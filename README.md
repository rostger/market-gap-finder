# Market Gap Finder

Finds real user pain points and potential business opportunities in recent online discussions, and turns the raw research into a clean, filterable CSV.

## How it works

1. **Research:** the `last30days` skill, run from Claude Code, collects recent discussions from sources such as Reddit, Hacker News and GitHub, and saves them as Markdown in `~/Documents/Last30Days/`.
2. **Extract:** `parse_gaps.py` reads the research files that have not been loaded yet, plus the newest one, and stores the findings in a local SQLite database, `gaps.db`, without duplicate posts. It also writes the newest run to `market_gaps.csv`.
3. **Validate:** promising gaps become short, testable experiments, such as `szamlaszinkron-teszt.md`.

## Tech stack

- **Python 3.12+**: required by the skill; `parse_gaps.py` uses only the standard library
- **[Claude Code](https://claude.com/claude-code)** with the `last30days` skill
- **Claude API** or a local **Ollama** model for scoring (`score_gaps.py`)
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

To categorize findings that have not been scored yet (needs `pip install -r requirements.txt` and Claude API access, which is billed):

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
python3 score_gaps.py --dry-run     # show what would be sent
python3 score_gaps.py --limit 10    # score up to 10 findings
```

To score for free with a local [Ollama](https://ollama.com) model instead, without an API key:

```bash
ollama pull qwen2.5:3b
python3 score_gaps.py --provider ollama --ollama-model qwen2.5:3b --limit 10
```

- `SCORER_PROVIDER` and `OLLAMA_MODEL` can replace the first two options; `--ollama-url` sets another address (default `http://localhost:11434`).
- The prompt and the quote checks are the same as with Claude. An invalid answer is retried once, then the finding is skipped.
- Small models are much less accurate: on 12 test findings, `qwen2.5:3b` chose the same opportunity type as Claude for 5. Try a larger model if your computer can run it.
- A finding scored by one provider is not scored again by the other. To redo the local scores: `sqlite3 gaps.db "DELETE FROM analyses WHERE keszitette LIKE 'ollama:%'"`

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

- **"Új kutatás indítása":** runs `fetch_gaps.py` from the sidebar, then selects the new run and shows its most promising posts.
- **Status:** mark each card as `új` (new), `vizsgálom` (investigating) or `elvetve` (rejected). It is saved in `gaps.db`, survives reloads and can be filtered in the sidebar.
- **Sorting:** newest first, most promising, highest pain score first, or by status.
- **"Adatok frissítése" button:** runs `parse_gaps.py` on the new local research files. It starts no research and makes no AI calls.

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

## Files

| File | Description |
|---|---|
| `parse_gaps.py` | Parses research files, saves them to `gaps.db`, and reports missing, empty or unreadable input with clear error messages. |
| `gaps_db.py` | Database schema, daily backup and deduplicated saving. |
| `fetch_gaps.py` | Live search in Hacker News and Reddit without a key or AI, saved to `gaps.db` as a new run. |
| `score_gaps.py` | Assigns industry, opportunity type and a 1–5 pain score with Claude or a local Ollama model, and saves them to `gaps.db`. |
| `app.py` | Streamlit dashboard for `gaps.db`: key figures, live research, charts, finding cards and CSV download. |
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
