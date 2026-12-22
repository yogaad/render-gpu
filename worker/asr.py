"""Job "asr": transkripsi faster-whisper large-v3-turbo (kontrak ytclip).

Hanya ada di image yang dibangun dengan WITH_WHISPER=1. vad_filter WAJIB
(tanpa VAD ada halusinasi intro); timestamp kata asli.
"""
import glob
import os
import subprocess
import sysconfig

MODEL_DIR = "/opt/models/whisper-large-v3-turbo"


def _load_cuda_libs():
    """Daftarkan pustaka CUDA dari wheel nvidia-* sebelum ctranslate2 diimpor
    (tanpa ini: 'libcublas.so.12 is not found')."""
    import ctypes
    libdirs = sorted(glob.glob(os.path.join(sysconfig.get_paths()["purelib"], "nvidia", "*", "lib")))
    for name in ("libcudart.so.12", "libcublas.so.12", "libcublasLt.so.12", "libcudnn.so.9"):
        for d in libdirs:
            p = os.path.join(d, name)
            if os.path.exists(p):
                try:
                    ctypes.CDLL(p, mode=ctypes.RTLD_GLOBAL)
                except OSError:
                    pass
                break


def _decode(src):
    """Audio -> float32 16 kHz mono lewat ffmpeg (hindari decode PyAV)."""
    import numpy as np
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src),
                        "-f", "f32le", "-ac", "1", "-ar", "16000", "-"], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg decode gagal: {r.stderr.decode()[-200:]}")
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


def transcribe(params, src):
    if src is None:
        raise ValueError("job asr butuh material_url (file audio)")
    try:
        _load_cuda_libs()
        from faster_whisper import WhisperModel
    except ImportError:
        raise RuntimeError("image worker ini dibangun tanpa Whisper (WITH_WHISPER=0)")
    model = WhisperModel(MODEL_DIR, device="cuda", compute_type="float16")
    seg_iter, info = model.transcribe(_decode(src), language=params.get("language") or None,
                                      vad_filter=True, word_timestamps=True)
    segments, words = [], []
    for i, seg in enumerate(seg_iter):
        sw = [{"word": w.word, "start": w.start, "end": w.end,
               "probability": getattr(w, "probability", None)} for w in (seg.words or [])]
        words.extend(sw)
        segments.append({"id": i, "seek": int(seg.start * 100), "start": seg.start,
                         "end": seg.end, "text": seg.text, "avg_logprob": seg.avg_logprob,
                         "no_speech_prob": seg.no_speech_prob, "words": sw})
    transcript = {"task": "transcribe", "language": info.language, "duration": info.duration,
                  "text": "".join(s["text"] for s in segments),
                  "segments": segments, "words": words}
    return {"ok": True, "kind": "asr", "transcript": transcript}
