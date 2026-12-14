import asyncio
from contextlib import closing
from datetime import datetime
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from queue import Queue
from unittest.mock import AsyncMock, Mock, patch

import requests

from cs2_platforms.cs2_pw.pw_reporter import PwStatsReporter
from cs2_platforms.cs2_pw import radar
from cs2_platforms.match_facts import match_peaks
from instances import cs2_match_report as reports
from instances.steam_auto import SteamAuto
from utils.steam_timeline import SteamTimelineRecorder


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

    def test_pw_promotions_follow_players_and_matches_in_both_formats(self):
        def row(mid, sid, score):
            return {"matchId": mid, "playerId": sid, "pvpScore": score, "team": 1}

        history = {
            "A": [row("one", "A", 2401), row("prev", "A", 2400)],
            "B": [row("later", "B", 2420), row("one", "B", 2408), row("prev", "B", 2399)],
            "C": [row("two", "C", 2500)],
            "D": [row("two", "D", 2404), row("prev", "D", 2401)],
        }
        details = {
            "one": [history["A"][0], history["B"][1]],
            "two": [history["C"][0], history["D"][0]],
        }
        def listing(sid, **kwargs):
            return {"data": {"matchList": history[sid]}}

        def detail(mid):
            return {"base": {}, "players": [
                {**player, "nickName": player["playerId"]} for player in details[mid]
            ]}

        self.bot.monitored_friends = set(history)
        self.bot.pw_api = Mock(get_csgopfmatch=AsyncMock(side_effect=listing),
                               get_match_detail=AsyncMock(side_effect=detail))
        output = asyncio.run(self.bot._fetch_pw_stats_async(["A", "C", "D"]))
        self.assertEqual(len(output), 2)
        by_id = {card.match["match_id"]: card for card in output}
        first, second = by_id["one"], by_id["two"]
        self.assertEqual(reports.card_html(first).count('class="rank-promotion"'), 2)
        self.assertNotIn('class="rank-promotion"', reports.card_html(second))
        self.assertIn("A · 晋级 S 段", first.fallback)
        self.assertIn("B · 晋级 S 段", first.fallback)
        self.assertNotIn("晋级 S 段", second.fallback)
        self.assertEqual(first.match["players"]["B"]["_prev_pvpScore"], 2399)

    def test_5e_exit_uses_detail_and_keeps_missing_adr_unknown(self):
        self.path.write_text(json.dumps({"monitored_friends": [{"steamid": "a", "fivee_uuid": "u"}]}))
        fight = {"group_id": 2, "rating": 1.2, "kill": 18, "death": 12, "assist": 3, "is_win": 1}
        detail = {"main": {"group1_all_score": 10, "group2_all_score": 13, "map_desc": "沙二",
                           "match_winner": "2", "group1_fh_score": "8", "group2_fh_score": "4",
                           "group1_sh_score": "2", "group2_sh_score": "9"},
                  "group_2": [{"fight": fight, "user_info": {"user_data": {
                      "steam": {"steamId": "a"}, "uuid": "u", "username": "A"}}}]}
        for i in range(9):
            side = 1 if i < 5 else 2
            detail.setdefault(f"group_{side}", []).append({
                "fight": {"group_id": side, "rating": 1, "kill": 19, "assist": 4},
                "user_info": {"user_data": {"uuid": str(i)}}})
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
        self.assertIn('上半场 4:8', markup)
        self.assertIn('<b class="best">1.20</b>', markup)
        self.assertNotIn('<b class="best">18</b>', markup)
        self.assertNotIn("六维表现", markup)

    def test_official_reads_stats_from_detail_and_uses_official_labels(self):
        listing = {"data": {"matchList": [{"matchId": "official-1", "playerId": "b",
                    "winTeam": 1, "score1": 9, "score2": 4, "mapName": "荒漠迷城"}]}}
        detail = {"base": {}, "players": [{"playerId": "b", "nickName": "B", "team": 1,
                  "kill": 6, "death": 13, "assist": 2, "rating": .47, "kast": 46.2, "rws": 0}]}
        detail["players"].extend({"playerId": str(i), "kill": 7, "assist": 2}
                                 for i in range(9))
        self.bot.pw_api = Mock(get_csgopfmatch=AsyncMock(return_value=listing),
                               get_match_detail=AsyncMock(return_value=detail))
        cards = asyncio.run(self.bot._fetch_official_stats_async(["b"]))
        self.assertEqual(len(cards), 1)
        player = cards[0].match["players"]["b"]
        self.assertEqual((player["team"], player["rws"], player["kast"]), (1, 0, 46.2))
        self.assertIn("46.2%", reports.card_html(cards[0]))
        self.assertEqual(cards[0].match["peaks"], {"kill": 7, "assist": 2})
        self.assertIn('<b class="best">2</b>', reports.card_html(cards[0]))
        self.bot.pw_api.get_match_detail.assert_awaited_once_with("official-1", dataSource=1)

    def test_original_text_fallback_and_following_card(self):
        outputs = []
        self.bot.send_message = lambda msg: outputs.append(("text", msg))
        self.bot.send_file = lambda path: outputs.append(("file", path))
        card = reports.Card({}, "单场原文")
        with patch("instances.steam_auto.render_png", side_effect=[RuntimeError("renderer unavailable"), "second.png"]):
            self.bot._send_status_outputs(["离开游戏", card, card, "普通通知"])
        self.assertEqual(outputs, [("text", "离开游戏"), ("text", "单场原文"), ("file", "second.png"), ("text", "普通通知")])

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

    def test_history_excludes_match_later_rows_duplicates_and_other_players(self):
        def item(mid, date, sid="me"):
            return {"match": mid, "user_id": sid, "match_name": "天梯绿色对局",
                    "match_result": {"date": date}}
        cutoff = datetime(2026, 12, 10, 22, 23)
        before = "2026-12-10 22:00:00"
        rows = [item("current", "2026-12-10 22:55:00"), item("later", "2026-12-10 23:00:00"),
                item("older", before), item("older", before), item("stranger", before, "them")]
        with patch.object(radar, "_page", return_value=rows):
            current, prior = radar._history("uid", "token", "me", cutoff, 20, "current")
        self.assertEqual(current["match"], "current")
        self.assertEqual([r["match"] for r in prior], ["older"])
        self.assertIsNone(radar.summarize(prior))

    def test_radar_totals_weight_by_rounds_and_preserve_zero(self):
        row = {k: 0 for k in ("first_kill", "trade_frag_count", "awp_kill_num",
                              "incendiary_dmg", "grenade_dmg", "1v1", "1v2", "1v3", "1v4", "1v5")}
        match_a = dict(row, adpr=90, match_result={"ct_win_times": 13, "t_win_times": 7})
        match_b = dict(row, adpr=60, match_result={"ct_win_times": 16, "t_win_times": 14})
        summary = radar.summarize([match_a, match_b])
        self.assertEqual(summary, {"count": 2, "rounds": 50, "totals": [3600, 0, 0, 0, 0, 0]})

    def test_five_player_and_daily_replay_use_production_panels(self):
        replay = json.loads((ROOT / "docs/assets/pw-data-audit/radar-replay.json").read_bytes())
        players = list(replay["match"]["players"].values())
        for n in range(1, 6):
            panel = reports.radar_section(players[:n])
            self.assertIn(f"rr-n{n}", panel)
            self.assertEqual(panel.count('class="rr-dash"'), n)
        self.assertIn("赛前 20 场", reports.card_html(reports.Card(replay["match"], "")))
        players[0]["radar"]["prior"] = None
        panel = reports.radar_section(players)
        self.assertEqual(panel.count('class="rr-dash"'), 4)
        self.assertIn("赛前 20 场数据不足", panel)

        self.bot.friend_pw_daily_stats = replay["day"]
        self.bot.friend_pw_history_stats = replay["history"]
        self.bot.pw_api = Mock(get_daily_radar=AsyncMock(side_effect=lambda sid, cutoff: replay["daily_radar"][sid]))
        sections = self.bot.build_daily_sections()
        self.assertEqual([s["title"] for s in sections], ["平台战绩统计", "完美六维对照", "历史战绩排行榜"])
        self.assertEqual(sections[1]["body_html"].count('class="rr-dash"'), 3)

    def test_match_highlights_ties_and_keeps_one_color_per_friend(self):
        replay = json.loads((ROOT / "docs/assets/pw-data-audit/radar-replay.json").read_bytes())
        players = list(replay["match"]["players"].values())[:2]
        for p in players:
            p.update(kill=12, death=20, assist=0, we=None)
            p["radar"]["current"].update(rounds=20, totals=[1500, 0, 4, 1, 0, 0])
        roster = {str(i): dict(kill=12, assist=0, radarAdr=80, radarTrade=4, radarAwp=2) for i in range(10)}
        roster["9"]["radarTrade"] = None
        peaks = match_peaks(roster, ("kill", "assist", "radarAdr", "radarTrade", "radarAwp"))
        board = reports.scoreboard("pw", players, peaks)
        panel = reports.radar_section(players, peaks=peaks)
        self.assertEqual(board.count('<b class="best">12</b>'), 2)
        self.assertNotIn('<b class="best">20</b>', board)
        self.assertNotIn('<b class="best">0</b>', board)
        self.assertNotIn('class="rr-best"', panel)
        self.assertNotIn("radarTrade", peaks)
        for i in range(2):
            accent = f'style="--player:{reports.player_color(i)}"'
            self.assertIn(accent, board)
            self.assertIn(accent, panel)
        self.assertIn('<b class="best">12</b>', reports.scoreboard("pw", players[:1], peaks))
        roster["9"]["kill"] = 14
        roster["9"]["radarTrade"] = 3
        peaks = match_peaks(roster, ("kill", "radarTrade"))
        self.assertNotIn('class="best"', reports.scoreboard("pw", players, peaks))
        self.assertEqual(reports.radar_section(players, peaks=peaks).count('class="rr-best"'), 2)
        del roster["9"]
        self.assertEqual(match_peaks(roster, ("kill",)), {})

    def test_header_periods_and_unsigned_comment(self):
        replay = json.loads((ROOT / "docs/assets/pw-data-audit/radar-replay.json").read_bytes())
        match = dict(replay["match"], score1=14, score2=16, halfScore1=8, halfScore2=4,
                     extraScore1=2, extraScore2=4)
        markup = reports.card_html(reports.Card(match, ""))
        hero = markup.split('class="hero ', 1)[1].split('</section>', 1)[0]
        for label in ("上半场 4:8", "下半场 8:4", "加时 4:2"):
            self.assertIn(label, hero)
        self.assertEqual(markup.count('class="halves"'), 1)
        self.assertIn('<div class="review"><p>', markup)
        for removed in ("MONO", 'class="mark"', 'rr-foot', "外圈刻度"):
            self.assertNotIn(removed, markup)
        del match["extraScore1"], match["extraScore2"]
        self.assertIn("加时 4:2", reports.half_scores(match, (2, 1)))
        self.assertNotIn("加时", reports.half_scores(replay["match"], (1, 2)))
        self.assertEqual(reports.half_scores({"score1": 13, "score2": 10}, (1, 2)), "")

    def test_web_peak_reuses_friends_and_requires_exact_game_and_player(self):
        roster = [str(i) for i in range(10)]
        sample = {"rounds": 20, "totals": [1400, 0, 0, 0, 50, 0]}
        current = {sid: sample for sid in roster[:-1]}
        row = {k: 0 for k in ("first_kill", "trade_frag_count", "awp_kill_num",
                             "grenade_dmg", "1v1", "1v2", "1v3", "1v4", "1v5")}
        row.update(match="game", user_id="9", adpr=90, incendiary_dmg=75,
                   match_result={"ct_win_times": 13, "t_win_times": 7})
        def fetch():
            return asyncio.run(radar.match_radar_peaks("uid", "token", roster, "PVP@game",
                               "2026-12-10 21:00:00", current))
        with patch.object(radar, "_page", return_value=[dict(row, match="other", adpr=180), row]) as page:
            self.assertEqual(fetch()["radarUtility"], 75)
            page.assert_called_once_with("uid", "token", "9", "2026-12-11 00:00:00", 1)
        with patch.object(radar, "_page", return_value=[dict(row, user_id="other")]):
            self.assertEqual(fetch(), {})


