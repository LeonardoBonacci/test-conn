"""Merge stored news articles into one coherent, speakable news report using a local Ollama/Qwen model.

Three steps:
  1. Editor:  reads every article at once and returns a structured analysis - which articles cover
              the same story, how important each story is, where sources agree, where they
              contradict, and how stories connect.
  2. Writer:  writes one spoken segment per story (most important first) from only that story's
              articles and analysis, so related sources are genuinely merged and reconciled.
  3. Anchor:  adds an opening overview and a sign-off around the segments.

The script (and the analysis behind it) is stored in the news_reports table, ready for the sink.

Usage:
  python3 newsroom/merge_news.py                # merge articles not used in any earlier report
  python3 newsroom/merge_news.py --all          # merge every article, even ones already reported
  python3 newsroom/merge_news.py --since 24     # only articles published in the last 24 hours
  python3 newsroom/merge_news.py --dry-run      # print the result without saving it
  python3 newsroom/merge_news.py --no-think     # skip Qwen's reasoning: roughly twice as fast, sloppier

Needs: pip install psycopg2-binary, and `docker compose up -d` for the database.
"""

import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone

import psycopg2
from psycopg2.extras import Json, RealDictCursor

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://news:news@localhost:5432/news")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen3:8b")
# Ollama's default context window is far too small to hold a batch of articles plus instructions.
OLLAMA_NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX", "16384"))

ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "stories": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string"},
                    "article_ids": {"type": "array", "items": {"type": "integer"}},
                    "importance": {"type": "integer", "minimum": 1, "maximum": 10},
                    "why_it_matters": {"type": "string"},
                    "key_facts": {"type": "array", "items": {"type": "string"}},
                    "agreements": {"type": "array", "items": {"type": "string"}},
                    "contradictions": {"type": "array", "items": {"type": "string"}},
                    "open_questions": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "topic", "article_ids", "importance", "why_it_matters",
                    "key_facts", "agreements", "contradictions", "open_questions",
                ],
            },
        },
        "connections": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["stories", "connections"],
}

EDITOR_PROMPT = """You are the senior news editor of a regional broadcaster. You receive a batch of raw
articles from different sources. Do NOT summarise them one by one. Instead, analyse them as an editor:

- Group articles that report on the same story or event into one story. Every article id must
  appear in exactly one story. A story may consist of a single article.
- Rate each story's importance from 1 to 10 for a general audience: impact on people's lives,
  safety, money and how many people are affected weigh most; light news weighs least.
- Explain briefly why each story matters.
- List the key facts, keeping concrete numbers, names, places, dates and the source of each fact.
- List where sources agree, i.e. facts confirmed by more than one article (name the sources).
- List every contradiction between sources precisely, e.g. "Valley Courier says X, National Wire
  says Y". A contradiction is two claims about the same thing that cannot both be fully true:
  different numbers, causes, dates or claims. Facts that are merely different are not
  contradictions. Use an empty list if there are none.
- List open questions that the articles leave unanswered.
- Under "connections", describe links BETWEEN different stories (for example one event causing or
  influencing another).

Only use information from the articles. Never invent facts."""

SEGMENT_PROMPT = """You write one story segment of a spoken news bulletin that will be read aloud by a
text-to-speech voice. You get the editor's analysis of the story and every source article about it.

How to write it:
- Write ONE merged account of the story, as a reporter who has read all sources. Do not retell the
  articles one after another, and do not copy sentences from them: use your own words.
- Start with the single most newsworthy development, then give the detail, context and
  consequences in a logical order (what happened, why, who is affected, what happens next).
- Keep the concrete facts that matter: numbers, names, places, dates and short quotes.
- Facts confirmed by several sources can be stated with confidence; say they are confirmed.
- Every contradiction listed by the editor MUST be told explicitly as a disagreement between named
  sources, e.g. "The Valley Courier puts the number at 1,200, while National Wire reports around
  800." Never present conflicting versions as separate events and never silently pick one.
- Mention the most important open questions, and any listed connection to the other stories.
- Report changes and revisions over time (for example a cost that rose from an earlier estimate)
  with both figures.
- Never invent facts, quotes, numbers or opinions that are not in the articles, never exaggerate
  them, and do not add your own speculation or filler commentary. Do not add currencies or units
  the articles do not state, and keep forecasts and predictions clearly separate from what has
  already happened.
- Never mention the editor, the analysis, these instructions or "the articles" themselves; only
  name the news outlets when attributing information.
- {transition}
- Plain spoken English in full sentences and short paragraphs. Write numbers and units the way a
  presenter says them: no abbreviations such as "1.2B" or "9km". No greeting, no sign-off, no
  headings, bullet points, markdown, emojis, stage directions, speaker labels or placeholders.
- Length: about {words} words."""

