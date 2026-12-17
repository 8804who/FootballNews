# Code review: architecture, performance, readability, reusability

_2026-12-17 · whole codebase at `a035fa1` · done: section 0, 1.1, 2.2, 2.3 (each marked ✅ with what was measured); everything else is a proposal._

Overall: the domain logic is in good shape. `edition.py`, `team_names.py`, `newsletter_sections.py`, the citations design, and the evaluation/gate split are well-reasoned, and their docstrings explain *why*. The weak spots are at the edges: the FotMob scraper, import-time configuration, and markdown used as a data format between pipeline stages. The items below are ordered by value within each section.

---

## 0. Fix first (bugs found during the review): ✅ fixed 2026-12-17

| # | Where | Problem | Fix |
|---|---|---|---|
| 0.1 | `evaluate/judge.py:39` | `DEFAULT_MODEL = "gpt-5-mini"`. Commit `05609f4` says that model is deprecated, but it only changed `setting.yml`. If the model is retired, `--judge` raises. The evaluate step is `continue-on-error`, so **the week's `summary.json` is silently lost**, and the dashboard misses a week. `evaluate/runs.yml:14` also still calls it "production". | Move the judge model into `setting.yml` (`judge_model:`), read it in `judge.py`, and update `runs.yml` and CLAUDE.md. Re-check the judge on its six calibration cases first (the comment at `judge.py:34`). |
| 0.2 | `scrappers/fotmob.py:81`, `edition.py:196` | Kickoffs are still parsed with `%Y-%m-%dT%H:%M:%S.%fZ`. The latest commit had to relax the same format for transfers. If `utcTime` drops the milliseconds too, every match is skipped with no message (`except ValueError: continue`). `fixture_kickoff` then returns None, so the gate can't flag the missing matches either. | Add one `parse_utc(s)` helper (`datetime.fromisoformat(s.replace("Z", "+00:00"))`) and use it in all three places. See 2.3. |
| 0.3 | `scrappers/fotmob.py:47-52` | The `"team" in page_props` branch matches whenever the key exists, even when its value is `None`, so the new SWR fallback is never tried. The fallback dict is also accepted without checking its shape. `team_data['details']['name']` (lines 156 and 197) then raises `KeyError`. | Try the candidates in order and keep the first one that is a dict containing `details` and `fixtures`, the same test `handle_response` already applies. |

**What was done**
- **0.1:** the judge model is `judge_model` in `setting.yml` (now `gpt-5.6-luna`, falling back to `model`), read by `judge.py` without `config.py`. `runs.yml`, CLAUDE.md and AGENTS.md were updated, and `gpt-5.6-luna` was added to `pricing.yml`. **Still open:** the judge hasn't been re-run on its six calibration cases with luna. Faithfulness scores from 2026-12-21 on come from a different judge; run `python evaluate/harness.py --rescore --judge` before comparing them with earlier weeks.
- **0.2:** `parse_utc()` (now in `models.py`, re-exported by `edition`) reads timestamps with or without milliseconds. Match kickoffs, transfer dates and `fixture_kickoff` use it, and an unreadable kickoff now logs a warning instead of disappearing.
- **0.3:** `scrappers/fotmob.team_payload()` tries the page props, `team` and the SWR fallback in order, and takes the first one with `details` and `fixtures`.
- `tests/test_fotmob.py` covers all three without a browser. This partly closes the first gap in section 5: these tests use hand-written payloads, and saving real ones is still worth doing.

---

## 1. Architecture

### 1.1 Stop using markdown as the data contract between collect and generate (highest value): ✅ done 2026-12-17
`fotmob.py` turns structured JSON into markdown (`generate_matches_markdown_report`). `edition.py` parses it back with 5 regexes (`_MATCH_HEADER_RE`, `_KICKOFF_RE`, `_VENUE_RE`, `_SCORE_LINE_RE`, …). `evaluate/utils.py` parses the same markdown again with a *different* parser (`_parse_fotmob_matches` splits on `"Match:"`, and `_EVENT_RE` extracts player names). Three representations of one match means:
- any wording change in the report breaks two parsers silently;
- match identity is `(kickoff, opponent string)` instead of FotMob's match `id`;
- the shootout logic has to re-join markdown blocks to `fixtures.json` by kickoff time.

