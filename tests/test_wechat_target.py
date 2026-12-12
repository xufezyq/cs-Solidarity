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
        self.wx = Mock(group_readers={}, listen={}, group_inbox=None)
        self.wx.GetAllNewMessage.return_value = {}
        self.wx.ChatWith.return_value = "group"
        self.wx.CurrentChat.return_value = "group (25)"
        self.wx.GetAllMessage.return_value = []
        self.wx.UiaAPI.NativeWindowHandle = 10
        self.wx.UiaAPI.ProcessId = 1
        self.child = Mock(Name="group", ClassName="ChatWnd", NativeWindowHandle=20, ProcessId=1)
        self.child.Exists.return_value = True
        self.editor = self.child.EditControl.return_value
        self.main_editor = self.wx.ChatBox.EditControl.return_value
        for editor, owner in [(self.editor, self.child), (self.main_editor, self.wx.UiaAPI)]:
            editor.Name = "group"
            editor.HasKeyboardFocus = True
            editor.GetTopLevelControl.return_value = owner
            editor.GetValuePattern.return_value.Value = "content"
        self.mock("core.wechat_instance.get_wechat", return_value=self.wx)
        self.mock("core.wechat_instance._get_main", return_value=self.main)
        self.mock("core.wechat_instance._seen_msg_ids", new=OrderedDict())
        self.mock("core.wechat_instance._pre_caught_other_chats", new={})
        self.mock("core.wechat_instance.human_delay")
        self.mock("core.wechat_instance.human_action_delay")
        self.mock("core.wechat_instance.time.sleep")
        self.mock("core.wechat_target.uia.WindowControl", return_value=self.child)
        self.gui = self.mock("core.wechat_target.win32gui")
        self.gui.FindWindow.return_value = 0
        self.from_handle = self.mock("core.wechat_target.uia.ControlFromHandle")
        self.gui.GetForegroundWindow.return_value = 20
        self.gui.IsIconic.return_value = False
        self.text = self.mock("core.wechat_target.SetClipboardText")
        self.files = self.mock("core.wechat_target.SetClipboardFiles")

    def tearDown(self):
        self.assertEqual(self.main._sending_count, 0)
        self.wx.SendMsg.assert_not_called()
        self.wx.SendMsgs.assert_not_called()
        self.wx.SendFiles.assert_not_called()

    def test_bound_window_keeps_pre_and_post_messages(self):
        reader = Mock(UiaAPI=self.child)
        self.wx.group_readers["group"] = reader
        old, new = message("before"), message("during")
        reader.ReadGroupUpdates.side_effect = [[old], [old, message("sent", "Self"), new]]
        self.assertEqual(api.send_message("hi", "group"), [old, new])
        self.text.assert_called_once_with("hi")
        self.assertEqual([c.args[0] for c in self.editor.SendKeys.call_args_list],
                         ["{Ctrl}a", "{Ctrl}v", "{Enter}"])
        self.wx.ChatWith.assert_not_called()
        self.wx.GetAllMessage.assert_not_called()
        self.wx.ChatBox.EditControl.assert_not_called()

    def test_manual_window_batch_mentions_and_file(self):
        self.wx._getmsgs.return_value = []
        api.send_messages([{"content": "one", "at": ["Alice"]}, "two"], "group")
        self.assertEqual(self.text.call_args_list, [call("one"), call("two")])
        self.assertEqual([c.args[0] for c in self.editor.SendKeys.call_args_list],
                         ["{Ctrl}a", "@Alice", "{Enter}", "{Ctrl}v", "{Enter}",
                          "{Ctrl}a", "{Ctrl}v", "{Enter}"])
        self.editor.SendKeys.reset_mock()
        api.send_file(__file__, "group")
        self.files.assert_called_once()
        self.assertEqual([c.args[0] for c in self.editor.SendKeys.call_args_list],
                         ["{Ctrl}a", "{Ctrl}v", "{Enter}"])
        self.wx.ChatWith.assert_not_called()
        self.wx.ChatBox.EditControl.assert_not_called()

    def test_window_during_quiet_hours_sends_without_reading_history(self):
        self.wx.group_readers["group"] = None
        self.wx.group_inbox = Mock(active_dates={"group": None})
        api.send_message("hi", "group", at_all=True)
        self.editor.SendKeys.assert_any_call("@所有人", waitTime=0.1)
        self.child.ListControl.assert_not_called()
        self.wx.ChatWith.assert_not_called()
        self.wx.OpenGroupReader.assert_not_called()

    def test_first_send_binds_detached_window_woken_by_single_click(self):
        self.wx.group_readers["group"] = None
        self.wx.group_inbox = Mock(active_dates={"group": True})
        self.wx.CurrentChat.return_value = "unrelated"
        self.wx.OpenGroupReader.side_effect = lambda group: WeChat.OpenGroupReader(self.wx, group)
        self.mock("wxauto.wxauto.win32gui.IsIconic", return_value=False)
        self.child.Exists.side_effect = [False, False, True]
        item = Mock()
        item.GetRuntimeId.return_value = [42]
        messages = self.child.ListControl.return_value
        messages.GetLastChildControl.return_value = item
        messages.GetChildren.return_value = [item]
        api.send_message("hello", "group")
        self.assertIs(self.wx.group_readers["group"].UiaAPI, self.child)
        self.wx._find_session_item.assert_not_called()
        self.wx.ChatBox.EditControl.assert_not_called()
        self.wx.UiaAPI.EditControl.assert_not_called()
        self.editor.SendKeys.assert_called_with("{Enter}", waitTime=0.1)

    def test_lost_reader_does_not_send_through_main_when_reopen_fails(self):
        self.wx.group_inbox = Mock(active_dates={"group": True})
        self.child.Exists.return_value = False
        self.wx.OpenGroupReader.side_effect = RuntimeError("独立群窗口未打开")
        self.gui.GetForegroundWindow.return_value = 10
        with self.assertRaisesRegex(RuntimeError, "发送前无法恢复独立群窗口"):
            api.send_message("private", "group")
        self.wx.OpenGroupReader.assert_called_once_with("group")
        self.wx.ChatWith.assert_not_called()
        self.wx.ChatBox.EditControl.assert_not_called()
        self.wx.UiaAPI.EditControl.assert_not_called()
        self.text.assert_not_called()

    def test_main_window_checks_exact_target_and_collects_arrivals(self):
        self.child.Exists.return_value = False
        self.gui.GetForegroundWindow.return_value = 10
        before, during = message("before"), message("during")
        self.wx.GetAllNewMessage.return_value = {"group": [before]}
        self.wx.GetAllMessage.side_effect = [[before], [before, during, message("sent", "Self")]]
        self.assertEqual(api.send_message("hi", "group"), [before, during])
        self.wx.ChatWith.assert_called_once_with("group", notfound="raise")
        self.wx.ChatBox.EditControl.assert_called_once_with(Name="group")
        self.main_editor.SendKeys.assert_called_with("{Enter}", waitTime=0.1)

    def test_click_activates_detached_window_instead_of_main(self):
        self.child.Exists.side_effect = [False, True]
        self.wx.CurrentChat.return_value = "unrelated"
        self.wx._getmsgs.return_value = []
        api.send_messages(["hi"], "group")
        self.editor.SendKeys.assert_called_with("{Enter}", waitTime=0.1)
        self.main_editor.SendKeys.assert_not_called()

    def test_deep_unnamed_reader_editor_is_reused(self):
        reader = Mock(UiaAPI=self.child, editbox=self.editor)
        reader.ReadGroupUpdates.return_value = []
        self.wx.group_readers["group"] = reader
        self.editor.Name = ""
        missing = Mock()
        missing.Exists.return_value = False
        self.child.EditControl.side_effect = [missing, missing]
        api.send_message("hello", "group")
        self.editor.Exists.assert_called_once_with(maxSearchSeconds=1.5)
        self.assertEqual(self.child.EditControl.call_args_list, [call(Name="group"), call(foundIndex=2)])
        self.editor.SendKeys.assert_called_with("{Enter}", waitTime=0.1)
        self.main_editor.SendKeys.assert_not_called()

    def test_refresh_original_handle_after_delayed_editor(self):
        self.wx._getmsgs.return_value = []
        missing = Mock()
        missing.Exists.return_value = False
        self.child.EditControl.side_effect = [missing, missing]
        fresh = Mock(Name="group", ClassName="ChatWnd", NativeWindowHandle=20, ProcessId=1)
        fresh.EditControl.return_value = self.editor
        self.from_handle.return_value = fresh
        submit = Mock()
        api.send_message("hello", "group", before_submit=submit)
        self.from_handle.assert_called_once_with(20)
        fresh.EditControl.assert_called_once_with(Name="group")
        self.editor.SendKeys.assert_called_with("{Enter}", waitTime=0.1)
        submit.assert_called_once_with()

    def test_hidden_child_is_resolved_by_native_handle(self):
        self.child.Exists.return_value = False
        self.gui.FindWindow.return_value = 20
        self.from_handle.return_value = self.child
        self.gui.IsIconic.return_value = True
        self.wx._getmsgs.return_value = []
        api.send_messages(["hello"], "group")
        self.gui.FindWindow.assert_called_once_with("ChatWnd", "group")
        self.wx.ChatWith.assert_not_called()
        self.editor.SendKeys.assert_called_with("{Enter}", waitTime=0.1)

    def test_late_detached_window_wins_after_main_editor_timeout(self):
        self.child.Exists.side_effect = [False, False, True]
        self.main_editor.Exists.return_value = False
        self.wx._getmsgs.return_value = []
        api.send_messages(["hello"], "group")
        self.editor.SendKeys.assert_called_with("{Enter}", waitTime=0.1)
        self.main_editor.SendKeys.assert_not_called()

    def test_missing_editor_and_changed_handle_never_submit_or_switch_to_main(self):
        self.editor.Exists.return_value = False
        self.from_handle.return_value = self.child
        submit = Mock()
        with self.assertRaisesRegex(RuntimeError, "独立窗口未找到输入框"):
            api.send_message("private", "group", before_submit=submit)
        self.from_handle.return_value = Mock(NativeWindowHandle=40, ProcessId=1)
        with self.assertRaisesRegex(RuntimeError, "已更换"):
            api.send_message("private", "group", before_submit=submit)
        submit.assert_not_called()
        self.text.assert_not_called()
        self.wx.ChatWith.assert_not_called()
        self.main_editor.SendKeys.assert_not_called()

    def test_failed_paste_or_persistence_never_presses_enter(self):
        self.wx._getmsgs.return_value = []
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
            self.wx.group_readers["group"] = None
            self.wx.group_inbox = Mock(active_dates={"group": None})
            self.from_handle.return_value = self.child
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
            self.main_editor.SendKeys.assert_not_called()

    def test_wrong_main_title_or_editor_aborts_and_keeps_unread(self):
        self.child.Exists.return_value = False
        self.gui.GetForegroundWindow.return_value = 10
        before = message("before")
        self.wx.GetAllNewMessage.return_value = {"group": [before]}
        self.wx.CurrentChat.return_value = "group two"
        with self.assertRaises(RuntimeError):
            api.send_message("private", "group")
        self.assertEqual(api.take_pre_caught_messages(), {"group": [before]})
        self.wx.CurrentChat.return_value = "group"
        self.main_editor.Name = "other"
        with self.assertRaises(api.FileSendError):
            api.send_file(__file__, "group")
        self.main_editor.SendKeys.assert_not_called()
        self.files.assert_not_called()
        self.text.assert_not_called()

    def test_stale_reader_or_wrong_editor_owner_never_falls_back(self):
        self.wx.group_readers["group"] = Mock(UiaAPI=self.child)
        self.wx.group_readers["group"].ReadGroupUpdates.return_value = []
        self.child.Exists.return_value = False
        with self.assertRaises(RuntimeError):
            api.send_message("private", "group")
        self.child.Exists.return_value = True
        self.editor.GetTopLevelControl.return_value = self.wx.UiaAPI
        with self.assertRaises(RuntimeError):
            api.send_messages(["private"], "group")
        self.wx.ChatWith.assert_not_called()
        self.editor.SendKeys.assert_not_called()
        self.main_editor.SendKeys.assert_not_called()

    def test_focus_lost_after_paste_blocks_enter_and_rest_of_batch(self):
        self.wx._getmsgs.return_value = []

        def change_focus(keys, **kwargs):
            if keys == "{Ctrl}v":
                self.gui.GetForegroundWindow.return_value = 10

        self.editor.SendKeys.side_effect = change_focus
        with self.assertRaises(RuntimeError):
            api.send_messages(["one", "two"], "group")
        self.text.assert_called_once_with("one")
        self.assertEqual([c.args[0] for c in self.editor.SendKeys.call_args_list],
                         ["{Ctrl}a", "{Ctrl}v"])
        self.main_editor.SendKeys.assert_not_called()

    def test_file_losing_input_focus_after_paste_reports_failure(self):
        self.wx._getmsgs.return_value = []

        def lose_focus(keys, **kwargs):
            if keys == "{Ctrl}v":
                self.editor.HasKeyboardFocus = False

        self.editor.SendKeys.side_effect = lose_focus
        with self.assertRaises(api.FileSendError):
            api.send_file(__file__, "group")
        self.assertEqual([c.args[0] for c in self.editor.SendKeys.call_args_list],
                         ["{Ctrl}a", "{Ctrl}v"])
        self.main_editor.SendKeys.assert_not_called()

    def test_unnamed_editor_must_be_unique_in_detached_window(self):
        self.wx._getmsgs.return_value = []
        named, second = Mock(), Mock()
        named.Exists.return_value = False
        self.editor.Name = ""
        self.child.EditControl.side_effect = [named, self.editor, second] * 2
        second.Exists.return_value = True
        with self.assertRaises(RuntimeError):
            api.send_messages(["private"], "group")
        self.editor.SendKeys.assert_not_called()
        second.Exists.return_value = False
        api.send_messages(["ok"], "group")
        self.text.assert_called_once_with("ok")

    def test_other_process_and_similar_title_refused(self):
        self.child.ProcessId = 2
        with self.assertRaises(RuntimeError):
            api.send_message("private", "group")
        self.child.ProcessId = 1
        self.child.Name = "group two"
        with self.assertRaises(RuntimeError):
            api.send_message("private", "group")
        self.child.Exists.return_value = False
        self.wx.ChatWith.return_value = "group two"
        with self.assertRaises(RuntimeError):
            api.send_message("private", "group")
        self.text.assert_not_called()
        self.editor.SendKeys.assert_not_called()
        self.main_editor.SendKeys.assert_not_called()
