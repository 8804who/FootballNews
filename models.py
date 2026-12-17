"""A collected match, in one shape for every stage.

collect_news.py saves FotMob's match data as team_daily_report_{team}_matches.json
(from Dec 2026); edition.py reads it into Match objects; the markdown the
model reads is rendered from them here, by Match.block, and nowhere else.
The evaluation and the edition checks read the same objects.

Folders collected before the JSON existed hold only a matches.md written by
the old renderer. Match.from_block reads those blocks back, and keeps the
original text, so an old edition's model input (and its scores) can't move.
render_block reproduces that old renderer byte for byte, so new and old
folders give the model the same text for the same match.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

# The emoji the old FotMob renderer wrote, spelled out so the bytes are exact.
_STADIUM = "\U0001F3DF\ufe0f"
_CHART = "\U0001F4CA"
_STOPWATCH = "\u23f1\ufe0f"
_SUB = "\U0001F504"
_BALL = "\u26bd"
_YELLOW = "\U0001F7E8"
_RED = "\U0001F7E5"

# Stats rows: FotMob key → label (the label's "Possesion" typo is in every
# saved file and every past model input, so it stays).
_STAT_LABELS = {
    "possesion": "Ball Possesion",
    "xg_point": "Expected goals (xG)",
    "total_shots": "Total Shots",
}
_STAT_KEYS = {label: key for key, label in _STAT_LABELS.items()}

_HEADER_RE = re.compile(r"^## .*?Match: (?:vs|@) (.+)$", re.MULTILINE)
_COMPETITION_RE = re.compile(r"^- \*\*Competition:\*\* (.*)$", re.MULTILINE)
_KICKOFF_RE = re.compile(r"^- \*\*Date:\*\* (\d{4}-\d{2}-\d{2} \d{2}:\d{2})", re.MULTILINE)
_VENUE_RE = re.compile(r"^- \*\*Venue:\*\* (Home|Away)", re.MULTILINE)
_SCORE_FIELD_RE = re.compile(r"^- \*\*Score:\*\* (.*)$", re.MULTILINE)
_SCORE_RE = re.compile(r"(\d+)\s*-\s*(\d+)[ \t]*")
_STATS_HEADER_RE = re.compile(r"^\| Stat \| (.+?) \| (.+?) \|$", re.MULTILINE)
_STAT_ROW_RE = re.compile(r"^\| (.+?) \| (.*?) \| (.*?) \|$", re.MULTILINE)
_EVENT_RE = re.compile(r"^- `([^`]*)'` \*\*(.*?)\*\*:  - (.*)$", re.MULTILINE)
_SUB_RE = re.compile(rf"^{_SUB} Player Substitution: (.*) -> (.*)$")
_GOAL_RE = re.compile(rf"^{_BALL} Goal: (.*?) (\(\d+\s*-\s*\d+\)|\S+) \(assist by (.*)\)$")
_CARD_RE = re.compile(rf"^(?:{_YELLOW}|{_RED}) (Yellow Card|Red Card(?: \([^)]*\))?): (.*)$")
_RUNNING_SCORE_RE = re.compile(r"\((\d+)\s*-\s*(\d+)\)")

# A match scraped this long after kickoff has FotMob's final events and
# stats, so the next collection runs reuse it instead of scraping it again.
SETTLED_AFTER = timedelta(hours=6)


def parse_utc(stamp: Optional[str]) -> Optional[datetime]:
    """FotMob's ISO timestamps, with or without milliseconds
    ("2026-11-08T20:00:00.000Z", "2026-12-14T09:47:08Z"), in UTC; None if
    missing or unreadable. FotMob dropped the milliseconds from some fields
    in Dec 2026, and a strict "%S.%fZ" format then rejected every value."""
    if not stamp:
        return None
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def _text(value) -> Optional[str]:
    """The old renderer printed None as "None"; read it back as None."""
    return None if value in (None, "None") else value


@dataclass(frozen=True)
class Event:
    time: str                       # "64", "45+2"
    type: str                       # "goal" | "substitution" | "card"
    side: Optional[str] = None      # "home" | "away"
    scorer: Optional[str] = None
    score: Optional[str] = None     # the running score, "(1 - 0)"
    assist: Optional[str] = None
    player_in: Optional[str] = None
    player_out: Optional[str] = None
    player: Optional[str] = None
    card_type: Optional[str] = None  # "Yellow Card", "Red Card", "Red Card (Second Yellow Card)"

    @classmethod
    def from_dict(cls, d: dict) -> "Event":
        return cls(**{k: d.get(k) for k in cls.__dataclass_fields__})

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__ if getattr(self, k) is not None}

    @property
    def minute(self) -> Optional[int]:
        """64 for "64", 47 for "45+2"."""
        parts = [p for p in self.time.split("+") if p.isdigit()]
        return sum(int(p) for p in parts) if parts else None

    @property
    def running_score(self) -> Optional[Tuple[int, int]]:
        """(home, away) after this goal."""
        m = _RUNNING_SCORE_RE.search(self.score or "")
        return (int(m.group(1)), int(m.group(2))) if m else None

    @property
    def people(self) -> List[str]:
        """Everyone the event names: scorer and assister (FotMob's "Own goal"
        and "Penalty" labels included), both substitutes, the booked player."""
        if self.type == "goal":
            names = [self.scorer, self.assist]
        elif self.type == "substitution":
            names = [self.player_out, self.player_in]
        else:
            names = [self.player]
        return [n.strip() for n in names if n and n.strip() and n.strip() != "None"]


@dataclass(frozen=True)
class Match:
    kickoff: Optional[datetime]     # UTC, to the minute
    opponent: str
    venue: Optional[str]            # "Home" | "Away"
    score_str: Optional[str]        # FotMob's scoreStr, home first: "2 - 1"
    competition: Optional[str] = None
    home_team: Optional[str] = None  # FotMob's short names ("Man City")
    away_team: Optional[str] = None
    stats: Dict[str, Dict[str, Optional[str]]] = field(default_factory=dict)
    events: Tuple[Event, ...] = ()
    id: Optional[int] = None        # FotMob's match id (JSON folders only)
    scraped_at: Optional[datetime] = None
    # The text an old matches.md held for this match (legacy folders only).
    source_block: Optional[str] = field(default=None, compare=False, repr=False)

    # ─── reading ───────────────────────────────────────────────────────────

    @classmethod
    def from_fotmob(cls, d: dict) -> "Match":
        """One entry of matches.json (scrappers/fotmob.get_team_matches)."""
        kickoff = parse_utc(d.get("utc_date"))
        return cls(
            kickoff=kickoff.replace(second=0, microsecond=0) if kickoff else None,
            opponent=d.get("opponent") or "",
            venue=d.get("venue"),
            score_str=d.get("score"),
            competition=d.get("competition"),
            home_team=d.get("home_team"),
            away_team=d.get("away_team"),
            stats=d.get("stats") or {},
            events=tuple(Event.from_dict(e) for e in d.get("events") or []),
            id=d.get("id"),
            scraped_at=parse_utc(d.get("scraped_at")),
        )

    @classmethod
    def from_block(cls, block: str) -> "Match":
        """A '## 🏟️ Match: vs …' section of an old matches.md."""
        def first(regex):
            m = regex.search(block)
            return m.group(1) if m else None

        header, kickoff = first(_HEADER_RE), first(_KICKOFF_RE)
        home_team = away_team = None
        teams = _STATS_HEADER_RE.search(block)
        if teams:
            home_team, away_team = teams.group(1), teams.group(2)
        stats = {}
        for label, home, away in _STAT_ROW_RE.findall(block):
            if label in _STAT_KEYS:
                stats[_STAT_KEYS[label]] = {"home": _text(home), "away": _text(away)}

        venue, opponent = first(_VENUE_RE), header.strip() if header else ""
        raw_events = _EVENT_RE.findall(block)
        if not teams and venue in ("Home", "Away"):
            # No stats table: the event lines still name both sides.
            ours = next((team for _, team, _ in raw_events if team != opponent), None)
            theirs = opponent if any(team == opponent for _, team, _ in raw_events) else None
            home_team, away_team = (ours, theirs) if venue == "Home" else (theirs, ours)

        events = []
        for time, team, rest in raw_events:
            event = _parse_event(time, rest)
            if event is None:
                continue
            if home_team is None and away_team is None:
                side = None
            else:
                side = "home" if team == home_team else "away"
            events.append(Event(**{**event.__dict__, "side": side}))

        return cls(
            kickoff=datetime.strptime(kickoff, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc) if kickoff else None,
            opponent=opponent,
            venue=venue,
            score_str=first(_SCORE_FIELD_RE),
            competition=_text(first(_COMPETITION_RE)),
            home_team=home_team,
            away_team=away_team,
            stats=stats,
            events=tuple(events),
            source_block=block,
        )

    def to_fotmob(self) -> dict:
        """The matches.json entry for this match."""
        return {
            "id": self.id,
            "utc_date": f"{self.kickoff:%Y-%m-%dT%H:%M:%S}.000Z" if self.kickoff else None,
            "opponent": self.opponent,
            "score": self.score_str,
            "home_team": self.home_team,
            "away_team": self.away_team,
            "competition": self.competition,
            "venue": self.venue,
            "stats": self.stats,
            "events": [e.to_dict() for e in self.events],
            "scraped_at": f"{self.scraped_at:%Y-%m-%dT%H:%M:%SZ}" if self.scraped_at else None,
        }

    # ─── facts ─────────────────────────────────────────────────────────────

    @property
    def score(self) -> Optional[Tuple[int, int]]:
        """(home goals, away goals), or None unless the score is just "N - N"."""
        m = _SCORE_RE.fullmatch(self.score_str or "")
        return (int(m.group(1)), int(m.group(2))) if m else None

    @property
    def settled(self) -> bool:
        """Scraped long enough after kickoff that FotMob's data was final."""
        return bool(self.kickoff and self.scraped_at and self.scraped_at - self.kickoff >= SETTLED_AFTER)

    def sides(self, team_name: str) -> Optional[Tuple[str, str]]:
        """(home, away) as `team_name` and the opponent, or None without a venue."""
        if self.venue not in ("Home", "Away"):
            return None
        return (team_name, self.opponent) if self.venue == "Home" else (self.opponent, team_name)

    # ─── the model's input ─────────────────────────────────────────────────

    @property
    def block(self) -> str:
        """The match as the model reads it."""
        return self.source_block if self.source_block is not None else render_block(self)


