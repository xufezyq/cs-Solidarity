"""
全局 WeChat 实例管理
"""
import logging
import threading
import random
import time
from dataclasses import dataclass, field
from datetime import datetime
import win32api
from collections import OrderedDict
from wxauto import WeChat
from .wechat_target import SendTarget
from utils.human_sim import human_delay, human_action_delay

# 隐藏 uiautomation 和 pywinauto 的 DEBUG 日志，避免输出大量 Release 信息
logging.getLogger('uiautomation').setLevel(logging.WARNING)
logging.getLogger('pywinauto').setLevel(logging.WARNING)

log = logging.getLogger(__name__)

_wx = None  # 全局WeChat单例对象，所有模块都可以导入使用
_wx_lock = threading.Lock()  # 防止多线程同时初始化
_send_op_lock = threading.Lock()  # 防止多个线程同时执行 ChatWith+SendMsg（KoriChat Timer 与主线程冲突）
_seen_msg_lock = threading.Lock()
_seen_msg_ids = OrderedDict()
_pre_caught_other_chats = {}
_MAX_SEEN_MSG_IDS = 5000
_IGNORED_MSG_TYPES = {'self', 'time', 'sys', 'recall'}
_IGNORED_SENDERS = {'Self', 'Time', 'SYS', 'Recall'}


def _is_cs2_recording() -> bool:
    """CS2 录制是否进行中。延迟导入避免循环依赖。

    bot.api_server 导入轻量，但 main.py 既导入 bot.api_server 又导入
    core.wechat_instance，延迟导入可彻底切断任何潜在循环；走 sys.modules
    缓存开销 <1μs。
    """
    try:
        from bot.api_server import cs2_recording
        return cs2_recording.is_set()
    except Exception:
        return False


def _msg_attr(msg, attr, fallback_index=None, default=None):
    if hasattr(msg, attr):
        return getattr(msg, attr)
    if fallback_index is not None and isinstance(msg, (list, tuple)) and len(msg) > fallback_index:
        return msg[fallback_index]
    return default


def _msg_identity(chat_name, msg):
    msg_id = _msg_attr(msg, 'id', 2)
    if msg_id:
        return chat_name, str(msg_id)

    sender = _msg_attr(msg, 'sender', 0, '')
    content = _msg_attr(msg, 'content', 1, str(msg))
    msg_type = _msg_attr(msg, 'type', default=type(msg).__name__)
    if not content:
        return None
    return chat_name, 'fallback', str(msg_type), str(sender), str(content)


def _is_user_message(msg):
    msg_type = str(_msg_attr(msg, 'type', default='')).lower()
    sender = _msg_attr(msg, 'sender', 0, '')
    if msg_type in _IGNORED_MSG_TYPES:
        return False
    if sender in _IGNORED_SENDERS:
        return False
    return True


def _filter_unseen_messages(chat_name, msgs, source='receive'):
    """Filter non-user and already dispatched messages.

    wxauto may repeatedly expose the same muted group chat as "new",
    especially for @ markers without a numeric unread count. Keep an
    application-level high-water mark so downstream instances see each
    message once.
    """
    if not msgs:
        return []

    filtered = []
    skipped_meta = 0
    skipped_seen = 0

    with _seen_msg_lock:
        for msg in msgs:
            if not _is_user_message(msg):
                skipped_meta += 1
                continue

            key = _msg_identity(chat_name, msg)
            if key and key in _seen_msg_ids:
                skipped_seen += 1
                continue

            if key:
                _seen_msg_ids[key] = time.time()
                while len(_seen_msg_ids) > _MAX_SEEN_MSG_IDS:
                    _seen_msg_ids.popitem(last=False)
            filtered.append(msg)

    if skipped_meta or skipped_seen:
        log.debug(
            "[msg-dedup] %s/%s: kept=%d, skipped_meta=%d, skipped_seen=%d",
            source, chat_name, len(filtered), skipped_meta, skipped_seen
        )
    return filtered


def _filter_new_message_map(newmessages, source='receive'):
    if not newmessages:
        return {}
    filtered = {}
    for chat_name, msgs in newmessages.items():
        kept = _filter_unseen_messages(chat_name, msgs, source=source)
        if kept:
            filtered[chat_name] = kept
    return filtered


def _scan_unread(wx):
    inbox = getattr(wx, 'group_inbox', None)
    if inbox:
        inbox.sync_schedule()
    return wx.GetAllNewMessage()


