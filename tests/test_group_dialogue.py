import unittest
from collections import OrderedDict
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import win32con

from core import wechat_instance
from instances.kori_chat import KoriChatInstance
from wxauto.elements import ChatWnd
from wxauto import WeChat


class GroupDialogueTests(unittest.TestCase):
    def setUp(self):
        self.bot = KoriChatInstance({"group_chat_config": [
            {"groupName": "group", "replyMode": "random", "listenIntervalSeconds": 60,
             "listenHours": [8, 24],
             "replyProbability": 0.1, "replyCooldownSeconds": 300, "conversationSeconds": 120},
            {"groupName": "other", "replyMode": "at_only"},
        ]})
        self.config = SimpleNamespace(avatar="avatars/MONO", triggers=["莫诺"], enable_at_trigger=True)
        self.dialogue = self.bot._dialogues["group"]

    def candidate(self, text, sender="Alice"):
        return self.bot._group_candidate("group", sender, text, self.config)

    def test_mentions_and_random_cooldown(self):
        self.assertEqual(self.bot.group_read_intervals, {"group": 60})
        self.assertEqual(self.bot.group_read_hours, {"group": (8, 24)})
        with patch("instances.kori_chat.random.random", side_effect=[0.8, 0.01, 0.05]), \
                patch("instances.kori_chat.time.monotonic", return_value=100) as clock:
            for text in ("@Bob 你看莫诺", "「Bob：在吗」\n我在", "/help", "[图片]"):
                self.assertIsNone(self.candidate(text))
            self.assertIsNone(self.candidate("路过"))
            self.assertEqual(self.candidate("有空吗"), ("有空吗", None))
            clock.return_value = 399
            self.assertIsNone(self.candidate("还在吗"))
            self.assertEqual(self.candidate("@MONO\u2005在吗"), ("在吗", None))
            self.assertEqual(self.candidate("「莫诺：等会」\n那几点"), ("那几点", None))
            clock.return_value = 400
            self.assertEqual(self.candidate("过会开吗"), ("过会开吗", None))

    def test_followup_requires_current_speaker_turn_and_positive_verdict(self):
        llm = Mock()
        with patch("instances.group_dialogue.time.monotonic", return_value=20) as clock:
            self.dialogue.remember("Alice", "几点开", "八点")
            self.assertIsNone(self.candidate("那明天呢", sender="Bob"))
            text, turn = self.candidate("那明天呢")
            llm.chat.side_effect = ["YES", "NO", "不确定", TimeoutError()]
            self.assertTrue(self.dialogue.is_followup(llm, turn, text))
            for _ in range(3):
                self.assertFalse(self.dialogue.is_followup(llm, turn, text))
            clock.return_value = 140
            self.assertFalse(self.dialogue.is_followup(llm, turn, text))
            self.assertEqual(llm.chat.call_count, 4)

    def test_superseded_decision_is_discarded(self):
        self.dialogue.remember("Alice", "几点", "八点")
        turn = self.dialogue.recent_turn()

        def next_speaker(*args, **kwargs):
            self.dialogue.remember("Bob", "周末呢", "九点")
            return "YES"

        llm = Mock()
        llm.chat.side_effect = next_speaker
        self.assertFalse(self.dialogue.is_followup(llm, turn, "还有谁"))


