import asyncio
import logging
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

from agent.handler import AgentHandler
from agent.watcher import LogWatcher
from shared import log_security
from shared.log_security import SafeFormatter, protect_values, redact_log
from shared.protocol import make_push
from web.bridge import AgentBridge


class LogSecurity(unittest.TestCase):
    def test_request_log_keeps_status_but_hides_steam_query_parameters(self):
        record = logging.LogRecord("urllib3.connectionpool", logging.DEBUG, "", 0,
                                   "GET %s HTTP/1.1 %d", ("/path?key=dummy&steamids=A%2CB", 200), None)
        self.assertEqual(SafeFormatter().format(record), "GET /path?key=***&steamids=*** HTTP/1.1 200")

    def test_request_fields_headers_and_credentials(self):
        for sample in [
            "/GetPlayerSummaries/?key=dummy&steamids=dummy%2Cdummy",
            "GET /ws/logs?token=dummy&access_token=dummy&api_key=dummy",
            "GET /?steamidkey=dummy&knowncode=dummy&signature=dummy",
            "Authorization: Bearer dummy",
            'POST /?password="dummy with spaces"&secret=dummy',
            'API Key: dummy',
            '--token=dummy',
            '{"password_hash": "dummy"}',
            "Cookie: a=dummy; b=dummy",
            """{'Authorization': 'Basic dummy', 'X-API-Key': 'dummy', 'pw_token': 'dummy'}""",
            '{"password":"dummy with spaces", "secret":"dummy", "bearer_auth":"dummy"}',
            "[(b'Set-Cookie', b'auth=dummy; Path=/'), (b'Msh-Uid', b'dummy')]",
            "receive_response_headers.complete return_value=(200, [(b'x-private', b'dummy')])",
            "Request options: {'json_data': 'dummy'}",
            "HTTP Response Headers({'private': 'dummy'})",
            "https://dummy:dummy@host.invalid/path",
            "python -m agent.client --token dummy --debug",
            "Agent 连接令牌（自动）: dummy",
            "密码:   dummy",
        ]:
            with self.subTest(sample=sample):
                redacted = redact_log(sample)
                self.assertNotIn("dummy", redacted)
                self.assertEqual(redact_log(redacted), redacted)
        self.assertEqual(redact_log("user/76561198000000000"), "user/***")
        self.assertEqual(redact_log("[Steam检测] 返回 18 个账号，查询耗时 2.3 秒"),
                         "[Steam检测] 返回 18 个账号，查询耗时 2.3 秒")

    def test_formatted_traceback_and_encoded_values(self):
        with patch.object(log_security, "_secrets", ()):
            protect_values("dummy +pass")
            try:
                raise RuntimeError("https://host.invalid/?key=hidden&limit=20")
            except RuntimeError:
                record = logging.LogRecord("test", logging.ERROR, "", 0,
                                           "failed %s %s", ("dummy +pass", "dummy+%2Bpass"), sys.exc_info())
            text = SafeFormatter().format(record)
            self.assertIn("RuntimeError", text)
            self.assertIn("limit=20", text)
            self.assertNotIn("dummy", text)
            self.assertNotIn("hidden", text)
            self.assertEqual(record.args[0], "dummy +pass")

    def test_history_filtered_before_search_and_overview(self):
        with tempfile.TemporaryDirectory() as root:
            agent = AgentHandler.__new__(AgentHandler)
            agent.root_dir = Path(root)
            agent.pid_file = Path(root) / ".bot.pid"
            path = Path(root) / "logs" / datetime.now().strftime("%Y-%m-%d.log")
            path.parent.mkdir()
            path.write_text("GET /?key=dummy HTTP/1.1 200\n", encoding="utf8")
            self.assertEqual(agent._log_read({"keyword": "dummy"})["data"]["total"], 0)
            self.assertNotIn("dummy", agent._log_read({})["data"]["lines"][0])
            self.assertNotIn("dummy", agent._status_overview({})["data"]["recent_logs"][0])
            self.assertIn("dummy", path.read_text(encoding="utf8"))

    def test_stream_waits_for_complete_line_and_only_broadcasts_logs(self):
        async def check(root):
            path = Path(root) / "test.log"
            watcher = LogWatcher(root, AsyncMock())
            watcher._current_file = path
            path.write_bytes(b"GET /?token=dum")
            await watcher._check_new_content()
            watcher.push_callback.assert_not_awaited()
            with path.open("ab") as out:
                out.write(b"my HTTP/1.1 200\r\n")
            await watcher._check_new_content()
            watcher.push_callback.assert_awaited_once()
            self.assertEqual(watcher.push_callback.await_args.args[1]["line"], "GET /?token=*** HTTP/1.1 200")
            bridge = AgentBridge()
            logs, chat = AsyncMock(), AsyncMock()
            bridge.subscribe_logs(logs)
            bridge.subscribe_chat(chat)
            await bridge.handle_agent_message(make_push("chat.message", {"content": "private"}))
            await bridge.handle_agent_message(make_push("file.chunk", {"chunk": "private"}))
            logs.send_text.assert_not_awaited()
            chat.send_text.assert_awaited_once()
            await bridge.handle_agent_message(make_push("log.new", {"line": "token=dummy"}))
            logs.send_text.assert_awaited_once()
            self.assertNotIn("dummy", logs.send_text.await_args.args[0])

        with tempfile.TemporaryDirectory() as root:
            asyncio.run(check(root))
