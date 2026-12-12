import queue
import threading
import unittest
from unittest.mock import Mock, patch

import core


class MainLoopTests(unittest.TestCase):
    def test_idle_start_then_receive_batched_notification(self):
        with patch.object(core, "check_maintenance", create=True):
            import main

        # 用真实主循环依次跑过空闲、收到提醒、等待合并、到期收取。隔离微信和后台线程。
        instances = [("dummy", object())]
        clock = Mock()
        clock.time.side_effect = [100, 102, 120, 132, KeyboardInterrupt]
        clock.monotonic.side_effect = [100, 102, 120, 132]
        flash = Mock(side_effect=[False, True])
        received_at = []
        api = Mock()
        api.take_pre_caught_messages.return_value = {}
        gui = Mock()
        gui.IsIconic.return_value = True
        with patch.multiple(
            main, wechat_instance=api, win32gui=gui, time=clock,
            cs2_recording=threading.Event(), web_msg_queue=queue.Queue(), api_send_queue=queue.Queue(),
            MOCK_SEND=False, ENABLE_RECEIVE=True, ENABLE_FLASH_DETECT=True, RECEIVE_BATCH_SECONDS=30,
            is_maintenance_time=Mock(return_value=False), random_poll_interval=Mock(return_value=2),
            human_action_delay=Mock(), human_delay=Mock(), random_human_pause=Mock(),
            minimize_wechat=Mock(), restore_wechat=Mock(), detect_flash=flash,
            process_receive_messages=lambda _: received_at.append(clock.time.call_count),
        ):
            main.start_instances(instances)

        self.assertEqual(flash.call_count, 2)
        self.assertEqual(received_at, [4])  # 第四轮才到 132 秒，距提醒恰好 30 秒。
