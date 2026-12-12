"""
Author: Cluic
Update: 2024-03-21
Version: 3.9.8.15
"""

import uiautomation as uia
from .languages import *
from .utils import *
from .elements import *
from .errors import *
from .color import *
import datetime
import time
import random
import os
import re
try:
    from typing import Literal
except ImportError:
    from typing_extensions import Literal

AT_SESSION_MARKERS = ('[有人@我]', '[有人@你]', '有人@我', '有人@你')
AT_SESSION_FALLBACK_AMOUNT = 5

class WeChat(WeChatBase):
    def __init__(self, language='cn') -> None:
        """微信UI自动化实例

        Args:
            language (str, optional): 微信客户端语言版本, 可选: cn简体中文  cn_t繁体中文  en英文, 默认cn, 即简体中文
        """
        self.VERSION = '3.9.8.15'
        self.language = language
        self.lastmsgid = None
        self.listen = dict()
        self.group_readers = {}
        self._checkversion()
        self.UiaAPI = uia.WindowControl(ClassName='WeChatMainWndForPC', searchDepth=1)
        self._show()
        self.SessionItemList = []
        MainControl1 = [i for i in self.UiaAPI.GetChildren() if not i.ClassName][0]
        MainControl2 = MainControl1.GetChildren()[0]
        # 三个布局，导航栏(A)、聊天列表(B)、聊天框(C)
        # _______________
        # |■|———|    -□×|
        # | |———|       |
        # |A| B |   C   |   <--- 微信窗口布局简图示意
        # | |———|———————|
        # |=|———|       |
        # ———————————————
        self.NavigationBox, self.SessionBox, self.ChatBox  = MainControl2.GetChildren()
        
        # 初始化导航栏，以A开头 | self.NavigationBox  -->  A_xxx
        self.A_MyIcon = self.NavigationBox.ButtonControl()
        self.A_ChatIcon = self.NavigationBox.ButtonControl(Name=self._lang('聊天'))
        self.A_ContactsIcon = self.NavigationBox.ButtonControl(Name=self._lang('通讯录'))
        self.A_FavoritesIcon = self.NavigationBox.ButtonControl(Name=self._lang('收藏'))
        self.A_FilesIcon = self.NavigationBox.ButtonControl(Name=self._lang('聊天文件'))
        self.A_MomentsIcon = self.NavigationBox.ButtonControl(Name=self._lang('朋友圈'))
        self.A_MiniProgram = self.NavigationBox.ButtonControl(Name=self._lang('小程序面板'))
        self.A_Phone = self.NavigationBox.ButtonControl(Name=self._lang('手机'))
        self.A_Settings = self.NavigationBox.ButtonControl(Name=self._lang('设置及其他'))
        
        # 初始化聊天列表，以B开头
        self.B_Search = self.SessionBox.EditControl(Name=self._lang('搜索'))
        
        # 初始化聊天栏，以C开头
        self.C_MsgList = self.ChatBox.ListControl(Name=self._lang('消息'))
        
        self.nickname = self.A_MyIcon.Name
        print(f'初始化成功，获取到已登录窗口：{self.nickname}')

    def _collect_session_names(self, SessionItem, max_depth=4):
        names = []

        def walk(ctrl, depth):
            if depth > max_depth:
                return
            try:
                name = (ctrl.Name or '').strip()
                if name:
                    names.append(name)
            except Exception:
                pass
            try:
                children = ctrl.GetChildren()
            except Exception:
                return
            for child in children:
                walk(child, depth + 1)

        walk(SessionItem, 0)
        return names

    def _strip_session_badges(self, name):
        clean = name or ''
        for marker in AT_SESSION_MARKERS:
            clean = clean.replace(marker, '')
        clean = re.sub(r'\d+条新消息', '', clean)
        return clean.strip()

    def _looks_like_session_title(self, text):
        if not text:
            return False
        if any(marker in text for marker in AT_SESSION_MARKERS):
            return False
        if re.fullmatch(r'\d+', text):
            return False
        if re.fullmatch(r'\d{1,2}:\d{2}', text):
            return False
        if re.fullmatch(r'\d{2,4}/\d{1,2}/\d{1,2}', text):
            return False
        if text in ('昨天', '前天'):
            return False
        if ':' in text or '：' in text:
            return False
        return True

    def _has_at_session_marker(self, SessionItem):
        return any(marker in ' '.join(self._collect_session_names(SessionItem)) for marker in AT_SESSION_MARKERS)

    def _get_at_session_title(self, SessionItem, fallback):
        raw_name = (SessionItem.Name or '').strip()
        for text in self._collect_session_names(SessionItem):
            if text == raw_name:
                continue
            text = self._strip_session_badges(text)
            if self._looks_like_session_title(text):
                return text
        fallback = self._strip_session_badges(fallback)
        return fallback

    def _find_session_item(self, who):
        item = self.SessionBox.ListItemControl()
        for _ in range(100):
            if not item:
                break
            try:
                if item.BoundingRectangle.width() != 0:
                    name, _ = self.GetSessionAmont(item)
                    if name == who:
                        return item
            except Exception:
                pass
            item = item.GetNextSiblingControl()
        return None
    
    def _checkversion(self):
        self.HWND = FindWindow(classname='WeChatMainWndForPC')
        wxpath = GetPathByHwnd(self.HWND)
        wxversion = GetVersionByPath(wxpath)
        if wxversion != self.VERSION:
            Warnings.lightred(self._lang('版本不一致', 'WARNING').format(wxversion, self.VERSION), stacklevel=2)
            return False
    
    def _show(self):
        self.HWND = FindWindow(classname='WeChatMainWndForPC')
        win32gui.ShowWindow(self.HWND, 1)
        win32gui.SetWindowPos(self.HWND, -1, 0, 0, 0, 0, 3)
        win32gui.SetWindowPos(self.HWND, -2, 0, 0, 0, 0, 3)
        self.UiaAPI.SwitchToThisWindow()
    
    def GetSessionAmont(self, SessionItem):
        """获取聊天对象名和新消息条数
        
        Args:
            SessionItem (uiautomation.ListItemControl): 聊天对象控件
            
        Returns:
            sessionname (str): 聊天对象名
            amount (int): 新消息条数
        """
        self._last_session_has_at_marker = False
        self._last_session_at_fallback = False
        raw_session_name = SessionItem.Name or ''
        matchobj = re.search(r'\d+条新消息', raw_session_name)
        has_at_marker = self._has_at_session_marker(SessionItem)
        self._last_session_has_at_marker = has_at_marker
        amount = 0
        if matchobj:
            try:
                amount = int([i for i in SessionItem.GetChildren()[0].GetChildren() if type(i) == uia.uiautomation.TextControl][0].Name)
            except (ValueError, IndexError, AttributeError):
                pass
        if amount:
            sessionname = raw_session_name.replace(f'{amount}条新消息','')
        else:
            sessionname = raw_session_name
        if has_at_marker:
            sessionname = self._get_at_session_title(SessionItem, sessionname)
            if amount <= 0:
                amount = AT_SESSION_FALLBACK_AMOUNT
                self._last_session_at_fallback = True
        return sessionname, amount

    def _filter_at_messages(self, msgs):
        """Only keep real @ messages from an @ notification session."""
        filtered = []
        for msg in msgs:
            content = msg.content if hasattr(msg, 'content') else (msg[1] if isinstance(msg, (list, tuple)) and len(msg) > 1 else str(msg))
            if isinstance(content, str) and '@' in content:
                filtered.append(msg)
        return filtered
    
    def CheckNewMessage(self):
        """是否有新消息"""
        self._show()
        return IsRedPixel(self.A_ChatIcon)
    
    def GetNextNewMessage(self, savepic=False):
        """获取下一个新消息"""
        msgs_ = self.GetAllMessage()
        if self.lastmsgid is not None and self.lastmsgid in [i[-1] for i in msgs_[:-1]]:
            print('获取当前窗口新消息')
            idx = [i[-1] for i in msgs_].index(self.lastmsgid)
            MsgItems = self.C_MsgList.GetChildren()[idx+1:]
            msgs = self._getmsgs(MsgItems, savepic)
            return {self.CurrentChat(): msgs}

        else:
            print('获取其他窗口新消息')
            sessiondict = {}
            for _ in range(3):
                self.A_ChatIcon.DoubleClick(simulateMove=False)
                sessiondict = self.GetSessionList(newmessage=True)
                if sessiondict or not self.CheckNewMessage():
                    break
            at_marker_sessions = set(getattr(self, '_at_marker_sessions', set()))
            for session in sessiondict:
                self.ChatWith(session)
                MsgItems = self.C_MsgList.GetChildren()[-sessiondict[session]:]
                msgs = self._getmsgs(MsgItems, savepic)
                if session in at_marker_sessions:
                    msgs = self._filter_at_messages(msgs)
                if msgs:
                    self.lastmsgid = msgs[-1][-1]
                    return {session:msgs}
            # print('没有新消息')
            return None
    
    def GetAllNewMessage(self):
        """获取所有新消息"""
        newmessages = {}
        processed_sessions = set()
        empty_checks = 0
        while True:
            self.A_ChatIcon.DoubleClick(simulateMove=False)
            sessiondict = self.GetSessionList(newmessage=True)
            at_marker_sessions = set(getattr(self, '_at_marker_sessions', set()))
            pending = {session: count for session, count in sessiondict.items()
                       if session not in processed_sessions and session not in self.group_readers}
            if not pending:
                empty_checks += 1
                if sessiondict and self.group_readers.keys() >= sessiondict.keys():
                    break
                if empty_checks < 3 and self.CheckNewMessage():
                    continue
                break
            empty_checks = 0
            for session in pending:
                self.ChatWith(session)
                msgs = self.GetAllMessage()[-pending[session]:]
                if session in at_marker_sessions:
                    msgs = self._filter_at_messages(msgs)
                if msgs:
                    newmessages[session] = msgs
                processed_sessions.add(session)
        self.ChatWith(self._lang('文件传输助手'))
        return newmessages
    
    def GetSessionList(self, reset=False, newmessage=False):
        """获取当前聊天列表中的所有聊天对象
        
        Args:
            reset (bool): 是否重置SessionItemList
            newmessage (bool): 是否只获取有新消息的聊天对象
            
        Returns:
            SessionList (dict): 聊天对象列表，键为聊天对象名，值为新消息条数
        """
        self.SessionItem = self.SessionBox.ListItemControl()
        if newmessage:
            self._at_marker_sessions = set()
            self._at_fallback_sessions = set()
        if reset:
            self.SessionItemList = []
        SessionList = {}
        for i in range(100):
            if self.SessionItem.BoundingRectangle.width() != 0:
                try:
                    name, amount = self.GetSessionAmont(self.SessionItem)
                except Exception:
                    break
                if name not in self.SessionItemList:
                    self.SessionItemList.append(name)
                if newmessage and getattr(self, '_last_session_has_at_marker', False):
                    self._at_marker_sessions.add(name)
                if newmessage and getattr(self, '_last_session_at_fallback', False):
                    self._at_fallback_sessions.add(name)
                if name not in SessionList:
                    SessionList[name] = amount
            self.SessionItem = self.SessionItem.GetNextSiblingControl()
            if not self.SessionItem:
                break
            
        if newmessage:
            return {i:SessionList[i] for i in SessionList if SessionList[i] > 0}
        return SessionList
    
    def ChatWith(self, who, notfound: Literal['raise', 'ignore']='ignore'):
        '''打开某个聊天框
        
        Args:
            who ( str ): 要打开的聊天框好友名;  * 最好完整匹配，不完全匹配只会选取搜索框第一个
            notfound ( str, optional ): 未找到时的处理方式，可选：raise-抛出异常  ignore-忽略，默认ignore
            
        Returns:
            chatname ( str ): 匹配值第一个的完整名字
        '''
        self._show()
        sessiondict = self.GetSessionList(True)
        if who in sessiondict:
            if sessiondict[who] > 0:
                who1 = f"{who}{sessiondict[who]}条新消息"
            else:
                who1 = who
            target_item = self.SessionBox.ListItemControl(Name=who1)
            if not target_item.Exists(maxSearchSeconds=0.2):
                target_item = self.SessionBox.ListItemControl(Name=who)
            if not target_item.Exists(maxSearchSeconds=0.2):
                target_item = self._find_session_item(who)
            if target_item:
                target_item.Click(simulateMove=False)
            else:
                self.SessionBox.ListItemControl(Name=who1).Click(simulateMove=False)
            return who
        self.UiaAPI.SendKeys('{Ctrl}f', waitTime=1)
        self.B_Search.SendKeys(who, waitTime=1.5)
        SearchResut = self.SessionBox.GetChildren()[1].GetChildren()[1]
        firstresult = [i for i in SearchResut.GetChildren()[0].GetChildren() if who in i.Name][0]
        if firstresult.Name == f'搜索 {who}':
            if len(self.SessionBox.GetChildren()[1].GetChildren()) > 1:
                self.B_Search.SendKeys('{Esc}')
            if notfound == 'raise':
                raise TargetNotFoundError(f'未查询到目标：{who}')
            elif notfound == 'ignore':
                return None
        chatname = firstresult.Name
        firstresult.Click(simulateMove=False)
        return chatname
    
    def SendMsg(self, msg, who=None, clear=True, at=None, at_all=False):
        """发送文本消息

        Args:
            msg (str): 要发送的文本消息
            who (str): 要发送给谁，如果为None，则发送到当前聊天页面。  *最好完整匹配，优先使用备注
            clear (bool, optional): 是否清除原本的内容
            at (list, optional): 需要@的人的列表，在群聊内生效
            at_all (bool, optional): 是否@所有人，在群聊内生效
        """
        if who in self.listen:
            chat = self.listen[who]
            chat.SendMsg(msg)
            return None
        if not msg:
            return None
        if who:
            try:
                editbox = self.ChatBox.EditControl(searchDepth=10)
                if who in self.CurrentChat() and who in editbox.Name:
                    pass
                else:
                    self.ChatWith(who)
                    editbox = self.ChatBox.EditControl(Name=who, searchDepth=10)
            except Exception:
                self.ChatWith(who)
                editbox = self.ChatBox.EditControl(Name=who, searchDepth=10)
        else:
            editbox = self.ChatBox.EditControl(searchDepth=10)
        if clear:
            editbox.SendKeys('{Ctrl}a', waitTime=0)
        self._show()
        if not editbox.HasKeyboardFocus:
            editbox.Click(simulateMove=False)

        # 处理@所有人
        if at_all:
            editbox.SendKeys('@', waitTime=0.2)
            # 等待@列表出现
            time.sleep(0.5)
            # 尝试点击"所有人"选项
            try:
                at_list = self.ChatBox.ListControl(searchDepth=10)
                if at_list.Exists():
                    # 查找"所有人"选项
                    for item in at_list.GetChildren():
                        if item.Name == '所有人' or item.Name == 'All':
                            item.Click(simulateMove=False)
                            time.sleep(0.2)
                            break
            except Exception:
                pass

        # 处理@特定成员
        if at and isinstance(at, list):
            for member in at:
                editbox.SendKeys(f'@{member}', waitTime=0.2)
                # 等待@列表出现
                time.sleep(0.5)
                # 尝试在列表中找到并点击匹配的成员
                try:
                    at_list = self.ChatBox.ListControl(searchDepth=10)
                    if at_list.Exists():
                        # 查找匹配的成员
                        for item in at_list.GetChildren():
                            if member in item.Name:
                                item.Click(simulateMove=False)
                                time.sleep(0.2)
                                break
                except Exception:
                    # 如果找不到，删除@+名字
                    editbox.SendKeys('{Backspace}' * (len(member) + 1), waitTime=0)

        # 发送消息内容
        t0 = time.time()
        while True:
            if time.time() - t0 > 10:
                raise TimeoutError(f'发送消息超时 --> {editbox.Name} - {msg}')
            SetClipboardText(msg)
            editbox.SendKeys('{Ctrl}v')
            if editbox.GetValuePattern().Value:
                break
        editbox.SendKeys('{Enter}')

    def SendMsgs(self, msgs, who=None, at=None, at_all=False, delay=0.4):
        """批量发送多条文本消息（只切换一次聊天窗口）

        Args:
            msgs (list[str]): 要发送的消息列表
            who (str): 目标聊天名称，为None则发送到当前聊天
            at (list, optional): 需要@的人的列表，在群聊内生效
            at_all (bool, optional): 是否@所有人，在群聊内生效
            delay (float, optional): 发送消息的时间间隔，单位秒
        """
        if not msgs:
            return None
        if isinstance(msgs, str):
            msgs = [msgs]

        # 只切换一次聊天窗口
        if who:
            try:
                editbox = self.ChatBox.EditControl(searchDepth=10)
                if who in self.CurrentChat() and who in editbox.Name:
                    pass
                else:
                    self.ChatWith(who)
                    editbox = self.ChatBox.EditControl(Name=who, searchDepth=10)
            except Exception:
                self.ChatWith(who)
                editbox = self.ChatBox.EditControl(Name=who, searchDepth=10)
        else:
            editbox = self.ChatBox.EditControl(searchDepth=10)

        for msg in msgs:
            if not msg:
                continue
            editbox.SendKeys('{Ctrl}a', waitTime=0)
            self._show()
            if not editbox.HasKeyboardFocus:
                editbox.Click(simulateMove=False)
            
            # 处理@所有人
            if at_all:
                editbox.SendKeys('@', waitTime=0.2)
                # 等待@列表出现
                time.sleep(0.5)
                # 尝试点击"所有人"选项
                try:
                    at_list = self.ChatBox.ListControl(searchDepth=10)
                    if at_list.Exists():
                        # 查找"所有人"选项
                        for item in at_list.GetChildren():
                            if item.Name == '所有人' or item.Name == 'All':
                                item.Click(simulateMove=False)
                                time.sleep(0.2)
                                break
                except Exception:
                    pass
            
            # 处理@特定成员
            if at and isinstance(at, list):
                for member in at:
                    editbox.SendKeys(f'@{member}', waitTime=0.2)
                    # 等待@列表出现
                    time.sleep(0.5)
                    # 尝试在列表中找到并点击匹配的成员
                    try:
                        at_list = self.ChatBox.ListControl(searchDepth=10)
                        if at_list.Exists():
                            # 查找匹配的成员
                            for item in at_list.GetChildren():
                                if member in item.Name:
                                    item.Click(simulateMove=False)
                                    time.sleep(0.2)
                                    break
                    except Exception:
                        # 如果找不到，删除@+名字
                        editbox.SendKeys('{Backspace}' * (len(member) + 1), waitTime=0)
            
            # 发送消息内容
            t0 = time.time()
            while True:
                if time.time() - t0 > 10:
                    raise TimeoutError(f'发送消息超时 --> {editbox.Name} - {msg}')
                SetClipboardText(msg)
                editbox.SendKeys('{Ctrl}v')
                if editbox.GetValuePattern().Value:
                    break
            editbox.SendKeys('{Enter}')
            time.sleep(max(delay, random.uniform(0.5, 2.0)))

    def SendMessagesToFriend(self, friend, messages, at=None, at_all=False, delay=0.4):
        """向单个好友或群聊发送多条消息

        Args:
            friend (str): 好友或群聊备注
            messages (list[str]): 待发送消息列表
            at (list, optional): 需要@的人的列表，在群聊内生效
            at_all (bool, optional): 是否@所有人，在群聊内生效
            delay (float, optional): 发送消息的时间间隔，单位秒
        """
        if not messages:
            return None
        if isinstance(messages, str):
            messages = [messages]

        # 只切换一次聊天窗口
        try:
            editbox = self.ChatBox.EditControl(searchDepth=10)
            if friend in self.CurrentChat() and friend in editbox.Name:
                pass
            else:
                self.ChatWith(friend)
                editbox = self.ChatBox.EditControl(Name=friend, searchDepth=10)
        except Exception:
            self.ChatWith(friend)
            editbox = self.ChatBox.EditControl(Name=friend, searchDepth=10)

        for msg in messages:
            if not msg:
                continue
            editbox.SendKeys('{Ctrl}a', waitTime=0)
            self._show()
            if not editbox.HasKeyboardFocus:
                editbox.Click(simulateMove=False)
            
            # 处理@所有人
            if at_all:
                editbox.SendKeys('@', waitTime=0.2)
                # 等待@列表出现
                time.sleep(0.5)
                # 尝试点击"所有人"选项
                try:
                    at_list = self.ChatBox.ListControl(searchDepth=10)
                    if at_list.Exists():
                        # 查找"所有人"选项
                        for item in at_list.GetChildren():
                            if item.Name == '所有人' or item.Name == 'All':
                                item.Click(simulateMove=False)
                                time.sleep(0.2)
                                break
                except Exception:
                    pass
            
            # 处理@特定成员
            if at and isinstance(at, list):
                for member in at:
                    editbox.SendKeys(f'@{member}', waitTime=0.2)
                    # 等待@列表出现
                    time.sleep(0.5)
                    # 尝试在列表中找到并点击匹配的成员
                    try:
                        at_list = self.ChatBox.ListControl(searchDepth=10)
                        if at_list.Exists():
                            # 查找匹配的成员
                            for item in at_list.GetChildren():
                                if member in item.Name:
                                    item.Click(simulateMove=False)
                                    time.sleep(0.2)
                                    break
                    except Exception:
                        # 如果找不到，删除@+名字
                        editbox.SendKeys('{Backspace}' * (len(member) + 1), waitTime=0)
            
            # 发送消息内容
            t0 = time.time()
            while True:
                if time.time() - t0 > 10:
                    raise TimeoutError(f'发送消息超时 --> {editbox.Name} - {msg}')
                SetClipboardText(msg)
                editbox.SendKeys('{Ctrl}v')
                if editbox.GetValuePattern().Value:
                    break
            editbox.SendKeys('{Enter}')
            time.sleep(max(delay, random.uniform(0.5, 2.0)))

    def SendMessageToFriends(self, friends, messages, at=None, at_all=False, delay=0.4):
        """向多个好友发送不同的消息

        Args:
            friends (list[str]): 好友或群聊备注列表
            messages (list[str]): 待发送消息列表，与friends一一对应
            at (list, optional): 需要@的人的列表，在群聊内生效
            at_all (bool, optional): 是否@所有人，在群聊内生效
            delay (float, optional): 发送消息的时间间隔，单位秒
        """
        if not friends or not messages:
            return None
        if len(friends) != len(messages):
            raise ValueError('friends和messages长度必须一致')

        # 向每个好友发送对应的消息
        for friend, message in zip(friends, messages):
            if not message:
                continue
            self.SendMsg(msg=message, who=friend, at=at, at_all=at_all)
            time.sleep(max(delay, random.uniform(0.5, 2.0)))

    def SendFiles(self, filepath, who=None):
        """向当前聊天窗口发送文件
        
        Args:
            filepath (str|list): 要复制文件的绝对路径  
            who (str): 要发送给谁，如果为None，则发送到当前聊天页面。  *最好完整匹配，优先使用备注
            
        Returns:
            bool: 是否成功发送文件
        """
        if who in self.listen:
            chat = self.listen[who]
            chat.SendFiles(filepath)
            return None
        filelist = []
        if isinstance(filepath, str):
            if not os.path.exists(filepath):
                Warnings.lightred(f'未找到文件：{filepath}，无法成功发送', stacklevel=2)
                return False
            else:
                filelist.append(os.path.realpath(filepath))
        elif isinstance(filepath, (list, tuple, set)):
            for i in filepath:
                if os.path.exists(i):
                    filelist.append(i)
                else:
                    Warnings.lightred(f'未找到文件：{i}', stacklevel=2)
        else:
            Warnings.lightred(f'filepath参数格式错误：{type(filepath)}，应为str、list、tuple、set格式', stacklevel=2)
            return False
        
        if filelist:
            self._show()
            if who:
                try:
                    if who in self.CurrentChat() and who in self.ChatBox.EditControl(searchDepth=10).Name:
                        pass
                    else:
                        self.ChatWith(who)
                except Exception:
                    self.ChatWith(who)
                editbox = self.ChatBox.EditControl(Name=who)
            else:
                editbox = self.ChatBox.EditControl()
            editbox.SendKeys('{Ctrl}a', waitTime=0)
            t0 = time.time()
            while True:
                if time.time() - t0 > 10:
                    raise TimeoutError(f'发送文件超时 --> {filelist}')
                SetClipboardFiles(filelist)
                time.sleep(0.2)
                editbox.SendKeys('{Ctrl}v')
                if editbox.GetValuePattern().Value:
                    break
            editbox.SendKeys('{Enter}')
            return True
        else:
            Warnings.lightred('所有文件都无法成功发送', stacklevel=2)
            return False
            
    def GetAllMessage(self, savepic=False, n=0):
        '''获取当前窗口中加载的所有聊天记录
        
        Args:
            savepic (bool): 是否自动保存聊天图片
            
        Returns:
            list: 聊天记录信息
        '''
        MsgItems = self.C_MsgList.GetChildren()
        msgs = self._getmsgs(MsgItems, savepic)
        return msgs
    
    def LoadMoreMessage(self):
        """加载当前聊天页面更多聊天信息
        
        Returns:
            bool: 是否成功加载更多聊天信息
        """
        loadmore = self.C_MsgList.GetChildren()[0]
        loadmore_top = loadmore.BoundingRectangle.top
        top = self.C_MsgList.BoundingRectangle.top
        while True:
            if loadmore.BoundingRectangle.top > top or loadmore.Name == '':
                isload = True
                break
            else:
                self.C_MsgList.WheelUp(wheelTimes=10, waitTime=0.1)
                if loadmore.BoundingRectangle.top == loadmore_top:
                    isload = False
                    break
                else:
                    loadmore_top = loadmore.BoundingRectangle.top
        self.C_MsgList.WheelUp(wheelTimes=1, waitTime=0.1)
        return isload
    
    def CurrentChat(self):
        '''获取当前聊天对象名'''
        uia.SetGlobalSearchTimeout(1)
        try:
            currentname = self.ChatBox.TextControl(searchDepth=15).Name
            return currentname
        except Exception:
            return None
        finally:
            uia.SetGlobalSearchTimeout(10)

    def GetNewFriends(self):
        """获取新的好友申请列表
        
        Returns:
            list: 新的好友申请列表，元素为NewFriendsElement对象，可直接调用Accept方法

        Example:
            >>> wx = WeChat()
            >>> newfriends = wx.GetNewFriends()
            >>> tags = ['标签1', '标签2']
            >>> for friend in newfriends:
            >>>     remark = f'备注{friend.name}'
            >>>     friend.Accept(remark=remark, tags=tags)  # 接受好友请求，并设置备注和标签
        """
        self._show()
        self.SwitchToContact()
        self.SessionBox.ButtonControl(Name='ContactListItem').Click(simulateMove=False)
        NewFriendsList = [NewFriendsElement(i, self) for i in self.ChatBox.ListControl(Name='新的朋友').GetChildren()]
        AcceptableNewFriendsList = [i for i in NewFriendsList if i.acceptable]
        print(f'获取到 {len(AcceptableNewFriendsList)} 条新的好友申请')
        return AcceptableNewFriendsList
    
    def OpenGroupReader(self, who):
        """绑定独立群窗口。只在首次创建时操作主窗口，后续读取不切换前台。"""
        window = uia.WindowControl(searchDepth=1, ClassName='ChatWnd', Name=who)
        create = not window.Exists(maxSearchSeconds=0.1)
        restore_minimized = create and win32gui.IsIconic(self.HWND)
        try:
            if create:
                if self.ChatWith(who, notfound='raise') != who:
                    raise TargetNotFoundError('群名未精确匹配')
                # 单击会话可能已唤起拆出的群窗口，此时主窗口不再显示该群。
                if not window.Exists(maxSearchSeconds=0.3):
                    item = self._find_session_item(who)
                    if not item:
                        raise TargetNotFoundError('找不到目标会话')
                    item.DoubleClick(simulateMove=False)
                    if not window.Exists(maxSearchSeconds=2):
                        raise TargetNotFoundError('独立群窗口未打开')
        finally:
            if restore_minimized:
                try:
                    self.ChatWith(self._lang('文件传输助手'))
                finally:
                    win32gui.ShowWindow(self.HWND, win32con.SW_SHOWMINNOACTIVE)

        # 主窗口收起后再检查独立窗口，避免微信连带最小化群聊。
        chat = ChatWnd(who, self.language, start_at_end=True)
        if chat.lastmsgid is None:
            raise RuntimeError('尚未加载群消息，稍后再建立读取起点')
        self.group_readers[who] = chat

    def AddListenChat(self, who, savepic=False):
        """添加监听对象
        
        Args:
            who (str): 要监听的聊天对象名
            savepic (bool, optional): 是否自动保存聊天图片，只针对该聊天对象有效
        """
        exists = uia.WindowControl(searchDepth=1, ClassName='ChatWnd', Name=who).Exists(maxSearchSeconds=0.1)
        if not exists:
            self.ChatWith(who)
            self.SessionBox.ListItemControl(Name=who).DoubleClick(simulateMove=False)
        self.listen[who] = ChatWnd(who, self.language)
        self.listen[who].savepic = savepic

    def GetListenMessage(self):
        """获取监听对象的新消息"""
        msgs = {}
        for who in self.listen:
            chat = self.listen[who]
            chat._show()
            msg = chat.GetNewMessage(savepic=chat.savepic)
            # if [i for i in msg if i[0] != 'Self']:
            if msg:
                msgs[chat] = msg
        return msgs

    def SwitchToContact(self):
        """切换到通讯录页面"""
        self._show()
        self.A_ContactsIcon.Click(simulateMove=False)

    def SwitchToChat(self):
        """切换到聊天页面"""
        self._show()
        self.A_ChatIcon.Click(simulateMove=False)

    # def DownloadFiles(self, who, amount=1):
    #     """切换到聊天文件页面
        
    #     Args:
    #         who (str): 要下载文件的聊天对象名
    #         amount (int): 要下载的文件数量
    #     """
    #     self._show()
    #     self.A_FilesIcon.Click(simulateMove=False)
    #     files = WeChatFiles()
    #     files.ChatWithFile(who)
    #     files.DownloadFiles(who, amount)
    #     files.Close()

    def GetGroupMembers(self):
        """获取当前聊天群成员

        Returns:
            list: 当前聊天群成员列表
        """
        ele = self.ChatBox.PaneControl(searchDepth=7, foundIndex=6).ButtonControl(Name='聊天信息')
        try:
            uia.SetGlobalSearchTimeout(1)
            rect = ele.BoundingRectangle
            Click(rect)
        except Exception:
            return
        finally:
            uia.SetGlobalSearchTimeout(10)
        roominfoWnd = self.UiaAPI.WindowControl(ClassName='SessionChatRoomDetailWnd', searchDepth=1)
        more = roominfoWnd.ButtonControl(Name='查看更多', searchDepth=8)
        try:
            uia.SetGlobalSearchTimeout(1)
            rect = more.BoundingRectangle
            Click(rect)
        except Exception:
            pass
        finally:
            uia.SetGlobalSearchTimeout(10)
        members = [i.Name for i in roominfoWnd.ListControl(Name='聊天成员').GetChildren()]
        while members[-1] in ['添加', '移出']:
            members = members[:-1]
        roominfoWnd.SendKeys('{Esc}')
        return members

    def GetAllFriends(self, keywords=None):
        """获取所有好友列表
        注：
            1. 该方法运行时间取决于好友数量，约每秒6~8个好友的速度
            2. 该方法未经过大量测试，可能存在未知问题，如有问题请微信群内反馈
        
        Args:
            keywords (str, optional): 搜索关键词，只返回包含关键词的好友列表
            
        Returns:
            list: 所有好友列表
        """
        self._show()
        self.SwitchToContact()
        self.SessionBox.ListControl(Name="联系人").ButtonControl(Name="通讯录管理").Click(simulateMove=False)
        contactwnd = ContactWnd()
        if keywords:
            contactwnd.Search(keywords)
        friends = contactwnd.GetAllFriends()
        contactwnd.Close()
        self.SwitchToChat()
        return friends
    