def _capture_before_send(wx, group):
    """调用方持有发送锁。保留全局扫描顺手读到的其他会话消息。"""
    try:
        unread = _scan_unread(wx) or {}
    except Exception as exc:
        log.debug(f"预捕获失败（非致命）: {exc}")
        unread = {}
    if getattr(_get_main(), 'ENABLE_RECEIVE', False):
        for chat, messages in unread.items():
            if chat != group and messages:
                _pre_caught_other_chats.setdefault(chat, []).extend(messages)
    return _read_send_updates(wx, group, unread.get(group, []))


def _read_send_updates(wx, group, fallback):
    # 两个窗口会给同一条消息分配不同的 UIA ID。监听正常时统一使用独立窗口的游标。
    inbox = getattr(wx, 'group_inbox', None)
    if inbox:
        inbox.sync_schedule()
    readers = getattr(wx, 'group_readers', None)
    if isinstance(readers, dict) and group in readers:
        if readers[group] is None:
            # 白天首次绑定前可能恰好有发送任务，保留主窗口在发送期间捕获的消息。
            return fallback if inbox and inbox.active_dates.get(group) else []
        try:
            updates = readers[group].ReadGroupUpdates()
            if any(_is_user_message(msg) for msg in fallback) and not any(_is_user_message(msg) for msg in updates):
                # 主窗口已有新消息，独立窗口却未更新。保留本次捕获并重新绑定游标。
                readers.pop(group, None)
                return fallback
            return updates
        except Exception as exc:
            readers.pop(group, None)
            log.warning("发送期间群窗口读取失败，改用主窗口捕获 (%s)", type(exc).__name__)
    return fallback


def take_pre_caught_messages():
    with _send_op_lock:
        caught = _pre_caught_other_chats.copy()
        _pre_caught_other_chats.clear()
    return _filter_new_message_map(caught, source='send-pre-other-chats')


class GroupInbox:
    """主线程定期读独立群窗口。读取失败后暂时交回普通未读扫描。"""

    def __init__(self, wx, intervals, hours=None):
        self.wx = wx
        self.intervals = intervals
        self.hours = hours or {}
        self.active_dates = {}
        self.next_read = {}
        if self.hours:
            wx.group_inbox = self
            self.sync_schedule()

    def sync_schedule(self):
        """只更新内存。None 占位让普通未读扫描也跳过休息中或待重新绑定的群。"""
        now = datetime.now()
        for group, (start, end) in self.hours.items():
            active_date = now.date() if start <= now.hour < end else None
            if group not in self.active_dates or self.active_dates[group] != active_date:
                self.active_dates[group] = active_date
                self.wx.group_readers[group] = None
                self.next_read.pop(group, None)

    def poll(self):
        updates = {}
        self.sync_schedule()
        now = time.monotonic()
        for group, seconds in self.intervals.items():
            if group in self.hours and self.active_dates[group] is None:
                continue
            if now < self.next_read.get(group, 0):
                continue
            with _send_op_lock:
                try:
                    reader = self.wx.group_readers.get(group)
                    if reader is None or not reader.UiaAPI.Exists(maxSearchSeconds=0.1):
                        self.wx.OpenGroupReader(group)
                        log.info("独立群窗口已绑定，轮询间隔 %s 秒", seconds)
                    else:
                        messages = reader.ReadGroupUpdates()
                        if messages:
                            updates[group] = messages
                    self.next_read[group] = time.monotonic() + seconds
                except Exception as exc:
                    self.wx.group_readers.pop(group, None)
                    self.next_read[group] = time.monotonic() + max(60, seconds)
                    log.warning("群窗口读取失败，暂用未读通知，稍后重试 (%s)", type(exc).__name__)
        return _filter_new_message_map(updates, source='group-window')

    def only_watched_unread(self):
        self.sync_schedule()
        if not self.intervals or not self.wx.group_readers:
            return False
        try:
            with _send_op_lock:
                unread = self.wx.GetSessionList(newmessage=True)
            return bool(unread) and self.wx.group_readers.keys() >= unread.keys()
        except Exception:
            return False


def _get_main():
    """获取 main.py 模块（在 sys.modules['main'] 被假模块占位时，通过 __main__ 绕过）"""
    import sys
    return sys.modules['__main__']