FRAME_SCHEMA = {
    "type": "object",
    "properties": {"opening": {"type": "string"}, "closing": {"type": "string"}},
    "required": ["opening", "closing"],
}

FRAME_PROMPT = """You are a news anchor. Given the stories of tonight's bulletin in running order,
write two pieces of spoken text for a text-to-speech voice:
- "opening": a short greeting followed by two or three sentences that preview the top stories in
  running order, making the listener want to keep listening.
- "closing": a brief, warm sign-off of one or two sentences.
Plain spoken English. Do not state any numbers or details beyond what is given. No names,
placeholders, markdown or emojis."""


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--all", action="store_true", help="Include articles already used in an earlier report")
    parser.add_argument("--since", type=float, metavar="HOURS", help="Only articles published in the last HOURS hours")
    parser.add_argument("--limit", type=int, default=50, help="Maximum number of articles to merge (newest first)")
    parser.add_argument("--words", type=int, default=800, help="Approximate length of the script in words")
    parser.add_argument(
        "--think", action=argparse.BooleanOptionalAction, default=True,
        help="Let Qwen reason before answering (default on; --no-think is faster but sloppier)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print the report without saving it")
    return parser.parse_args()


def fetch_articles(conn, include_used, since_hours, limit):
    conditions, params = [], []
    if not include_used:
        conditions.append("NOT EXISTS (SELECT 1 FROM news_reports r WHERE a.id = ANY (r.article_ids))")
    if since_hours is not None:
        conditions.append("a.published_at >= now() - make_interval(secs => %s)")
        params.append(since_hours * 3600)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    params.append(limit)
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            f"""SELECT * FROM (
                    SELECT a.id, a.source, a.title, a.body, a.published_at
                    FROM articles a {where}
                    ORDER BY a.published_at DESC
                    LIMIT %s
                ) newest
                ORDER BY published_at""",
            params,
        )
        return cur.fetchall()


def format_articles(articles):
    blocks = []
    for a in articles:
        published = a["published_at"].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        blocks.append(
            f"[Article {a['id']}]\nSource: {a['source']}\nPublished: {published}\n"
            f"Title: {a['title']}\n{a['body']}"
        )
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"Current time: {now}\n\n" + "\n\n".join(blocks)


def chat(system, user, think=False, schema=None, temperature=0.4):
    payload = {
        "model": OLLAMA_MODEL,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "stream": False,
        "think": think,
        "options": {"num_ctx": OLLAMA_NUM_CTX, "temperature": temperature},
    }
    if schema:
        payload["format"] = schema
    request = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request) as response:
        reply = json.load(response)["message"]["content"]
    # Older Ollama versions ignore "think" and inline Qwen3's reasoning.
    return re.sub(r"<think>.*?</think>", "", reply, flags=re.DOTALL).strip()


def analyse(articles, think):
    by_id = {a["id"]: a for a in articles}
    analysis = json.loads(chat(EDITOR_PROMPT, format_articles(articles), think=think, schema=ANALYSIS_SCHEMA, temperature=0.2))
    stories = analysis.get("stories", [])
    for story in stories:
        story["article_ids"] = [i for i in story.get("article_ids", []) if i in by_id]
    stories.sort(key=lambda s: s.get("importance", 0), reverse=True)

    # Never let an article silently drop out of the bulletin because the model forgot it.
    covered = {i for s in stories for i in s["article_ids"]}
    for missing in sorted(by_id.keys() - covered):
        stories.append({
            "topic": by_id[missing]["title"], "article_ids": [missing], "importance": 1,
            "why_it_matters": "", "key_facts": [], "agreements": [], "contradictions": [], "open_questions": [],
        })
    analysis["stories"] = stories
    return analysis


