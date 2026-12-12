import threading
import unittest
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from core import wechat_instance as api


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

    def test_main_window_checks_exact_target_and_collects_arrivals(self):
        self.child.Exists.return_value = False
        self.gui.GetForegroundWindow.return_value = 10
        before, during = message("before"), message("during")
        self.wx.GetAllNewMessage.return_value = {"group": [before]}
        self.wx.GetAllMessage.side_effect = [[before], [before, during, message("sent", "Self")]]
        self.assertEqual(api.send_message("hi", "group"), [before, during])
        self.wx.ChatWith.assert_called_once_with("group", notfound="raise")
        self.wx.ChatBox.EditControl.assert_called_once_with(Name="group", searchDepth=10)
        self.main_editor.SendKeys.assert_called_with("{Enter}", waitTime=0.1)

    def test_click_activates_detached_window_instead_of_main(self):
        self.child.Exists.side_effect = [False, True]
        self.wx.CurrentChat.return_value = "unrelated"
        self.wx._getmsgs.return_value = []
        api.send_messages(["hi"], "group")
        self.editor.SendKeys.assert_called_with("{Enter}", waitTime=0.1)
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
