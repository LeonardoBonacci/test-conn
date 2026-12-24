"""Read a saved bulletin from the news_reports table and render it as speech and a newsreader video.

Uses the report's script for speech, the top story's headline for the banner and the other
headlines for the scrolling ticker.

Usage: python3 report.py [REPORT_ID] [--output news.mp4] [--audio out.wav] [--background IMAGE] [--no-talking]
Without REPORT_ID the latest report is used. Needs psycopg2-binary and the Kokoro model files.
"""

import argparse
import os
from pathlib import Path

import psycopg2
from psycopg2.extras import RealDictCursor

from news import DEFAULT_BACKGROUND, make_video

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://news:news@localhost:5432/news")
VOICE = os.environ.get("KOKORO_VOICE", "af_heart")

ROOT = Path(__file__).resolve().parent
MODEL_FILE = ROOT / "kokoro-v1.0.onnx"
VOICES_FILE = ROOT / "voices-v1.0.bin"


def fetch_report(report_id=None):
    sql = "SELECT id, created_at, script, analysis FROM news_reports"
    if report_id is None:
        sql, params = sql + " ORDER BY created_at DESC, id DESC LIMIT 1", ()
    else:
        sql, params = sql + " WHERE id = %s", (report_id,)
    with psycopg2.connect(DATABASE_URL) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    if row is None:
        raise SystemExit(f"No report with id {report_id}." if report_id is not None else "No reports saved yet.")
    if not (row["script"] or "").strip():
        raise SystemExit(f"Report {row['id']} has an empty script.")
    return row


def graphics(report):
    stories = (report["analysis"] or {}).get("stories") or []
    headlines = [s["headline"].strip() for s in stories if isinstance(s, dict) and (s.get("headline") or "").strip()]
    headline = headlines[0] if headlines else "NEWS BULLETIN"
    ticker = "   +++   ".join(headlines[1:]) or headline
    return headline, ticker


def speak(text, output):
    import soundfile as sf
    from kokoro_onnx import Kokoro

    kokoro = Kokoro(str(MODEL_FILE), str(VOICES_FILE))
    samples, sample_rate = kokoro.create(text, voice=VOICE, speed=1.0, lang="en-us")
    sf.write(output, samples, sample_rate)
    print(f"Wrote {output} ({len(samples) / sample_rate:.1f}s)")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("report_id", nargs="?", type=int, help="Report id (default: latest)")
    parser.add_argument("--audio", default=ROOT / "out.wav")
    parser.add_argument("--output", default=ROOT / "news.mp4")
    parser.add_argument("--background", default=os.environ.get("NEWS_BACKGROUND", DEFAULT_BACKGROUND))
    parser.add_argument("--no-talking", dest="talking", action="store_false", help="Skip lip-sync of the anchor")
    args = parser.parse_args()

    report = fetch_report(args.report_id)
    headline, ticker = graphics(report)
    print(f"Report {report['id']} ({report['created_at']:%Y-%m-%d %H:%M}): {len(report['script'].split())} words")
    print(f"Headline: {headline}\nTicker: {ticker}")

    print("Speaking...")
    speak(report["script"], args.audio)
    print("Rendering video...")
    video = make_video(args.audio, headline, ticker, args.output, args.background, talking=args.talking)
    print(f"Wrote {video}")


if __name__ == "__main__":
    main()
