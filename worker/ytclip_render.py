"""Job "render" untuk ytclip: potong, crop 9:16, subtitle/overlay, encode NVENC.

Dipindah apa adanya dari pod_worker lama (kontrak params ytclip tidak berubah):
params.clips[] = {start, end|duration, output?, crop?, ass?|srt?|subtitles?,
logo?, intro?}, params.transcript opsional untuk irisan subtitle.
NVENC gagal -> libx264, dicatat per file di outputs[].nvenc.
"""
import subprocess


def sh(cmd):
    """Jalankan argv langsung tanpa shell (quote force_style di filtergraph
    termakan shell kalau lewat shell)."""
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True)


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


def _encode(base, dest, dur=None):
    """Encode NVENC, jatuh ke libx264 bila NVENC gagal (pola lama do_render).
    dur -> '-t' di posisi OPSI KELUARAN (sesudah semua -i): menaruhnya di
    antara dua -i membuatnya terbaca sebagai opsi masukan input berikutnya
    (bug cabang logo: durasi klip lari ke panjang bahan)."""
    from nvenc import nvenc_ok
    potong = ["-t", str(dur)] if dur else []
    if nvenc_ok():
        r = sh(base + potong + ["-c:v", "h264_nvenc", "-preset", "p4", "-b:v", "6M",
                                "-c:a", "aac", str(dest)])
        if r.returncode == 0 and dest.exists():
            return True
    r = sh(base + potong + ["-c:v", "libx264", "-preset", "medium", "-crf", "20",
                            "-c:a", "aac", str(dest)])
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


def render(params, src, workdir, outdir, progress=lambda f, n: None):
    """Job 'render': pod BARU per job (diatur dispatcher). Bahan = potongan HQ
    pendek dari server. Per momen: ekstrak -c copy -> trim presisi -> crop
    9:16 (koordinat dari server bila ada) -> burn-in subtitle -> NVENC.
    Overlay opsional dari server (kontrak gpu-overlay): 'ass' (teks ASS utuh:
    subtitle + watermark teks), 'logo' (PNG + posisi), 'intro' (segmen
    frame-beku + judul ASS + audio TTS). Tanpa ketiganya: perilaku lama persis."""
    if src is None:
        raise ValueError("job render butuh material_url (potongan video)")
    transcript = params.get("transcript") or {}
    segments = transcript.get("segments") or []
    outputs = []
    clips = params.get("clips") or []
    if not clips:
        raise ValueError("params.clips kosong")
    for i, clip in enumerate(clips):
        progress(0.05 + 0.9 * i / len(clips), f"klip {i + 1} dari {len(clips)}")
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
