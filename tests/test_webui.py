import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from webui import human_size, list_library, parse_progress, record_history, safe_media_path  # noqa: E402


def test_parse_progress():
    p = parse_progress("[download]  45.2% of   10.00MiB at    2.00MiB/s ETA 00:03")
    assert p["percent"] == 45.2 and "2.00MiB/s" in p["speed"] and p["eta"] == "00:03"
    assert parse_progress("[download] 100% of 10MiB")["percent"] == 100
    assert parse_progress("hello") is None


def test_library_and_history(tmp_path):
    (tmp_path / "a.mp4").write_bytes(b"x" * 2048)
    (tmp_path / "b.mp3").write_bytes(b"y")
    (tmp_path / "c.txt").write_text("no")
    record_history(tmp_path, "a.mp4", {"url": "https://youtu.be/x", "quality": "720",
                                       "format": "mp4"})
    items = list_library(tmp_path)
    assert {i["name"] for i in items} == {"a.mp4", "b.mp3"}
    a = next(i for i in items if i["name"] == "a.mp4")
    assert a["url"] == "https://youtu.be/x" and a["is_video"] and a["size"] == 2048


def test_safe_path_blocks_traversal(tmp_path):
    (tmp_path / "a.mp4").write_bytes(b"x")
    assert safe_media_path(str(tmp_path / "a.mp4"), tmp_path) is not None
    assert safe_media_path("/etc/passwd", tmp_path) is None
    assert safe_media_path(str(tmp_path / ".." / "a.mp4"), tmp_path) is None


def test_human_size():
    assert human_size(512) == "512 B"
    assert "KB" in human_size(2048)
    assert "MB" in human_size(5 * 1024 * 1024)