class GameActivitySummary(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bot = SteamAuto(data_path=str(Path(temp.name) / "steam_data.json"))
        # 状态汇总测试不读取本机凭据对应的真实战绩。
        self.bot.pw_api = None
        self.bot.timeline_recorder = Mock()
        self.bot._move_teamspeak_home_for_game_start = Mock()
        self.bot._get_cn_game_name = lambda app, name: name
        self.bot._status_send_paused = Mock(return_value=False)
        self.bot.get_steam_friend_status = Mock()
        self.bot._fetch_5e_stats_async = AsyncMock(return_value=[])
        self.sender = self.bot.send_message
        self.bot.send_message = Mock()
        self.bot.send_file = Mock()
        self.clock = patch("instances.steam_auto.datetime").start()
        self.timer = patch("instances.steam_auto.threading.Timer").start()
        self.addCleanup(patch.stopall)
        self.clock.now.return_value = datetime(2026, 12, 11, 20, 3, 30)

    def poll(self, *players):
        self.bot.get_steam_friend_status.return_value = [
            {"steamid": nick, "personaname": nick, "gameid": game, "gameextrainfo": "CS2"}
            for nick, game in players
        ]
        self.bot.check_status_changes()

    def finish(self, timer_call):
        _, callback = timer_call.args
        callback(*timer_call.kwargs["args"])

    def test_all_transitions_survive_until_aligned_boundary(self):
        self.poll(("甲", "730"), ("乙", "730"))
        for game in ("0", "730", "0", "730"):
            self.poll(("甲", game))
        self.bot.send_message.assert_not_called()
        self.timer.assert_called_once()
        self.assertEqual(self.timer.call_args.args[0], 90)
        self.poll()  # An empty poll does not prevent the timer from running.
        self.finish(self.timer.call_args)
        lines = self.bot.send_message.call_args.args[0].splitlines()
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[0], "🎮 甲, 乙 → CS2")
        self.assertEqual(lines[2], lines[4])
        self.assertEqual(lines[4], "🎮 甲 → CS2")
        self.assertTrue(all(lines[i].startswith("👋 甲(") and lines[i].endswith(" 离开CS2") for i in (1, 3)))
        self.assertEqual(self.bot.timeline_recorder.record_game_end.call_count, 2)

    def test_unchanged_ingame_status_updates_web_without_repeating_summary(self):
        path = Path(self.bot.data_path)
        profiles = [{"steamid": str(i), "personaname": f"player{i}", "personastate": 1} for i in range(6)]
        path.write_text(json.dumps({"monitored_friends": profiles}), encoding="utf8")
        self.bot.monitored_friends = {p["steamid"] for p in profiles}
        players = [dict(p, gameid="730", gameextrainfo="CS2") for p in profiles[:4]] + profiles[4:]
        self.bot.check_status_changes(players)
        self.finish(self.timer.call_args)
        self.bot.send_message.assert_called_once()
        self.clock.now.return_value = datetime(2026, 12, 11, 20, 6)
        with patch("instances.steam_auto.log.debug") as debug:
            self.bot.check_status_changes(players)
        saved = json.loads(path.read_bytes())["monitored_friends"]
        self.assertEqual([p["gameextrainfo"] for p in saved], ["CS2"] * 4 + ["未游玩游戏"] * 2)
        self.assertEqual(self.bot.timeline_recorder.record_game_start.call_count, 4)
        self.assertEqual(self.bot.timeline_recorder.record_game_end.call_count, 0)
        self.assertTrue(any(c.args[2:] == (4, 0) for c in debug.call_args_list))
        self.timer.assert_called_once()
        self.bot.send_message.assert_called_once()

    def test_polling_preserves_exit_and_restart_while_consumer_busy(self):
        self.bot.timeline_recorder = SteamTimelineRecorder(self.bot.data_path)
        samples, stop = Queue(), Mock()
        stop.is_set.side_effect = [False, False, False, True]
        playing = [{"steamid": "A", "personaname": "甲", "gameid": "730", "gameextrainfo": "CS2"}]
        idle = [{"steamid": "A", "personaname": "甲"}]
        self.bot.get_steam_friend_status.side_effect = [playing, idle, playing]
        start = datetime(2026, 12, 12, 20, 1).timestamp()
        with patch("instances.steam_auto.time") as clock:
            clock.monotonic.side_effect = [0, 2, 2, 30, 32, 32, 60, 62, 62]
            clock.time.side_effect = [start, start + 30, start + 60]
            self.bot._poll_friend_status(samples, stop, 30)
        self.assertEqual([c.args[0] for c in stop.wait.call_args_list], [28, 28, 28])
        self.assertEqual(samples.qsize(), 3)
        self.clock.fromtimestamp.side_effect = datetime.fromtimestamp
        while not samples.empty():
            self.bot.check_status_changes(*samples.get_nowait())
        self.assertEqual(self.bot.friend_daily_stats["A"]["games"]["CS2"], 30)
        timeline = Path(self.bot.data_path).with_name("steam_timeline.json")
        records = json.loads(timeline.read_bytes())["play_records"]
        self.assertEqual([(e["kind"], e["timestamp"]) for e in records], [
            ("start", "2026-12-12 20:01:00"),
            ("end", "2026-12-12 20:01:30"),
            ("start", "2026-12-12 20:02:00"),
        ])
        self.finish(self.timer.call_args)
        self.assertEqual(len(self.bot.send_message.call_args.args[0].splitlines()), 3)

    def test_failed_or_empty_query_does_not_stop_polling_or_invent_exit(self):
        samples, stop = Queue(), Mock()
        stop.is_set.side_effect = [False, False, False, True]
        playing = [{"steamid": "A", "gameid": "730"}]
        self.bot.get_steam_friend_status.side_effect = [TimeoutError(), [], playing]
        with patch("instances.steam_auto.time") as clock:
            clock.monotonic.side_effect = [0, 32, 33, 35, 35, 63, 65, 65]
            self.bot._poll_friend_status(samples, stop, 30)
        self.assertEqual([c.args[0] for c in stop.wait.call_args_list], [1, 28, 28])
        self.assertEqual(samples.qsize(), 1)
        self.assertEqual(samples.get_nowait()[0], playing)

    def test_status_request_recovers_from_timeout_but_does_not_retry_http_errors(self):
        del self.bot.get_steam_friend_status
        self.bot.cached_friend_list = [{"steamid": "A"}]
        self.bot.steam_id = "B"
        self.bot.status_api.api_key = "dummy"
        players = [{"steamid": "A"}, {"steamid": "B"}]
        ok = Mock()
        ok.json.return_value = {"response": {"players": players}}
        with patch.object(self.bot.status_api.session, "get") as get:
            get.side_effect = [requests.Timeout(), ok]
            self.assertEqual(self.bot.get_steam_friend_status(), players)
            self.assertEqual(get.call_count, 2)
            get.reset_mock()
            get.side_effect = requests.ConnectionError()
            self.assertEqual(self.bot.get_steam_friend_status(), [])
            self.assertEqual(get.call_count, 2)
            get.reset_mock()
            get.side_effect = requests.HTTPError(response=Mock(status_code=429))
            self.assertEqual(self.bot.get_steam_friend_status(), [])
            get.assert_called_once()

    def test_restart_summary_retries_only_group_that_failed_before_enter(self):
        import main

        self.bot.wechat_groups = ["A", "B", "C"]
        self.bot.friend_game_status["甲"] = {"gameid": "730", "game_name": "CS2"}
        self.poll(("甲", "0"))
        self.poll(("甲", "730"))
        self.finish(self.timer.call_args)
        summary = self.bot.send_message.call_args.args[0]
        self.assertEqual(len(summary.splitlines()), 2)
        submitted = []
        delivered = []

        def send(text, group, *, before_submit):
            if group == "B" and len(submitted) == 1:
                raise RuntimeError("输入框未加载")
            before_submit()
            submitted.append(group)
            if group == "C":
                raise RuntimeError("回车结果未知")
            return [group + " message"]

        with (patch.object(main, "human_action_delay"),
              patch.object(main, "is_maintenance_time", return_value=False),
              patch.object(main, "dispatch_caught", side_effect=lambda g, msgs, _: delivered.append((g, msgs))),
              patch("core.wechat_instance.send_message", side_effect=send) as wx_send):
            self.assertTrue(main.process_send_message("steam", summary, {"steam": self.sender},
                                                      instances=[("receiver", object())]))
            self.assertEqual([c.args[1] for c in wx_send.call_args_list], ["A", "B", "C", "B"])
            self.assertEqual(submitted, ["A", "C", "B"])
            self.assertEqual(delivered, [("A", ["A message"]), ("B", ["B message"])])

    def test_summary_cannot_report_success_when_no_group_submitted(self):
        import main

        self.bot.wechat_groups = ["A"]
        self.poll(("甲", "730"))
        self.finish(self.timer.call_args)
        summary = self.bot.send_message.call_args.args[0]
        with (patch.object(main, "human_action_delay"),
              patch.object(main, "is_maintenance_time", return_value=False),
              patch("core.wechat_instance.send_message", side_effect=RuntimeError("输入框不可用")) as send):
            self.assertFalse(main.process_send_message("steam", summary, {"steam": self.sender}))
            self.assertEqual(send.call_count, 2)
            send.reset_mock()
            with patch.object(main.cs2_recording, "is_set", return_value=True):
                self.assertFalse(main.process_send_message("steam", summary, {"steam": self.sender}))
                send.assert_called_once()

    def test_reports_follow_separate_summary_and_timer_does_not_repeat_it(self):
        output = []
        self.bot.send_message = lambda msg: output.append(("text", msg))
        self.bot.send_file = lambda path: output.append(("file", path))
        self.bot._fetch_5e_stats_async.return_value = [reports.Card({}, "第一场"), reports.Card({}, "第二场")]
        self.poll(("甲", "730"))
        with patch("instances.steam_auto.render_png", side_effect=["one.png", "two.png"]):
            self.poll(("甲", "0"))
        self.assertEqual([kind for kind, _ in output], ["text", "file", "file"])
        self.assertIn("离开CS2", output[0][1])
        self.finish(self.timer.call_args)
        self.assertEqual(len(output), 3)

    def test_late_callback_cannot_drain_new_window_and_maintenance_discards_pending(self):
        self.bot.game_event_summary_minutes = 10
        self.poll(("甲", "730"))
        first = self.timer.call_args
        self.assertEqual(first.args[0], 390)
        self.clock.now.return_value = datetime(2026, 12, 11, 20, 10)
        self.poll(("乙", "730"))
        self.bot.send_message.assert_called_once_with("🎮 甲 → CS2")
        self.finish(first)
        self.bot._status_send_paused.return_value = True
        self.finish(self.timer.call_args)
        self.assertFalse(self.bot._pending_game_messages)
        self.bot.send_message.assert_called_once()

    def test_busy_group_keeps_every_name_within_message_limit(self):
        names = [f"player{i:04d}" for i in range(500)]
        self.bot._queue_game_events({("start", "CS2"): names})
        self.finish(self.timer.call_args)
        received = []
        for call in self.bot.send_message.call_args_list:
            message = call.args[0]
            self.assertLessEqual(len(message), 1800)
            for line in message.splitlines():
                received.extend(line.removeprefix("🎮 ").removesuffix(" → CS2").split(", "))
        self.assertEqual(received, names)
