"""Regresi kompatibilitas H.264 Galeri iPhone untuk kedua encoder."""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pod_image"))
import pod_worker  # noqa: E402


EXPECTED_IPHONE_ARGS = [
    "-profile:v", "high", "-level:v", "4.2",
    "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
    "-video_track_timescale", "15360",
]


def test_encode_memuat_argumen_iphone_pada_nvenc_dan_libx264(tmp_path, monkeypatch):
    perintah = []

    def fake_sh(cmd, **kw):
        perintah.append(cmd)
        return subprocess.CompletedProcess(cmd, 1 if len(perintah) == 1 else 0,
                                           "", "nvenc gagal")

    monkeypatch.setattr(pod_worker, "sh", fake_sh)
    pod_worker._encode(["ffmpeg", "-y", "-i", "input.mp4"], tmp_path / "output.mp4")

    assert len(perintah) == 2
    assert "h264_nvenc" in perintah[0]
    assert "libx264" in perintah[1]
    for cmd in perintah:
        for arg, value in zip(EXPECTED_IPHONE_ARGS[::2],
                              EXPECTED_IPHONE_ARGS[1::2]):
            i = cmd.index(arg)
            assert cmd[i + 1] == value
