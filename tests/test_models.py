"""models.Match: matches.json and old matches.md folders give the same match,
and the same text for the model."""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import collect_news
import edition
from evaluate import gate, match_facts, utils
from models import Match, render_block
from scrappers.fotmob import FotMobCrawler

UTC = timezone.utc

# An old matches.md section, byte for byte as collect_news.py wrote it.
OLD_BLOCK = (
    "## 🏟️ Match: vs Getafe\n"
    "- **Competition:** LaLiga\n"
    "- **Date:** 2026-12-06 15:15\n"
    "- **Venue:** Away\n"
    "- **Score:** 1 - 3\n"
    "\n**📊 Match Stats:**\n"
    "| Stat | Getafe | Atlético Madrid |\n"
    "|---|:-:|:-:|\n"
    "| Ball Possesion | 41% | 59% |\n"
    "| Expected goals (xG) | 0.62 | 2.10 |\n"
    "| Total Shots | 8 | 15 |\n"
    "\n**⏱️ Match Events:**\n"
    "- `12'` **Getafe**:  - ⚽ Goal: Borja Mayoral (1 - 0) (assist by None)\n"
    "- `41'` **Atlético Madrid**:  - ⚽ Goal: Julián Álvarez (1 - 1) (assist by Álex Baena)\n"
    "- `45+2'` **Getafe**:  - 🟨 Yellow Card: Djené\n"
    "- `56'` **Atlético Madrid**:  - 🔄 Player Substitution: Álex Baena -> Jonathan David\n"
    "- `70'` **Atlético Madrid**:  - ⚽ Goal: Alexander Sørloth (1 - 2) (assist by Penalty)\n"
    "- `88'` **Atlético Madrid**:  - ⚽ Goal: Antoine Griezmann (1 - 3) (assist by Koke)\n"
    "---\n"
)

# The same match as collect_news.py now saves it.
FOTMOB_ENTRY = {
    "id": 4810123, "utc_date": "2026-12-06T15:15:00.000Z", "scraped_at": "2026-12-07T05:31:00Z",
    "opponent": "Getafe", "score": "1 - 3", "home_team": "Getafe", "away_team": "Atlético Madrid",
    "competition": "LaLiga", "venue": "Away",
    "stats": {"possesion": {"home": "41%", "away": "59%"}, "xg_point": {"home": "0.62", "away": "2.10"},
              "total_shots": {"home": "8", "away": "15"}},
    "events": [
        {"time": "12", "type": "goal", "side": "home", "scorer": "Borja Mayoral", "score": "(1 - 0)", "assist": None},
        {"time": "41", "type": "goal", "side": "away", "scorer": "Julián Álvarez", "score": "(1 - 1)", "assist": "Álex Baena"},
        {"time": "45+2", "type": "card", "side": "home", "player": "Djené", "card_type": "Yellow Card"},
        {"time": "56", "type": "substitution", "side": "away", "player_in": "Jonathan David", "player_out": "Álex Baena"},
        {"time": "70", "type": "goal", "side": "away", "scorer": "Alexander Sørloth", "score": "(1 - 2)", "assist": "Penalty"},
        {"time": "88", "type": "goal", "side": "away", "scorer": "Antoine Griezmann", "score": "(1 - 3)", "assist": "Koke"},
    ],
}


class MatchShapeTest(unittest.TestCase):
    def test_json_renders_the_old_files_text(self):
        self.assertEqual(Match.from_fotmob(FOTMOB_ENTRY).block, OLD_BLOCK)

    def test_old_block_reads_into_the_same_match(self):
        old, new = Match.from_block(OLD_BLOCK), Match.from_fotmob(FOTMOB_ENTRY)
        for field in ("kickoff", "opponent", "venue", "score_str", "competition", "home_team", "away_team",
                      "stats", "events"):
            self.assertEqual(getattr(old, field), getattr(new, field), field)
        self.assertEqual(old.block, OLD_BLOCK)

    def test_goal_fields(self):
        goal = Match.from_block(OLD_BLOCK).events[1]
        self.assertEqual((goal.scorer, goal.score, goal.assist, goal.minute), ("Julián Álvarez", "(1 - 1)", "Álex Baena", 41))
        self.assertEqual(Match.from_block(OLD_BLOCK).events[2].minute, 47)

    def test_without_a_stats_table_the_sides_come_from_the_events(self):
        block = OLD_BLOCK.split("\n**📊")[0] + "- No match stats recorded.\n" + OLD_BLOCK[OLD_BLOCK.index("\n**⏱️"):]
        match = Match.from_block(block)
        self.assertEqual((match.home_team, match.away_team), ("Getafe", "Atlético Madrid"))
        self.assertEqual(render_block(Match(**{**match.__dict__, "source_block": None})), block)

    def test_settled(self):
        self.assertTrue(Match.from_fotmob(FOTMOB_ENTRY).settled)
        early = dict(FOTMOB_ENTRY, scraped_at="2026-12-06T18:00:00Z")
        self.assertFalse(Match.from_fotmob(early).settled)
        self.assertFalse(Match.from_block(OLD_BLOCK).settled)


