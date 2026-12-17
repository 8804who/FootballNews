import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import BBC_TEAMS, FOTMOB_TEAMS, TEAMS
from scrappers.fotmob import fot_mob_crawler
from scrappers.news_rss import news_rss
from team_names import file_token

# Each run re-collects the last few days, so a day whose run failed is picked
# up by the next one. The repeats are harmless: edition.py selects matches by
# kickoff time and keeps each one once, and a match an earlier run already
# scraped in full is copied from its matches.json instead of scraped again.
LOOKBACK_DAYS = 3
FOTMOB_ROOT = Path("datas/fotmob")


def today_utc() -> datetime:
    """Folders are named by the UTC day, like every other stage's dates."""
    return datetime.now(timezone.utc)


def known_matches(token: str, today: datetime, root: Path = FOTMOB_ROOT) -> dict:
    """FotMob match id → matches.json entry, from this club's folders of the
    last LOOKBACK_DAYS days and today, the newest copy of each match winning.
    In CI the collect workflow downloads these files before the run."""
    known = {}
    for days_ago in range(LOOKBACK_DAYS, -1, -1):
        path = root / f"{today - timedelta(days=days_ago):%Y%m%d}" / f"team_daily_report_{token}_matches.json"
        if not path.exists():
            continue
        for match in json.loads(path.read_text(encoding="utf-8")):
            if match.get("id") is not None:
                known[match["id"]] = match
    return known


def get_fotmob_data(team, start_date, end_date, today=None):
    fotmob_team = next((t for t in FOTMOB_TEAMS if t['name'] == team['name']), None)
    if not fotmob_team:
        print(f"Warning: Team '{team['name']}' not found in FOTMOB_TEAMS")
        return None

    today = today or today_utc()
    team_name = file_token(fotmob_team['name'])
    known = known_matches(team_name, today)

    raw_data = fot_mob_crawler.get_team_data(start_date, end_date, fotmob_team['id'], known)
    if raw_data is None:
        raise RuntimeError(f"[{team['name']}] could not capture FotMob team data")
    transfers_output = fot_mob_crawler.generate_transfers_report(raw_data)

    out_dir = FOTMOB_ROOT / f"{today:%Y%m%d}"
    os.makedirs(out_dir, exist_ok=True)
    # The match data itself: edition.py reads it into models.Match and renders
    # the model's markdown from it (models.render_block).
    with open(out_dir / f"team_daily_report_{team_name}_matches.json", "w", encoding="utf-8") as f:
        json.dump(raw_data["matches"], f, ensure_ascii=False, indent=1)
    with open(out_dir / f"team_daily_report_{team_name}_transfers.md", "w") as f:
        f.write(transfers_output if transfers_output else "")
    with open(out_dir / f"team_daily_report_{team_name}_fixtures.json", "w") as f:
        json.dump(raw_data["fixtures"], f, ensure_ascii=False, indent=1)
    # Table + injuries for the newsletter's code-rendered blocks. A missing
    # overview only costs those blocks, so it never fails the collection.
    if raw_data.get("overview"):
        with open(out_dir / f"team_daily_report_{team_name}_overview.json", "w") as f:
            json.dump(raw_data["overview"], f, ensure_ascii=False, indent=1)
    else:
        print(f"[{team['name']}] ⚠ fotmob: no table/injury overview this run")
    matches, reused = len(raw_data['matches']), raw_data['reused']
    print(f"[{team['name']}] fotmob: wrote {matches} match(es) ({matches - reused} scraped, "
          f"{reused} reused from earlier runs) + transfers + fixture list")
    return raw_data

def get_news_rss_data(team):
    news_items = news_rss.get_transfer_news_rss(team['name'])
    markdown_output = news_rss.get_news_rss_markdown(news_items, team['name'])
    out_dir = f"datas/news_rss/{today_utc():%Y%m%d}"
    token = file_token(team['name'])
    os.makedirs(out_dir, exist_ok=True)
    with open(f"{out_dir}/team_daily_report_{token}.md", "w") as f:
        f.write(markdown_output if markdown_output else "There is no transfer news this week.")
    print(f"[{team['name']}] news_rss: wrote {len(news_items)} item(s)")

    # BBC's own club feed carries a one-line summary per story. It goes in a
    # separate file, so generate code that predates it never reads it, and
    # a failed fetch writes nothing (Google News above still stands).
    bbc_team = next((t for t in BBC_TEAMS if t['name'] == team['name']), None)
    if bbc_team:
        bbc_items = news_rss.get_bbc_team_news(team['name'], bbc_team['slug'])
        if bbc_items is not None:
            with open(f"{out_dir}/team_daily_report_{token}_bbc.json", "w") as f:
                json.dump(bbc_items, f, ensure_ascii=False, indent=1)
            print(f"[{team['name']}] bbc: wrote {len(bbc_items)} item(s)")



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Collect FotMob + RSS data for each team")
    parser.add_argument("--team", help="Only collect this team (partial match)")
    args = parser.parse_args()

    now = today_utc()
    today = now.strftime('%Y%m%d')
    start_date = (now - timedelta(days=LOOKBACK_DAYS)).strftime('%Y%m%d')

    for team in TEAMS:
        if args.team and args.team.lower() not in team['name'].lower():
            continue
        get_fotmob_data(team, start_date, today, now)
        get_news_rss_data(team)
