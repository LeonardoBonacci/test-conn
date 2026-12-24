"""Turn an audio file into a cheap newsreader-style video with ffmpeg.

Usage: python3 news.py out.wav "HEADLINE" ["ticker text"] [--background ChimpanzeeNews.png] [--output news.mp4] [--talking]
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
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}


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


def headline_fontsize(headline, max_size=36, min_size=18, margin=30):
    # Uppercase Arial Black averages ~0.7 em per character; shrink long headlines to fit the banner.
    fitting = int((WIDTH - 2 * margin) / (0.72 * max(len(headline), 1)))
    return max(min_size, min(max_size, fitting))


def is_video(path):
    return Path(path).suffix.lower() in VIDEO_EXTENSIONS


def make_video(audio, headline, ticker="", output="news.mp4", background=DEFAULT_BACKGROUND, talking=False):
    ffmpeg = find_ffmpeg()
    ticker = ticker or headline

    with tempfile.TemporaryDirectory() as tmp:
        if talking and not is_video(background):
            from lipsync import animate

            print("Animating the anchor...")
            background = animate(background, audio, Path(tmp, "talking.mp4"), with_audio=False)
        if is_video(background):
            background_input = ["-stream_loop", "-1", "-i", str(background)]
        else:
            background_input = ["-loop", "1", "-framerate", str(FPS), "-i", str(background)]

        # textfile= avoids ffmpeg's escaping rules for quotes, colons, etc.
        headline_file = Path(tmp, "headline.txt")
        ticker_file = Path(tmp, "ticker.txt")
        headline_file.write_text(headline.upper())
        ticker_file.write_text(f"{ticker.upper()}   +++   ")

        text = f"fontfile='{FONT}'"
        headline_size = headline_fontsize(headline)
        filters = (
            f"[0:v]fps={FPS},scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,crop={WIDTH}:{HEIGHT},"
            "drawbox=y=600:w=iw:h=64:color=0xc00000@0.92:t=fill,"
            f"drawtext={text}:textfile='{headline_file}':expansion=none:fontsize={headline_size}:fontcolor=white:x=30:y=632-th/2,"
            "drawbox=y=664:w=iw:h=56:color=black@0.85:t=fill,"
            f"drawtext={text}:textfile='{ticker_file}':expansion=none:fontsize=30:fontcolor=yellow:"
            "x=w-mod(t*220\\,w+tw):y=676[v]"
        )

        subprocess.run(
            [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
             *background_input, "-i", str(audio),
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
    parser.add_argument("--background", default=DEFAULT_BACKGROUND, help="Newsroom/anchor image or video")
    parser.add_argument("--output", default="news.mp4")
    parser.add_argument("--talking", action="store_true", help="Lip-sync the anchor image to the audio (see lipsync.py)")
    args = parser.parse_args()
    video = make_video(args.audio, args.headline, args.ticker, args.output, args.background, args.talking)
    print(f"Wrote {video}")


if __name__ == "__main__":
    main()
