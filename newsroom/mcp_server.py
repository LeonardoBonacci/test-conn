"""Newsroom MCP server: narrow, purpose-built tools over the articles and news_reports tables.

Copilot reads articles through this server, writes the bulletin itself and saves it back with
save_report. The server runs as one stdio process per chat session and remembers which articles were
fetched, so a report can only claim articles that were actually read.

Run: python3 newsroom/mcp_server.py   (normally started by VS Code from .vscode/mcp.json)
Needs: pip install 'mcp<2' psycopg2-binary, and `docker compose up -d` for the database.
"""

import os
import re

import psycopg2
from mcp.server.fastmcp import FastMCP
from psycopg2.extras import Json, RealDictCursor

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://news:news@localhost:5432/news")
MAX_IDS_PER_CALL = 20

mcp = FastMCP("newsroom")
read_ids: set[int] = set()


def query(sql, params=(), write=False):
    with psycopg2.connect(DATABASE_URL) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql, params)
            rows = cur.fetchall() if cur.description else []
        if write:
            conn.commit()
    return [{k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in row.items()} for row in rows]


@mcp.tool()
def list_articles(since_hours: float | None = None, unreported_only: bool = True, limit: int = 50) -> dict:
    """List article metadata (no body): id, source, title, published_at, word_count, oldest first.

    Takes the newest `limit` articles. With unreported_only (default), skips articles already used in a
    saved report. since_hours restricts to articles published in the last N hours.
    Use get_articles to read the full text.
    """
    conditions, params = [], []
    if unreported_only:
        conditions.append("NOT EXISTS (SELECT 1 FROM news_reports r WHERE a.id = ANY (r.article_ids))")
    if since_hours is not None:
        conditions.append("a.published_at >= now() - make_interval(secs => %s)")
        params.append(since_hours * 3600)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    params.append(max(1, min(limit, 500)))
    articles = query(
        f"""SELECT * FROM (
                SELECT a.id, a.source, a.title, a.published_at,
                       coalesce(array_length(regexp_split_to_array(trim(a.body), '\\s+'), 1), 0) AS word_count
                FROM articles a {where}
                ORDER BY a.published_at DESC
                LIMIT %s
            ) newest
            ORDER BY published_at""",
        params,
    )
    return {"count": len(articles), "articles": articles}


@mcp.tool()
def get_articles(ids: list[int]) -> dict:
    """Read full articles (id, source, title, published_at, body), at most 20 ids per call.

    Every article included in a report must be read here first; save_report rejects unread ids.
    """
    if not ids:
        raise ValueError("Pass at least one article id.")
    if len(ids) > MAX_IDS_PER_CALL:
        raise ValueError(f"At most {MAX_IDS_PER_CALL} ids per call; split the request into batches.")
    rows = query(
        "SELECT id, source, title, published_at, body FROM articles WHERE id = ANY (%s::bigint[]) ORDER BY published_at",
        (list(ids),),
    )
    found = {row["id"] for row in rows}
    missing = sorted(set(ids) - found)
    if missing:
        raise ValueError(f"Unknown article ids: {missing}. Use list_articles to see valid ids.")
    read_ids.update(found)
    return {"articles": rows}


def has_str(obj, key):
    return isinstance(obj.get(key), str) and obj[key].strip() != ""


def is_str_list(value):
    return isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)


def is_id_list(value):
    return isinstance(value, list) and value != [] and all(isinstance(v, int) and not isinstance(v, bool) for v in value)


def validate_story(n, story):
    where = f"stories[{n}]"
    if not isinstance(story, dict):
        return [f"{where} must be an object."]
    errors = []
    for key in ("headline", "why_it_matters"):
        if not has_str(story, key):
            errors.append(f"{where}.{key} must be a non-empty string.")
    if not is_id_list(story.get("article_ids")):
        errors.append(f"{where}.article_ids must be a non-empty list of integers.")
    importance = story.get("importance")
    if not (isinstance(importance, int) and not isinstance(importance, bool) and 1 <= importance <= 10):
        errors.append(f"{where}.importance must be an integer from 1 to 10.")
    corroborated = story.get("corroborated")
    if not isinstance(corroborated, list):
        errors.append(f"{where}.corroborated must be a list (may be empty).")
    else:
        for i, item in enumerate(corroborated):
            if not (isinstance(item, dict) and has_str(item, "fact") and is_str_list(item.get("sources"))
                    and len(item["sources"]) >= 2):
                errors.append(f"{where}.corroborated[{i}] needs a 'fact' and at least two 'sources'.")
    conflicts = story.get("conflicts")
    if not isinstance(conflicts, list):
        errors.append(f"{where}.conflicts must be a list (may be empty).")
    else:
        for i, item in enumerate(conflicts):
            versions = item.get("versions") if isinstance(item, dict) else None
            if not (isinstance(item, dict) and has_str(item, "subject") and isinstance(versions, list)
                    and len(versions) >= 2
                    and all(isinstance(v, dict) and has_str(v, "source") and has_str(v, "claim") for v in versions)):
                errors.append(f"{where}.conflicts[{i}] needs a 'subject' and at least two 'versions' "
                              "with 'source' and 'claim'.")
    if not (isinstance(story.get("open_questions"), list)
            and all(isinstance(q, str) for q in story["open_questions"])):
        errors.append(f"{where}.open_questions must be a list of strings (may be empty).")
    return errors


