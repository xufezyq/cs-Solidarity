import asyncio
from contextlib import closing
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from cs2_platforms.cs2_pw.pw_reporter import PwStatsReporter
from instances import cs2_match_report as reports
from instances.steam_auto import SteamAuto


ROOT = Path(__file__).resolve().parents[1]


class MatchReports(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "steam_data.json"
        self.path.write_text("{}", encoding="utf8")
        self.bot = SteamAuto(data_path=str(self.path))

    def test_real_pw_report_flows_through_collection_and_archive(self):
        blocks = json.loads((ROOT / "cs2_platforms/cs2_pw/request example.json").read_bytes())
        detail = next(row for row in blocks if "players" in row and "base" in row)
        listing = next(row for row in blocks if row.get("data", {}).get("matchList"))
        latest = listing["data"]["matchList"][0]
        self.assertEqual(latest["matchId"], detail["base"]["matchId"])
        sid = str(latest["playerId"])
        friends = [str(p["playerId"]) for p in detail["players"] if p["team"] == 2]
        self.assertIn(sid, friends)
        self.bot.monitored_friends = set(friends)
        self.bot.pw_api = Mock(get_csgopfmatch=AsyncMock(return_value=listing),
                               get_match_detail=AsyncMock(return_value=detail),
                               get_match_mvp=AsyncMock(return_value={}))
        with patch.object(PwStatsReporter, "MAX_MATCH_AGE_SECONDS", None):
            result = asyncio.run(self.bot._fetch_pw_stats_async([sid]))
            duplicate = asyncio.run(self.bot._fetch_pw_stats_async([sid]))
        cards = [item for item in result if isinstance(item, reports.Card)]
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual(len(card.match["players"]), 5)
        self.assertEqual(card.match["peaks"]["entryKill"], 4)
        self.assertEqual(card.match["peaks"]["tradeFragCount"], 8)
        self.assertEqual(len(card.records), 12)
        markup = reports.card_html(card)
        self.assertEqual(markup.count('<svg '), 5)
        self.assertIn('<strong>4</strong><small>好友队', markup)
        self.assertIn('上半场 4:8', markup)
        self.assertIn('皮剑侠拿了 3 个首杀', markup)
        self.assertIn('纪录交接', markup)
        self.assertFalse(duplicate)
        for stats in self.bot.friend_pw_daily_stats.values():
            self.assertEqual(stats["match_count"], 1)
        with closing(sqlite3.connect(self.path.with_name("cs2_matches.sqlite3"))) as db:
            archived = json.loads(db.execute("SELECT facts FROM matches").fetchone()[0])
        self.assertEqual(archived, card.match)

    def test_same_platform_merges_late_friends_and_different_platforms_stay_separate(self):
        entry = {"match_id": "same", "platform": "5e", "players": {"A": {"kill": 0}}}
        self.assertTrue(reports.archive_match(self.path, entry))
        self.assertFalse(reports.archive_match(self.path, {**entry, "players": {"B": {"assist": 3}}}))
        self.assertTrue(reports.archive_match(self.path, {**entry, "platform": "official"}))
        with closing(sqlite3.connect(self.path.with_name("cs2_matches.sqlite3"))) as db:
            rows = dict(db.execute("SELECT platform, facts FROM matches"))
        self.assertEqual(json.loads(rows["5e"])["players"], {"A": {"kill": 0}, "B": {"assist": 3}})
        recorder = self.bot.timeline_recorder
        for plat, sid in (("5e", "A"), ("5e", "B"), ("5e", "A"), ("official", "A")):
            recorder.record_game_match("same", "map", "13:10", [{"steamid": sid}], platform=plat)
        events = recorder.get_play_records()
        self.assertEqual([len(e["players"]) for e in events], [2, 1])

    def test_5e_exit_uses_detail_and_keeps_missing_adr_unknown(self):
        self.path.write_text(json.dumps({"monitored_friends": [{"steamid": "a", "fivee_uuid": "u"}]}))
        fight = {"group_id": 2, "rating": 1.2, "kill": 18, "death": 12, "assist": 3, "is_win": 1}
        detail = {"main": {"group1_all_score": 10, "group2_all_score": 13, "map_desc": "沙二",
                           "match_winner": "2"},
                  "group_2": [{"fight": fight, "user_info": {"user_data": {
                      "steam": {"steamId": "a"}, "uuid": "u", "username": "A"}}}]}
        self.bot.fivee_api = Mock(get_match_list=AsyncMock(return_value=[{"match_id": "game"}]),
                                  get_match_detail=AsyncMock(return_value=detail), asset_url=lambda url: url)
        cards = asyncio.run(self.bot._fetch_5e_stats_async(["a"]))
        self.assertEqual(len(cards), 1)
        facts = cards[0].match["players"]["a"]
        self.assertNotIn("adr", facts)
        self.assertNotIn("elo", facts)
        self.assertEqual(facts["rating"], 1.2)
        markup = reports.card_html(cards[0])
        self.assertIn("<strong>13</strong><small>好友队", markup)
        self.assertNotIn("六维表现", markup)

    def test_official_reads_stats_from_detail_and_uses_official_labels(self):
        listing = {"data": {"matchList": [{"matchId": "official-1", "playerId": "b",
                    "winTeam": 1, "score1": 9, "score2": 4, "mapName": "荒漠迷城"}]}}
        detail = {"base": {}, "players": [{"playerId": "b", "nickName": "B", "team": 1,
                  "kill": 6, "death": 13, "assist": 2, "rating": .47, "kast": 46.2, "rws": 0}]}
        self.bot.pw_api = Mock(get_csgopfmatch=AsyncMock(return_value=listing),
                               get_match_detail=AsyncMock(return_value=detail))
        cards = asyncio.run(self.bot._fetch_official_stats_async(["b"]))
        self.assertEqual(len(cards), 1)
        player = cards[0].match["players"]["b"]
        self.assertEqual((player["team"], player["rws"], player["kast"]), (1, 0, 46.2))
        self.assertIn("46.2%", reports.card_html(cards[0]))
        self.bot.pw_api.get_match_detail.assert_awaited_once_with("official-1", dataSource=1)

    def test_original_text_fallback_and_following_card(self):
        outputs = []
        self.bot.send_message = lambda msg: outputs.append(("text", msg))
        self.bot.send_file = lambda path: outputs.append(("file", path))
        card = reports.Card({}, "单场原文")
        with patch("instances.steam_auto.render_png", side_effect=[RuntimeError("renderer unavailable"), "second.png"]):
            self.bot._send_status_outputs(["离开游戏", card, card, "晋级"])
        self.assertEqual(outputs, [("text", "离开游戏"), ("text", "单场原文"), ("file", "second.png"), ("text", "晋级")])

    def test_ambiguous_record_becomes_separate_and_unique_change_goes_to_its_match(self):
        one = reports.Card({"match_id": "one"}, "第一场")
        two = reports.Card({"match_id": "two"}, "第二场")
        output = [one, two]
        entries = [("a", {"matchId": "one", "kill": 20, "we": 9}),
                   ("a", {"matchId": "two", "kill": 20, "we": 8})]
        changes = [("max_kills", "击杀王", None, {"steamid": "a", "value": 20}),
                   ("max_we", "WE 之神", None, {"steamid": "a", "value": 9})]
        reports.attach_records(output, entries, changes, ["击杀刷新", "WE 刷新"], lambda sid: "")
        self.assertEqual(len(output), 3)
        self.assertEqual(one.records[0][0], "WE 之神")
        self.assertFalse(two.records)
        self.assertEqual(output[2].records[0][0], "击杀王")

    def test_daily_avatars_follow_ids_even_when_nicknames_repeat(self):
        day = {sid: {"nickname": "同名", "games": {"CS2": 3600}} for sid in ("a", "b")}
        self.bot.friend_game_status = {sid: {"avatar": f"https://avatars.steamstatic.com/{sid}.jpg"} for sid in day}
        markup = self.bot.build_game_stats_html(day)
        self.assertEqual(markup.count("data-art="), 2)
        for sid in day:
            self.assertIn(f"https://avatars.steamstatic.com/{sid}.jpg", markup)

    def test_missing_reference_displays_known_values_without_radar(self):
        html = reports.six_axes([{"nickname": "<好友>", "adpr": 0}], {})
        self.assertIn("&lt;好友&gt;", html)
        self.assertNotIn("<svg", html)
        self.assertIn("<td>0</td>", html)
        self.assertIn("<td>—</td>", html)