def to_spoken_text(text):
    text = re.sub(r"^\s*#+\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\[[^\]]*\]", "", text)  # placeholders such as "[Your Name]"
    text = text.replace("*", "").replace("__", "")
    text = re.sub(r"(\d)\s?km\b", r"\1 kilometres", text)
    text = re.sub(r"[ \t]+([.,!?])", r"\1", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def segment_word_budgets(stories, total_words):
    weights = [max(story.get("importance", 1), 1) for story in stories]
    return [max(80, round(total_words * w / sum(weights))) for w in weights]


def write_segment(story, articles, connections, previous_topic, words, think):
    if previous_topic:
        transition = (
            f'The previous segment was about "{previous_topic}". Open with one short, natural spoken '
            "transition that leads into this story without repeating that topic title word for word "
            'and without starting with "Following".'
        )
    else:
        transition = "This is the lead story of the bulletin: open directly with the news, no transition."
    user = (
        f"EDITOR'S ANALYSIS OF THIS STORY\n\n{json.dumps(story, indent=2)}\n\n"
        f"CONNECTIONS BETWEEN ALL STORIES IN THE BULLETIN\n\n{json.dumps(connections, indent=2)}\n\n"
        f"SOURCE ARTICLES\n\n{format_articles(articles)}"
    )
    system = SEGMENT_PROMPT.format(transition=transition, words=words)
    return to_spoken_text(chat(system, user, think=think, temperature=0.5))


def write_frame(stories, think):
    running_order = "\n".join(
        f"{n}. {s['topic']}: {s.get('why_it_matters', '')}" for n, s in enumerate(stories, start=1)
    )
    frame = json.loads(chat(FRAME_PROMPT, running_order, think=think, schema=FRAME_SCHEMA, temperature=0.6))
    return to_spoken_text(frame["opening"]), to_spoken_text(frame["closing"])


def write_script(articles, analysis, words, think):
    by_id = {a["id"]: a for a in articles}
    stories = [s for s in analysis["stories"] if s["article_ids"]]
    budgets = segment_word_budgets(stories, words)
    segments, previous_topic = [], None
    for n, (story, budget) in enumerate(zip(stories, budgets), start=1):
        print(f"  segment {n}/{len(stories)}: {story['topic']} (~{budget} words)")
        story_articles = [by_id[i] for i in story["article_ids"]]
        segments.append(write_segment(story, story_articles, analysis.get("connections", []), previous_topic, budget, think))
        previous_topic = story["topic"]
    opening, closing = write_frame(stories, think)
    return "\n\n".join([opening, *segments, closing])


def save_report(conn, article_ids, analysis, script):
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO news_reports (model, article_ids, analysis, script)
               VALUES (%s, %s::bigint[], %s, %s) RETURNING id""",
            (OLLAMA_MODEL, article_ids, Json(analysis), script),
        )
        report_id = cur.fetchone()[0]
    conn.commit()
    return report_id


def print_analysis(analysis):
    for story in analysis["stories"]:
        print(f"  [{story['importance']:>2}] {story['topic']}  (articles {story['article_ids']})")
        for contradiction in story.get("contradictions", []):
            print(f"         ! {contradiction}")
    for connection in analysis.get("connections", []):
        print(f"  ~ {connection}")


def main():
    args = parse_args()
    with psycopg2.connect(DATABASE_URL) as conn:
        articles = fetch_articles(conn, args.all, args.since, args.limit)
        if not articles:
            sys.exit("No articles to merge (use --all to include articles that were already reported).")

        ids = [a["id"] for a in articles]
        print(f"Merging {len(articles)} articles with {OLLAMA_MODEL}...")

        print("Step 1/3: editorial analysis of all articles...")
        analysis = analyse(articles, args.think)
        print_analysis(analysis)

        print("Step 2/3: writing one segment per story...")
        script = write_script(articles, analysis, args.words, args.think)
        print("Step 3/3: opening and sign-off written.")
        print(f"\n{script}\n")

        if args.dry_run:
            print("Dry run: report not saved.")
        else:
            report_id = save_report(conn, ids, analysis, script)
            print(f"Saved news report {report_id} ({len(script.split())} words).")


if __name__ == "__main__":
    main()
