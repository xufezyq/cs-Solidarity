import json
import threading
import unittest
from collections import OrderedDict
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from core import wechat_instance as api
from instances.steam_auto import SteamAuto
from wxauto import WeChat


def message(mid, sender="friend"):
    return SimpleNamespace(id=mid, sender=sender, content=mid, type="friend")


class WeChatTargetTests(unittest.TestCase):
    def mock(self, name, **kwargs):
        p = patch(name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def setUp(self):
        self.main = SimpleNamespace(_send_lock=threading.Lock(), _sending_count=0,
                                    ENABLE_RECEIVE=True, MOCK_SEND=False)
        self.wx = Mock()
        self.wx.GetAllNewMessage.return_value = {}
        self.wx.ChatWith.return_value = "group"
        self.wx.CurrentChat.return_value = "group (25)"
        self.wx.GetAllMessage.return_value = []
        self.wx.UiaAPI.NativeWindowHandle = 10
        self.editor = self.wx.ChatBox.EditControl.return_value
        self.editor.Name = "group"
        self.editor.HasKeyboardFocus = True
        self.editor.GetTopLevelControl.return_value = self.wx.UiaAPI
        self.editor.GetValuePattern.return_value.Value = "content"
        self.wx.UiaAPI.EditControl.return_value.Exists.return_value = False
        self.mock("core.wechat_instance.get_wechat", return_value=self.wx)
        self.mock("core.wechat_instance._get_main", return_value=self.main)
        self.mock("core.wechat_instance._seen_msg_ids", new=OrderedDict())
        self.mock("core.wechat_instance._pre_caught_other_chats", new={})
        self.mock("core.wechat_instance.human_delay")
        self.mock("core.wechat_instance.human_action_delay")
        self.mock("core.wechat_instance.time.sleep")
        self.gui = self.mock("core.wechat_target.win32gui")
        self.gui.GetForegroundWindow.return_value = 10
        self.text = self.mock("core.wechat_target.SetClipboardText")
        self.files = self.mock("core.wechat_target.SetClipboardFiles")

    def tearDown(self):
        self.assertEqual(self.main._sending_count, 0)
        self.wx.SendMsg.assert_not_called()
        self.wx.SendMsgs.assert_not_called()
        self.wx.SendFiles.assert_not_called()
        self.wx.AddListenChat.assert_not_called()
        self.gui.FindWindow.assert_not_called()

    def test_normal_unread_scan_includes_group_and_skips_wrong_main_chat(self):
        self.wx._at_fallback_sessions = set()
        self.wx.GetSessionList.side_effect = [{"group": 1, "other": 1}, {}]
        self.wx.ChatWith.side_effect = lambda name: name
        self.wx.CurrentChat.side_effect = ["previous", "group (25)", "group (25)", "group (25)"]
        self.wx.CheckNewMessage.return_value = False
        arrived = message("new")
        self.wx.GetAllMessage.return_value = [message("old"), arrived]
        self.assertEqual(WeChat.GetAllNewMessage(self.wx), {"group": [arrived]})
        self.wx.GetAllMessage.assert_called_once_with()
        self.assertEqual(self.wx.ChatWith.call_args_list[:2], [call("group"), call("other")])

    def test_at_marker_keeps_real_unread_batch_but_excludes_old_history(self):
        mention, ordinary = message("@MONO 在吗"), message("明天呢")
        self.wx.CheckNewMessage.return_value = False
        self.wx.GetAllMessage.return_value = [mention, ordinary]
        self.wx._filter_at_messages.side_effect = lambda msgs: WeChat._filter_at_messages(self.wx, msgs)
        for count, fallback, expected in [(2, set(), [mention, ordinary]), (5, {"group"}, [mention])]:
            self.wx._at_fallback_sessions = fallback
            self.wx.GetSessionList.side_effect = [{"group": count}, {}]
            self.assertEqual(WeChat.GetAllNewMessage(self.wx), {"group": expected})

    def test_reply_recorded_once_after_last_enter_and_not_on_failure(self):
        sent = Mock()
        self.editor.SendKeys.side_effect = lambda *a, **kw: sent.assert_not_called()
        api.send_messages(["first", "second"], "group", on_sent=sent)
        sent.assert_called_once_with("first\nsecond")
        sent.reset_mock()
        self.editor.SendKeys.side_effect = RuntimeError("焦点丢失")
        with self.assertRaises(RuntimeError):
            api.send_message("failed", "group", on_sent=sent)
        sent.assert_not_called()
        self.main.MOCK_SEND = True
        api.send_message("mock", "group", on_sent=sent)
        sent.assert_not_called()

    def test_other_unread_preserved_before_main_window_switch(self):
        other = message("other")
        self.wx.GetAllNewMessage.return_value = {"other": [other]}
        api.send_messages(["hello"], "group")
        self.assertEqual(api.take_pre_caught_messages(), {"other": [other]})
        self.assertEqual(api.take_pre_caught_messages(), {})

    def test_main_window_batch_mentions_and_file(self):
        choices = self.wx.ChatBox.ListControl.return_value
        similar, exact = Mock(Name="Alice2", IsOffscreen=False), Mock(Name="Alice", IsOffscreen=False)
        choices.Exists.side_effect = [True, False]
        choices.GetChildren.return_value = [similar, exact]
        api.send_messages([{"content": "one", "at": ["Alice"]}, "two"], "group")
        similar.Click.assert_not_called()
        exact.Click.assert_called_once_with(simulateMove=False)
        self.assertEqual(self.text.call_args_list, [call("one"), call("two")])
        self.assertEqual([c.args[0] for c in self.editor.SendKeys.call_args_list],
                         ["{Ctrl}a", "@Alice", "{Ctrl}v", "{Enter}",
                          "{Ctrl}a", "{Ctrl}v", "{Enter}"])
        self.editor.SendKeys.reset_mock()
        api.send_file(__file__, "group")
        self.files.assert_called_once()
        self.assertEqual([c.args[0] for c in self.editor.SendKeys.call_args_list],
                         ["{Ctrl}a", "{Ctrl}v", "{Enter}"])
        self.assertEqual(self.wx.ChatWith.call_args_list, [call("group", notfound="raise")] * 2)

    def test_missing_or_duplicate_exact_member_never_selects_first_result(self):
        choices = self.wx.ChatBox.ListControl.return_value
        choices.Exists.return_value = True
        sent = Mock()
        for names in (["Alice2"], ["Alice", "Alice"]):
            items = [Mock(Name=name, IsOffscreen=False) for name in names]
            choices.GetChildren.return_value = items
            with self.assertRaisesRegex(RuntimeError, "唯一同名"):
                api.send_messages(["one", "two"], "group", at=["Alice"], on_sent=sent)
            for item in items:
                item.Click.assert_not_called()
        self.text.assert_not_called()
        sent.assert_not_called()
        self.assertNotIn("{Enter}", [c.args[0] for c in self.editor.SendKeys.call_args_list])

    def test_unavailable_member_list_uses_plain_text_without_selecting_by_enter(self):
        choices = self.wx.ChatBox.ListControl.return_value
        choices.Exists.return_value = False
        self.wx._lang.return_value = "消息"
        self.editor.GetValuePattern.return_value.Value = "@Alice one"
        api.send_messages(["one", "two"], "group", at=["Alice"])
        compare = self.wx.ChatBox.ListControl.call_args.kwargs["Compare"]
        self.assertFalse(compare(Mock(Name="消息", IsOffscreen=False), 1))
        self.assertTrue(compare(Mock(Name="", IsOffscreen=False), 1))
        self.assertEqual(self.text.call_args_list, [call("@Alice one"), call("two")])
        self.assertEqual([c.args[0] for c in self.editor.SendKeys.call_args_list],
                         ["{Ctrl}a", "@Alice", "{Ctrl}a", "{Ctrl}v", "{Enter}",
                          "{Ctrl}a", "{Ctrl}v", "{Enter}"])

    def test_member_lookup_alone_is_not_a_successful_paste(self):
        self.wx.ChatBox.ListControl.return_value.Exists.return_value = False
        self.editor.GetValuePattern.return_value.Value = "@Alice"
        with self.assertRaisesRegex(RuntimeError, "未接受粘贴"):
            api.send_message("one", "group", at=["Alice"])
        self.assertNotIn("{Enter}", [c.args[0] for c in self.editor.SendKeys.call_args_list])

    def test_member_selection_must_close_before_pasting(self):
        choices = self.wx.ChatBox.ListControl.return_value
        choices.Exists.return_value = True
        choices.GetChildren.return_value = [Mock(Name="Alice", IsOffscreen=False)]
        with self.assertRaisesRegex(RuntimeError, "未确认成员选择"):
            api.send_message("one", "group", at=["Alice"])
        self.text.assert_not_called()
        self.assertNotIn("{Enter}", [c.args[0] for c in self.editor.SendKeys.call_args_list])

    def test_main_window_checks_exact_target_and_collects_arrivals(self):
        before, during = message("before"), message("during")
        self.wx.GetAllNewMessage.return_value = {"group": [before]}
        self.wx.GetAllMessage.side_effect = [[before], [before, during, message("sent", "Self")]]
        self.assertEqual(api.send_message("hi", "group", at_all=True), [before, during])
        self.editor.SendKeys.assert_any_call("@所有人", waitTime=0.1)
        self.wx.ChatWith.assert_called_once_with("group", notfound="raise")
        self.wx.ChatBox.EditControl.assert_called_once_with(Name="group")
        self.editor.SendKeys.assert_called_with("{Enter}", waitTime=0.1)

    def test_rebuilt_chatbox_only_retries_in_main_window_by_name(self):
        missing = Mock()
        missing.Exists.return_value = False
        self.wx.ChatBox.EditControl.return_value = missing
        self.wx.UiaAPI.EditControl.return_value = self.editor
        api.send_messages(["ok"], "group")
        self.wx.UiaAPI.EditControl.assert_called_once_with(Name="group")
        self.editor.SendKeys.assert_called_with("{Enter}", waitTime=0.1)

    def test_missing_editor_never_submits_or_uses_another_window(self):
        self.editor.Exists.return_value = False
        submit = Mock()
        with self.assertRaisesRegex(RuntimeError, "主窗口未找到目标输入框"):
            api.send_message("private", "group", before_submit=submit)
        submit.assert_not_called()
        self.text.assert_not_called()
        self.editor.SendKeys.assert_not_called()

    def test_failed_paste_or_persistence_never_presses_enter(self):
        submit = Mock(side_effect=OSError("disk"))
        self.editor.GetValuePattern.return_value.Value = ""
        with self.assertRaises(RuntimeError):
            api.send_message("private", "group", before_submit=submit)
        submit.assert_not_called()
        self.editor.GetValuePattern.return_value.Value = "private"
        with self.assertRaises(OSError):
            api.send_message("private", "group", before_submit=submit)
        self.assertNotIn("{Enter}", [c.args[0] for c in self.editor.SendKeys.call_args_list])

    def test_notice_retries_missing_editor_and_survives_restart_after_enter(self):
        with TemporaryDirectory() as directory:
            state = Path(directory) / "steam_data.json"
            options = dict(data_path=str(state), wechat_groups=["group"], code_update_lines=["hello"])
            self.editor.Exists.return_value = False
            SteamAuto(**options)._queue_startup_notice()
            self.assertFalse(state.exists())
            self.editor.Exists.return_value = True
            submissions = []

            def check_state(keys, **kwargs):
                if keys == "{Enter}":
                    submissions.append(json.loads(state.read_bytes())["startup_notice_dates"]["group"])

            self.editor.SendKeys.side_effect = check_state
            SteamAuto(**options)._queue_startup_notice()
            SteamAuto(**options)._queue_startup_notice()
            self.assertEqual(len(submissions), 1)
            self.text.assert_called_once_with("hello")

    def test_wrong_main_title_or_editor_aborts_and_keeps_unread(self):
        before = message("before")
        self.wx.GetAllNewMessage.return_value = {"group": [before]}
        self.wx.CurrentChat.return_value = "group two"
        with self.assertRaises(RuntimeError):
            api.send_message("private", "group")
        self.assertEqual(api.take_pre_caught_messages(), {"group": [before]})
        self.wx.CurrentChat.return_value = "group"
        self.editor.Name = "other"
        with self.assertRaises(api.FileSendError):
            api.send_file(__file__, "group")
        self.files.assert_not_called()
        self.text.assert_not_called()

    def test_wrong_editor_owner_blocks_send(self):
        self.editor.GetTopLevelControl.return_value = Mock(NativeWindowHandle=20)
        with self.assertRaisesRegex(RuntimeError, "输入框不属于目标窗口"):
            api.send_messages(["private"], "group")
        self.editor.SendKeys.assert_not_called()
        self.text.assert_not_called()

    def test_wrong_session_or_unnamed_editor_blocks_send(self):
        self.wx.ChatWith.return_value = "group two"
        with self.assertRaisesRegex(RuntimeError, "未打开指定会话"):
            api.send_message("private", "group")
        self.wx.ChatWith.return_value = "group"
        self.editor.Name = ""
        with self.assertRaisesRegex(RuntimeError, "会话输入框不匹配"):
            api.send_message("private", "group")
        self.text.assert_not_called()
        self.editor.SendKeys.assert_not_called()

    def test_window_replaced_after_paste_blocks_enter(self):
        def replace(keys, **kwargs):
            if keys == "{Ctrl}v":
                self.wx.UiaAPI.NativeWindowHandle = 20

        self.editor.SendKeys.side_effect = replace
        with self.assertRaisesRegex(RuntimeError, "主窗口已更换"):
            api.send_messages(["one"], "group")
        self.assertNotIn("{Enter}", [c.args[0] for c in self.editor.SendKeys.call_args_list])

    def test_focus_lost_after_paste_blocks_enter_and_rest_of_batch(self):
        def change_focus(keys, **kwargs):
            if keys == "{Ctrl}v":
                self.gui.GetForegroundWindow.return_value = 20

        self.editor.SendKeys.side_effect = change_focus
        with self.assertRaises(RuntimeError):
            api.send_messages(["one", "two"], "group")
        self.text.assert_called_once_with("one")
        self.assertEqual([c.args[0] for c in self.editor.SendKeys.call_args_list],
                         ["{Ctrl}a", "{Ctrl}v"])

    def test_file_losing_input_focus_after_paste_reports_failure(self):
        def lose_focus(keys, **kwargs):
            if keys == "{Ctrl}v":
                self.editor.HasKeyboardFocus = False

        self.editor.SendKeys.side_effect = lose_focus
        with self.assertRaises(api.FileSendError):
            api.send_file(__file__, "group")
        self.assertEqual([c.args[0] for c in self.editor.SendKeys.call_args_list],
                         ["{Ctrl}a", "{Ctrl}v"])
