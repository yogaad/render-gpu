#!/usr/bin/env python3
"""Worker di dalam pod RunPod. Tanpa dependensi ke kode dispatcher.

Baca job.json {id, kind, params, materials:[{name, path|url}], upload_url?},
kerjakan, tulis out/result.json, lalu (bila ada upload_url) unggah seluruh
out/ lewat uploader.py — SATU proses, chunk + resume, timeout eksplisit.

Model job resmi (mas, 2026-12-06 — job "proses" RESMI MATI):
- asr    : bahan = file AUDIO saja (server mengunduh bestaudio). Pod hanya
           menjalankan faster-whisper large-v3-turbo, vad_filter=True (WAJIB
           — tanpa VAD ada halusinasi intro), word_timestamps=True (timestamp
           kata ASLI, bukan bagi-rata). Preview BUKAN urusan pod.
- render : bahan = potongan HQ pendek (yt-dlp --download-sections di server).
           Per momen: trim -> crop 9:16 memakai KOORDINAT yang sudah dihitung
           server (YuNet+smoothing dari video 480p, diskalakan ke resolusi
           potongan) -> burn-in subtitle (irisan SRT dari server / diiris dari
           transkrip) -> h264_nvenc; NVENC gagal -> libx264, dicatat di hasil.
           Pod TIDAK menjalankan deteksi wajah.
"""
import argparse
import json
import subprocess
import sys
import urllib.request
from pathlib import Path


def _gpu_lib_bootstrap():
    """Muat pustaka CUDA dari wheel pip (nvidia-*-cu12) secara eksplisit.

    Pustaka itu tinggal di site-packages/nvidia/*/lib — BUKAN path loader
    sistem — dan sesi SSH tidak mewarisi LD_LIBRARY_PATH dari ENV image.
    Snippet LD dispatcher pun tidak bisa diandalkan: ia memakai
    os.path.dirname(nvidia.cublas.__file__), padahal nvidia.cublas adalah
    paket namespace (__file__ = None) sehingga path yang dihasilkan kosong
    dan ctranslate2 gagal dengan 'Library libcublas.so.12 is not found or
    cannot be loaded' (terbukti di pod 2026-12-06 + reproduksi container).
    Bootstrap ini membuat worker mandiri dari env pemanggil: daftarkan
    semua dir lib nvidia ke LD_LIBRARY_PATH lalu CDLL RTLD_GLOBAL SONAME
    kuncinya SEBELUM faster-whisper/ctranslate2 diimpor.
    """
    import ctypes
    import glob
    import os
    import sysconfig

    purelib = sysconfig.get_paths().get("purelib", "")
    libdirs = sorted(glob.glob(os.path.join(purelib, "nvidia", "*", "lib")))
    if not libdirs:
        return
    cur = os.environ.get("LD_LIBRARY_PATH", "")
    os.environ["LD_LIBRARY_PATH"] = ":".join(libdirs + ([cur] if cur else []))
    for name in ("libcudart.so.12", "libcublas.so.12", "libcublasLt.so.12",
                 "libcudnn.so.9"):
        for d in libdirs:
            p = os.path.join(d, name)
            if os.path.exists(p):
                try:
                    ctypes.CDLL(p, mode=ctypes.RTLD_GLOBAL)
                except OSError:
                    pass
                break


_gpu_lib_bootstrap()

MODEL_DIR = "/opt/models/whisper-large-v3-turbo"

# ATURAN CADANGAN preview (mas, 2026-12-06): preview saat ini BUKAN urusan
# pod — server mengunduh video 480p langsung sebagai preview, tanpa encode.
# Konstanta ini hanya berlaku BILA suatu saat preview dibuat di pod lagi:
# bitrate video MAKS 500 kbps, audio 64 kbps mono, tinggi 480.
PREVIEW_MAX_VIDEO_KBPS = 500
PREVIEW_AUDIO_KBPS = 64
PREVIEW_HEIGHT = 480


def sh(cmd, **kw):
    """Jalankan perintah: list = argv langsung (TANPA shell), str = shell.

    Jalur render WAJIB argv: filtergraph memuat quote force_style
    ('FontSize=..,PrimaryColour=..') yang termakan shell sehingga ffmpeg
    membaca 'PrimaryColour' sebagai filter terpisah dan gagal
    ("No such filter: 'PrimaryColour'", terbukti di pod 2026-12-06).
    """
    if isinstance(cmd, (list, tuple)):
        return subprocess.run([str(c) for c in cmd],
                              capture_output=True, text=True, **kw)
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, **kw)


