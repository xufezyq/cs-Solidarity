"""Bot、Agent 与 Web 共用。只处理日志副本，不改请求和聊天数据。"""
import logging
import os
import re
from urllib.parse import quote, quote_plus


_FIELDS = (
    r"(?:[\w-]+[_-])?(?:api[ _-]?key|key|token|secret|password(?:_hash)?|passwd|pwd|signature|"
    r"auth|authcode|authorization|cookie|session[_-]?id|steam[ _-]?ids?|steamidkey|knowncode|uid)"
    r"|accessToken|refreshToken|pwasteamid|mySteamId|(?:登录|初始|管理员)?密码|(?:API[ ]*)?密钥|(?:连接)?令牌(?:（自动）)?"
)
_QUERY = re.compile(rf"""([?&](?:{_FIELDS})=)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^&\s"'<>]*)""", re.I)
# 兼容 urllib3、httpcore 的 bytes 元组、字典、JSON、环境变量与普通文本。
_FIELD = re.compile(
    rf"""((?<![\w?&-])(?:b?["'])?(?:{_FIELDS})["']?[ \t]*(?:[:：=]|,[ \t]*(?=b?["']))[ \t]*)"""
    r"""(?:(b?")(?:\\.|[^"\\\r\n])*"|(b?')(?:\\.|[^'\\\r\n])*'|[^\r\n]+)""", re.I
)
_AUTH = re.compile(r"(\b(?:Bearer|Basic)\s+)[^\s,'\"<>]+", re.I)
_USERINFO = re.compile(r"((?:https?|wss?|socks5h?)://)[^/\s@]+@", re.I)
_RAW_ID = re.compile(r"(?<!\d)7656\d{13}(?!\d)|\beyJ[\w-]+\.[\w-]+\.[\w-]+|\bsk-[\w-]{10,}")
_COMMAND = re.compile(r"""(--(?:token|password|api-key)(?:\s+|=))(?:"[^"]*"|'[^']*'|\S+)""", re.I)
_HTTP_DUMP = re.compile(r"(receive_response_headers\.complete|Request options:|\bHeaders\()[^\r\n]*", re.I)
_secrets = ()


def protect_values(*values):
    """有些异常只含凭据值，没有字段名。也匹配 URL 编码形式。"""
    global _secrets
    known = set(_secrets)
    for value in values:
        if isinstance(value, str) and len(value) >= 6:
            known.update((value, quote(value, safe=""), quote_plus(value)))
    _secrets = tuple(sorted(known, key=len, reverse=True))


def _mask_field(match):
    quote_mark = match[2] or match[3] or ""
    return match[1] + quote_mark + "***" + quote_mark[-1:]


def redact_log(text: str) -> str:
    text = _HTTP_DUMP.sub(r"\1 ***", text)
    text = _USERINFO.sub(r"\1***@", text)
    text = _QUERY.sub(r"\1***", text)
    text = _FIELD.sub(_mask_field, text)
    text = _AUTH.sub(r"\1***", text)
    text = _COMMAND.sub(r"\1***", text)
    text = _RAW_ID.sub("***", text)
    for value in _secrets:
        text = text.replace(value, "***")
    return text


class SafeFormatter(logging.Formatter):
    """参数插值和异常堆栈格式化后再脱敏，保留 Uvicorn 等已有格式。"""
    def __init__(self, *args, inner=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.inner = inner

    def format(self, record):
        line = self.inner.format(record) if self.inner else super().format(record)
        return redact_log(line)


def protect_logging():
    protect_values(*(os.getenv(name) for name in (
        "STEAM_API_KEY", "STEAM_ID", "PW_UID", "PW_TOKEN", "CS2_TOKEN", "TOKEN",
        "DEEPSEEK_API_KEY", "OPENCLAW_API_KEY", "OPENAI_API_KEY", "GOLD_API_KEY",
    )))
    # 网络库的调试输出可能包含完整请求、响应头和 WebSocket 帧。
    for name in ("httpcore", "httpx", "urllib3", "openai", "websockets", "uvicorn.asgi",
                 "hpack", "multipart", "python_multipart"):
        logger = logging.getLogger(name)
        logger.setLevel(max(logger.getEffectiveLevel(), logging.WARNING))
    for name in (None, "uvicorn", "uvicorn.access", "uvicorn.error"):
        for handler in logging.getLogger(name).handlers:
            if not isinstance(handler.formatter, SafeFormatter):
                handler.setFormatter(SafeFormatter(inner=handler.formatter))
