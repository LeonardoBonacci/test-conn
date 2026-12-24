"""Animate a still anchor image so it appears to speak an audio file.

The mouth is driven by the audio itself (loudness + spectrum), so it works with any voice
or TTS engine. Blinks and a slight head sway are added on top. The face layout (head,
mouth, eyes) is read from --face, else from a sidecar "<image>.face.json", else it is
auto-detected once with a local Ollama vision model and cached in that sidecar, which
you can hand-edit. Boxes are [x1, y1, x2, y2] in source-image pixels.

Usage:
  python3 lipsync.py image.png speech.wav [--output talking.mp4]
  python3 lipsync.py image.png --detect-only     # (re)detect face layout + write a debug overlay
"""

import argparse
import base64
import json
import math
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

import numpy as np

try:
    import cv2
except ImportError:
    subprocess.run([sys.executable, "-m", "pip", "install", "opencv-python-headless"], check=True)
    import cv2

from news import FPS, find_ffmpeg

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
VISION_MODEL = os.environ.get("OLLAMA_VISION_MODEL", "qwen2.5vl:7b")
SAMPLE_RATE = 16000

FEATURES = {
    "head": "the head of the main person or character (the news anchor)",
    "mouth": "the mouth of the news anchor, including both lips",
    "mouth_opening": "the open gap between the lips of the news anchor (dark inside of the mouth and teeth)",
    "eyes": "each eye of the news anchor",
}


# ---------------------------------------------------------------- face layout

def _ask_vision(image_b64, description):
    prompt = (
        f"Locate {description} in the image. Output the bounding box coordinates in JSON format: "
        '[{"bbox_2d": [x1, y1, x2, y2], "label": "..."}]'
    )
    payload = {"model": VISION_MODEL, "prompt": prompt, "images": [image_b64], "stream": False,
               "options": {"temperature": 0}}
    request = urllib.request.Request(f"{OLLAMA_URL}/api/generate", data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=600) as response:
        reply = json.load(response)["response"]
    boxes = re.findall(r"\[\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\]", reply)
    return [[float(v) for v in box] for box in boxes]


def detect_face(image_path):
    """Ask the vision model for head/mouth/eye boxes; returns a layout dict in source pixels."""
    img = cv2.imread(str(image_path))
    h, w = img.shape[:2]
    # Qwen2.5-VL answers in pixels of the image it is sent, but Ollama rescales small images
    # internally and skews the coordinates, so only downscale very large images.
    scale = min(1.0, 2048 / max(w, h))
    sw, sh = round(w * scale), round(h * scale)
    ok, png = cv2.imencode(".png", cv2.resize(img, (sw, sh), interpolation=cv2.INTER_AREA) if scale < 1 else img)
    image_b64 = base64.b64encode(png.tobytes()).decode()

    def to_source(box):
        x1, y1, x2, y2 = box
        xs = sorted(min(w, max(0, round(v * w / sw))) for v in (x1, x2))
        ys = sorted(min(h, max(0, round(v * h / sh))) for v in (y1, y2))
        return [xs[0], ys[0], xs[1], ys[1]]

    layout = {}
    for key, description in FEATURES.items():
        print(f"  locating {key} with {VISION_MODEL}...")
        boxes = [to_source(b) for b in _ask_vision(image_b64, description)]
        if key == "eyes":
            layout[key] = sorted(boxes[:2])
        elif boxes:
            layout[key] = boxes[0]
    if "mouth" not in layout:
        raise RuntimeError("Vision model could not find a mouth; pass --face or edit the .face.json sidecar.")

    opening = layout.pop("mouth_opening", None)
    mouth = layout["mouth"]
    if opening and opening[3] - opening[1] > 0.12 * (mouth[3] - mouth[1]):
        layout["mouth_opening"] = opening
    return refine_layout(layout, w, h)


def refine_layout(layout, w, h):
    """Use the (reliably detected) eyes to fix the vision model's typical biases.

    Qwen tends to box only one half of the mouth and to return the whole body as "head";
    faces are left-right symmetric, so mirror mouth boxes around the eye midline and rebuild
    an oversized head box from eye spacing.
    """
    eyes = layout.get("eyes") or []
    if len(eyes) != 2:
        return layout
    (l, r) = [((x1 + x2) / 2, (y1 + y2) / 2) for x1, y1, x2, y2 in eyes]
    mid, eye_y, spacing = (l[0] + r[0]) / 2, (l[1] + r[1]) / 2, abs(r[0] - l[0])
    if spacing < 1:
        return layout
    for key in ("mouth", "mouth_opening"):
        if key in layout:
            x1, y1, x2, y2 = layout[key]
            half = max(mid - x1, x2 - mid, 0.3 * spacing if key == "mouth" else 0)
            layout[key] = [max(0, round(mid - half)), y1, min(w, round(mid + half)), y2]
    head = layout.get("head")
    if not head or head[2] - head[0] > 4 * spacing:
        mouth = layout["mouth"]
        bottom = mouth[3] + 1.2 * (mouth[3] - mouth[1])
        layout["head"] = [max(0, round(mid - 1.7 * spacing)), max(0, round(eye_y - 1.6 * spacing)),
                          min(w, round(mid + 1.7 * spacing)), min(h, round(bottom))]
    return layout


