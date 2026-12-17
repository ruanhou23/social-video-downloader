import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from downloader import build_command, detect_platform, read_batch, valid_url  # noqa: E402


def test_platforms():
    cases = {
        "https://www.youtube.com/watch?v=abc": "YouTube",
        "https://youtu.be/abc": "YouTube",
        "https://www.tiktok.com/@u/video/1": "TikTok",
        "https://fb.watch/abc": "Facebook",
        "https://www.instagram.com/reel/abc/": "Instagram",
        "https://x.com/u/status/1": "X/Twitter",
        "https://www.threads.net/@u/post/1": "Threads",
        "https://www.reddit.com/r/x/comments/1": "Reddit",
        "https://vimeo.com/123": "Vimeo",
        "https://dai.ly/x123": "Dailymotion",
        "https://www.twitch.tv/videos/1": "Twitch",
        "https://www.bilibili.com/video/BV1": "Bilibili",
        "https://b23.tv/abc": "Bilibili",
    }
    for url, name in cases.items():
        assert detect_platform(url) == name, url


def test_valid_url():
    assert valid_url("https://youtu.be/abc")
    assert not valid_url("youtu.be/abc")
    assert not valid_url("")


def test_build_command_mp3_and_subs(tmp_path):
    cmd = build_command("https://youtu.be/abc", tmp_path, fmt="mp3", subtitles=True,
                        cookies_browser="chrome")
    assert "--audio-format" in cmd and "mp3" in cmd
    assert "--write-subs" in cmd
    assert cmd[cmd.index("--cookies-from-browser") + 1] == "chrome"
    assert cmd[-1] == "https://youtu.be/abc"


def test_batch(tmp_path):
    f = tmp_path / "links.txt"
    f.write_text("# comment\nhttps://youtu.be/a\n\nhttps://vimeo.com/1\n", encoding="utf-8")
    assert read_batch(f) == ["https://youtu.be/a", "https://vimeo.com/1"]