**Proposal:** have collect write `team_daily_report_{team}_matches.json` (a list of match dicts with `id`, `utc_time`, `home`, `away`, `score`, `venue`, `events`, `stats`), the same way it already writes `fixtures.json` and `overview.json`. Add a `Match` dataclass in a small `models.py`. `edition.load_matches` dedupes by `id`, and `matches_markdown()` becomes the *only* markdown renderer, used just before the LLM call. The evaluation reads the same `Match` objects instead of regex-parsing. Keep the `.md` reader as a legacy path for old folders, as `load_news` already does for lines without timestamps.

**What was done**
- `models.py`: `Match` and `Event` dataclasses. `Match.from_fotmob` reads `matches.json`, and `Match.from_block` reads an old `matches.md` section, keeping its original text. `render_block` is now the only renderer of the model's match markdown.
- Collect writes `team_daily_report_{team}_matches.json` (with FotMob's match `id` and `scraped_at`) instead of `matches.md`. `edition.load_matches` reads either, preferring JSON, and returns `Match` objects. Generate, `evaluate/utils`, `match_facts` and `gate` all read those objects. The two other parsers (`_parse_fotmob_matches`/`_EVENT_RE` in `utils`, `_EVENT_RE` in `match_facts`) and the gate's goal regex are gone.
- Within a week, matches are still deduplicated by `(kickoff, opponent)`, so a match in an old `.md` folder and a new `.json` folder counts once. The `id` joins a match to its fixture (shootouts, coverage) and keys the cache (2.2).
- **Verified:** `render_block` reproduces all 185 match blocks in the local data byte for byte, both read straight from markdown and after a JSON round trip. A before/after snapshot over every local edition shows the model's input identical for all 1,155 club-editions (11 clubs × 105 edition dates). Of 142 scored editions, 141 scored identically. The other (Atlético, 2026-12-07) went from 97.1 to 100, because the old regex took only `[A-Z]` initials: "Álex Baena", who is in that week's events, was flagged as a hallucinated name. The gate lost the same false warning. `METRICS_VERSION` was not bumped: the metric's definition didn't change, and one edition moved (stored `summary.json` files are not rewritten).
- **Speed:** none, by design. Loading every edition's data took 1.45 s before and 1.58 s after across 1,155 club-editions (about +0.1 ms per club). Generation time is LLM calls (see 2.3).

### 1.2 Remove import-time side effects in `config.py`
`config.py` reads four YAML files relative to the **current working directory** and does `os.environ["OPENAI_API_KEY"]` when it is imported. Any module that imports it (almost all of them) therefore:
- needs placeholder secrets to import at all (that's why `tests.yaml` sets fake env vars);
- breaks if run from another directory (`team_names.py` already avoids this with `Path(__file__)`).

**Proposal:** anchor paths at `Path(__file__).parent` and load lazily with `@lru_cache def settings() -> Settings` (a frozen dataclass). Read secrets only where they are used (`smtp_sender`, `ChatOpenAI`), and give a clear error message when one is missing.

### 1.3 Replace module-level singletons with explicit construction
`llmSummarizer = LLMSummarizer()` creates a `ChatOpenAI` client at import time. `smtp_sender`, `google_sheet_parser`, `fot_mob_crawler` and `news_rss` are created the same way. Tests and the harness work around this by passing objects in (`sheet=`, `sender=`, `summarizer=`), which is the right pattern. Make it the only one: build each object in `main()` and pass it down. `FotMobCrawler` and `NewsRSS` hold no state; they can be plain modules of functions.

### 1.4 One place for storage layout and GCS paths
The path layout is spelled out in many places:
- `datas/fotmob/{d}/team_daily_report_{token}_*.{md,json}` in `collect_news.py`, `edition.py` (×5) and `evaluate/utils.py`;
- `datas/newsletter/{date}` in `generate_newsletter.py`, `send_mail.py` and `gate.py`;
- `gs://my-football-news/football-news/datas/...` in `gcs.py` **and** as literal strings in the shell of every workflow.

**Proposal:** add `paths.py` with functions such as `fotmob_file(day, token, kind)`, `newsletter_dir(day)` and `news_file(day, token, kind)`. In CI, replace the 9-iteration `gcloud storage cp` loops with `python download_from_gcs.py --days 8 --types fotmob,news_rss`, so there is only one copy of the bucket path and one rule for which folders an edition needs (`edition.folder_dates`). The workflow comment and the code currently state that rule separately.

### 1.5 Make `evaluate/` a real package
`evaluate_main.py`, `gate.py` and others start with `sys.path.insert(0, …)`. Add `pyproject.toml` (or run them as `python -m evaluate.gate`) and drop the path hacks. Moving the top-level modules (`edition`, `team_names`, `newsletter_sections`, `gcs`, `config`) into one `footballnews/` package would also stop them shadowing PyPI names and make the stage boundaries visible:

```
footballnews/
  collect/   (fotmob, news_rss, bbc)
  edition/   (window, matches, news, overview)
  generate/  (llm, citations, tidy, blocks)
  deliver/   (smtp, sheet, send)
  evaluate/
  storage/   (paths, gcs)
```

### 1.6 Dead code and dependencies
`scrappers/fbref.py` and `fpl.py` are not wired in, but they keep `pandas`, `beautifulsoup4` and the `FBREF_TEAMS`/`FPL_TEAMS` config alive. `fbref.py` also needs `lxml`, which isn't in `requirements.txt`, so it can't run as installed. Either delete them, or move them to `tools/` with their own optional requirements. Removing `pandas` speeds up every CI install.

---

## 2. Performance

### 2.1 FotMob scraping: one browser, no fixed sleeps (largest win)
Each club launches a **new Chromium** for the team page, again for the transfers page, and **again for every match** (`_analyze_match_details`). It also waits a fixed 8 s, 8 s and 10 s (+0.5 s) for those pages. Across 11 clubs that is roughly 11 × (2 + matches) browser launches and several minutes of pure sleeping each day.

- Launch one browser in `collect_news.py` and pass a `BrowserContext` (or one page) to the crawler.
- Replace `wait_for_timeout(8000)` with `page.expect_response(lambda r: …)` / `wait_for_selector(...)`, which return as soon as the data has arrived, plus a timeout.
- Read match events from the match page's `__NEXT_DATA__` / API JSON instead of DOM class names (`MatchEventItemWrapper`, `bounding_box()` to decide home/away). This is faster and much less fragile: CSS-module class names change with every FotMob deploy.

### 2.2 Don't re-scrape the same match three times: ✅ done 2026-12-17
`LOOKBACK_DAYS = 3` means each finished match is fully re-scraped on three consecutive days. Keep a per-club cache keyed by match `id` (only possible once 1.1 is done). Re-scrape only matches newer than about 36 h, the window in which FotMob still corrects events, and copy older ones forward.

**What was done**
- `collect_news.known_matches` loads the club's `matches.json` from the last 3 days and today (the newest copy of each match wins). `fotmob.get_team_matches` reuses an entry instead of opening the match page when it has the same score and was scraped at least `models.SETTLED_AFTER` = 6 h after kickoff. Otherwise the match is scraped again, so a match first collected right after the final whistle still gets FotMob's final data the next day.
- `collect_news.yaml` downloads the previous 3 days' `*_matches.json` before the run. If none are found, it's a full scrape, as before. The log line shows "N scraped, M reused".
- Folder names now use the UTC day (`datetime.now(timezone.utc)`), like every other stage. They used to be local time.

**Measured**
| | Before | After |
|---|---|---|
| One match-page scrape, live (6 scrapes) | 14.7 s each (14.3–15.4) | skipped when reused |
| A club with one finished match, live | 42.8 s (mean of 6 clubs) | 21.8 s when the match is reused |
| FotMob pass over 11 clubs, live, 6 matches | 388 s | 238 s (all 6 reused) |
| Match scrapes, replayed over every collection since the 3-day lookback (2026-11-01 to 12-17, 35 days, 93 matches) | 247 (2.66 per match) | 98: **60% fewer** |
| Match scrapes per collection day (same replay) | 7.06 | 2.80 |

At about 15 s a scrape, the replayed history works out to roughly 65 s less FotMob work per daily run (≈107 s → ≈42 s). That figure is an estimate: replayed counts multiplied by the measured time per scrape. Scrape times in the replay are the real start times of the successful collect runs.

**Not measured yet:** a real CI collect run with the cache. The first one has nothing to reuse, because earlier folders only have `.md`. Reuse starts the day after this ships.

### 2.3 Parallelism where work is I/O-bound: ✅ generation done 2026-12-17 (collect and SMTP still open)
- `generate_newsletter.py`: each club's two LLM calls are independent, and clubs are independent of each other. A `ThreadPoolExecutor(max_workers=4)` over clubs (or `llm.batch`) cuts generation wall time by about 4× with the same tokens.
  **Done:** `generate_all()` runs 6 clubs at a time (`--workers`, `1` = the old order), each with its own `LLMSummarizer`. The module-level `llmSummarizer` singleton, which built an OpenAI client at import time, is gone. Measured on the 2026-12-07 edition (11 clubs, `gpt-5.6-luna`), the old code against the new, two runs each:

  | | Run 1 | Run 2 | Mean |
  |---|---|---|---|
  | Before: one club after another | 172 s | 170 s | 171 s |
  | After: 6 at a time | 33 s | 32 s | **32.5 s (−81%, 5.3× faster)** |

  Both versions made the same 20 calls with the same 75,715 input tokens (identical model input). The sum of per-call times was 161–169 s either way, so concurrency didn't slow individual calls. Cost is unchanged, about $0.03 per edition on luna. With `gpt-5-mini`, the 2026-11-23, 11-30 and 12-07 editions spent 698–820 s in LLM calls one after another. The parallel run wasn't measured on that model.
- `collect_news.py`: run RSS/BBC fetching concurrently with FotMob, or run clubs in parallel with one browser context each.
- `send_mail.py`/`smtp_sender.py`: each email opens a **new SMTP connection** with STARTTLS and login. Open one connection per run (a context manager on `SMTPSender`) and reconnect only on failure.

### 2.4 Evaluation reloads the same data repeatedly
For one edition, `evaluate_newsletter` calls `load_match_blocks` and then `load_fotmob_for_team`, which loads the blocks again. It also calls `edition.load_fixtures` twice and re-parses the window several times. `gate.club_sources` repeats all of this. Build one `EditionSources` object per (token, date): blocks, fixtures, news items, transfers, players, window. Pass it to every metric and to the gate. It is faster, and the evaluation, the gate and the dashboard are then guaranteed to agree on the inputs.

### 2.5 Small ones
- `edition._mentions` and `gate._contains` compile a new regex for every (word, text) pair. Cache the compiled patterns with `lru_cache` on the word.
- `google_sheet_parser.get_team_subscribers` rebuilds `{s.lower() for s in subscribers}` for every record, which is O(n²). Keep a `seen` set.
- `gate.check_edition` calls `example_names()`, which re-reads and re-parses `example.yml`, once per club. Cache it.

---

## 3. Readability

### 3.1 `scrappers/fotmob.py`
- The three browser-setup blocks (`_get_team_data`, `_get_transfers_data`, `_analyze_match_details`) are nearly identical. Extract one `_capture_json(url, predicate)` helper.
- Bare `except:` at lines 312, 324, 336 and 348, plus `except Exception: pass` at 30, 142 and 177, hide the exact failures that broke collection this month. At least log what failed and for which club.
- The markdown renderers build strings with `md +=`. Use a list of lines and `"\n".join` (or a small template), and keep the renderer next to the data model (see 1.1).
- `get_team_data` accepts `str | datetime` for its dates and converts them inside. Have callers (`collect_news.py`) pass UTC datetimes; it currently formats dates as strings only for this function to parse them back.
- Fix typos that leak into data and prompts: `possesion` (dict key and "Ball Possesion" in the LLM input) and the package name `scrappers`. Rename both behind the 1.1 migration so it only happens once.
- `collect_news.get_fotmob_data` uses 8-space indentation and builds the folder name with `datetime.now()` (local time), while every other stage uses UTC. Locally in KST, folder dates and edition windows can disagree by one day between 00:00 and 09:00. Use `datetime.now(timezone.utc)`.

### 3.2 Repeated date formats
`"%Y-%m-%d %H:%M"`, `"%Y%m%d"` and `"%Y-%m-%dT%H:%M:%SZ"` are parsed or formatted in more than 15 places (`edition.py`, `evaluate/utils.py`, `generate_newsletter.py`, `send_mail.py`, `news_rss.py`, `blocks.py`). Add a `dates.py` with `parse_utc`, `fmt_minute`, `folder_day` and `parse_folder_day`. It also gives the fix in 0.2 a single home.

### 3.3 Stringly-typed results
Metric results are dicts with keys such as `"score"`, `"rate"`, `"ratio"` and `"detected"`, and `evaluate_main` maps each one by hand (`(1.0 - m4["rate"])`, `m5["ratio"]`, …). A `MetricResult(score: float | None, detail: str, problems: list[str])` that every metric returns would replace the `m1`…`m8` juggling, `_metric_rows` and `_problem_lines` with a loop over a registry: `METRICS = {"score_accuracy": (score_accuracy.evaluate, 0.20, "Score Accuracy"), …}`. Adding a metric then touches one line instead of `WEIGHTS`, `LABELS`, `components`, `_metric_rows` and `_problem_lines`.

### 3.4 Naming
- `llmSummarizer`, `fot_mob_crawler` and `news_rss` (the instance) have the same name as the module. With 1.3 they disappear.
- `generate_matches_report` and `generate_transfers_and_news_report` return `None` despite `-> str`; annotate them `Optional[str]`.
- `generate_markdown_report(data, report_type: str)` branches on a string. Use two functions, `matches_markdown` and `transfers_markdown`, as `edition.py` already does.

---

## 4. Reusability

### 4.1 One "does this text mention this club" function
There are three implementations with slightly different rules:
- `scrappers/news_rss._mentions_team`: aliases, lower-case, `[^\W_]` boundaries;
- `edition._mentions`: folded, distinctive words, `[^\W\d_]` boundaries;
- `gate._contains`: ASCII-only `[A-Za-z]` boundaries.

Move them into `team_names.mentions(text, team)` (and `mentions_any(text, names)`), and document which boundary rule is correct and why: Hangul particles matter (see CLAUDE.md's note on `\b`).

### 4.2 Pluggable sources
Google News and BBC are already separate files with separate parsers (`load_news`, `load_bbc_news`). A `NewsSource` protocol (`fetch(team) -> list[NewsItem]` on collect, `load(token, window) -> list[NewsItem]` on edition) would make a third source (Sky, The Athletic, a Korean outlet) a single new file, and remove the near-duplicate loops in `load_news` and `load_bbc_news`.

### 4.3 LLM client in one place
`summarizers/llm.py` and `evaluate/judge.py` each build `ChatOpenAI` and record usage. Add `llm_client(model, reasoning_effort=None)` plus a `timed_invoke(section, llm, messages) -> (response, usage_record)` helper. It would also make a provider switch (or a Claude comparison arm in `harness.py`) a config change.

### 4.4 Email rendering separate from sending
`SMTPSender.convert_markdown_to_html` couples HTML rendering to the SMTP class. Move it to `email_sender/render.py`. Then `send_test`, the dashboard (which could show the exact email preview) and any other sender can all use it, and `EmailSender` only sends.

---

## 5. Testing gaps worth closing (they back the refactors above)

- **No tests for `scrappers/fotmob.py`**, the module that broke twice this month. Save a few real `__NEXT_DATA__` / API payloads under `tests/fixtures/fotmob/`, including the new SWR fallback shape and a payload without milliseconds, and test `get_team_matches`, `get_fixture_list`, `get_overview` and team-data selection without a browser.
- A contract test that `collect` output → `edition.load_matches` → `evaluate.utils` agree on one match. It guards 1.1 during the migration.
- A test that `judge.DEFAULT_MODEL` (or the new setting) appears in `evaluate/pricing.yml`, so a model change without a price, or with a retired model, is caught in CI rather than on Monday.

---

## Suggested order

1. ~~**0.1-0.3**~~ done 2026-12-17 (the luna judge calibration is still open).
2. **2.1 + 3.1**: one browser, no sleeps, JSON instead of DOM. This is where the latest bugs came from.
3. ~~**1.1 + 2.2**~~ done 2026-12-17, with generation in parallel (2.3); **3.2** (`dates.py`) still open.
4. **1.2 + 1.3 + 1.5**: config, singletons, packaging (mostly mechanical, low risk with the existing tests).
5. **2.4 + 3.3**: `EditionSources` and a metric registry. Remember that a change in metric *behaviour* needs a `METRICS_VERSION` bump; a pure refactor shouldn't move any score, and `tests/golden/` will confirm that.
6. **4.x** as new sources or models are added.
