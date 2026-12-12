"""一次微信发送只绑定一个窗口。目标失效时禁止向其他窗口重试输入。"""
import os
import re
import time

import uiautomation as uia
import win32con
import win32gui

from wxauto.utils import SetClipboardFiles, SetClipboardText


class SendTarget:
    def __init__(self, wx, group):
        if not isinstance(group, str) or not group.strip():
            raise ValueError("微信发送目标不能为空")
        self.wx = wx
        self.group = group
        reader = wx.group_readers.get(group) or wx.listen.get(group)
        # 夜间停读、首次轮询前和手动双击打开的会话，也可能有独立窗口。
        window = reader.UiaAPI if reader is not None else uia.WindowControl(
            searchDepth=1, ClassName='ChatWnd', Name=group)
        self.detached = window.Exists(maxSearchSeconds=0.1)
        if not self.detached:
            if reader is not None:
                raise RuntimeError("独立群窗口已关闭，等待监听重新绑定")
            if wx.ChatWith(group, notfound='raise') != group:
                raise RuntimeError("微信未打开指定会话")
            # 点击会话也可能唤起独立窗口，不能将 ChatWith 的返回值视为切换成功。
            self.detached = window.Exists(maxSearchSeconds=0.1)

        self.window = window if self.detached else wx.UiaAPI
        self.hwnd = self.window.NativeWindowHandle
        if not self.hwnd or self.window.ProcessId != wx.UiaAPI.ProcessId:
            raise RuntimeError("微信窗口与当前实例不匹配")
        if self.detached:
            self._check_window()
            if win32gui.IsIconic(self.hwnd):
                win32gui.ShowWindow(self.hwnd, win32con.SW_RESTORE)
            if win32gui.GetForegroundWindow() != self.hwnd:
                win32gui.SetForegroundWindow(self.hwnd)
            self.edit = window.EditControl(Name=group, searchDepth=10)
            if not self.edit.Exists(maxSearchSeconds=0.2):
                # 部分版本独立窗口的编辑框没有名称，只允许唯一的消息输入框。
                self.edit = window.EditControl(searchDepth=10)
                if window.EditControl(searchDepth=10, foundIndex=2).Exists(maxSearchSeconds=0.1):
                    raise RuntimeError("无法唯一确定独立窗口输入框")
        else:
            self.edit = wx.ChatBox.EditControl(Name=group, searchDepth=10)
        if not self.edit.Exists(maxSearchSeconds=1):
            raise RuntimeError("未找到目标会话输入框")
        self._check_editor()

    def _check_window(self):
        if self.window.NativeWindowHandle != self.hwnd:
            raise RuntimeError("发送期间微信窗口已更换")
        if self.detached:
            if self.window.ClassName != 'ChatWnd' or self.window.Name != self.group:
                raise RuntimeError("独立窗口群名不匹配")
        else:
            title = self.wx.CurrentChat() or ''
            if title != self.group and not re.fullmatch(re.escape(self.group) + r'\s*\(\d+\)', title):
                raise RuntimeError("主窗口当前会话与发送目标不符")

    def _check_editor(self):
        self._check_window()
        owner = self.edit.GetTopLevelControl()
        if not owner or owner.NativeWindowHandle != self.hwnd:
            raise RuntimeError("输入框不属于目标窗口")
        if self.edit.Name != self.group and not (self.detached and self.edit.Name in ('', '输入', '输入框')):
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

    def send_text(self, text, at=None, at_all=False):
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
        self._paste()

    def send_file(self, filepath):
        files = [filepath] if isinstance(filepath, (str, os.PathLike)) else list(filepath)
        if not files or not all(os.path.isfile(path) for path in files):
            raise FileNotFoundError("发送文件不存在")
        self._prepare()
        SetClipboardFiles([os.path.realpath(path) for path in files])
        self._paste()
        return True

    def _paste(self):
        self._keys('{Ctrl}v')
        for _ in range(20):
            if self.edit.GetValuePattern().Value:
                self._keys('{Enter}')
                return
            time.sleep(0.1)
        raise RuntimeError("微信输入框未接受粘贴内容")

    def messages(self):
        """只读取本次发送所在会话，不推进独立窗口监听器的游标。"""
        self._check_window()
        if self.group in self.wx.group_readers:
            # 监听中的独立窗口由 _read_send_updates 增量捕获，停读期间不读历史。
            inbox = getattr(self.wx, 'group_inbox', None)
            if self.wx.group_readers[self.group] is not None or not (
                    inbox and inbox.active_dates.get(self.group)):
                return None
        if self.detached:
            return self.wx._getmsgs(self.window.ListControl().GetChildren())
        return self.wx.GetAllMessage()
