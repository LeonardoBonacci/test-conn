# Newsroom: editorial news bulletins with Copilot, read aloud by a virtual anchor

News articles live in Postgres. GitHub Copilot in VS Code reads them through a small MCP server, writes
one spoken bulletin that merges and cross-checks the sources, and saves it back to the database. The
`sink/` scripts turn a script into speech (Kokoro TTS) and a newsreader video (ffmpeg, optional lip-sync).

```
Postgres (articles, news_reports)                      docker-compose.yml, db/init/01-articles.sql
   ▲
   │  psycopg2
newsroom/mcp_server.py                                 narrow tools: list/read articles, save/read reports
   ▲
   │  MCP over stdio                                   registered in .vscode/mcp.json
Copilot Chat in VS Code (agent mode)
   ▲
   │  /bulletin                                        .github/prompts/bulletin.prompt.md
You
                                     news_reports.script
                                            │
                                            ▼
sink/report.py ──► out.wav ──► news.mp4               (Kokoro TTS + sink/news.py, see step 6)
```

The bulletin is real editorial work, not article-by-article summaries: articles about the same event
are merged into one story, facts confirmed by two sources are marked as corroborated, conflicting
claims are told as a disagreement between named outlets, stories are ranked by importance, and
duplicates or minor items are dropped with a reason.

## Repository layout

| Path | Purpose |
|---|---|
| `docker-compose.yml` | Postgres 17 (`newsroom-postgres`), bound to `127.0.0.1:5432`. User, password and database default to `news`. |
| `db/init/01-articles.sql` | Schema (`articles`, `news_reports`) plus 10 fictional seed articles with deliberate overlaps and conflicts. Runs only when the database volume is first created. |
| `newsroom/mcp_server.py` | The `newsroom` MCP server (FastMCP, stdio). |
| `.vscode/mcp.json` | Registers the MCP server with VS Code. |
| `.github/prompts/bulletin.prompt.md` | The `/bulletin` prompt: editorial rules and workflow. |
| `sink/report.py` | Reads a saved report from `news_reports` and renders it: speech to `out.wav`, video to `news.mp4`. |
| `sink/tts.py` | Text to speech with Kokoro, writes `out.wav`. |
| `sink/news.py` | Audio to newsreader video with a headline banner and scrolling ticker, writes `news.mp4`. |
| `sink/lipsync.py` | Animates the anchor image from the audio (used by `news.py --talking`). |
| `sink/ask.py` | Standalone demo: ask a local Ollama model a question, speak and render the answer. Not part of the bulletin pipeline. |

## Prerequisites

- Docker (for Postgres)
- Python 3.10 or newer
- VS Code with GitHub Copilot Chat (agent mode and MCP support)
- For audio and video only: the Kokoro model files and an ffmpeg with the `drawtext` filter (see step 6)

## Running the pipeline

### 1. Start the database

```bash
docker compose up -d
docker compose ps        # wait until newsroom-postgres is "healthy"
```

On first start, `db/init/01-articles.sql` creates the tables and loads the seed articles.

### 2. Install the MCP server's dependencies

```bash
pip3 install 'mcp<2' psycopg2-binary    # FastMCP lives in mcp 1.x
python3 -c "import mcp, psycopg2; print('ok')"
```

`.vscode/mcp.json` starts the server with `/usr/local/bin/python3`. If you installed the packages into
another interpreter (for example a virtualenv), change `command` to that interpreter's path.

The server reads `DATABASE_URL` from the `env` block in `.vscode/mcp.json`. It points at the local
development database from `docker-compose.yml`. Never put real credentials in the repository.

### 3. Start the MCP server in VS Code

Open this folder in VS Code, then run **MCP: List Servers** from the Command Palette, select
`newsroom` and choose **Start Server**. In Copilot Chat, switch to **Agent** mode and make sure the
`newsroom` tools are enabled in the tools picker.

To test the server outside VS Code:

```bash
npx @modelcontextprotocol/inspector python3 newsroom/mcp_server.py
```

### 4. Write a bulletin

In Copilot Chat (agent mode), type:

```
/bulletin
```

By default this uses the newest 50 unreported articles (articles not yet used in any saved report),
with no time window, and aims for about 800 words. Text after the command overrides the defaults:

| Option | Effect |
|---|---|
| `include reported` or `all` | Also use articles that already appear in an earlier report |
| `since N hours` | Only articles published in the last N hours |
| `N words` | Target length of the script |

For example: `/bulletin since 24 hours, 600 words` or `/bulletin include reported`.

Copilot then:

