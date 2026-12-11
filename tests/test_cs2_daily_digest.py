import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from instances.cs2_daily_digest import finish_time, personal_card, player_matches, read_matches
from instances.cs2_match_report import archive_match


class DailyDigestTests(unittest.TestCase):
    def test_verified_replay(self):
        assets = Path(__file__).resolve().parents[1] / "docs/assets/pw-data-audit"
        replay = json.loads((assets / "daily-archive-replay.json").read_bytes())
        totals = json.loads((assets / "radar-replay.json").read_bytes())["day"]
        day = date(2026, 12, 10)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "steam_data.json"
            self.assertEqual(read_matches(path, day), [])
            self.assertFalse(path.with_name("cs2_matches.sqlite3").exists())
            for match in replay["matches"]:
                archive_match(path, match)
            games = player_matches(path, day)["pw", "皮剑侠"]
        card = personal_card("pw", games, totals["皮剑侠"])
        self.assertIn("收官局贡献 14 次", card)
        self.assertIn("1787 → 1768", card)
        self.assertNotIn("<svg", personal_card("pw", games[:-1], totals["皮剑侠"]))

    def test_missing_values_and_dates(self):
        self.assertEqual(finish_time("0").hour, 8)
        self.assertIsNone(finish_time("unknown"))
