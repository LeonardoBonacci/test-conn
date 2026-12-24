import sys

import soundfile as sf
from kokoro_onnx import Kokoro

text = " ".join(sys.argv[1:]) or "Hello! This is Kokoro, running locally on your Mac."

kokoro = Kokoro("kokoro-v1.0.onnx", "voices-v1.0.bin")
samples, sample_rate = kokoro.create(text, voice="af_heart", speed=1.0, lang="en-us")
sf.write("out.wav", samples, sample_rate)
print(f"Wrote out.wav ({len(samples) / sample_rate:.1f}s)")