def _bezier_move(from_x, from_y, to_x, to_y):
    """用 Bezier 曲线模拟人类鼠标移动轨迹

    随机生成 2~4 个控制点的二次/三次 Bezier 曲线，
    分 10~25 步移动鼠标，每步 5~15ms，总耗时 100~300ms。
    """
    import uiautomation as uia
    steps = random.randint(10, 25)

    # 随机控制点：在起点和终点之间偏移
    cx1 = (from_x + to_x) / 2 + random.gauss(0, abs(to_x - from_x) * 0.3 + 20)
    cy1 = (from_y + to_y) / 2 + random.gauss(0, abs(to_y - from_y) * 0.3 + 20)

    if random.random() < 0.5:
        # 三次 Bezier：两个控制点
        cx2 = (from_x + to_x) / 2 + random.gauss(0, abs(to_x - from_x) * 0.2 + 15)
        cy2 = (from_y + to_y) / 2 + random.gauss(0, abs(to_y - from_y) * 0.2 + 15)
        for i in range(1, steps + 1):
            t = i / steps
            t2 = t * t
            t3 = t2 * t
            mt = 1 - t
            mt2 = mt * mt
            mt3 = mt2 * mt
            x = mt3 * from_x + 3 * mt2 * t * cx1 + 3 * mt * t2 * cx2 + t3 * to_x
            y = mt3 * from_y + 3 * mt2 * t * cy1 + 3 * mt * t2 * cy2 + t3 * to_y
            uia.SetCursorPos(round(x), round(y))
            time.sleep(random.uniform(0.005, 0.015))
    else:
        # 二次 Bezier：一个控制点
        for i in range(1, steps + 1):
            t = i / steps
            mt = 1 - t
            x = mt * mt * from_x + 2 * mt * t * cx1 + t * t * to_x
            y = mt * mt * from_y + 2 * mt * t * cy1 + t * t * to_y
            uia.SetCursorPos(round(x), round(y))
            time.sleep(random.uniform(0.005, 0.015))


