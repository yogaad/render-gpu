#!/usr/bin/env python3
"""Worker di dalam pod RunPod. Tanpa dependensi ke kode dispatcher.

Baca job.json {id, kind, params, materials:[{name, path|url}]}, kerjakan, tulis out/result.json.
- asr    : faster-whisper large-v3-turbo, vad_filter=True (WAJIB — tanpa VAD ada halusinasi
           intro), word_timestamps=True (timestamp kata ASLI, bukan bagi-rata).
- render : ffmpeg per klip (potong -> crop 9:16 -> burn-in subtitle -> h264_nvenc;
           NVENC gagal -> libx264 dan dicatat di hasil).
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
    local = {}
    for m in job.get("materials", []):
        dest = workdir / m["name"]
        if m.get("url"):
            urllib.request.urlretrieve(m["url"], dest)
        elif m.get("path"):
            dest = Path(m["path"])
        local[m["name"]] = dest
    return local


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


def do_render(job, workdir, outdir, materials):
    params = job.get("params", {})
    src = next(iter(materials.values()))
    srt = materials.get("transcript.srt") or materials.get("subtitles.srt")
    outputs = []
    for i, clip in enumerate(params.get("clips", [])):
        name = clip.get("output") or f"clip-{i + 1:03d}.mp4"
        dest = outdir / name
        vf = []
        if clip.get("crop", "center") == "center":
            vf.append("crop=ih*9/16:ih,scale=1080:1920")
        if clip.get("subtitles", bool(srt)) and srt:
            vf.append(f"subtitles={srt}:force_style='FontSize=22,PrimaryColour=&HFFFFFF,"
                      f"OutlineColour=&H80000000,BorderStyle=1,Outline=2'")
        vf_arg = f"-vf {','.join(vf)}" if vf else ""
        base = (f"ffmpeg -v error -y -ss {clip['start']} -i \"{src}\" -t {clip['duration']} {vf_arg}")
        r = sh(f"{base} -c:v h264_nvenc -preset p4 -b:v 6M -c:a aac \"{dest}\"")
        nvenc = r.returncode == 0 and dest.exists()
        if not nvenc:
            r = sh(f"{base} -c:v libx264 -preset medium -crf 20 -c:a aac \"{dest}\"")
            if r.returncode != 0:
                raise RuntimeError(f"ffmpeg gagal untuk {name}: {r.stderr[-200:]}")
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
    materials = fetch_materials(job, workdir)
    if job["kind"] == "asr":
        result = do_asr(job, workdir, outdir, materials)
    elif job["kind"] == "render":
        result = do_render(job, workdir, outdir, materials)
    else:
        raise ValueError(f"kind tidak dikenal: {job['kind']}")
    (outdir / "result.json").write_text(json.dumps(result, ensure_ascii=False))
    print("OK", job["kind"])


if __name__ == "__main__":
    main()
