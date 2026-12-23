"""Ask the local Ollama/Qwen model a question and speak the answer with Kokoro.

Usage: python3 ask.py "your question"
"""

import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

from news import DEFAULT_BACKGROUND, make_video

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen3:8b")
VOICE = os.environ.get("KOKORO_VOICE", "af_heart")

ROOT = Path(__file__).resolve().parent
MODEL_BASE_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
MODEL_FILE = ROOT / "kokoro-v1.0.onnx"
VOICES_FILE = ROOT / "voices-v1.0.bin"
OUTPUT_FILE = ROOT / "out.wav"
VIDEO_FILE = ROOT / "news.mp4"
BACKGROUND = os.environ.get("NEWS_BACKGROUND", DEFAULT_BACKGROUND)
LIPSYNC = os.environ.get("NEWS_LIPSYNC", "1") != "0"

SYSTEM_PROMPT = (
    "Your answers are read aloud by a text-to-speech engine. "
    "Reply in short, plain spoken sentences. No markdown, lists, code, or emojis."
)
HEADLINE_PROMPT = (
    "You write tabloid TV news graphics. Given a news segment, reply with exactly two lines: "
    "line 1 is an over-dramatic headline of at most 6 words, "
    "line 2 is a silly one-sentence ticker. No labels, quotes, markdown, or emojis."
)


def ensure_packages():
    try:
        import kokoro_onnx, soundfile  # noqa: F401
    except ImportError:
        print("Installing kokoro-onnx and soundfile...")
        subprocess.run([sys.executable, "-m", "pip", "install", "kokoro-onnx", "soundfile"], check=True)


def ensure_model_files():
    for path in (MODEL_FILE, VOICES_FILE):
        if path.exists():
            continue
        print(f"Downloading {path.name}...")
        partial = path.with_suffix(path.suffix + ".part")
        urllib.request.urlretrieve(f"{MODEL_BASE_URL}/{path.name}", partial)
        partial.replace(path)


def ask_ollama(prompt, system=SYSTEM_PROMPT):
    payload = {
        "model": OLLAMA_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "stream": False,
        "think": False,
    }
    request = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request) as response:
        reply = json.load(response)["message"]["content"]
    # Older Ollama versions ignore "think" and inline Qwen3's reasoning.
    return re.sub(r"<think>.*?</think>", "", reply, flags=re.DOTALL).strip()


def write_headlines(text):
    reply = ask_ollama(text, system=HEADLINE_PROMPT)
    lines = [line.strip(" -*\"'") for line in reply.splitlines() if line.strip()]
    headline = lines[0] if lines else "LOCAL AI SAYS THINGS"
    ticker = lines[1] if len(lines) > 1 else headline
    return headline[:60], ticker


def speak(text):
    import soundfile as sf
    from kokoro_onnx import Kokoro

    kokoro = Kokoro(str(MODEL_FILE), str(VOICES_FILE))
    samples, sample_rate = kokoro.create(text, voice=VOICE, speed=1.0, lang="en-us")
    sf.write(OUTPUT_FILE, samples, sample_rate)
    subprocess.run(["afplay", str(OUTPUT_FILE)], check=True)


def main():
    prompt = " ".join(sys.argv[1:]) or input("Ask Qwen: ").strip()
    if not prompt:
        sys.exit("No question given.")

    ensure_packages()
    ensure_model_files()

    print(f"Asking {OLLAMA_MODEL}...")
    reply = ask_ollama(prompt)
    print(f"\n{reply}\n")
    speak(reply)

    headline, ticker = write_headlines(reply)
    print(f"Rendering video: {headline} | {ticker}")
    video = make_video(OUTPUT_FILE, headline, ticker, VIDEO_FILE, BACKGROUND, talking=LIPSYNC)
    print(f"Wrote {video}")


if __name__ == "__main__":
    main()
