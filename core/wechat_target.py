"""只通过微信主窗口发送，切换会话或失去焦点时停止输入。"""
import os
import time

import win32gui

from wxauto.utils import SetClipboardFiles, SetClipboardText, chat_title_matches


class SendTarget:
    def __init__(self, wx, group):
        if not isinstance(group, str) or not group.strip():
            raise ValueError("微信发送目标不能为空")
        self.wx = wx
        self.group = group
        self.hwnd = wx.UiaAPI.NativeWindowHandle
        if not self.hwnd or wx.ChatWith(group, notfound='raise') != group:
            raise RuntimeError("微信未打开指定会话")
        self.edit = wx.ChatBox.EditControl(Name=group)
        if not self.edit.Exists(maxSearchSeconds=2):
            # 微信切换会话时可能重建 ChatBox，只在同一个主窗口按完整群名重查。
            self.edit = wx.UiaAPI.EditControl(Name=group)
            if not self.edit.Exists(maxSearchSeconds=0.5):
                raise RuntimeError("主窗口未找到目标输入框，请确认该群已在主窗口打开")
        self._check_editor()

    def _check_window(self):
        if self.wx.UiaAPI.NativeWindowHandle != self.hwnd:
            raise RuntimeError("发送期间微信主窗口已更换")
        if not chat_title_matches(self.wx.CurrentChat(), self.group):
            raise RuntimeError("主窗口当前会话与发送目标不符")

    def _check_editor(self):
        self._check_window()
        owner = self.edit.GetTopLevelControl()
        if not owner or owner.NativeWindowHandle != self.hwnd:
            raise RuntimeError("输入框不属于目标窗口")
        if self.edit.Name != self.group:
            raise RuntimeError("会话输入框不匹配")
        if win32gui.GetForegroundWindow() != self.hwnd:
            raise RuntimeError("微信目标窗口已失去前台焦点")

    def _check_focus(self):
        self._check_editor()
        if not self.edit.HasKeyboardFocus:
            raise RuntimeError("目标输入框已失去焦点")

    def _keys(self, keys):
        self._check_focus()
        self.edit.SendKeys(keys, waitTime=0.1)

    def _prepare(self):
        self._check_editor()
        if not self.edit.HasKeyboardFocus:
            self.edit.SetFocus()
        if not self.edit.HasKeyboardFocus:
            self._check_editor()
            self.edit.Click(simulateMove=False)
        self._keys('{Ctrl}a')

    def send_text(self, text, at=None, at_all=False, *, before_submit=None):
        if not text:
            return
        self._prepare()
        expected = None
        if isinstance(at, list):
            for name in at:
                if not self._select_member(name):
                    # 微信未暴露候选列表时，重写整段为普通文本，避免回车误选第一项。
                    self._keys('{Ctrl}a')
                    text = ''.join(f'@{member} ' for member in at) + text
                    expected = text
                    break
        if at_all:
            self._keys('@所有人')
            time.sleep(0.5)
            self._keys('{Enter}')
            time.sleep(0.2)
        SetClipboardText(text)
        self._paste(before_submit, expected=expected)

    def _select_member(self, name):
        if not isinstance(name, str) or not name.strip() or name.strip() in ('所有人', 'All'):
            raise ValueError("无效的微信成员名")
        # SendKeys 会将花括号中的文本解释为按键。
        self._keys('@' + name.translate(str.maketrans({'{': '{{}', '}': '{}}'})))
        time.sleep(0.5)
        self._check_focus()
        history_name = self.wx._lang('消息')
        choices = self.wx.ChatBox.ListControl(
            searchDepth=10, Compare=lambda ctrl, depth: ctrl.Name != history_name and not ctrl.IsOffscreen)
        if not choices.Exists(maxSearchSeconds=0.5):
            return False
        matches = [item for item in choices.GetChildren() if item.Name == name]
        if len(matches) != 1 or matches[0].IsOffscreen:
            self._keys('{Esc}')
            self._keys('{Ctrl}a')
            self._keys('{Backspace}')
            raise RuntimeError("微信未找到唯一同名成员，已停止发送")
        self._check_focus()
        matches[0].Click(simulateMove=False)
        time.sleep(0.2)
        if choices.Exists(maxSearchSeconds=0):
            raise RuntimeError("微信未确认成员选择，已停止发送")
        return True

    def send_file(self, filepath):
        files = [filepath] if isinstance(filepath, (str, os.PathLike)) else list(filepath)
        if not files or not all(os.path.isfile(path) for path in files):
            raise FileNotFoundError("发送文件不存在")
        self._prepare()
        SetClipboardFiles([os.path.realpath(path) for path in files])
        self._paste()
        return True

    def _paste(self, before_submit=None, *, expected=None):
        self._keys('{Ctrl}v')
        for _ in range(20):
            value = self.edit.GetValuePattern().Value
            # 输入框可能还留着查找成员的 @昵称，确认普通文本确实替换了它。
            if value and (not expected or '\n'.join(value.splitlines()).endswith('\n'.join(expected.splitlines()))):
                if before_submit is not None:
                    self._check_focus()
                    before_submit()
                self._keys('{Enter}')
                return
            time.sleep(0.1)
        raise RuntimeError("微信输入框未接受粘贴内容")

    def messages(self):
        self._check_window()
        return self.wx.GetAllMessage()
