import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Tuple

import edition
from config import MODEL, TEAMS
from summarizers import blocks
from summarizers.llm import LLMSummarizer
from team_names import file_token


def load_weekly_data(team_name: str, start: datetime, end: datetime, run_date: datetime, fixtures):
    """This edition's matches, transfers and stories for one team — each
    match and story once, selected by kickoff/publish time (edition.py)."""
    token = file_token(team_name)

    matches = edition.load_matches(token, start, end, run_date)
    matches_data = edition.matches_markdown(team_name, matches, start, end, fixtures)
    transfers_data = edition.transfers_markdown(team_name, edition.load_transfers(token, start, end, run_date))
    news_items = edition.edition_news(token, team_name, start, end, run_date, matches)

    return matches_data, transfers_data, news_items


def load_data_blocks(team_name: str, start: datetime, end: datetime, run_date: datetime, fixtures):
    """The code-rendered 순위 / 다음 경기 / 결장 blocks, why any was left out,
    and the injured players' names (the news call is told not to restate them)."""
    token = file_token(team_name)
    overview = edition.load_overview(token, start, end, run_date)
    markdown, info = blocks.render(overview, fixtures, end, team_name)
    injured = [p["name"] for p in (overview or {}).get("injuries") or [] if p.get("name")]
    return markdown, info, injured


def edition_inputs(team_name: str, run_date: datetime, news_items, block_info: dict, injured,
                   summarizer) -> dict:
    """What the model was given and what code added: the evaluation scores an
    edition against this (evaluate/utils.load_inputs), not against a fresh
    read of datas/, so later changes to edition.py can't move old scores."""
    return {
        "version": 1,
        "team": team_name,
        "date": run_date.strftime("%Y%m%d"),
        "news": [
            {"tag": f"N{i}", "headline": item.headline, "link": item.link,
             "published": item.published.strftime("%Y-%m-%d %H:%M") if item.published else None,
             "collected": item.collected.strftime("%Y-%m-%d"), "summary": item.summary}
            for i, item in enumerate(news_items, 1)
        ],
        "shown_separately": list(injured),
        "blocks": block_info,
        "tidied": summarizer.tidied,
        "raw": summarizer.raw,
    }


def generate_edition(team_name: str, run_date: datetime, summarizer=None) -> Tuple[str, dict]:
    """One team's newsletter for the edition of `run_date`, and its inputs
    record. The LLM calls it made are left in summarizer.calls
    (evaluate/harness.py reuses this with other models and prompts).

    A summarizer keeps the state of one edition (its calls, raw and tidied
    sections), so editions generated at the same time need one each."""
    summarizer = summarizer or LLMSummarizer()
    start, end = edition.edition_window(run_date)
    fixtures = edition.load_fixtures(file_token(team_name), start, run_date)
    matches_data, transfers_data, news_items = load_weekly_data(team_name, start, end, run_date, fixtures)
    data_blocks, block_info, injured = load_data_blocks(team_name, start, end, run_date, fixtures)
    summarizer.calls = []
    body = summarizer.generate_newsletter(matches_data, transfers_data, news_items, data_blocks, injured)
    markdown = f"# {team_name} · 주간 뉴스레터 ({edition.date_range_label(start, end)})\n\n" + body
    return markdown, edition_inputs(team_name, run_date, news_items, block_info, injured, summarizer)


def write_edition(folder, team_name: str, markdown: str, inputs: dict) -> str:
    """newsletter_{team}.md, plus inputs/{team}.json beside it."""
    folder = Path(folder)
    token = file_token(team_name)
    (folder / "inputs").mkdir(parents=True, exist_ok=True)
    path = folder / f"newsletter_{token}.md"
    path.write_text(markdown, encoding="utf-8")
    (folder / "inputs" / f"{token}.json").write_text(json.dumps(inputs, ensure_ascii=False, indent=1), encoding="utf-8")
    return str(path)


def write_usage(folder: str, model: str, usage_by_team: dict) -> None:
    """Record each team's LLM calls (tokens, time) next to its newsletter, so
    the evaluation can report what the edition cost. Merges with an existing
    usage.json, so regenerating one team keeps the others."""
    path = os.path.join(folder, "usage.json")
    usage = {"teams": {}}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            usage = json.load(f)
    usage["model"] = model
    usage["teams"].update(usage_by_team)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(usage, f, indent=1)


# Clubs are generated side by side: each one is two LLM calls of up to about
# a minute, and one after another the week's 11 clubs took 12-14 minutes.
# The calls are independent, so the run takes about as long as its slowest
# clubs, with the same calls and tokens.
WORKERS = 6


def generate_all(team_names, run_date: datetime, folder: str, workers: int = WORKERS) -> dict:
    """Generate and write each club's edition, `workers` at a time. Returns
    {team: its LLM calls}, in the order given."""
    def one(team_name):
        summarizer = LLMSummarizer()
        started = time.perf_counter()
        newsletter, inputs = generate_edition(team_name, run_date, summarizer)
        path = write_edition(folder, team_name, newsletter, inputs)
        print(f"Generated: {path} ({time.perf_counter() - started:.0f}s)")
        return team_name, summarizer

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        done = list(pool.map(one, team_names))
    return {team_name: summarizer.calls for team_name, summarizer in done}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate this week's newsletter for each team")
    parser.add_argument("--date", help="Generate as if run on this day (YYYYMMDD); defaults to today (UTC)")
    parser.add_argument("--team", help="Only generate this team (partial match)")
    parser.add_argument("--workers", type=int, default=WORKERS,
                        help=f"Clubs generated at the same time (default {WORKERS}; 1 = one after another)")
    args = parser.parse_args()

    run_date = (
        datetime.strptime(args.date, "%Y%m%d").replace(tzinfo=timezone.utc)
        if args.date else datetime.now(timezone.utc)
    )
    start, end = edition.edition_window(run_date)
    run_str = run_date.strftime('%Y%m%d')
    folder = f"datas/newsletter/{run_str}"
    print(f"Edition {run_str}: matches and news from {edition.date_range_label(start, end)} (UTC)")

    team_names = [t['name'] for t in TEAMS if not args.team or args.team.lower() in t['name'].lower()]
    started = time.perf_counter()
    usage_by_team = generate_all(team_names, run_date, folder, args.workers)
    print(f"{len(team_names)} edition(s) in {time.perf_counter() - started:.0f}s "
          f"({args.workers} at a time)")

    if usage_by_team:
        write_usage(folder, MODEL, usage_by_team)