def _patch_wxauto_human_behavior():
    """Monkey-patch uiautomation + wxauto，注入人类行为模拟

    覆盖范围：
    1. uiautomation.SetCursorPos → 带抖动
    2. uiautomation.Click → 带抖动 + Bezier轨迹 + 随机延迟
    3. uiautomation.MoveTo → 带抖动
    4. uiautomation.SendKeys → 随机化时序
    5. wxauto.utils.Click（通过命名空间引用）→ 带抖动+延迟
    6. wxauto.WeChat._show → 去掉 TOPMOST 切换
    7. win32api.SetCursorPos → 全局防御
    """
    try:
        import uiautomation as uia
        import ctypes
        import ctypes.wintypes

        # ── 记录当前鼠标位置（用于 Bezier 轨迹起点）──
        _cursor_pos = [0, 0]

        _original_set_cursor_pos = uia.SetCursorPos
        _click_count = 0

        # ============================================================
        # 1. Patch uiautomation.SetCursorPos
        # ============================================================
        def _jittered_set_cursor_pos(x, y):
            if random.random() < 0.08:
                jx = round(random.gauss(0, 5.0))
                jy = round(random.gauss(0, 5.0))
            else:
                jx = round(random.gauss(0, 2.0))
                jy = round(random.gauss(0, 2.0))
            _cursor_pos[0] = x + jx
            _cursor_pos[1] = y + jy
            return _original_set_cursor_pos(x + jx, y + jy)

        # ============================================================
        # 2. Patch uiautomation.Click
        # ============================================================
        def _humanized_click(x, y, waitTime=0.05):
            nonlocal _click_count
            _click_count += 1

            # Bezier 轨迹移动（约 40% 概率），其余瞬移+抖动
            if random.random() < 0.4 and (_cursor_pos[0] != 0 or _cursor_pos[1] != 0):
                _bezier_move(_cursor_pos[0], _cursor_pos[1], x, y)
                tx, ty = x, y
            else:
                # 抖动
                if random.random() < 0.08:
                    jx = round(random.gauss(0, 5.0))
                    jy = round(random.gauss(0, 5.0))
                else:
                    jx = round(random.gauss(0, 2.5))
                    jy = round(random.gauss(0, 2.5))
                tx, ty = x + jx, y + jy

            _cursor_pos[0] = tx
            _cursor_pos[1] = ty

            # 移动
            _original_set_cursor_pos(tx, ty)
            time.sleep(random.uniform(0.02, 0.08))

            from uiautomation import MouseEventFlag, GetScreenSize
            sw, sh = GetScreenSize()
            abs_x = tx * 65535 // sw
            abs_y = ty * 65535 // sh
            ctypes.windll.user32.mouse_event(
                MouseEventFlag.LeftDown | MouseEventFlag.Absolute,
                abs_x, abs_y, 0, 0
            )

            # 按下到释放：人类一般 40~150ms
            time.sleep(random.uniform(0.04, 0.15))

            ctypes.windll.user32.mouse_event(
                MouseEventFlag.LeftUp | MouseEventFlag.Absolute,
                abs_x, abs_y, 0, 0
            )

            # 点击后停顿
            time.sleep(max(0, waitTime + random.uniform(0.01, 0.08)))

            # 每 15~30 次点击后模拟"犹豫"
            if _click_count % random.randint(15, 30) == 0:
                time.sleep(random.uniform(0.5, 2.0))

        # ============================================================
        # 3. Patch uiautomation.MoveTo
        # ============================================================
        _original_move_to = getattr(uia, 'MoveTo', None)
        if _original_move_to:
            def _humanized_move_to(x, y, waitTime=0.01):
                jx = round(random.gauss(0, 1.5))
                jy = round(random.gauss(0, 1.5))
                _cursor_pos[0] = x + jx
                _cursor_pos[1] = y + jy
                _original_move_to(x + jx, y + jy, waitTime)
                time.sleep(random.uniform(0.005, 0.03))
            uia.MoveTo = _humanized_move_to

        # ============================================================
        # 4. Patch uiautomation.SendKeys
        # ============================================================
        _original_send_keys = uia.SendKeys

        def _humanized_send_keys(keys, waitTime=0.05, **kwargs):
            key_str = str(keys)
            # 组合键：加操作前"思考"延迟
            if '{' in key_str:
                time.sleep(random.uniform(0.1, 0.3))
            # 随机化 waitTime
            actual_wait = waitTime + random.uniform(0.02, 0.1)
            _original_send_keys(keys, waitTime=actual_wait, **kwargs)
            time.sleep(random.uniform(0.05, 0.2))

        uia.SendKeys = _humanized_send_keys

        # ============================================================
        # 5. Patch wxauto.utils.Click（命名空间注入）
        # ============================================================
        try:
            import wxauto.wxauto as wxmod
            import wxauto.elements as elmod
            import win32con

            _original_utils_click = wxmod.Click

            def _humanized_utils_click(rect):
                x = (rect.left + rect.right) // 2
                y = (rect.top + rect.bottom) // 2
                # Bezier 轨迹（40% 概率）
                if random.random() < 0.4 and (_cursor_pos[0] != 0 or _cursor_pos[1] != 0):
                    _bezier_move(_cursor_pos[0], _cursor_pos[1], x, y)
                    tx, ty = x, y
                else:
                    jx = round(random.gauss(0, 2.5))
                    jy = round(random.gauss(0, 2.5))
                    tx, ty = x + jx, y + jy

                _cursor_pos[0] = tx
                _cursor_pos[1] = ty

                win32api.SetCursorPos((tx, ty))
                time.sleep(random.uniform(0.02, 0.08))
                win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, tx, ty, 0, 0)
                time.sleep(random.uniform(0.04, 0.15))
                win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, tx, ty, 0, 0)
                time.sleep(random.uniform(0.01, 0.08))

            wxmod.Click = _humanized_utils_click
            elmod.Click = _humanized_utils_click
            log.info("wxauto.utils.Click 已注入人类行为模拟")
        except Exception as e:
            log.warning(f"wxauto Click 注入失败: {e}")

        # ============================================================
        # 6. Patch wxauto._show（去掉 TOPMOST + 操作锁）
        # ============================================================
        try:
            import wxauto.wxauto as wxmod
            import wxauto.elements as elmod
            from wxauto.utils import FindWindow
            import win32gui

            _wx_show_lock = threading.Lock()

            def _safe_show(self):
                with _wx_show_lock:
                    self.HWND = FindWindow(classname='WeChatMainWndForPC')
                    win32gui.ShowWindow(self.HWND, 1)
                    # CS2 录制期间不抢前台焦点：CS2 在后台会被 Win11 限帧降级，
                    # 导致 Insight 录屏卡顿。仍保留 ShowWindow 以恢复最小化窗口，
                    # 让 UIAutomation 控件树可访问。
                    if not _is_cs2_recording():
                        win32gui.SetForegroundWindow(self.HWND)
                    time.sleep(random.uniform(0.05, 0.15))

            def _safe_chatwnd_show(self):
                with _wx_show_lock:
                    self.HWND = FindWindow(name=self.who, classname='ChatWnd')
                    win32gui.ShowWindow(self.HWND, 1)
                    if not _is_cs2_recording():
                        win32gui.SetForegroundWindow(self.HWND)
                    time.sleep(random.uniform(0.05, 0.15))

            wxmod.WeChat._show = _safe_show
            elmod.ChatWnd._show = _safe_chatwnd_show
            log.info("wxauto._show 已替换为安全版本（操作锁 + 无 TOPMOST）")
        except Exception as e:
            log.warning(f"wxauto._show 注入失败: {e}")

        # ============================================================
        # 7. Patch win32api.SetCursorPos（全局防御）
        # ============================================================
        try:
            _original_win32_set_cursor = win32api.SetCursorPos

            def _jittered_win32_set_cursor(pos):
                x, y = pos
                jx = round(random.gauss(0, 2.0))
                jy = round(random.gauss(0, 2.0))
                _cursor_pos[0] = x + jx
                _cursor_pos[1] = y + jy
                _original_win32_set_cursor((x + jx, y + jy))

            win32api.SetCursorPos = _jittered_win32_set_cursor
            log.info("win32api.SetCursorPos 已注入全局抖动")
        except Exception as e:
            log.warning(f"win32api SetCursorPos 注入失败: {e}")

        # ============================================================
        # Apply patches
        # ============================================================
        uia.SetCursorPos = _jittered_set_cursor_pos
        uia.Click = _humanized_click

        log.info("uiautomation UI 操作已注入人类行为模拟（增强版）")
        return True
    except Exception as e:
        log.warning(f"uiautomation 行为注入失败（不影响核心功能）: {e}")
        return False


