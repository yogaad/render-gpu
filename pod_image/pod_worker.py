#!/usr/bin/env python3
"""Worker di dalam pod RunPod. Tanpa dependensi ke kode dispatcher.

Baca job.json {id, kind, params, materials:[{name, path|url}]}, kerjakan, tulis out/result.json.
- asr    : faster-whisper large-v3-turbo, vad_filter=True (WAJIB — tanpa VAD ada halusinasi
           intro), word_timestamps=True (timestamp kata ASLI, bukan bagi-rata).
- proses : PARALEL di pod: Whisper turbo (audio dari video) + preview 480p NVENC
           (-hwaccel cuda). Transkrip + preview dikembalikan.
- render : per momen: ekstrak -c copy (padding ±2 dtk) -> trim -> crop 9:16 ->
           burn-in subtitle (diiris dari transkrip, waktu digeser) -> h264_nvenc;
           NVENC gagal -> libx264 dan dicatat di hasil.
"""
import argparse
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

MODEL_DIR = "/opt/models/whisper-large-v3-turbo"


def sh(cmd, **kw):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, **kw)


def fetch_materials(job, workdir):
    """Unduh bahan lewat tautan HTTP bila ada URL; ukur kecepatan tarik (MB/s)
    untuk log dispatcher (kriteria mas: HTTP >= 15 MB/s stabil)."""
    import time
    local = {}
    stats = {}
    for m in job.get("materials", []):
        dest = workdir / m["name"]
        if m.get("url"):
            t0 = time.time()
            urllib.request.urlretrieve(m["url"], dest)
            dt = max(time.time() - t0, 0.01)
            stats = {"mode": "http",
                     "down_MBps": round(dest.stat().st_size / 1e6 / dt, 2),
                     "bytes": dest.stat().st_size}
        elif m.get("path"):
            dest = Path(m["path"])
        local[m["name"]] = dest
    return local, stats


def do_asr(job, workdir, outdir, materials):
    from faster_whisper import WhisperModel

    src = next(iter(materials.values()))
    params = job.get("params", {})
    model = WhisperModel(MODEL_DIR, device="cuda", compute_type="float16")
    segments_iter, info = model.transcribe(
        str(src),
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


def do_proses(job, workdir, outdir, materials):
    """Job 'proses': Whisper + preview 480p NVENC berjalan PARALEL di pod."""
    import threading

    src = next(iter(materials.values()))
    holder = {}

    def _whisper():
        try:
            holder["asr"] = do_asr(job, workdir, outdir, materials)
        except Exception as e:  # diteruskan setelah thread preview selesai
            holder["asr_error"] = e

    t = threading.Thread(target=_whisper)
    t.start()
    # Batas bitrate preview (aturan mas 2026-12-06): video MAKS 500 kbps +
    # audio 64 kbps mono — cukup untuk editor; preview 41,8 mnt ≈ 175 MB.
    # (Sebelumnya tak terkendali: preview tes pertama 819 MB, unggah balik >9 mnt.)
    preview = outdir / "preview.mp4"
    r = sh(f"ffmpeg -v error -y -hwaccel cuda -i \"{src}\" -vf scale=-2:480 "
           f"-c:v h264_nvenc -preset p4 -b:v 500k -c:a aac -b:a 64k -ac 1 \"{preview}\"")
    encoder = "h264_nvenc"
    if r.returncode != 0 or not preview.exists():
        encoder = "libx264"
        r = sh(f"ffmpeg -v error -y -i \"{src}\" -vf scale=-2:480 "
               f"-c:v libx264 -preset veryfast -b:v 500k -c:a aac -b:a 64k -ac 1 \"{preview}\"")
        if r.returncode != 0:
            raise RuntimeError(f"preview gagal: {r.stderr[-200:]}")
    t.join()
    if "asr_error" in holder:
        raise holder["asr_error"]
    return {"ok": True, "kind": "proses",
            "transcript": holder["asr"]["transcript"],
            "preview": {"file": "preview.mp4", "encoder": encoder,
                        "bytes": preview.stat().st_size}}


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


def do_render(job, workdir, outdir, materials):
    """Job 'render': pod BARU per job (diatur dispatcher). Per momen: ekstrak
    -c copy dengan padding ±2 dtk -> trim presisi -> crop 9:16 -> burn-in
    subtitle dari transkrip -> NVENC."""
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
        r = sh(f"ffmpeg -v error -y -ss {pad_start} -i \"{src}\" "
               f"-t {end - pad_start + 2.0} -c copy \"{raw}\"")
        if r.returncode != 0:
            raise RuntimeError(f"ekstrak -c copy gagal untuk {name}: {r.stderr[-200:]}")
        vf = []
        crop = clip.get("crop", "center")
        if isinstance(crop, dict):
            # Koordinat crop dari server (skema mas 2026-12-06): deteksi wajah
            # YuNet + smoothing jalan di SERVER atas preview 480p; koordinat
            # diskalakan ke resolusi bahan HQ dan dikirim sebagai params.
            # Pod TIDAK menjalankan deteksi wajah — hanya mengikuti koordinat.
            cw, chh = int(crop["w"]), int(crop["h"])
            cx, cy = int(crop["x"]), int(crop["y"])
            vf.append(f"crop={cw}:{chh}:{cx}:{cy},scale=1080:1920")
        elif crop == "center":
            vf.append("crop=ih*9/16:ih,scale=1080:1920")
        if clip.get("subtitles", True) and segments:
            srt_path = workdir / f"clip-{i + 1:03d}.srt"
            srt_path.write_text(_clip_srt(segments, start, end))
            vf.append(f"subtitles={srt_path}:force_style='FontSize=22,"
                      f"PrimaryColour=&HFFFFFF,OutlineColour=&H80000000,"
                      f"BorderStyle=1,Outline=2'")
        vf_arg = f"-vf {','.join(vf)}" if vf else ""
        base = (f"ffmpeg -v error -y -ss {start - pad_start} -i \"{raw}\" -t {dur} {vf_arg}")
        r = sh(f"{base} -c:v h264_nvenc -preset p4 -b:v 6M -c:a aac \"{dest}\"")
        nvenc = r.returncode == 0 and dest.exists()
        if not nvenc:
            r = sh(f"{base} -c:v libx264 -preset medium -crf 20 -c:a aac \"{dest}\"")
            if r.returncode != 0:
                raise RuntimeError(f"ffmpeg gagal untuk {name}: {r.stderr[-200:]}")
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
    elif job["kind"] == "proses":
        result = do_proses(job, workdir, outdir, materials)
    elif job["kind"] == "render":
        result = do_render(job, workdir, outdir, materials)
    else:
        raise ValueError(f"kind tidak dikenal: {job['kind']}")
    if transfer_stats:
        result["_transfer"] = transfer_stats
    (outdir / "result.json").write_text(json.dumps(result, ensure_ascii=False))
    print("OK", job["kind"])


if __name__ == "__main__":
    main()