def validate_analysis(analysis, article_ids):
    if not isinstance(analysis, dict):
        return ["analysis must be an object with 'stories', 'connections' and 'dropped'."]
    errors = []
    stories, dropped = analysis.get("stories"), analysis.get("dropped")
    if not isinstance(stories, list) or not stories:
        errors.append("analysis.stories must be a non-empty list, in running order.")
        stories = []
    if not is_str_list(analysis.get("connections")):
        errors.append("analysis.connections must be a list of strings (may be empty).")
    if not isinstance(dropped, list):
        errors.append("analysis.dropped must be a list (may be empty).")
        dropped = []

    placements = []  # (article id, where it was placed)
    for n, story in enumerate(stories):
        errors += validate_story(n, story)
        if isinstance(story, dict) and is_id_list(story.get("article_ids")):
            placements += [(i, f"stories[{n}]") for i in story["article_ids"]]
    for n, item in enumerate(dropped):
        if not (isinstance(item, dict) and is_id_list(item.get("article_ids")) and has_str(item, "reason")):
            errors.append(f"dropped[{n}] needs non-empty 'article_ids' and a 'reason'.")
        else:
            placements += [(i, f"dropped[{n}]") for i in item["article_ids"]]

    claimed = set(article_ids)
    seen: dict[int, list[str]] = {}
    for article_id, where in placements:
        seen.setdefault(article_id, []).append(where)
    for article_id, places in sorted(seen.items()):
        if article_id not in claimed:
            errors.append(f"Article {article_id} appears in {', '.join(places)} but not in article_ids.")
        elif len(places) > 1:
            errors.append(f"Article {article_id} appears more than once: {', '.join(places)}. "
                          "Place it in exactly one story or in dropped.")
    unplaced = sorted(claimed - seen.keys())
    if unplaced:
        errors.append(f"Articles {unplaced} are in article_ids but in no story and not in dropped.")
    return errors


def validate_script(script):
    if not isinstance(script, str) or not script.strip():
        return ["script must be non-empty spoken text."]
    errors = []
    if re.search(r"^\s*#", script, re.MULTILINE):
        errors.append("script contains markdown headings; write plain spoken text.")
    if re.search(r"^\s*([-*•+]|\d+[.)])\s", script, re.MULTILINE):
        errors.append("script contains bullet or numbered list items; write full spoken paragraphs.")
    if re.search(r"\*\*|__|`", script):
        errors.append("script contains markdown formatting (**, __ or backticks).")
    placeholders = re.findall(r"\[[^\]]*\]", script)
    if placeholders:
        errors.append(f"script contains placeholders or bracketed text: {placeholders[:5]}.")
    return errors


@mcp.tool()
def save_report(article_ids: list[int], analysis: dict, script: str, model: str = "copilot") -> dict:
    """Save a finished bulletin. Returns the new report id and the script's word count.

    article_ids: every article covered, all read with get_articles in this session.
    analysis: {"stories": [{"headline", "article_ids", "importance" (1-10), "why_it_matters",
      "corroborated": [{"fact", "sources": [>=2 names]}], "conflicts": [{"subject", "versions":
      [{"source", "claim"}, ...>=2]}], "open_questions": [str]}] in running order,
      "connections": [str], "dropped": [{"article_ids", "reason"}]}.
      Every id in article_ids must be in exactly one story or in dropped, and nowhere else.
    script: plain spoken text, no markdown, bullets or [placeholders].
    On a validation error nothing is saved: fix the listed problems and call again.
    """
    errors = []
    if not is_id_list(article_ids):
        errors.append("article_ids must be a non-empty list of integers.")
        article_ids = []
    elif len(set(article_ids)) != len(article_ids):
        errors.append("article_ids contains duplicates.")
    if article_ids:
        existing = {row["id"] for row in query("SELECT id FROM articles WHERE id = ANY (%s::bigint[])",
                                               (list(article_ids),))}
        unknown = sorted(set(article_ids) - existing)
        if unknown:
            errors.append(f"Unknown article ids: {unknown}.")
        unread = sorted(existing - read_ids)
        if unread:
            errors.append(f"Articles {unread} were never read with get_articles in this session; read them first.")
    errors += validate_analysis(analysis, article_ids)
    errors += validate_script(script)
    if not isinstance(model, str) or not model.strip():
        errors.append("model must be a non-empty string.")
    if errors:
        raise ValueError("Report not saved. Fix these problems and call save_report again:\n- " + "\n- ".join(errors))

    row = query(
        """INSERT INTO news_reports (model, article_ids, analysis, script)
           VALUES (%s, %s::bigint[], %s, %s) RETURNING id""",
        (model, list(article_ids), Json(analysis), script.strip()),
        write=True,
    )[0]
    return {"id": row["id"], "word_count": len(script.split())}


@mcp.tool()
def list_reports(limit: int = 10) -> dict:
    """List saved reports, newest first: id, created_at, model, article_ids, word_count."""
    reports = query(
        """SELECT id, created_at, model, article_ids,
                  coalesce(array_length(regexp_split_to_array(trim(script), '\\s+'), 1), 0) AS word_count
           FROM news_reports ORDER BY created_at DESC, id DESC LIMIT %s""",
        (max(1, min(limit, 100)),),
    )
    return {"reports": reports}


@mcp.tool()
def get_report(id: int) -> dict:
    """Get one saved report in full: id, created_at, model, article_ids, analysis, script."""
    rows = query(
        "SELECT id, created_at, model, article_ids, analysis, script FROM news_reports WHERE id = %s",
        (id,),
    )
    if not rows:
        raise ValueError(f"No report with id {id}. Use list_reports to see saved reports.")
    return rows[0]


if __name__ == "__main__":
    mcp.run()
