"""Tes overlay pod (kontrak gpu-overlay): ass (watermark teks), logo, intro.
Memakai ffmpeg ASLI host (NVENC absen -> jalur fallback libx264 _encode).
Juga menegaskan zero-copy: ekstrak bahan tetap '-c copy'."""
import base64
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pod_image"))
import pod_worker  # noqa: E402

ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,48,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,2,0,2,10,10,60,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,Halo dunia
Dialogue: 1,0:00:00.00,0:00:02.00,Default,,0,0,0,,BRANDKU
"""


def _buat_sumber(p: Path):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=1280x720:rate=30:duration=6",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-shortest", str(p)], check=True, capture_output=True, timeout=60)


def _png_b64(p: Path) -> str:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=red:size=120x60", "-frames:v", "1", str(p)],
                   check=True, capture_output=True, timeout=30)
    return base64.b64encode(p.read_bytes()).decode()


def _mp3_b64(p: Path) -> str:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=660:duration=2.5", str(p)],
                   check=True, capture_output=True, timeout=30)
    return base64.b64encode(p.read_bytes()).decode()


def _durasi(p: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "format=duration", "-of", "csv=p=0", str(p)],
                         check=True, capture_output=True, text=True, timeout=30)
    return float(out.stdout.strip())


@pytest.fixture()
def bahan(tmp_path):
    src = tmp_path / "section.mp4"
    _buat_sumber(src)
    return src


def test_render_polos_tetap_zero_copy_dan_jalan(bahan, tmp_path, monkeypatch):
    perintah = []
    asli = pod_worker.sh

    def catat(cmd, **kw):
        perintah.append([str(c) for c in cmd] if isinstance(cmd, (list, tuple)) else [cmd])
        return asli(cmd, **kw)

    monkeypatch.setattr(pod_worker, "sh", catat)
    job = {"params": {"clips": [{"start": 1.0, "end": 3.0, "output": "polos.mp4",
                                 "crop": {"x": 100, "y": 0, "w": 405, "h": 720},
                                 "srt": "1\n00:00:00,000 --> 00:00:01,500\nHalo\n",
                                 "subtitles": True}]}}
    (tmp_path / "w").mkdir(exist_ok=True); (tmp_path / "o").mkdir(exist_ok=True)
    hasil = pod_worker.do_render(job, tmp_path / "w", tmp_path / "o", {"section.mp4": bahan})
    keluar = tmp_path / "o" / "polos.mp4"
    assert hasil["outputs"][0]["file"] == "polos.mp4"
    assert keluar.is_file() and abs(_durasi(keluar) - 2.0) < 0.4
    ekstrak = perintah[0]
    assert "-c" in ekstrak and "copy" in ekstrak   # zero-copy utuh


def test_render_watermark_ass_dan_logo(bahan, tmp_path):
    logo = _png_b64(tmp_path / "logo.png")
    job = {"params": {"clips": [{"start": 1.0, "end": 3.0, "output": "wm.mp4",
                                 "crop": {"x": 100, "y": 0, "w": 405, "h": 720},
                                 "ass": ASS,
                                 "logo": {"png_b64": logo, "size_pct": 18,
                                          "opacity": 0.9, "pos": "tr"}}]}}
    (tmp_path / "w").mkdir(exist_ok=True); (tmp_path / "o").mkdir(exist_ok=True)
    hasil = pod_worker.do_render(job, tmp_path / "w", tmp_path / "o", {"section.mp4": bahan})
    keluar = tmp_path / "o" / "wm.mp4"
    assert hasil["outputs"][0]["bytes"] > 0 and keluar.is_file()
    assert abs(_durasi(keluar) - 2.0) < 0.4


def test_render_intro_segmen_menambah_durasi(bahan, tmp_path):
    audio = _mp3_b64(tmp_path / "intro.mp3")
    job = {"params": {"clips": [{"start": 1.0, "end": 3.0, "output": "intro.mp4",
                                 "crop": {"x": 100, "y": 0, "w": 405, "h": 720},
                                 "srt": "1\n00:00:00,000 --> 00:00:01,500\nHalo\n",
                                 "subtitles": True,
                                 "intro": {"dur": 2.5, "ass": ASS, "audio_b64": audio}}]}}
    (tmp_path / "w").mkdir(exist_ok=True); (tmp_path / "o").mkdir(exist_ok=True)
    pod_worker.do_render(job, tmp_path / "w", tmp_path / "o", {"section.mp4": bahan})
    keluar = tmp_path / "o" / "intro.mp4"
    assert keluar.is_file()
    assert abs(_durasi(keluar) - 4.5) < 0.6   # 2,5 intro + 2,0 klip
