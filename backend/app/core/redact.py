"""日志脱敏：任何已登记的密钥只保留前 4 位与后 4 位。"""
from __future__ import annotations

import logging
import re
from typing import Set

_PATTERNS = (
    re.compile(r'("(?:api_key|secret_key|passphrase)"\s*:\s*")(.{4})[^"]+(")'),
    re.compile(r'((?:OK-ACCESS-KEY|OK-ACCESS-SIGN|OK-ACCESS-PASSPHRASE)[=:]\s*)(\S{8,})'),
)


def _mask(value: str) -> str:
    if len(value) < 12:
        return "*" * max(len(value), 4)
    return f"{value[:4]}****{value[-4:]}"


class SecretRedactFilter(logging.Filter):
    def __init__(self) -> None:
        super().__init__()
        self._secrets: Set[str] = set()

    def register(self, value: str) -> None:
        if value and len(value) >= 8:
            self._secrets.add(value)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        original = message
        message = self.redact(message)
        if message != original:
            record.msg = message
            record.args = ()
        return True

    def redact(self, text: str) -> str:
        """对任意文本做与日志一致的脱敏（诊断包、crash.log 复用）。"""
        message = text
        for secret in self._secrets:
            if secret in message:
                message = message.replace(secret, _mask(secret))
        for pattern in _PATTERNS:
            def _replace(match):
                if (match.lastindex or 0) >= 3:
                    return match.group(1) + match.group(2) + "****" + match.group(3)
                return match.group(1) + _mask(match.group(2))
            message = pattern.sub(_replace, message)
        return message


redact_filter = SecretRedactFilter()


def redact_text(text: str) -> str:
    """模块级脱敏入口，供诊断包等非日志路径使用。"""
    return redact_filter.redact(text)