def load_face(image_path, face_path=None, redetect=False):
    sidecar = Path(face_path) if face_path else Path(image_path).with_suffix(".face.json")
    if sidecar.exists() and not redetect:
        return json.loads(sidecar.read_text())
    print(f"Detecting face layout of {image_path}...")
    layout = detect_face(image_path)
    sidecar.write_text(json.dumps(layout, indent=2) + "\n")
    print(f"Wrote {sidecar} (edit it if the boxes are off; see --detect-only overlay)")
    return layout


def draw_layout(image_path, layout, output):
    img = cv2.imread(str(image_path))
    colors = {"head": (255, 200, 0), "mouth": (0, 0, 255), "mouth_opening": (0, 255, 255), "eyes": (0, 255, 0)}
    for key, color in colors.items():
        boxes = layout.get(key) or []
        for box in boxes if key == "eyes" else [boxes]:
            if box:
                cv2.rectangle(img, tuple(box[:2]), tuple(box[2:]), color, 2)
                cv2.putText(img, key, (box[0], box[1] - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
    cv2.imwrite(str(output), img)


# ---------------------------------------------------------------- audio -> motion

def load_audio(ffmpeg, audio):
    raw = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(audio),
                          "-f", "f32le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def mouth_track(samples, n_frames, fps=FPS):
    """Per-frame mouth openness (0..1) and width factor (~0.9..1.08) from the audio."""
    hop, win = SAMPLE_RATE / fps, int(SAMPLE_RATE * 0.05)
    window = np.hanning(win)
    freqs = np.fft.rfftfreq(win, 1 / SAMPLE_RATE)
    db, centroid = np.full(n_frames, -120.0), np.zeros(n_frames)
    for i in range(n_frames):
        start = int((i + 0.5) * hop) - win // 2
        seg = samples[max(0, start):start + win]
        if len(seg) < win:
            seg = np.pad(seg, (0, win - len(seg)))
        db[i] = 20 * np.log10(np.sqrt(np.mean(seg ** 2)) + 1e-9)
        spectrum = np.abs(np.fft.rfft(seg * window))
        centroid[i] = (freqs * spectrum).sum() / (spectrum.sum() + 1e-9)

    peak = np.percentile(db, 95)
    openness = np.clip((db - (peak - 30)) / 27, 0, 1) ** 1.2
    # Sibilants (s, sh, f, t) are loud but spoken through nearly closed teeth.
    openness *= np.interp(centroid, [2500, 4500], [1.0, 0.35])
    width = np.interp(centroid, [600, 1200, 2500], [0.9, 1.0, 1.08])

    smoothed, value = np.zeros(n_frames), 0.0
    for i, target in enumerate(openness):
        value += (0.7 if target > value else 0.45) * (target - value)
        smoothed[i] = value
    return smoothed, width


def blink_track(n_frames, fps=FPS, seed=7):
    rng = np.random.default_rng(seed)
    closure, t = np.zeros(n_frames), rng.uniform(0.8, 2.5)
    while t * fps < n_frames:
        start = int(t * fps)
        for offset, value in enumerate((0.5, 1.0, 1.0, 0.6, 0.2)):
            if start + offset < n_frames:
                closure[start + offset] = value
        t += rng.uniform(2.5, 6.0)
    return closure


# ---------------------------------------------------------------- warps

def _window(u):
    """Smooth 1 -> 0 bump for |u| in 0..1."""
    return 0.5 * (1 + np.cos(np.pi * np.clip(u, -1, 1)))


class Animator:
    def __init__(self, image, layout):
        self.base = image
        self.h, self.w = image.shape[:2]
        self.layout = layout
        self._prepare_mouth()
        self._prepare_eyes()
        self._prepare_head()

    def _clip_roi(self, x1, y1, x2, y2):
        x1, y1 = max(0, int(x1)), max(0, int(y1))
        x2, y2 = min(self.w, int(math.ceil(x2))), min(self.h, int(math.ceil(y2)))
        return x1, y1, x2, y2

    def _prepare_mouth(self):
        mx1, my1, mx2, my2 = self.layout["mouth"]
        mw, mh = mx2 - mx1, my2 - my1
        opening = self.layout.get("mouth_opening")
        self.cx = (mx1 + mx2) / 2
        self.seam = opening[1] if opening else my1 + 0.5 * mh
        self.rest_gap = (opening[3] - opening[1]) if opening else 0.0
        self.max_gap = max(self.rest_gap * 1.5, 0.45 * mh)
        self.hw = 0.75 * mw
        chin, jaw_end = my2 + 0.5 * mh, my2 + 1.4 * mh
        x1, y1, x2, y2 = self._clip_roi(self.cx - self.hw, self.seam - 0.8 * mh, self.cx + self.hw, jaw_end)
        self.mouth_roi = (x1, y1, x2, y2)
        xs, ys = np.meshgrid(np.arange(x1, x2, dtype=np.float32), np.arange(y1, y2, dtype=np.float32))
        self.m_xs, self.m_ys = xs, ys
        self.m_wx = _window((xs - self.cx) / self.hw).astype(np.float32)
        # Closing must cover the whole original opening (flat), the new gap is lens-shaped.
        core = 0.4 * mw
        self.m_flat = _window(np.maximum(0, np.abs(xs - self.cx) - core) / (0.15 * mw)).astype(np.float32)
        self.m_lens = _window((xs - self.cx) / (0.55 * mw)).astype(np.float32)
        self.m_fy = np.interp(ys, [chin, jaw_end], [1.0, 0.0]).astype(np.float32)
        lip_y = (self.seam + my2) / 2
        self.m_wy = np.exp(-(((ys - lip_y) / mh) ** 2)).astype(np.float32)
        lips = self.base[my1:my2, mx1:mx2].reshape(-1, 3)
        dark = lips[np.argsort(lips.sum(axis=1))[: max(1, len(lips) // 20)]].mean(axis=0)
        self.interior = (dark * 0.6).astype(np.float32)

    def _prepare_eyes(self):
        self.eyes = []
        for ex1, ey1, ex2, ey2 in self.layout.get("eyes") or []:
            ew, eh = ex2 - ex1, ey2 - ey1
            lid = 0.6 * eh
            x1, y1, x2, y2 = self._clip_roi(ex1 - 0.1 * ew, ey1 - lid, ex2 + 0.1 * ew, ey2)
            xs, ys = np.meshgrid(np.arange(x1, x2, dtype=np.float32), np.arange(y1, y2, dtype=np.float32))
            wx = _window((xs - (ex1 + ex2) / 2) / (0.6 * ew)).astype(np.float32)
            self.eyes.append(((x1, y1, x2, y2), xs, ys, wx, ey1 - lid, lid, eh))

    def _prepare_head(self):
        head = self.layout.get("head")
        if not head:
            self.head_roi = None
            return
        hx1, hy1, hx2, hy2 = head
        hw, hh = hx2 - hx1, hy2 - hy1
        margin = 0.35 * max(hw, hh)
        x1, y1, x2, y2 = self._clip_roi(hx1 - margin, hy1 - margin, hx2 + margin, hy2 + margin)
        self.head_roi = (x1, y1, x2, y2)
        xs, ys = np.meshgrid(np.arange(x1, x2, dtype=np.float32), np.arange(y1, y2, dtype=np.float32))
        dx = np.maximum(0, np.maximum(hx1 - xs, xs - hx2)) / margin
        dy = np.maximum(0, np.maximum(hy1 - ys, ys - hy2)) / margin
        self.h_mask = _window(np.sqrt(dx ** 2 + dy ** 2)).astype(np.float32)
        self.h_xs, self.h_ys = xs, ys
        self.pivot = ((hx1 + hx2) / 2, hy2)

    def _remap(self, src, map_x, map_y):
        return cv2.remap(src, map_x.astype(np.float32), map_y.astype(np.float32), cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_REFLECT)

    def mouth(self, frame, openness, width):
        gap_total = openness * self.max_gap
        rest = self.rest_gap * self.m_flat
        gap = gap_total * self.m_lens
        shift = gap - rest
        ys, xs = self.m_ys, self.m_xs
        inside = (ys >= self.seam) & (ys < self.seam + gap)
        below = ys >= self.seam + gap

        map_y = ys.copy()
        map_y[below] = (ys - shift * self.m_fy)[below]
        if self.rest_gap >= 2:
            ratio = rest / np.maximum(gap, 1e-3)
            map_y[inside] = (self.seam + (ys - self.seam) * ratio)[inside]
        squeeze = 1 - 1 / width
        map_x = xs - (xs - self.cx) * squeeze * self.m_wx * self.m_wy

        x1, y1, x2, y2 = self.mouth_roi
        patch = self._remap(frame, map_x, map_y).astype(np.float32)
        if self.rest_gap < 2 and gap_total > 0.5:
            alpha = cv2.GaussianBlur(inside.astype(np.float32), (3, 3), 0)[..., None]
            patch = patch * (1 - alpha) + self.interior * alpha
        frame[y1:y2, x1:x2] = np.clip(patch, 0, 255).astype(np.uint8)

    def blink(self, frame, closure):
        if closure <= 0:
            return
        for roi, xs, ys, wx, lid_top, lid, eh in self.eyes:
            cover = closure * eh * wx
            region = ys < lid_top + lid + cover
            map_y = ys.copy()
            map_y[region] = (lid_top + (ys - lid_top) * lid / (lid + cover))[region]
            x1, y1, x2, y2 = roi
            frame[y1:y2, x1:x2] = self._remap(frame, xs, map_y)

    def sway(self, frame, t, energy):
        if self.head_roi is None:
            return frame
        angle = math.radians(1.1 * math.sin(2 * math.pi * t / 5.3) + 0.5 * math.sin(2 * math.pi * t / 2.3 + 1))
        nod = 0.012 * (self.layout["head"][3] - self.layout["head"][1]) * energy
        px, py = self.pivot
        cos, sin = math.cos(angle), math.sin(angle)
        rx, ry = self.h_xs - px, self.h_ys - py
        # Inverse map: rotate sample points the other way, faded out by the head mask.
        src_x = px + cos * rx + sin * ry
        src_y = py - sin * rx + cos * ry - nod
        map_x = self.h_xs + (src_x - self.h_xs) * self.h_mask
        map_y = self.h_ys + (src_y - self.h_ys) * self.h_mask
        x1, y1, x2, y2 = self.head_roi
        out = frame.copy()
        out[y1:y2, x1:x2] = self._remap(frame, map_x, map_y)
        return out

    def render(self, t, openness, width, closure):
        frame = self.base.copy()
        self.mouth(frame, openness, width)
        self.blink(frame, closure)
        return self.sway(frame, t, openness)


# ---------------------------------------------------------------- pipeline

def animate(image, audio, output="talking.mp4", face=None, with_audio=True, extras=True, fps=FPS):
    ffmpeg = find_ffmpeg()
    layout = load_face(image, face)
    img = cv2.imread(str(image))
    if img is None:
        raise RuntimeError(f"Could not read image {image}")
    img = img[: img.shape[0] // 2 * 2, : img.shape[1] // 2 * 2]  # yuv420p needs even dimensions
    animator = Animator(img, layout)

    samples = load_audio(ffmpeg, audio)
    n_frames = max(1, math.ceil(len(samples) / SAMPLE_RATE * fps))
    openness, width = mouth_track(samples, n_frames, fps)
    closure = blink_track(n_frames, fps) if extras else np.zeros(n_frames)

    h, w = img.shape[:2]
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-"]
    if with_audio:
        cmd += ["-i", str(audio), "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-b:a", "192k", "-shortest"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-pix_fmt", "yuv420p", str(output)]

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for i in range(n_frames):
            t = i / fps
            if extras:
                frame = animator.render(t, openness[i], width[i], closure[i])
            else:
                frame = animator.base.copy()
                animator.mouth(frame, openness[i], width[i])
            proc.stdin.write(frame.tobytes())
    finally:
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError("ffmpeg failed while encoding the talking video")
    return Path(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("image")
    parser.add_argument("audio", nargs="?")
    parser.add_argument("--output", default="talking.mp4")
    parser.add_argument("--face", help="Face layout JSON (default: <image>.face.json, auto-detected if missing)")
    parser.add_argument("--detect-only", action="store_true", help="(Re)detect the face layout and write <image>.face.png")
    parser.add_argument("--no-extras", action="store_true", help="Mouth only: no blinks or head sway")
    args = parser.parse_args()

    if args.detect_only:
        layout = load_face(args.image, args.face, redetect=True)
        overlay = Path(args.image).with_suffix(".face.png")
        draw_layout(args.image, layout, overlay)
        print(json.dumps(layout, indent=2))
        print(f"Wrote {overlay}")
        return
    if not args.audio:
        parser.error("audio is required unless --detect-only is given")
    print(f"Wrote {animate(args.image, args.audio, args.output, args.face, extras=not args.no_extras)}")


if __name__ == "__main__":
    main()
