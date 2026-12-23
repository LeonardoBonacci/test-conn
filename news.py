"""Turn an audio file into a cheap newsreader-style video with ffmpeg.

Usage: python3 news.py out.wav "HEADLINE" ["ticker text"] [--background ChimpanzeeNews.png] [--output news.mp4]
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

WIDTH, HEIGHT, FPS = 1280, 720, 25
FONT = os.environ.get("NEWS_FONT", "/System/Library/Fonts/Supplemental/Arial Black.ttf")
DEFAULT_BACKGROUND = Path(__file__).resolve().parent / "ChimpanzeeNews.png"


def _has_drawtext(ffmpeg):
    result = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True)
    return " drawtext " in result.stdout


def find_ffmpeg():
    """Return an ffmpeg binary that supports drawtext (Homebrew's build doesn't)."""
    candidates = [os.environ.get("FFMPEG"), shutil.which("ffmpeg"), "/opt/homebrew/bin/ffmpeg"]
    for candidate in filter(None, candidates):
        if Path(candidate).exists() and _has_drawtext(candidate):
            return candidate
    try:
        import imageio_ffmpeg
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "imageio-ffmpeg"], check=True)
        import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def audio_duration(ffmpeg, audio):
    # The bundled ffmpeg has no ffprobe, so read "Duration: HH:MM:SS.xx" from its banner.
    info = subprocess.run([ffmpeg, "-hide_banner", "-i", str(audio)], capture_output=True, text=True).stderr
    match = re.search(r"Duration: (\d+):(\d+):([\d.]+)", info)
    if not match:
        raise RuntimeError(f"Could not read duration of {audio}")
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def make_video(audio, headline, ticker="", output="news.mp4", background=DEFAULT_BACKGROUND):
    ffmpeg = find_ffmpeg()
    ticker = ticker or headline

    with tempfile.TemporaryDirectory() as tmp:
        # textfile= avoids ffmpeg's escaping rules for quotes, colons, etc.
        headline_file = Path(tmp, "headline.txt")
        ticker_file = Path(tmp, "ticker.txt")
        headline_file.write_text(headline.upper())
        ticker_file.write_text(f"{ticker.upper()}   +++   ")

        text = f"fontfile='{FONT}'"
        filters = (
            f"[0:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,crop={WIDTH}:{HEIGHT},"
            "drawbox=y=600:w=iw:h=64:color=0xc00000@0.92:t=fill,"
            f"drawtext={text}:textfile='{headline_file}':expansion=none:fontsize=36:fontcolor=white:x=30:y=612,"
            "drawbox=y=664:w=iw:h=56:color=black@0.85:t=fill,"
            f"drawtext={text}:textfile='{ticker_file}':expansion=none:fontsize=30:fontcolor=yellow:"
            "x=w-mod(t*220\\,w+tw):y=676[v]"
        )

        subprocess.run(
            [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
             "-loop", "1", "-framerate", str(FPS), "-i", str(background), "-i", str(audio),
             "-filter_complex", filters, "-map", "[v]", "-map", "1:a",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", "-t", f"{audio_duration(ffmpeg, audio):.3f}", str(output)],
            check=True,
        )
    return Path(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio")
    parser.add_argument("headline")
    parser.add_argument("ticker", nargs="?", default="")
    parser.add_argument("--background", default=DEFAULT_BACKGROUND, help="Newsroom/anchor image template")
    parser.add_argument("--output", default="news.mp4")
    args = parser.parse_args()
    print(f"Wrote {make_video(args.audio, args.headline, args.ticker, args.output, args.background)}")


if __name__ == "__main__":
    main()
