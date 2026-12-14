import json
import threading
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

import core
import schedule
from core import wechat_instance
from cs2_platforms.daily_totals import update_live
from cs2_platforms.match_facts import text_score
from instances import cs2_daily_digest as digest
from instances import cs2_match_report as reports
from instances.daily_auto import DailyAuto
from instances.info_push import InfoPush
from instances.steam_auto import SteamAuto
from utils.steam_state import edit_json


class ReportPipeline(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "steam_data.json"
        self.bot = SteamAuto(data_path=str(self.path), wechat_groups=["A", "B"])

    def test_startup_notice_once_per_group_per_day_across_restarts(self):
        self.path.write_text('{"existing": 1}', encoding="utf-8")
        sent = []
        def submit(text, group, *, before_submit=None):
            if before_submit:
                before_submit()
            sent.append((group, text))

        self.bot.code_update_lines = ["v{version}", "one"]
        with (patch.object(wechat_instance, "send_message", side_effect=submit),
              patch("instances.steam_auto.datetime") as clock):
            clock.now.return_value = datetime(2026, 12, 12, 23, 59)
            queue = []
            with patch.object(self.bot, "send_message", side_effect=queue.append):
                self.bot._queue_startup_notice()
                self.bot._queue_startup_notice()
            self.assertEqual(len(queue), 2)
            self.assertNotIn("startup_notice_dates", json.loads(self.path.read_bytes()))
            for item in queue:
                self.bot.send_message(item)
            self.assertEqual([g for g, _ in sent], ["A", "B"])
            self.assertNotIn("{version}", sent[0][1])
            restarted = SteamAuto(data_path=str(self.path), wechat_groups=["A", "B", "B", "C"],
                                  code_update_lines=["different"])
            restarted._queue_startup_notice()
            self.assertEqual([g for g, _ in sent], ["A", "B", "C"])
            with patch.object(restarted, "send_message") as enqueue:
                restarted._queue_startup_notice()
                enqueue.assert_not_called()
            self.bot.send_message("normal")
            self.assertEqual(sent[-2:], [("A", "normal"), ("B", "normal")])
            clock.now.return_value = datetime(2026, 12, 13, 8)
            restarted._queue_startup_notice()
            self.assertEqual(sent[-3:], [("A", "different"), ("B", "different"), ("C", "different")])
        data = json.loads(self.path.read_bytes())
        self.assertEqual(data["existing"], 1)
        self.assertEqual(data["startup_notice_dates"], dict.fromkeys("ABC", "2026-12-13"))

    def test_notice_missing_editor_only_retries_unsent_group(self):
        self.bot.code_update_lines = ["hello"]
        calls = []
        def submit(text, group, *, before_submit):
            calls.append(group)
            if group == "A" and calls.count(group) == 1:
                raise RuntimeError("未找到目标会话输入框")
            before_submit()
            if group == "B":
                raise RuntimeError("提交结果不确定")
        with patch.object(wechat_instance, "send_message", side_effect=submit):
            self.bot._queue_startup_notice()
            self.bot._queue_startup_notice()
            self.bot._queue_startup_notice()
        self.assertEqual(calls, ["A", "B", "A"])

    def test_empty_debug_and_mock_notices_do_not_record_delivery(self):
        with patch.object(self.bot, "send_message") as enqueue:
            self.bot._queue_startup_notice()
            self.bot.debug = True
            self.bot.code_update_lines = ["hello"]
            self.bot._queue_startup_notice()
            enqueue.assert_not_called()
        self.bot.debug = False
        with patch.object(wechat_instance, "_get_main", return_value=SimpleNamespace(MOCK_SEND=True)):
            self.bot._queue_startup_notice()
        self.assertFalse(self.path.exists())

    def test_group_delivery_retries_only_failures_and_dispatches_captured_messages(self):
        # Importing the entry point installs its maintenance hook on core.
        with patch.object(core, "check_maintenance", create=True):
            import main
        report = self.path.parent / "generated/daily_stats/card.png"
        report.parent.mkdir(parents=True)
        handled = []

        class Receiver:
            def handle_message(self, group, message):
                handled.append((group, message))

        for succeeds in (False, True):
            with self.subTest(succeeds=succeeds):
                handled.clear()
                report.touch()
                failure = wechat_instance.FileSendError("failed", ["before"])
                responses = [["first"], failure, ["after"] if succeeds else OSError("offline")]
                with (patch.object(wechat_instance, "send_file", side_effect=responses) as send,
                      patch.object(main, "human_action_delay"),
                      patch.object(main, "is_maintenance_time", return_value=False)):
                    self.assertTrue(main.process_send_file("steam", str(report), {"steam": self.bot.send_file},
                                                         [("receiver", Receiver())]))
                self.assertEqual([c.args[1] for c in send.call_args_list], ["A", "B", "B"])
                self.assertEqual(report.exists(), not succeeds)
                self.assertEqual(handled, [("A", "first"), ("B", "before")] + ([("B", "after")] if succeeds else []))

    def test_restart_and_late_arrivals_use_the_same_totals(self):
        day = date(2026, 12, 10)
        for platform in ("pw", "5e", "official"):
            live = {}
            for i, mid in enumerate(("one", "two")):
                player = dict(nickname="A", result="胜利", kill=8+i, death=4, assist=2, rating=1.2, we=9,
                              pwRating=1.3, rws=8.5, kast=75, adr=80, pvpStars=0, _prev_pvpStars=0,
                              pvpScoreChange=20, eloChange=15)
                match = dict(match_id=mid, platform=platform, endTime=f"{day} 23:00:00", players={"id": player})
                reports.archive_match(self.path, match)
                reports.archive_match(self.path, match)
                if i == 1:  # Memory only saw the second game after restart.
                    data = dict(player, matchId=mid, endTime=match["endTime"])
                    entry = ("id", data, "", 13, 5, "A", "胜利")
                    update_live(platform, live, [entry, entry])
            archived = digest.player_matches(self.path, day)
            after_restart = digest.daily_totals(platform, {}, archived, day)
            self.assertEqual(after_restart, digest.daily_totals(platform, live, archived, day))
            self.assertEqual([after_restart["id"][k] for k in ("match_count", "wins", "total_kills",
                                                              "total_deaths", "total_assists")], [2, 2, 17, 8, 4])
            self.assertEqual(digest.daily_totals(platform, live, {}, date(2026, 12, 11)), {})
        sections = self.bot.build_daily_sections(radar_html="", report_day=day)
        self.assertEqual([s["title"] for s in sections], ["平台战绩统计"])
        self.assertEqual(sections[0]["body_html"].count("2 场对局"), 3)

    def test_file_rejected_by_wx_keeps_messages_received_during_attempt(self):
        wx = Mock()
        target = Mock()
        wx.GetAllNewMessage.return_value = {}
        previous = SimpleNamespace(id="old", sender="user", type="friend", content="old")
        arrived = SimpleNamespace(id="new", sender="user", type="friend", content="new")
        target.messages.side_effect = [[previous], [previous, arrived]]
        target.send_file.return_value = False
        state = SimpleNamespace(_send_lock=threading.Lock(), _sending_count=0)
        with (patch.object(wechat_instance, "_get_main", return_value=state),
              patch.object(wechat_instance, "get_wechat", return_value=wx),
              patch.object(wechat_instance, "SendTarget", return_value=target),
              patch.object(wechat_instance, "_seen_msg_ids", {}),
              patch.object(wechat_instance, "human_delay"), patch.object(wechat_instance, "human_action_delay"),
              self.assertRaises(wechat_instance.FileSendError) as error):
            wechat_instance.send_file("test.png", "A")
        target.send_file.assert_called_once_with("test.png")
        self.assertEqual(error.exception.caught, [arrived])
        self.assertEqual(state._sending_count, 0)

    def test_partial_archives_and_legacy_counters(self):
        day = date(2026, 12, 10)
        games = {("pw", "id"): [({"match_id": "one"}, {"kill": 0, "result": "胜利", "nickname": "A"})]}
        row = digest.daily_totals("pw", {}, games, day)["id"]
        self.assertEqual(digest.metric(row, 0, ".1f", "total_kills"), "0.0")
        self.assertEqual(digest.metric(row, 0, ".1f", "total_rating"), "—")
        legacy = {"id": {"match_count": 1, "total_rating": 1.3, "wins": 1}}
        self.assertEqual(digest.daily_totals("pw", legacy, games, day)["id"]["total_rating"], 1.3)
        legacy["id"]["match_count"] = 2
        self.assertEqual(digest.daily_totals("pw", legacy, games, day), legacy)

    def test_concurrent_state_updates_and_failed_write(self):
        self.bot.friend_pw_history_stats = {"A": {"max_kills": 12}}
        self.bot.cached_news_gids = {"news": 1}
        gate = Barrier(2)
        def save(fn):
            gate.wait(timeout=5)
            fn()
        with ThreadPoolExecutor(2) as workers:
            list(workers.map(save, (self.bot.save_news_cache, self.bot.save_history_stats)))
        saved = json.loads(self.path.read_bytes())
        self.assertIn("news", saved["cached_news_gids"])
        self.assertIn("A", saved["friend_pw_history_stats"])
        with self.assertRaises(TypeError), edit_json(self.path) as state:
            state["invalid"] = object()
        self.assertEqual(saved, json.loads(self.path.read_bytes()))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_each_instance_runs_its_own_jobs(self):
        schedulers = [schedule.Scheduler() for _ in range(3)]
        for scheduler in schedulers:
            scheduler.run_pending = Mock(side_effect=KeyboardInterrupt)
        with (patch.object(schedule, "Scheduler", side_effect=schedulers),
              patch("instances.steam_auto.threading.Thread") as worker):
            for instance in (self.bot, DailyAuto(), InfoPush(push_times=["09:00"])):
                instance.start()
        self.assertEqual([len(s.jobs) for s in schedulers], [2, 1, 1])
        self.assertEqual(worker.call_args.kwargs["target"], self.bot._poll_friend_status)
        self.assertEqual(worker.call_args.kwargs["args"][2], self.bot.check_interval)
        self.assertTrue(worker.call_args.kwargs["args"][1].is_set())

    def test_periods_match_when_overtime_is_inferred(self):
        match = dict(score1=16, score2=14, halfScore1=8, halfScore2=4)
        self.assertEqual(text_score(match), "16:14 (半场 8:4/4:8 | 加时 4:2)")
        for label in ("上半场 8:4", "下半场 4:8", "加时 4:2"):
            self.assertIn(label, reports.half_scores(match, (1, 2)))
