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
            # 最小化或 UIA 缓存失效时，顶层遍历可能漏掉已存在的独立窗口。
            hwnd = win32gui.FindWindow('ChatWnd', group)
            if hwnd:
                window = uia.ControlFromHandle(hwnd)
                if not window or window.NativeWindowHandle != hwnd:
                    raise RuntimeError("独立窗口存在，但无法绑定到对应的控件树")
                self.detached = True
                reader = None
        # 发送队列先于首次轮询执行。即使读取失败清掉了 reader，监听时段仍只向独立窗口发送。
        inbox = getattr(wx, 'group_inbox', None)
        if not self.detached and inbox and inbox.active_dates.get(group):
            try:
                wx.OpenGroupReader(group)
            except Exception as exc:
                raise RuntimeError(f"发送前无法恢复独立群窗口：{exc}") from exc
            reader = wx.group_readers.get(group)
            if reader is None:
                raise RuntimeError("独立群窗口未绑定")
            window = reader.UiaAPI
            self.detached = True
        if not self.detached:
            if reader is not None:
                raise RuntimeError("独立群窗口已关闭，等待监听重新绑定")
            if wx.ChatWith(group, notfound='raise') != group:
                raise RuntimeError("微信未打开指定会话")
            # 点击会话也可能唤起独立窗口，不能将 ChatWith 的返回值视为切换成功。
            self.detached = window.Exists(maxSearchSeconds=0.3)

        if not self.detached:
            # ChatWith 返回时，微信可能还没完成主窗口切换或唤起独立窗口。
            edit = wx.ChatBox.EditControl(Name=group)
            ready = edit.Exists(maxSearchSeconds=2)
            self.detached = window.Exists(maxSearchSeconds=0.1)
            if not self.detached and not ready:
                # 主窗口的 ChatBox 也可能已被微信重建，只允许按完整名称在同一主窗口内查找。
                edit = wx.UiaAPI.EditControl(Name=group)
                if not edit.Exists(maxSearchSeconds=0.5):
                    raise RuntimeError("主窗口未找到与群名匹配的输入框，未检测到独立窗口")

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
            self.edit = self._find_detached_editor(reader)
        else:
            self.edit = edit
        self._check_editor()

    def _find_detached_editor(self, reader):
        # ChatWnd 的消息编辑器可能嵌套在十层以上，和 wxauto 的监听器一样不限制深度。
        for attempt in range(2):
            if attempt:
                # 恢复窗口后 UIA 可能重建控件树。只从已校验的原句柄重新取根节点。
                root = uia.ControlFromHandle(self.hwnd)
                if not root or root.ProcessId != self.wx.UiaAPI.ProcessId:
                    raise RuntimeError("独立窗口已失效或所属进程已变化")
                self.window = root
            self._check_window()
            named = self.window.EditControl(Name=self.group)
            if named.Exists(maxSearchSeconds=0.3):
                return named
            edit = reader.editbox if reader is not None and not attempt else self.window.EditControl()
            if not edit.Exists(maxSearchSeconds=1.5):
                continue
            if edit.Name != self.group and self.window.EditControl(foundIndex=2).Exists(maxSearchSeconds=0.1):
                raise RuntimeError("无法唯一确定独立窗口输入框")
            return edit
        raise RuntimeError(
            f"独立窗口未找到输入框（已刷新控件树，前台={win32gui.GetForegroundWindow() == self.hwnd}，"
            f"最小化={bool(win32gui.IsIconic(self.hwnd))}）"
        )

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