@dataclass
class GroupFileResult:
    group: str
    sent: bool
    caught: list = field(default_factory=list)


class FileSendError(RuntimeError):
    def __init__(self, message, caught):
        super().__init__(message)
        self.caught = caught


def _capture_during_send(target, before, wait_for_self):
    """只收取同一窗口中快照之后的消息。控件重建时不重放历史。"""
    if before is None:
        return []
    last_id = _msg_attr(before[-1], 'id', 2) if before else None
    updates = []
    for _ in range(20 if wait_for_self else 1):
        if wait_for_self:
            time.sleep(0.5)
        try:
            current = target.messages()
        except Exception as exc:
            log.warning("发送后无法确认原会话，停止读取 (%s)", type(exc).__name__)
            break
        if last_id is not None:
            index = next((i for i, msg in enumerate(current)
                          if _msg_attr(msg, 'id', 2) == last_id), None)
            if index is None:
                break
            updates = current[index + 1:]
        else:
            updates = current
        if any(_msg_attr(msg, 'type') == 'self' or _msg_attr(msg, 'sender', 0) == 'Self'
               for msg in updates):
            return updates
    if wait_for_self:
        log.warning("未在目标会话确认本次发送")
    return updates


def _send_to_chat(group, send, *, file=False, wait_for_self=False):
    """文本、分段回复与文件统一绑定目标。整个收发过程由微信主线程持锁。"""
    main = _get_main()
    if getattr(main, 'MOCK_SEND', False):
        log.info("[MOCK] 跳过微信发送")
        return []
    with main._send_lock:
        main._sending_count += 1
        main._is_sending = True
        main._last_send_time = time.time()

    try:
        wx = get_wechat()
        human_action_delay()
        with _send_op_lock:
            # 必须在任何切换前捕获未读，包括其他会话。
            captured = _capture_before_send(wx, group)
            target = before = error = None
            try:
                target = SendTarget(wx, group)
                human_delay(400, 900)
                try:
                    before = target.messages()
                except Exception as exc:
                    log.debug("发送前快照不可用 (%s)", type(exc).__name__)
                if send(target) is False:
                    raise RuntimeError("微信未接受发送内容")
                with main._send_lock:
                    main._last_send_time = time.time()
            except Exception as exc:
                error = exc
                log.error("微信发送中止 (%s): %s", group, exc)

            if target is not None:
                if not wait_for_self or error or before is None:
                    human_delay(400, 1000)
                updates = _capture_during_send(target, before, wait_for_self and not error)
                captured.extend(_read_send_updates(wx, group, updates))

            if error is not None:
                if file:
                    raise FileSendError(str(error), _filter_unseen_messages(
                        group, captured, source='send-file')) from error
                if captured and getattr(main, 'ENABLE_RECEIVE', False):
                    _pre_caught_other_chats.setdefault(group, []).extend(captured)
                raise error
            return _filter_unseen_messages(group, captured, source='send')
    finally:
        with main._send_lock:
            main._sending_count = max(0, main._sending_count - 1)
            main._is_sending = main._sending_count > 0


