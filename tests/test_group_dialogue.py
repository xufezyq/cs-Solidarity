import sys
import threading
import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from instances.kori_chat import KoriChatInstance


class GroupDialogueTests(unittest.TestCase):
    def setUp(self):
        self.bot = KoriChatInstance({"group_chat_config": [
            {"groupName": "group", "replyMode": "random",
             "replyProbability": 0.1, "replyCooldownSeconds": 300, "conversationSeconds": 120},
            {"groupName": "other", "replyMode": "at_only"},
        ]})
        self.config = SimpleNamespace(avatar="avatars/MONO", triggers=["莫诺"], enable_at_trigger=True)
        self.dialogue = self.bot._dialogues["group"]

    def candidate(self, text, sender="Alice"):
        return self.bot._group_candidate("group", sender, text, self.config)

    def test_mentions_and_random_cooldown(self):
        with patch("instances.kori_chat.random.random", side_effect=[0.8, 0.01, 0.05]), \
                patch("instances.kori_chat.time.monotonic", return_value=100) as clock:
            for text in ("@Bob 你看莫诺", "「Bob：在吗」\n我在", "/help", "[图片]"):
                self.assertIsNone(self.candidate(text))
            self.assertIsNone(self.candidate("路过"))
            self.assertEqual(self.candidate("有空吗"), ("有空吗", None))
            clock.return_value = 399
            self.assertIsNone(self.candidate("还在吗"))
            self.assertEqual(self.candidate("@MONO\u2005在吗"), ("在吗", None))
            self.assertEqual(self.candidate("@MONO"), ("@MONO", None))
            self.assertEqual(self.candidate("莫诺"), ("莫诺", None))
            self.assertEqual(self.candidate("「莫诺：等会」\n那几点"), ("那几点", None))
            clock.return_value = 400
            self.assertEqual(self.candidate("过会开吗"), ("过会开吗", None))

    def test_followup_requires_current_speaker_turn_and_positive_verdict(self):
        llm = Mock()
        with patch("instances.group_dialogue.time.monotonic", return_value=20) as clock:
            self.dialogue.remember("Alice", "几点开", "八点")
            self.assertIsNone(self.candidate("那明天呢", sender="Bob"))
            text, turn = self.candidate("那明天呢")
            llm.chat.side_effect = ["YES", "NO", "不确定", TimeoutError()]
            self.assertTrue(self.dialogue.is_followup(llm, turn, text))
            for _ in range(3):
                self.assertFalse(self.dialogue.is_followup(llm, turn, text))
            clock.return_value = 140
            self.assertFalse(self.dialogue.is_followup(llm, turn, text))
            self.assertEqual(llm.chat.call_count, 4)

    def test_superseded_decision_is_discarded(self):
        self.dialogue.remember("Alice", "几点", "八点")
        turn = self.dialogue.recent_turn()

        def next_speaker(*args, **kwargs):
            self.dialogue.remember("Bob", "周末呢", "九点")
            return "YES"

        llm = Mock()
        llm.chat.side_effect = next_speaker
        self.assertFalse(self.dialogue.is_followup(llm, turn, "还有谁"))

    def make_handler(self):
        # 走实际的合并队列与回复逻辑，隔离数据库、模型、定时器和微信。
        deps = {name: Mock() for name in (
            "src.services.database", "src.services.ai.llm_service",
            "src.services.ai.network_search_service", "modules.recognition", "src.handlers.debug")}
        deps["data.config"] = SimpleNamespace(config=None, WEBLENS_ENABLED=False, NETWORK_SEARCH_ENABLED=False,
                                              MAX_GROUPS=10)
        deps["emoji"] = SimpleNamespace(emojize=str, demojize=str)
        with patch.dict(sys.modules, deps):
            from src.handlers.message import MessageHandler
            from modules.memory.memory_service import MemoryService
        handler = MessageHandler.__new__(MessageHandler)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        handler.root_dir = directory.name
        handler._random_groups = {"group", "group_two"}
        handler.QUEUE_TIMEOUT = 0
        handler.queue_lock = threading.Lock()
        handler.message_queues, handler.queue_timers = {}, {}
        handler.current_avatar, handler.prompt_content = "MONO", ""
        handler.emoji_handler = Mock()
        handler.emoji_handler.extract_emotion_tags.return_value = []
        handler.remind_request_recognitor = Mock()
        handler.remind_request_recognitor.recognize.return_value = "NOT_TIME_RELATED"
        handler.deepseek = Mock()
        handler.deepseek.chat_contexts = {}
        handler.memory_service = MemoryService(directory.name, "", "", "", 100, 0)
        handler.memory_service.llm_client = SimpleNamespace(config={"max_groups": 10})
        return handler

    def test_interleaved_members_use_separate_history_memory_and_mentions(self):
        handler = self.make_handler()
        memory = handler.memory_service
        alice = handler._conversation_id("group", "Alice", True)
        bob = handler._conversation_id("group", "Bob", True)
        self.assertNotEqual(alice, bob)
        self.assertNotEqual(alice, handler._conversation_id("group_two", "Alice", True))
        self.assertNotEqual(handler._get_queue_key("group_two", "Alice", True),
                            handler._get_queue_key("group", "two_Alice", True))
        self.assertEqual(handler._conversation_id("Alice", "Alice", False), "Alice")
        self.assertEqual(handler._conversation_id("other", "Bob", True), "other")
        self.assertRegex(handler._conversation_id("group", "A:/B?", True), r"^member_[a-f0-9]+$")

        memory.add_conversation("MONO", "旧的混合记录", "旧回答", "group")
        memory.get_core_memory = Mock(wraps=memory.get_core_memory)
        handler.deepseek.get_response.side_effect = ["@Alice 八点", "@Bob，九点$@Bob 一起", "可以"]
        with (patch("threading.Timer"), patch("threading.Thread") as thread,
              patch("core.wechat_instance.send_message") as single,
              patch("core.wechat_instance.send_messages") as batch):
            # 同批入队，反序生成。同步执行保存回调，再模拟重启时读取历史。
            thread.side_effect = lambda target, args: SimpleNamespace(start=lambda: target(*args))

            def enqueue(sender, text):
                handler._add_to_message_queue(text, "group", sender, sender, True, False, self.dialogue)

            def process(sender):
                handler._process_message_queue(handler._get_queue_key("group", sender, True))

            enqueue("Alice", "明天几点")
            enqueue("Bob", "今晚几点")
            enqueue("Alice", "一起吗")
            process("Bob")
            process("Alice")
            self.assertEqual(single.call_args.args, ("八点", "group"))
            self.assertEqual(single.call_args.kwargs["at"], ["Bob"])
            self.assertEqual(batch.call_args.args, (["九点", "一起"], "group"))
            self.assertEqual(batch.call_args.kwargs["at"], ["Alice"])
            history = memory.get_recent_context("MONO", bob)
            self.assertEqual(history, [{"role": "user", "content": "[群聊消息] Bob: 今晚几点"},
                                       {"role": "assistant", "content": "八点"}])
            self.assertEqual(memory.get_recent_context("MONO", alice)[0]["content"],
                             "[群聊消息] Alice: 明天几点；一起吗")
            self.assertEqual(len(memory.get_recent_context("MONO", "group")), 2)
            handler.deepseek.chat_contexts.clear()
            enqueue("Bob", "晚一点呢")
            process("Bob")
            requests = [c.kwargs for c in handler.deepseek.get_response.call_args_list]
            self.assertEqual([r["user_id"] for r in requests], [bob, alice, bob])
            self.assertEqual([r["previous_context"] for r in requests], [[], [], history])
            self.assertIn("当前发言人是 Alice", requests[1]["system_prompt"])
            self.assertNotIn("Bob", requests[1]["system_prompt"])
            self.assertEqual([c.kwargs["user_id"] for c in memory.get_core_memory.call_args_list],
                             [bob, alice, bob])

    def test_random_group_without_sender_never_falls_through_to_private_chat(self):
        self.bot._initialized = True
        self.bot._message_handler = Mock()
        for msg in ("在吗", ("group", "在吗"), ("", "在吗"), (None, "在吗")):
            self.bot.handle_message("group", msg)
        self.bot._message_handler.handle_user_message.assert_not_called()

    def test_random_then_same_sender_followup_refreshes_only_on_submit(self):
        handler = self.make_handler()
        handler.get_api_response = Mock(side_effect=["八点", "明天$九点"])
        handler.deepseek.chat.side_effect = ["YES", "NO"]

        def receive(text):
            content, turn = self.candidate(text)
            handler._add_to_message_queue(content, "group", "Alice", "Alice", True, False,
                                          self.dialogue, turn)
            handler._process_message_queue(handler._get_queue_key("group", "Alice", True))

        with (patch("threading.Timer"), patch("threading.Thread"),
              patch("core.wechat_instance.send_message") as single,
              patch("core.wechat_instance.send_messages") as batch,
              patch("instances.kori_chat.random.random", return_value=0.09) as draw,
              patch("instances.group_dialogue.time.monotonic", return_value=0) as clock):
            receive("今晚几点开")
            self.assertIsNone(self.dialogue.recent_turn())
            clock.return_value = 30
            single.call_args.kwargs["on_sent"]("八点")
            clock.return_value = 140
            receive("那明天呢")
            self.assertEqual(batch.call_args.args[0], ["明天", "九点"])
            self.assertEqual(self.dialogue.recent_turn().answer, "八点")
            batch.call_args.kwargs["on_sent"]("明天\n九点")
            clock.return_value = 200
            self.assertIsNone(self.candidate("还有谁", sender="Bob"))
            receive("大家想吃什么")
            self.assertEqual(handler.deepseek.chat.call_count, 2)
            self.assertEqual(handler.get_api_response.call_count, 2)
            clock.return_value = 260
            self.assertIsNone(self.dialogue.recent_turn())
            self.assertIsNone(self.candidate("路过"))
            draw.assert_called_once_with()
