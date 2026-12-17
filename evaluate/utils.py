"""Shared paths, regex helpers, and data-loading utilities for all evaluators."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Sequence, Set, Tuple

import edition
from models import Match
from team_names import team_from_token

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_ROOT = BASE_DIR / "datas"
NEWSLETTER_ROOT = DATA_ROOT / "newsletter"

SCORE_RE = re.compile(r"(\d+)\s*-\s*(\d+)")

_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
_URL_RE = re.compile(r"https?://\S+")


def parse_date(name: str) -> Optional[datetime]:
    try:
        return datetime.strptime(name, "%Y%m%d")
    except ValueError:
        return None


def strip_links(text: str) -> str:
    """'[BBC](https://…)' → 'BBC', bare URLs removed — so link targets aren't
    read as names or English text by the metrics."""
    return _URL_RE.sub("", _MD_LINK_RE.sub(r"\1", text))


def extract_links(text: str) -> List[Tuple[str, str]]:
    """(label, url) for every markdown link in the text."""
    return _MD_LINK_RE.findall(text)


def extract_newsletter_matches(text: str) -> List[Tuple[str, str, int, int]]:
    """Extract (home, away, home_goals, away_goals) from a newsletter scoreboard table."""
    results = []
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            continue
        if re.match(r"^\|\s*[-:]+", s):
            continue
        cells = [c.strip() for c in s.split("|")[1:-1]]
        if len(cells) < 2 or not re.search(r"\svs\s", cells[0], re.IGNORECASE):
            continue
        vm = re.search(r"(.+?)\s+vs\s+(.+)", cells[0], re.IGNORECASE)
        if not vm:
            continue
        home = re.sub(r"\s*\([^)]*\)", "", vm.group(1)).strip()
        away = re.sub(r"\s*\([^)]*\)", "", vm.group(2)).strip()
        sm = SCORE_RE.search(cells[1])
        if not sm:
            continue
        if home and away:
            results.append((home, away, int(sm.group(1)), int(sm.group(2))))
    return results


# FotMob's labels in the assist slot, not people.
_NOT_ASSISTERS = {"Own goal", "Penalty"}


def source_scores(matches: Sequence[Match], team_name: str) -> List[Tuple[str, str, int, int]]:
    """(home, away, home goals, away goals) for each collected match, the
    tracked club under its configured name and the opponent as FotMob has it."""
    rows = []
    for m in matches:
        sides, goals = m.sides(team_name), SCORE_RE.search(m.score_str or "")
        if sides and goals:
            rows.append((sides[0], sides[1], int(goals.group(1)), int(goals.group(2))))
    return rows


def source_names(matches: Sequence[Match]) -> Set[str]:
    """Every name the match data gives: the people in its events, and both
    sides as the stats table names them."""
    names: Set[str] = set()
    for m in matches:
        for e in m.events:
            names.update(n for n in e.people if not (e.type == "goal" and n == e.assist and n in _NOT_ASSISTERS))
        if m.stats:
            names.update(n for n in (m.home_team, m.away_team) if n)
    return names


def source_available(token: str, newsletter_date: datetime) -> bool:
    """Whether any collected data for this team exists in the edition's
    folders. Without it nothing can be measured (e.g. a partial download),
    which is different from a week that genuinely had no matches or news."""
    start, _ = edition.edition_window(newsletter_date)
    for d in edition.folder_dates(start, newsletter_date):
        for path in (DATA_ROOT / "fotmob" / d / f"team_daily_report_{token}_matches.json",
                     DATA_ROOT / "fotmob" / d / f"team_daily_report_{token}_matches.md",
                     DATA_ROOT / "news_rss" / d / f"team_daily_report_{token}.md"):
            if path.exists():
                return True
    return False


def load_match_blocks(token: str, newsletter_date: datetime) -> List[Match]:
    """The matches generate_newsletter.py gave the model for this edition
    (edition.load_matches: kicked off in the edition week, each once)."""
    start, end = edition.edition_window(newsletter_date)
    return edition.load_matches(token, start, end, newsletter_date, root=DATA_ROOT)


def load_transfer_lines(token: str, newsletter_date: datetime) -> List[str]:
    start, end = edition.edition_window(newsletter_date)
    return edition.load_transfers(token, start, end, newsletter_date, root=DATA_ROOT)


def load_fotmob_for_team(
    token: str,
    newsletter_date: datetime,
    matches: Optional[Sequence[Match]] = None,
) -> Tuple[List[Tuple[str, str, int, int]], Set[str]]:
    """Scores + known names for the edition dated `newsletter_date`, from the
    same matches generate_newsletter.py gives the model (edition.load_matches).

    The club names are known names too (both sides of every score), so the
    hallucination check doesn't flag a correctly used team name.
    """
    if matches is None:
        matches = load_match_blocks(token, newsletter_date)
    scores = source_scores(matches, team_from_token(token))
    names = source_names(matches)
    for home, away, _, _ in scores:
        names.update((home, away))
    return scores, names


def resolve_newsletter_token(stem: str) -> Optional[str]:
    """Extract the team token from a newsletter filename stem.

    Real newsletter files are named "newsletter_{Team_Name}.md" by
    generate_newsletter.py.
    """
    prefix = "newsletter_"
    if stem.startswith(prefix):
        return stem[len(prefix):]
    return None


def load_news_items_for_team(token: str, newsletter_date: datetime) -> List["edition.NewsItem"]:
    """The headlines generate_newsletter.py gave the model for this edition."""
    start, end = edition.edition_window(newsletter_date)
    matches = edition.load_matches(token, start, end, newsletter_date, root=DATA_ROOT)
    return edition.load_news(
        token, team_from_token(token), start, end, newsletter_date,
        edition.played_matches(matches), root=DATA_ROOT,
    )


def load_news_source_for_team(token: str, newsletter_date: datetime,
                              items: Optional[List["edition.NewsItem"]] = None) -> str:
    """Headlines (with summaries) + FotMob transfer lines the model saw for
    this edition, as plain text (URLs left out so opaque Google News IDs
    don't pollute the word pool)."""
    if items is None:
        items = load_news_items_for_team(token, newsletter_date)
    return "\n".join([item.source_text for item in items] + load_transfer_lines(token, newsletter_date))


def load_inputs(newsletter_file: Path) -> Optional[dict]:
    """inputs/{team}.json beside a newsletter: exactly what it was generated
    from (generate_newsletter.edition_inputs). Editions from before Nov 2026
    have none and are scored against a fresh read of datas/ instead."""
    token = resolve_newsletter_token(newsletter_file.stem)
    path = newsletter_file.parent / "inputs" / f"{token}.json"
    if not token or not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def news_items_from_inputs(inputs: dict) -> List["edition.NewsItem"]:
    items = []
    for raw in inputs.get("news") or []:
        published = (datetime.strptime(raw["published"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
                     if raw.get("published") else None)
        items.append(edition.NewsItem(
            headline=raw["headline"], link=raw["link"], published=published,
            collected=datetime.strptime(raw["collected"], "%Y-%m-%d").date(), summary=raw.get("summary") or "",
        ))
    return items


def edition_news_items(newsletter_file: Path, token: str, newsletter_date: datetime,
                       inputs: Optional[dict] = None) -> List["edition.NewsItem"]:
    """The stories an edition was written from: its inputs record if it has
    one, else the legacy re-read (unchanged, so old scores don't move)."""
    inputs = inputs if inputs is not None else load_inputs(newsletter_file)
    if inputs is not None:
        return news_items_from_inputs(inputs)
    return load_news_items_for_team(token, newsletter_date)