class EvaluationReadsMatchesTest(unittest.TestCase):
    def test_names_with_an_accented_capital_are_known(self):
        # The old regex parser took only [A-Z] initials, so "Álex Baena" was
        # missing from the source and flagged as hallucinated (Dec 7 2026).
        names = utils.source_names([Match.from_block(OLD_BLOCK)])
        self.assertIn("Álex Baena", names)
        self.assertNotIn("Penalty", names)
        self.assertIn("Atlético Madrid", names)

    def test_scores_put_the_tracked_club_on_its_side(self):
        rows = utils.source_scores([Match.from_fotmob(FOTMOB_ENTRY)], "Atletico Madrid")
        self.assertEqual(rows, [("Getafe", "Atletico Madrid", 1, 3)])

    def test_match_facts_and_lead_changes(self):
        match = Match.from_fotmob(FOTMOB_ENTRY)
        self.assertIn((88, {"antoine", "griezmann"}), match_facts.parse_events([match]))
        self.assertTrue(gate._had_lead_change(match))


class LoadMatchesTest(unittest.TestCase):
    RUN = datetime(2026, 12, 7, 6, tzinfo=UTC)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, day, name, text):
        path = self.root / "fotmob" / day / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_a_match_in_old_and_new_folders_appears_once_with_the_new_copy(self):
        self.write("20261206", "team_daily_report_Atletico_Madrid_matches.md", "# 📅 Weekly Report: x\n\n" + OLD_BLOCK)
        self.write("20261207", "team_daily_report_Atletico_Madrid_matches.json", json.dumps([FOTMOB_ENTRY]))
        start, end = edition.edition_window(self.RUN)
        matches = edition.load_matches("Atletico_Madrid", start, end, self.RUN, root=self.root)
        self.assertEqual([m.id for m in matches], [4810123])

    def test_a_folders_json_wins_over_its_md(self):
        self.write("20261207", "team_daily_report_Atletico_Madrid_matches.md", "")
        self.write("20261207", "team_daily_report_Atletico_Madrid_matches.json", json.dumps([FOTMOB_ENTRY]))
        start, end = edition.edition_window(self.RUN)
        self.assertEqual(len(edition.load_matches("Atletico_Madrid", start, end, self.RUN, root=self.root)), 1)

    def test_shootout_and_coverage_use_the_match_id(self):
        entry = dict(FOTMOB_ENTRY, score="1 - 1")
        fixtures = [{"id": 4810123, "utc_time": "2026-12-06T15:15:00Z", "finished": True, "home": "Getafe",
                     "away": "Atlético Madrid", "decided": "After penalties", "home_total": 4, "away_total": 6}]
        match = Match.from_fotmob(entry)
        self.assertEqual(edition.shootout(match, fixtures), "Atlético Madrid won 5-3 on penalties")
        start, end = edition.edition_window(self.RUN)
        self.assertEqual(edition.uncollected_fixtures(fixtures, [match], start, end), (1, []))


class _NoBrowser(FotMobCrawler):
    def __init__(self):
        self.scraped = []

    def _analyze_match_details(self, match_url):
        self.scraped.append(match_url)
        return {"competition": "LaLiga", "stats": {}, "events": []}


def fixture(score="1 - 3"):
    return {"id": 4810123, "pageUrl": "/matches/getafe-atletico", "opponent": {"name": "Getafe"},
            "home": {"id": 8305, "name": "Getafe"}, "away": {"id": 9906, "name": "Atlético Madrid"},
            "status": {"utcTime": "2026-12-06T15:15:00.000Z", "finished": True, "scoreStr": score}}


class MatchCacheTest(unittest.TestCase):
    start = datetime(2026, 12, 4, tzinfo=UTC)
    end = datetime(2026, 12, 7, 23, 59, tzinfo=UTC)
    team = {"details": {"id": 9906, "name": "Atlético Madrid"}}

    def matches(self, known, score="1 - 3"):
        crawler = _NoBrowser()
        team = dict(self.team, fixtures={"allFixtures": {"fixtures": [fixture(score)]}})
        return crawler.get_team_matches(self.start, self.end, team, 9906, known), crawler.scraped

    def test_a_settled_match_is_reused(self):
        matches, scraped = self.matches({4810123: FOTMOB_ENTRY})
        self.assertEqual((matches, scraped), ([FOTMOB_ENTRY], []))

    def test_a_match_scraped_soon_after_kickoff_is_scraped_again(self):
        early = dict(FOTMOB_ENTRY, scraped_at="2026-12-06T18:00:00Z")
        matches, scraped = self.matches({4810123: early})
        self.assertEqual(len(scraped), 1)
        self.assertEqual(matches[0]["id"], 4810123)

    def test_a_changed_score_is_scraped_again(self):
        _, scraped = self.matches({4810123: FOTMOB_ENTRY}, score="1 - 2")
        self.assertEqual(len(scraped), 1)

    def test_known_matches_reads_the_last_days_newest_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            older = dict(FOTMOB_ENTRY, scraped_at="2026-12-06T18:00:00Z")
            for day, entry in (("20261206", older), ("20261207", FOTMOB_ENTRY), ("20261201", {"id": 1})):
                (root / day).mkdir()
                (root / day / "team_daily_report_Atletico_Madrid_matches.json").write_text(json.dumps([entry]))
            known = collect_news.known_matches("Atletico_Madrid", datetime(2026, 12, 8, tzinfo=UTC), root)
        self.assertEqual(known, {4810123: FOTMOB_ENTRY})


if __name__ == "__main__":
    unittest.main()