1. Lists the articles and reads every one of them.
2. Groups them into stories, records corroborated facts, conflicts, open questions and connections,
   and ranks the stories by importance.
3. Writes a script in plain spoken English for a text-to-speech voice.
4. Saves the script and its analysis with `save_report`. If validation fails, it fixes the problems
   and saves again.
5. Replies with the report id, word count, running order, conflicts and dropped items.

If there are no unreported articles, it says so and stops. Use `include reported` to work on the seed
data again.

### 5. Inspect the saved reports

Reports are stored in the `news_reports` table. Each row has the `script`, the structured `analysis`
(stories in running order, corroborated facts, conflicts, open questions, connections, dropped items),
the `article_ids` it covers, the `model` and `created_at`.

From Copilot Chat, ask for `list_reports` or `get_report` with an id. From the terminal:

```bash
docker exec newsroom-postgres psql -U news -d news \
  -c "SELECT id, created_at, model, article_ids FROM news_reports ORDER BY id DESC LIMIT 5;"

# Script of the latest report
docker exec newsroom-postgres psql -U news -d news -At \
  -c "SELECT script FROM news_reports ORDER BY id DESC LIMIT 1;"
```

### 6. Produce audio and video

`sink/report.py` reads a report straight from `news_reports`. It speaks the `script`, uses the top
story's headline for the banner and the other headlines for the scrolling ticker.

Download the Kokoro model files into `sink/` once (they are git-ignored):

```bash
cd sink
curl -LO https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
curl -LO https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin
pip3 install kokoro-onnx soundfile numpy
```

Then, from `sink/` (also needs `psycopg2-binary`):

```bash
python3 report.py            # latest report
python3 report.py 7          # a specific report id; writes out.wav and news.mp4
python3 report.py 7 --no-talking --output report7.mp4
```

`report.py` connects with `DATABASE_URL` (default: the local development database from
`docker-compose.yml`). `KOKORO_VOICE` and `NEWS_BACKGROUND` override the voice and the anchor image.

To render arbitrary text by hand instead, use `tts.py` and `news.py` directly. Run them from `sink/`,
because `tts.py` loads the model files from the current directory:

```bash
# Speech: writes out.wav
SCRIPT=$(docker exec newsroom-postgres psql -U news -d news -At \
  -c "SELECT script FROM news_reports ORDER BY id DESC LIMIT 1;")
python3 tts.py "$SCRIPT"

# Headline of the top story for the banner
HEADLINE=$(docker exec newsroom-postgres psql -U news -d news -At \
  -c "SELECT analysis->'stories'->0->>'headline' FROM news_reports ORDER BY id DESC LIMIT 1;")

# Video: writes news.mp4. --talking lip-syncs the anchor image to the audio.
python3 news.py out.wav "$HEADLINE" --talking
```

`news.py` looks for an ffmpeg with the `drawtext` filter (set `FFMPEG` to override). If none is
found, it installs `imageio-ffmpeg` and uses its bundled binary. The anchor's face layout for
lip-sync is kept in `ChimpanzeeNews.face.json`. Run `python3 lipsync.py --help` for options.

## MCP tools

| Tool | Purpose |
|---|---|
| `list_articles(since_hours=None, unreported_only=True, limit=50)` | Article metadata (id, source, title, published_at, word_count), oldest first |
| `get_articles(ids)` | Full articles, at most 20 ids per call. Records the ids as read. |
| `save_report(article_ids, analysis, script, model="copilot")` | Validates and inserts a report. Returns the new id and the word count. |
| `list_reports(limit=10)` | Saved reports, newest first |
| `get_report(id)` | One report in full: analysis, script, article ids |

`save_report` saves nothing and returns a list of problems if any of these fail:

- Every article id exists and was read with `get_articles` in the same chat session. The server
  remembers which articles were read, so a bulletin cannot claim sources it never saw.
- Every article id appears in exactly one story or in `dropped`, and nowhere else.
- Each story has a headline, `why_it_matters`, article ids and an importance from 1 to 10.
  Corroborated facts need at least two sources, and conflicts need at least two attributed versions.
- The script is non-empty and has no markdown, bullet points or `[placeholders]`.

## Resetting the data

- To make all articles unreported again, delete the reports:
  `docker exec newsroom-postgres psql -U news -d news -c "TRUNCATE news_reports;"`
- To rebuild the database from `db/init/` from scratch:
  `docker compose down -v && docker compose up -d`

## Limitations and next steps

- Bulletins are written interactively in Copilot Chat, so they cannot run unattended on a schedule
  yet. The same MCP server and prompt could later be driven by a script that calls a model API.