class WeChatFiles:
    def __init__(self, language='cn') -> None:
        self.language = language
        self.api = uia.WindowControl(ClassName='FileListMgrWnd', searchDepth=1)
        MainControl3 = [i for i in self.api.GetChildren() if not i.ClassName][0]
        self.FileBox ,self.Search ,self.SessionBox = MainControl3.GetChildren()

        self.allfiles = self.SessionBox.ButtonControl(Name=self._lang('全部'))
        self.recentfiles = self.SessionBox.ButtonControl(Name=self._lang('最近使用'))
        self.whofiles = self.SessionBox.ButtonControl(Name=self._lang('发送者'))
        self.chatfiles = self.SessionBox.ButtonControl(Name=self._lang('聊天'))
        self.typefiles = self.SessionBox.ButtonControl(Name=self._lang('类型'))

    def GetSessionName(self, SessionItem):
        """获取聊天对象的名字

        Args:
            SessionItem (uiautomation.ListItemControl): 聊天对象控件

        Returns:
            sessionname (str): 聊天对象名
        """
        return SessionItem.Name

    def GetSessionList(self, reset=False):
        """获取当前聊天列表中的所有聊天对象的名字

        Args:
            reset (bool): 是否重置SessionItemList

        Returns:
            session_names (list): 对象名称列表
        """
        self.SessionItem = self.SessionBox.ListControl(Name='',searchDepth=3).GetChildren()
        if reset:
            self.SessionItemList = []
        session_names = []
        for i in range(len(self.SessionItem)):
            session_names.append(self.GetSessionName(self.SessionItem[i]))

        return session_names

    def __repr__(self) -> str:
        return f"<wxauto WeChat Image at {hex(id(self))}>"

    def _lang(self, text):
        return FILE_LANGUAGE[text][self.language]

    def _show(self):
        HWND = FindWindow(classname='ImagePreviewWnd')
        win32gui.ShowWindow(HWND, 1)
        self.api.SwitchToThisWindow()

    def ChatWithFile(self, who):
        '''打开某个聊天会话

        Args:
            who ( str ): 要打开的聊天框好友名。

        Returns:
            chatname ( str ): 打开的聊天框的名字。
        '''
        self._show()
        self.chatfiles.Click(simulateMove=False)
        sessiondict = self.GetSessionList(True)

        if who in sessiondict:
            # 直接点击已存在的聊天框
            self.SessionBox.ListItemControl(Name=who).Click(simulateMove=False)
            return who
        else:
            # 如果聊天框不在列表中，则抛出异常
            raise TargetNotFoundError(f'未查询到目标：{who}')

    def DownloadFiles(self, who, amount, deadline=None, size=None):
        '''开始下载文件

        Args:
            who ( str )：聊天名称
            amount ( num )：下载的文件数量限制。
            deadline ( str )：截止日期限制。
            size ( str )：文件大小限制。

        Returns:
            result ( bool )：下载是否成功

        '''
        self._show()
        itemlist = self.GetSessionList()
        if who in itemlist:
            self.item = self.SessionBox.ListItemControl(Name=who)
            self.item.Click(simulateMove=False)
        else:
            print(f'未查询到目标：{who}')
        itemfileslist = []

        item = self.SessionBox.ListControl(Name='', searchDepth=7).GetParentControl()
        item = item.GetNextSiblingControl()
        item = item.ListControl(Name='', searchDepth=5).GetChildren()
        del item[0]

        for i in range(amount):
            try:

                itemfileslist.append(item[i].Name)
                self.itemfiles = item[i]
                self.itemfiles.Click()
                time.sleep(0.5)
            except Exception:
                pass

    def Close(self):
        self._show()
        self.api.SendKeys('{Esc}')