def fetch_materials(job, workdir):
    """Unduh bahan lewat tautan HTTP bila ada URL — streaming per potongan
    1 MB dengan timeout soket eksplisit 300 dtk; ukur kecepatan tarik (MB/s)
    untuk log dispatcher (kriteria mas: HTTP >= 15 MB/s stabil)."""
    import time
    local = {}
    stats = {}
    for m in job.get("materials", []):
        dest = workdir / m["name"]
        if m.get("url"):
            t0 = time.time()
            req = urllib.request.Request(
                m["url"], headers={"User-Agent": "render-gpu-pod"})
            with urllib.request.urlopen(req, timeout=300) as resp, \
                    open(dest, "wb") as f:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
            dt = max(time.time() - t0, 0.01)
            stats = {"mode": "http",
                     "down_MBps": round(dest.stat().st_size / 1e6 / dt, 2),
                     "bytes": dest.stat().st_size}
        elif m.get("path"):
            dest = Path(m["path"])
        local[m["name"]] = dest
    return local, stats


def load_audio_ffmpeg(src):
    """Decode audio jadi float32 array 16kHz mono PAKAI FFMPEG - bypass PyAV total.

    Alternatif permanen (perintah mas 2026-12-06: retry 2x gagal = ganti cara):
    faster-whisper.decode_audio memakai av.open(metadata_errors=) yang crash
    di PyAV >=14. Dengan array, transcribe() tidak menyentuh PyAV sama sekali,
    jadi versi av berapa pun di image tidak masalah.
    """
    import numpy as np
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(src),
         "-f", "f32le", "-ac", "1", "-ar", "16000", "-"],
        capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg decode gagal: {r.stderr.decode()[-200:]}")
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


def do_asr(job, workdir, outdir, materials):
    from faster_whisper import WhisperModel

    src = next(iter(materials.values()))
    params = job.get("params", {})
    model = WhisperModel(MODEL_DIR, device="cuda", compute_type="float16")
    segments_iter, info = model.transcribe(
        load_audio_ffmpeg(src),
        language=params.get("language") or None,
        vad_filter=True,
        word_timestamps=True,
    )
    segments, words = [], []
    for i, seg in enumerate(segments_iter):
        seg_words = [{"word": w.word, "start": w.start, "end": w.end,
                      "probability": getattr(w, "probability", None)}
                     for w in (seg.words or [])]
        words.extend(seg_words)
        segments.append({"id": i, "seek": int(seg.start * 100), "start": seg.start,
                         "end": seg.end, "text": seg.text,
                         "avg_logprob": seg.avg_logprob,
                         "no_speech_prob": seg.no_speech_prob, "words": seg_words})
    transcript = {"task": "transcribe", "language": info.language,
                  "duration": info.duration,
                  "text": "".join(s["text"] for s in segments),
                  "segments": segments, "words": words}
    (outdir / "transcript.json").write_text(json.dumps(transcript, ensure_ascii=False))

    def ts(t):
        h, rem = divmod(t, 3600)
        m, s = divmod(rem, 60)
        return f"{int(h):02d}:{int(m):02d}:{s:06.3f}".replace(".", ",")

    srt = "\n".join(f"{i + 1}\n{ts(s['start'])} --> {ts(s['end'])}\n{s['text'].strip()}\n"
                    for i, s in enumerate(segments))
    (outdir / "transcript.srt").write_text(srt)
    return {"ok": True, "kind": "asr", "transcript": transcript}


