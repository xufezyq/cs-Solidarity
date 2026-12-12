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

    def _keys(self, keys):
        self._check_editor()
        if not self.edit.HasKeyboardFocus:
            raise RuntimeError("目标输入框已失去焦点")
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
        members = ['所有人'] if at_all else []
        if isinstance(at, list):
            members.extend(at)
        for name in members:
            self._keys(f'@{name}')
            time.sleep(0.5)
            self._keys('{Enter}')
            time.sleep(0.2)
        SetClipboardText(text)
        self._paste(before_submit)

    def send_file(self, filepath):
        files = [filepath] if isinstance(filepath, (str, os.PathLike)) else list(filepath)
        if not files or not all(os.path.isfile(path) for path in files):
            raise FileNotFoundError("发送文件不存在")
        self._prepare()
        SetClipboardFiles([os.path.realpath(path) for path in files])
        self._paste()
        return True

    def _paste(self, before_submit=None):
        self._keys('{Ctrl}v')
        for _ in range(20):
            if self.edit.GetValuePattern().Value:
                if before_submit is not None:
                    self._check_editor()
                    if not self.edit.HasKeyboardFocus:
                        raise RuntimeError("目标输入框已失去焦点")
                    before_submit()
                self._keys('{Enter}')
                return
            time.sleep(0.1)
        raise RuntimeError("微信输入框未接受粘贴内容")

    def messages(self):
        self._check_window()
        return self.wx.GetAllMessage()