def _parse_event(time: str, rest: str) -> Optional[Event]:
    m = _SUB_RE.match(rest)
    if m:
        return Event(time=time, type="substitution", player_out=_text(m.group(1)), player_in=_text(m.group(2)))
    m = _GOAL_RE.match(rest)
    if m:
        return Event(time=time, type="goal", scorer=_text(m.group(1)), score=_text(m.group(2)),
                     assist=_text(m.group(3)))
    m = _CARD_RE.match(rest)
    if m:
        return Event(time=time, type="card", card_type=m.group(1), player=_text(m.group(2)))
    return None


def render_block(match: Match) -> str:
    """The '## 🏟️ Match: vs …' section, exactly as collect_news.py wrote
    matches.md until Dec 2026."""
    lines = [
        f"## {_STADIUM} Match: vs {match.opponent}\n",
        f"- **Competition:** {match.competition}\n",
        f"- **Date:** {match.kickoff:%Y-%m-%d %H:%M}\n",
        f"- **Venue:** {match.venue}\n",
        f"- **Score:** {match.score_str}\n",
    ]
    if not match.stats:
        lines.append("- No match stats recorded.\n")
    else:
        lines.append(f"\n**{_CHART} Match Stats:**\n")
        lines.append(f"| Stat | {match.home_team} | {match.away_team} |\n")
        lines.append("|---|:-:|:-:|\n")
        for key, values in match.stats.items():
            if key in _STAT_LABELS:
                lines.append(f"| {_STAT_LABELS[key]} | {values.get('home')} | {values.get('away')} |\n")

    if not match.events:
        lines.append("- No match events recorded.\n")
    else:
        lines.append(f"\n**{_STOPWATCH} Match Events:**\n")
        for e in match.events:
            team = match.home_team if e.side == "home" else match.away_team
            line = f"- `{e.time}'` **{team}**:"
            if e.type == "substitution":
                line += f"  - {_SUB} Player Substitution: {e.player_out} -> {e.player_in}\n"
            elif e.type == "goal":
                line += f"  - {_BALL} Goal: {e.scorer} {e.score} (assist by {e.assist})\n"
            elif e.type == "card":
                card = _YELLOW if e.card_type == "Yellow Card" else _RED
                line += f"  - {card} {e.card_type}: {e.player}\n"
            lines.append(line)
    lines.append("---\n")
    return "".join(lines)


def split_blocks(text: str) -> List[str]:
    """The '## 🏟️ Match: vs …' sections of an old matches.md."""
    starts = [m.start() for m in _HEADER_RE.finditer(text)]
    return [text[a:b] for a, b in zip(starts, starts[1:] + [len(text)])]