def send_message(message, group, at=None, at_all=False, *, before_submit=None):
    """单条消息与批量消息共用目标校验和 @ 处理。"""
    return _send_texts([message], group, at, at_all, single=True, before_submit=before_submit)


def send_messages(messages, group, at=None, at_all=False):
    """整批绑定到同一个输入框，仅第一条带 @。"""
    if isinstance(messages, str):
        messages = [messages]
    return _send_texts(messages, group, at, at_all, single=False)


def _send_texts(messages, group, at, at_all, *, single, before_submit=None):
    if not messages:
        return []
    first = messages[0]
    if isinstance(first, dict):
        at = first.get("at", at)
        at_all = first.get("at_all", at_all)
    texts = [m.get("content") if isinstance(m, dict) else m for m in messages]
    if not any(texts):
        return []

    def send(target):
        total = sum(len(s) for s in texts if s)
        if single:
            time.sleep(min(max(total * 0.05, 0.3), 2.0) + random.uniform(0, 0.3))
        else:
            time.sleep(min(5.0, max(0.8, total * 0.02 + random.uniform(0.5, 1.5))))
        for index, text in enumerate(texts):
            if index:
                time.sleep(random.uniform(0.5, 2.0))
            target.send_text(text, at if index == 0 else None, at_all if index == 0 else False,
                             before_submit=before_submit)

    return _send_to_chat(group, send, wait_for_self=single)


def send_file(filepath, group):
    """发送文件，失败时保留发送前及发送期间捕获的消息。"""
    return _send_to_chat(group, lambda target: target.send_file(filepath), file=True)


def get_wechat():
    """获取WeChat实例，延迟初始化（线程安全）"""
    global _wx
    if _wx is None:
        if getattr(_get_main(), 'MOCK_SEND', False):
            _wx = True
            return _wx
        with _wx_lock:
            if _wx is None:
                _wx = WeChat()
    return _wx


def is_using_wxauto():
    """是否使用 wxauto（当前固定 True）"""
    return True


def init_wechat():
    """显式初始化WeChat实例（线程安全）"""
    global _wx
    if _wx is None:
        if getattr(_get_main(), 'MOCK_SEND', False):
            log.info("[MOCK] 跳过微信初始化（mock_send 已开启）")
            _wx = True  # 标记为已初始化，但非真实实例
            return _wx
        with _wx_lock:
            if _wx is None:
                _wx = WeChat()
                _patch_wxauto_human_behavior()
    return _wx


def get_new_messages():
    """获取所有新消息（受互斥锁保护，避免与发送操作冲突）"""
    if getattr(_get_main(), 'MOCK_SEND', False):
        return {}
    wx = get_wechat()
    if wx:
        try:
            log.debug("调用 wx.GetAllNewMessage()")
            human_delay(500, 2000)
            # 互斥锁：确保收消息时不会有其他线程同时执行 ChatWith
            with _send_op_lock:
                msgs = _scan_unread(wx)
            human_delay(200, 600)
            filtered = _filter_new_message_map(msgs, source='receive')
            if msgs != filtered:
                raw_count = sum(len(v) for v in msgs.values()) if isinstance(msgs, dict) else 0
                kept_count = sum(len(v) for v in filtered.values())
                log.debug(f"wxauto 返回消息已过滤: raw={raw_count}, kept={kept_count}, chats={list(filtered.keys())}")
            else:
                log.debug(f"wxauto 返回消息: {msgs}")
            return filtered
        except Exception as e:
            log.error(f"获取新消息失败: {e}")
            import traceback
            log.debug(traceback.format_exc())
            return {}
    return {}