class GroupInboxTests(unittest.TestCase):
    def test_closed_window_reopens_on_poll_and_only_main_window_is_minimized(self):
        wx = WeChat.__new__(WeChat)
        wx.language = "cn"
        wx.HWND = 10
        wx.ChatWith = Mock(side_effect=lambda who, **kwargs: who)
        wx._find_session_item = Mock()
        old = Mock()
        old.UiaAPI.Exists.return_value = False
        wx.group_readers = {"group": old}
        window = Mock(NativeWindowHandle=20)
        window.Exists.side_effect = [False, False, True]
        window.ListControl.return_value.GetLastChildControl.return_value.GetRuntimeId.return_value = [42]
        with patch('wxauto.wxauto.uia.WindowControl', return_value=window), \
                patch('wxauto.wxauto.win32gui.IsIconic', side_effect=lambda hwnd: hwnd == 10), \
                patch('wxauto.wxauto.win32gui.ShowWindow') as show:
            inbox = wechat_instance.GroupInbox(wx, {"group": 60})
            self.assertEqual(inbox.poll(), {})
            self.assertEqual(wx.group_readers["group"].lastmsgid, "42")
            wx._find_session_item.assert_called_once_with("group")
            wx._find_session_item.return_value.DoubleClick.assert_called_once_with(simulateMove=False)
            show.assert_called_once_with(10, win32con.SW_SHOWMINNOACTIVE)
            old.ReadGroupUpdates.assert_not_called()

    def test_restore_on_bind_and_after_minimize_without_skipping_unlaid_out_message(self):
        window = Mock(NativeWindowHandle=20)
        first, new = Mock(), Mock()
        first.GetRuntimeId.return_value = [1]
        new.GetRuntimeId.return_value = [2]
        new.BoundingRectangle.width.side_effect = [0, 300]
        messages = window.ListControl.return_value
        messages.GetLastChildControl.return_value = first
        messages.GetChildren.return_value = [first, new]
        with patch('wxauto.elements.uia.WindowControl', return_value=window), \
                patch('wxauto.elements.win32gui.IsIconic', side_effect=[True, True, False]), \
                patch('wxauto.elements.win32gui.ShowWindow') as show:
            reader = ChatWnd("group", start_at_end=True)
            reader._getmsgs = Mock(return_value=[SimpleNamespace(id="2")])
            self.assertEqual(reader.ReadGroupUpdates(), [])
            self.assertEqual(reader.lastmsgid, "1")
            reader._getmsgs.assert_not_called()
            self.assertEqual(reader.ReadGroupUpdates()[0].id, "2")
            self.assertEqual(show.call_args_list, [call(20, win32con.SW_SHOWNOACTIVATE)] * 2)
            window.SwitchToThisWindow.assert_not_called()

    def test_reuse_window_across_quiet_hours_without_reading_history(self):
        wx = WeChat.__new__(WeChat)
        wx.language = 'cn'
        wx.group_readers = {}
        wx.ChatWith = Mock()
        window = Mock()
        item = window.ListControl.return_value.GetLastChildControl.return_value
        item.GetRuntimeId.return_value = [1]
        with patch('wxauto.wxauto.uia.WindowControl', return_value=window) as lookup, \
                patch('wxauto.wxauto.win32gui.IsIconic', return_value=False), \
                patch('wxauto.wxauto.win32gui.ShowWindow') as show, \
                patch('core.wechat_instance.datetime') as current, \
                patch('core.wechat_instance.time.monotonic', return_value=0) as clock:
            current.now.return_value = datetime(2026, 12, 12, 23, 58)
            inbox = wechat_instance.GroupInbox(wx, {"group": 60}, {"group": (8, 24)})
            inbox.poll()
            reader = wx.group_readers["group"]
            self.assertEqual(reader.lastmsgid, "1")
            reader.ReadGroupUpdates = Mock(return_value=[])
            clock.return_value = 59
            inbox.poll()
            reader.ReadGroupUpdates.assert_not_called()
            current.now.return_value = datetime(2026, 12, 12, 23, 59)
            clock.return_value = 60
            inbox.poll()
            reader.ReadGroupUpdates.assert_called_once()

            current.now.return_value = datetime(2026, 12, 13, 0)
            lookup.reset_mock()
            self.assertEqual(wechat_instance._read_send_updates(wx, "group", ["old"]), [])
            self.assertEqual(wechat_instance._read_send_updates(wx, "other", ["ok"]), ["ok"])
            clock.return_value = 120
            inbox.poll()
            current.now.return_value = datetime(2026, 12, 13, 7, 59)
            inbox.poll()
            lookup.assert_not_called()
            reader.ReadGroupUpdates.assert_called_once()
            current.now.return_value = datetime(2026, 12, 13, 8)
            self.assertEqual(wechat_instance._read_send_updates(wx, "group", ["new"]), ["new"])
            item.GetRuntimeId.return_value = [99]
            self.assertEqual(inbox.poll(), {})
            self.assertEqual(wx.group_readers["group"].lastmsgid, "99")
            window.ListControl.return_value.GetChildren.assert_not_called()
            wx.ChatWith.assert_not_called()
            show.assert_not_called()

    def test_night_start_and_overnight_sleep(self):
        wx = Mock(group_readers={})
        wx.GetSessionList.return_value = {"group": 1}
        reader = Mock()
        wx.OpenGroupReader.side_effect = lambda group: wx.group_readers.update({group: reader})
        with patch('core.wechat_instance.datetime') as current:
            current.now.return_value = datetime(2026, 12, 12, 1)
            inbox = wechat_instance.GroupInbox(wx, {"group": 60}, {"group": (8, 22)})
            inbox.poll()
            self.assertTrue(inbox.only_watched_unread())
            wx.OpenGroupReader.assert_not_called()
            for day in (12, 13):
                current.now.return_value = datetime(2026, 12, day, 10)
                inbox.poll()
            self.assertEqual(wx.OpenGroupReader.call_count, 2)
            reader.ReadGroupUpdates.assert_not_called()

    def test_independent_window_only_decodes_new_items(self):
        reader = ChatWnd.__new__(ChatWnd)
        reader.lastmsgid = "1"
        reader.C_MsgList = Mock()
        reader._ensure_group_window = Mock()
        reader._show = Mock()
        reader._getmsgs = lambda items, savepic: [item.message for item in items]

        def item(number):
            return SimpleNamespace(GetRuntimeId=lambda: [number], message=SimpleNamespace(id=str(number)),
                                   BoundingRectangle=SimpleNamespace(width=lambda: 300))

        reader.C_MsgList.GetChildren.return_value = [item(1), item(2), item(3)]
        self.assertEqual([m.id for m in reader.ReadGroupUpdates()], ["2", "3"])
        self.assertEqual(reader.ReadGroupUpdates(), [])
        reader.C_MsgList.GetChildren.return_value = [item(10), item(11)]
        self.assertEqual(reader.ReadGroupUpdates(), [])
        reader.C_MsgList.GetChildren.return_value.append(item(12))
        self.assertEqual([m.id for m in reader.ReadGroupUpdates()], ["12"])
        reader._show.assert_not_called()

    def test_send_uses_reader_cursor_and_preserves_main_window_fallback(self):
        reader = Mock()
        wx = Mock(group_readers={"group": reader})
        main = SimpleNamespace(type="friend", sender="Alice", id="main", content="hi")
        other = SimpleNamespace(type="friend", sender="Alice", id="child", content="hi")
        reader.ReadGroupUpdates.side_effect = [[other], []]
        capture = wechat_instance._read_send_updates
        self.assertEqual(capture(wx, "group", [main]), [other])
        self.assertEqual(capture(wx, "group", [main]), [main])
        self.assertNotIn("group", wx.group_readers)

    def test_polling_without_flash_deduplicates_and_retries_after_disconnect(self):
        wx = Mock(group_readers={})
        reader = Mock()
        wx.OpenGroupReader.side_effect = lambda group: wx.group_readers.update({group: reader})
        message = SimpleNamespace(type="friend", sender="Alice", id="1", content="hi")
        own = SimpleNamespace(type="self", sender="Self", id="2", content="hi")
        reader.ReadGroupUpdates.return_value = [message, own]
        wx.GetSessionList.return_value = {"group": 1}
        inbox = wechat_instance.GroupInbox(wx, {"group": 5})
        with patch.object(wechat_instance, "_seen_msg_ids", OrderedDict()), \
                patch("core.wechat_instance.time.monotonic", return_value=0) as clock:
            self.assertEqual(inbox.poll(), {})
            self.assertTrue(inbox.only_watched_unread())
            clock.return_value = 5
            self.assertEqual(inbox.poll(), {"group": [message]})
            clock.return_value = 10
            self.assertEqual(inbox.poll(), {})
            reader.UiaAPI.Exists.return_value = False
            wx.OpenGroupReader.side_effect = RuntimeError("窗口暂时不可用")
            clock.return_value = 15
            self.assertEqual(inbox.poll(), {})
            self.assertFalse(inbox.only_watched_unread())
            clock.return_value = 74
            inbox.poll()
            self.assertEqual(wx.OpenGroupReader.call_count, 2)
            wx.OpenGroupReader.side_effect = lambda group: wx.group_readers.update({group: reader})
            clock.return_value = 75
            inbox.poll()
            self.assertEqual(wx.OpenGroupReader.call_count, 3)
            self.assertTrue(inbox.only_watched_unread())
        wx.ChatWith.assert_not_called()
