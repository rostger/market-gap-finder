# Market Gap Finder

Finds real user pain points and potential business opportunities in recent online discussions, and turns the raw research into a clean, filterable CSV.

## How it works

1. **Research:** the `last30days` skill, run from Claude Code, collects recent discussions from sources such as Reddit, Hacker News and GitHub, and saves them as Markdown in `~/Documents/Last30Days/`.
2. **Extract:** `parse_gaps.py` reads the research files that have not been loaded yet, plus the newest one, and stores the findings in a local SQLite database, `gaps.db`, without duplicate posts. It also writes the newest run to `market_gaps.csv`.
3. **Validate:** promising gaps become short, testable experiments, such as `szamlaszinkron-teszt.md`.

## Tech stack

- **Python 3.12+**: required by the skill; `parse_gaps.py` uses only the standard library
- **[Claude Code](https://claude.com/claude-code)** with the `last30days` skill
- **Gemini** (default), OpenRouter, Groq or Claude API for scoring (`score_gaps.py`)
- **PostgreSQL** (e.g. Neon) instead of SQLite, if `DATABASE_URL` is set
- **Markdown** input, **SQLite** history and **CSV** output

## Quick start

```bash
git clone https://github.com/rostger/market-gap-finder.git
cd market-gap-finder
```

Open the folder in Claude Code and run a research query:

```text
/last30days small business admin automation
```

Then extract the findings:

```bash
python3 parse_gaps.py
```

Each run adds to `gaps.db` and overwrites `market_gaps.csv`. Loading the same file again updates its run instead of duplicating it. To load specific files into the database only:

```bash
python3 parse_gaps.py path/to/file.md
```

The Markdown files hold only short excerpts. After each load, `parse_gaps.py` therefore also copies the longer post text from the skill's `~/.config/last30days/last-report.json` into `gaps.full_text`. The skill overwrites that report on every research run, so run `parse_gaps.py` before starting the next one. This text can still be cut off (Reddit posts at about 500 characters) and can include comments.

To categorize findings that have not been scored yet, copy `.env.example` to `.env` and set the key and model name of one provider (`gemini`, `openrouter` or `groq`; `AI_PROVIDER` selects it, `gemini` is the default). API use can be billed.

```bash
pip install -r requirements.txt
python3 score_gaps.py --dry-run     # show what would be sent
python3 score_gaps.py --limit 10    # score up to 10 findings
```

`--provider claude` still works, with `ant auth login` or `ANTHROPIC_API_KEY`. The `--max-usd` limit applies only to Claude.

`GEMINI_FALLBACK_MODELS` (optional, comma-separated) lists the models to try when `GEMINI_MODEL` stays overloaded (503) or rate-limited (429) after the retries. The log and the database show which model scored each finding.

To use PostgreSQL instead of the local `gaps.db`, set `DATABASE_URL=postgresql://…` in `.env`. All scripts and the dashboard then use it. To copy the existing local data (safe to repeat, `gaps.db` is only read):

```bash
python3 migrate_sqlite_to_pg.py --dry-run
python3 migrate_sqlite_to_pg.py
```

To search live discussions directly, without an API key or AI cost:

```bash
python3 fetch_gaps.py "invoice automation"
python3 fetch_gaps.py "ecommerce returns" --mode hianyossag --days 365 --limit 40
python3 fetch_gaps.py "bookkeeping" --subreddit smallbusiness
```

- **Modes:** `res` (default) looks for new market gaps, `hianyossag` for shortcomings in your own industry or company.
- **Sources:** the public Hacker News search and Reddit's public JSON search. Reddit often refuses such requests (403 or 429); the script then reports it and still saves the Hacker News results.
- **Pre-filter:** findings get a 0–100 "promising" score from pain keywords and activity (points, comments). It is a rough sorting aid, not a validated pain score.
- `--limit` applies per source (default 25), `--days` is the time range (default 90). English topics find the most.

To browse everything in `gaps.db`, with filters by research run, finding type, platform and your own status:

```bash
streamlit run app.py
```

- **"Új kutatás indítása":** runs `fetch_gaps.py` from the sidebar, then selects the new run and shows its most promising posts. Needs Google sign-in and counts towards a daily quota, see [below](#google-sign-in-and-search-quota).
- **Status:** mark each card as `új` (new), `vizsgálom` (investigating) or `elvetve` (rejected). It is saved in the database, survives reloads and can be filtered in the sidebar. Changing it needs the same sign-in as a new search.
- **Sorting:** newest first, most promising, highest pain score first, or by status.
- **"Adatok frissítése" button:** runs `parse_gaps.py` on the new local research files. It starts no research and makes no AI calls. It also needs sign-in.

To create the weekly summary (new findings, top 3 problems, items under investigation), without AI calls:

```bash
python3 weekly_report.py              # writes reports/latest_report.md and prints it
python3 weekly_report.py --telegram   # also sends it to Telegram
```

The report covers the last 7 days, or the latest run if nothing new came in. Sending needs the `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` environment variables; without them the report is only saved and printed. Keep both outside the repository.

To import the existing CSV files, including the manual analyses (safe to repeat):

```bash
python3 import_csv.py
```

The first change each day saves a copy of the database in `backups/`. Neither the database nor the backups are tracked in git.

Some sources need an API key; the skill stores keys outside this repository, in `~/.config/last30days/.env`.

### Google sign-in and search quota

Everyone can view the dashboard. Starting a search, changing a status and refreshing the data need a Google account. Without a complete `[auth]` section, the dashboard is read-only, also on your own machine.

1. In the [Google Cloud Console](https://console.cloud.google.com/auth/clients), set up the consent screen and create an OAuth client of type **Web application**. While the consent screen is in testing mode, only the listed test users can sign in.
2. Add the authorized redirect URI `http://localhost:8501/oauth2callback`, and later the one of the deployed app.
3. Copy `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml` and fill in `cookie_secret`, `client_id` and `client_secret`. The file is not tracked in git.

Optional settings, as environment variables or top-level secrets:

- `DAILY_SEARCH_LIMIT`: searches per user and UTC day (default `3`, `0` turns searching off). A search counts when it starts, even if it finds nothing.
- `ALLOWED_SEARCH_EMAILS`: comma-separated addresses that may search and edit. If empty, any signed-in Google user can, so set it for a public app.

### Deploy to Streamlit Community Cloud

1. Push the branch to GitHub, then create an app on [share.streamlit.io](https://share.streamlit.io) with `app.py` as the main file. Choose Python 3.12 under **Advanced settings**.
2. Paste the contents of your `secrets.toml` into the **Secrets** field. Set `DATABASE_URL` there (the local `gaps.db` is not deployed), and change `redirect_uri` to `https://<your-app>.streamlit.app/oauth2callback`.
3. Add the same redirect URI to the Google OAuth client.

### Daily run on GitHub Actions

`.github/workflows/daily-research.yml` runs `fetch_gaps.py` and `score_gaps.py` every day at 05:00 UTC, or on demand from the Actions tab, and writes to the PostgreSQL database. Set these under Settings → Secrets and variables → Actions:

- **Secrets:** `DATABASE_URL`, `GEMINI_API_KEY` (or `OPENROUTER_API_KEY` / `GROQ_API_KEY`)
- **Variables:** `GEMINI_MODEL`, and optionally `GEMINI_FALLBACK_MODELS`, `AI_PROVIDER`, `RESEARCH_QUERY` (default `invoice automation`), `OPENROUTER_MODEL`, `GROQ_MODEL`. Except for `RESEARCH_QUERY`, these also work as secrets, but GitHub then hides their values in the log.

With `CI=true`, the scripts stop with an error if `DATABASE_URL` is missing, instead of writing to a temporary SQLite file.

## Files

| File | Description |
|---|---|
| `parse_gaps.py` | Parses research files, saves them to `gaps.db`, and reports missing, empty or unreadable input with clear error messages. |
| `gaps_db.py` | Database schema for SQLite and PostgreSQL, daily SQLite backup, deduplicated saving, the daily search quota and the email allowlist. |
| `fetch_gaps.py` | Live search in Hacker News and Reddit without a key or AI, saved to `gaps.db` as a new run. |
| `score_gaps.py` | Assigns industry, opportunity type and a 1–5 pain score with the chosen AI provider, and saves them to the database. |
| `migrate_sqlite_to_pg.py` | Repeatable copy of `gaps.db` to the PostgreSQL database in `DATABASE_URL`. |
| `app.py` | Streamlit dashboard for `gaps.db`: key figures, live research, charts, finding cards and CSV download. |
| `.streamlit/secrets.toml.example` | Template for the Google sign-in, quota and database settings. |
| `weekly_report.py` | Weekly Markdown summary from `gaps.db`, with optional Telegram delivery. |
| `import_csv.py` | Repeatable import of `market_gaps.csv` and `uzleti_elemzes.csv`. |
| `market_gaps.csv` | Sample output with 26 Reddit findings on small business admin and AI automation. |
| `szamlaszinkron-teszt.md` | One-page, two-week market test (in Hungarian) for an invoice-to-project-sheet sync aimed at small Hungarian companies. |
| `CLAUDE.md` | Project instructions for Claude Code (in Hungarian). |
| `.claude/skills/last30days/` | Bundled copy of the third-party research skill. |

### CSV columns

| Column | Meaning |
|---|---|
| `problema` | Problem summary or original post title |
| `leiras` | Excerpt, if available |
| `tipus` | `összefoglalt probléma` (summarized problem) or `nyers találat` (raw, unreviewed finding) |
| `platform` | Source platform |
| `forras` | Community or publisher |
| `datum` | Publication date, if available |
| `link` | Source URL |

Raw findings are leads, not validated market gaps. Check the source before acting on them.

## Credits

Research is powered by **[mvanhorn/last30days-skill](https://github.com/mvanhorn/last30days-skill)**. The copy in `.claude/skills/last30days/` is © 2026 Matt Van Horn, released under the [MIT License](https://github.com/mvanhorn/last30days-skill/blob/main/LICENSE). The exact version is pinned in `skills-lock.json`.

## License

The project's own code is released under the [MIT License](LICENSE). The bundled skill is covered by [its own MIT License](.claude/skills/last30days/LICENSE). The market test document and research data are not covered by either license.