def _ts(t):
    h, rem = divmod(max(t, 0.0), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{s:06.3f}".replace(".", ",")


def _clip_srt(segments, start, end):
    """Iris segmen transkrip ke jendela klip dan geser waktunya ke 0."""
    lines, n = [], 0
    for seg in segments or []:
        if seg["end"] <= start or seg["start"] >= end:
            continue
        n += 1
        lines.append(f"{n}\n{_ts(seg['start'] - start)} --> {_ts(seg['end'] - start)}\n"
                     f"{seg['text'].strip()}\n")
    return "\n".join(lines)


H264_IPHONE_ARGS = [
    "-profile:v", "high", "-level:v", "4.2",
    "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
    "-video_track_timescale", "15360",
]


def _encode(base, dest, dur=None):
    """Encode NVENC, jatuh ke libx264 bila NVENC gagal (pola lama do_render).
    dur -> '-t' di posisi OPSI KELUARAN (sesudah semua -i): menaruhnya di
    antara dua -i membuatnya terbaca sebagai opsi masukan input berikutnya
    (bug cabang logo: durasi klip lari ke panjang bahan)."""
    potong = ["-t", str(dur)] if dur else []
    r = sh(base + potong + ["-c:v", "h264_nvenc", "-preset", "p4", "-b:v", "6M",
                            *H264_IPHONE_ARGS, "-c:a", "aac", str(dest)])
    if r.returncode == 0 and dest.exists():
        return True
    r = sh(base + potong + ["-c:v", "libx264", "-preset", "medium", "-crf", "20",
                            *H264_IPHONE_ARGS, "-c:a", "aac", str(dest)])
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg gagal untuk {dest.name}: {r.stderr[-200:]}")
    return False


_LOGO_X = {"l": "40", "c": "(W-w)/2", "r": "W-w-40"}
_LOGO_Y = {"t": "40", "m": "(H-h)/2", "b": "H-h-40"}


def _logo_chain(logo, workdir, idx):
    """Siapkan berkas logo + potongan filter overlay (posisi meniru
    graph.logo_piece ytclip: margin 40 di kanvas 1080x1920)."""
    import base64
    path = workdir / f"logo-{idx + 1:03d}.png"
    path.write_bytes(base64.b64decode(logo["png_b64"]))
    pct = max(3.0, min(80.0, float(logo.get("size_pct") or 18)))
    op = max(0.05, min(1.0, float(logo.get("opacity") if logo.get("opacity") is not None else 0.9)))
    lw = int(1080 * pct / 100)
    lw -= lw % 2
    pos = logo.get("pos") or "tr"
    r_, c_ = ("m", "c") if pos == "c" else (pos[0], pos[1])
    chain = (f"[1:v]scale={lw}:-1,format=rgba,colorchannelmixer=aa={op:.2f}[lg];"
             f"[base][lg]overlay={_LOGO_X[c_]}:{_LOGO_Y[r_]}:format=auto[vout]")
    return path, chain


def _intro_segment(raw, seek, crop_scale, clip, workdir, idx, intro):
    """Segmen intro ala ytclip lokal: frame pertama klip dibekukan, judul
    besar (ASS dari server) di atasnya, audio = suara TTS dari server
    (audio_b64) atau sunyi. Encode 30 fps supaya concat -c copy valid."""
    import base64
    frame = workdir / f"frame-{idx + 1:03d}.png"
    r = sh(["ffmpeg", "-v", "error", "-y", "-ss", str(seek), "-i", str(raw),
            "-frames:v", "1", "-vf", crop_scale, str(frame)])
    if r.returncode != 0:
        raise RuntimeError(f"ambil frame intro gagal: {r.stderr[-200:]}")
    ass = workdir / f"intro-{idx + 1:03d}.ass"
    ass.write_text(intro["ass"])
    dur = float(intro["dur"])
    if intro.get("audio_b64"):
        audio = workdir / f"intro-{idx + 1:03d}.mp3"
        audio.write_bytes(base64.b64decode(intro["audio_b64"]))
        ain = ["-i", str(audio)]
        amap = ["-map", "0:v", "-map", "1:a"]
    else:
        ain = ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
        amap = ["-map", "0:v", "-map", "1:a"]
    dest = workdir / f"intro-{idx + 1:03d}.mp4"
    base = ["ffmpeg", "-v", "error", "-y", "-loop", "1", "-framerate", "30",
            "-i", str(frame), *ain, *amap,
            "-vf", f"ass={ass}", "-t", str(dur), "-r", "30",
            "-ar", "44100", "-ac", "2"]
    _encode(base, dest)
    return dest


def do_render(job, workdir, outdir, materials):
    """Job 'render': pod BARU per job (diatur dispatcher). Bahan = potongan HQ
    pendek dari server. Per momen: ekstrak -c copy -> trim presisi -> crop
    9:16 (koordinat dari server bila ada) -> burn-in subtitle -> NVENC.
    Overlay opsional dari server (kontrak gpu-overlay): 'ass' (teks ASS utuh:
    subtitle + watermark teks), 'logo' (PNG + posisi), 'intro' (segmen
    frame-beku + judul ASS + audio TTS). Tanpa ketiganya: perilaku lama persis."""
    params = job.get("params", {})
    src = next(iter(materials.values()))
    transcript = params.get("transcript") or {}
    if not transcript and "transcript.json" in materials:
        transcript = json.loads(Path(materials["transcript.json"]).read_text())
    segments = transcript.get("segments") or []
    outputs = []
    for i, clip in enumerate(params.get("clips", [])):
        name = clip.get("output") or f"clip-{i + 1:03d}.mp4"
        dest = outdir / name
        start = float(clip["start"])
        end = float(clip.get("end") or start + float(clip.get("duration", 0)))
        dur = end - start
        raw = workdir / f"raw-{i + 1:03d}.mp4"
        pad_start = max(0.0, start - 2.0)
        r = sh(["ffmpeg", "-v", "error", "-y", "-ss", str(pad_start),
                "-i", str(src), "-t", str(end - pad_start + 2.0),
                "-c", "copy", str(raw)])
        if r.returncode != 0:
            raise RuntimeError(f"ekstrak -c copy gagal untuk {name}: {r.stderr[-200:]}")
        crop_scale = []
        crop = clip.get("crop")
        if isinstance(crop, dict) and {"x", "y", "w", "h"} <= set(crop):
            # Koordinat crop SUDAH dihitung server (YuNet + smoothing dari
            # video 480p, diskalakan ke resolusi potongan HQ ini). Pod TIDAK
            # menjalankan deteksi wajah — hanya memotong sesuai koordinat.
            crop_scale.append(f"crop={int(crop['w'])}:{int(crop['h'])}:"
                              f"{int(crop['x'])}:{int(crop['y'])},scale=1080:1920")
        elif clip.get("crop", "center") == "center":
            crop_scale.append("crop=ih*9/16:ih,scale=1080:1920")
        intro = clip.get("intro")
        if intro:
            crop_scale.append("fps=30")
        vf = list(crop_scale)
        if clip.get("ass"):
            # ASS utuh dari server: subtitle + watermark teks + gaya, sama
            # seperti render lokal (subs.build_ass). Menggantikan jalur SRT.
            ass_path = workdir / f"clip-{i + 1:03d}.ass"
            ass_path.write_text(clip["ass"])
            vf.append(f"ass={ass_path}")
        elif clip.get("subtitles", True):
            # Irisan SRT dari server (clip['srt']) didahulukan; cadangan:
            # iris sendiri dari segmen transkrip utuh.
            srt_text = clip.get("srt") or (
                _clip_srt(segments, start, end) if segments else "")
            if srt_text:
                srt_path = workdir / f"clip-{i + 1:03d}.srt"
                srt_path.write_text(srt_text)
                vf.append(f"subtitles={srt_path}:force_style='FontSize=22,"
                          f"PrimaryColour=&HFFFFFF,OutlineColour=&H80000000,"
                          f"BorderStyle=1,Outline=2'")
        logo = clip.get("logo")
        main_dest = workdir / f"main-{i + 1:03d}.mp4" if intro else dest
        base = ["ffmpeg", "-v", "error", "-y", "-ss", str(start - pad_start),
                "-i", str(raw)]
        if logo:
            logo_path, chain = _logo_chain(logo, workdir, i)
            fc = f"[0:v]{','.join(vf)}[base];{chain}" if vf else f"[0:v]null[base];{chain}"
            base += ["-i", str(logo_path), "-filter_complex", fc,
                     "-map", "[vout]", "-map", "0:a"]
        elif vf:
            base += ["-vf", ",".join(vf)]
        nvenc = _encode(base, main_dest, dur=dur)
        if intro:
            seg = _intro_segment(raw, start - pad_start, ",".join(crop_scale),
                                 clip, workdir, i, intro)
            lst = workdir / f"concat-{i + 1:03d}.txt"
            lst.write_text("file '%s'\nfile '%s'\n" % (seg, main_dest))
            r = sh(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
                    "-i", str(lst), "-c", "copy", str(dest)])
            if r.returncode != 0 or not dest.exists():
                raise RuntimeError(f"concat intro gagal untuk {name}: {r.stderr[-200:]}")
        raw.unlink(missing_ok=True)
        outputs.append({"file": name, "nvenc": nvenc,
                        "bytes": dest.stat().st_size})
    return {"ok": True, "kind": "render", "outputs": outputs}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    workdir = Path(args.job).resolve().parent
    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    job = json.loads(Path(args.job).read_text())
    materials, transfer_stats = fetch_materials(job, workdir)
    if job["kind"] == "asr":
        result = do_asr(job, workdir, outdir, materials)
    elif job["kind"] == "render":
        result = do_render(job, workdir, outdir, materials)
    else:
        raise ValueError(f"kind tidak dikenal / sudah pensiun: {job['kind']}")
    if transfer_stats:
        result["_transfer"] = transfer_stats
    (outdir / "result.json").write_text(json.dumps(result, ensure_ascii=False))
    if job.get("upload_url"):
        # Hasil balik: SATU uploader per job, chunk + resume (uploader.py).
        # Statistik unggah ditulis sebagai file terpisah lalu diunggah juga
        # (file yang sudah lengkap dilewati server secara idempoten).
        import uploader
        stats = uploader.upload_dir(job["upload_url"], outdir, job["id"])
        (outdir / "upload_stats.json").write_text(json.dumps(stats))
        uploader.upload_dir(job["upload_url"], outdir, job["id"])
    print("OK", job["kind"])


if __name__ == "__main__":
    main()
