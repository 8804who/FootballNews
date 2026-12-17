"""FotMob team-page parsing, without a browser: which object is the team,
and which timestamps are read (FotMob changed both in Dec 2026)."""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import edition
from models import Match
from scrappers.fotmob import FotMobCrawler, team_payload

UTC = timezone.utc
TEAM = {"details": {"id": 9825, "name": "Arsenal"}, "fixtures": {"allFixtures": {"fixtures": []}}}


def fixture(utc_time, home_id=9825, finished=True):
    return {
        "id": 1, "pageUrl": "/matches/x", "opponent": {"name": "Everton"},
        "home": {"id": home_id, "name": "Arsenal"}, "away": {"id": 8668, "name": "Everton"},
        "status": {"utcTime": utc_time, "finished": finished, "scoreStr": "2 - 0"},
    }


class TeamPayloadTest(unittest.TestCase):
    def test_page_props_themselves(self):
        self.assertIs(team_payload(TEAM, 9825), TEAM)

    def test_team_key(self):
        self.assertIs(team_payload({"team": TEAM}, 9825), TEAM)

    def test_swr_fallback(self):
        self.assertIs(team_payload({"fallback": {"team-9825": TEAM}}, 9825), TEAM)

    def test_empty_team_key_does_not_hide_the_fallback(self):
        props = {"team": None, "fallback": {"team-9825": TEAM}}
        self.assertIs(team_payload(props, 9825), TEAM)

    def test_team_key_of_another_shape_does_not_hide_the_fallback(self):
        props = {"team": {"id": 9825}, "fallback": {"team-9825": TEAM}}
        self.assertIs(team_payload(props, 9825), TEAM)

    def test_fallback_without_details_is_rejected(self):
        props = {"fallback": {"team-9825": {"data": TEAM}}}
        self.assertIsNone(team_payload(props, 9825))

    def test_another_clubs_fallback_is_ignored(self):
        self.assertIsNone(team_payload({"fallback": {"team-8668": TEAM}}, 9825))

    def test_not_a_dict(self):
        self.assertIsNone(team_payload(None, 9825))


class ParseUtcTest(unittest.TestCase):
    def test_with_and_without_milliseconds(self):
        expected = datetime(2026, 12, 13, 15, 0, tzinfo=UTC)
        self.assertEqual(edition.parse_utc("2026-12-13T15:00:00.000Z"), expected)
        self.assertEqual(edition.parse_utc("2026-12-13T15:00:00Z"), expected)

    def test_unreadable(self):
        for stamp in (None, "", "TBD", "13/12/2026"):
            self.assertIsNone(edition.parse_utc(stamp))

    def test_fixture_kickoff_without_milliseconds(self):
        self.assertEqual(edition.fixture_kickoff({"utc_time": "2026-12-13T15:00:00Z"}),
                         datetime(2026, 12, 13, 15, 0, tzinfo=UTC))


class _NoBrowser(FotMobCrawler):
    def _analyze_match_details(self, match_url):
        return {"competition": "Premier League", "stats": {}, "events": []}

    def _get_transfers_data(self, team_id):
        return {"transfers": [
            {"name": "A Player", "fromClub": "X", "toClub": "Arsenal", "transferDate": "2026-12-12T09:47:08Z"},
            {"name": "Old", "fromClub": "Y", "toClub": "Arsenal", "transferDate": "2026-11-01T09:47:08.000Z"},
            {"name": "Bad", "fromClub": "Z", "toClub": "Arsenal", "transferDate": "soon"},
        ]}


class CrawlerTimestampsTest(unittest.TestCase):
    start = datetime(2026, 12, 10, tzinfo=UTC)
    end = datetime(2026, 12, 14, 23, 59, 59, tzinfo=UTC)

    def test_matches_without_milliseconds_are_kept(self):
        team = {**TEAM, "fixtures": {"allFixtures": {"fixtures": [
            fixture("2026-12-13T15:00:00Z"),
            fixture("2026-12-11T20:00:00.000Z", home_id=8668),
            fixture("2026-12-01T15:00:00Z"),               # before the window
            fixture("2026-12-14T15:00:00Z", finished=False),
        ]}}}
        matches = _NoBrowser().get_team_matches(self.start, self.end, team, 9825)
        self.assertEqual([(f"{Match.from_fotmob(m).kickoff:%Y-%m-%d %H:%M}", m["venue"]) for m in matches],
                         [("2026-12-13 15:00", "Home"), ("2026-12-11 20:00", "Away")])

    def test_transfers_in_window_either_format(self):
        transfers = _NoBrowser().get_team_transfers(self.start, self.end, TEAM, 9825)
        self.assertEqual([t["player"] for t in transfers], ["A Player"])


if __name__ == "__main__":
    unittest.main()
