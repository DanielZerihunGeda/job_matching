"""Mask structured and free-text data before serialization or truncation."""

import hashlib
import hmac
import json
import re
from dataclasses import asdict, is_dataclass
from typing import Any

from pydantic import BaseModel


class DocumentText(str):
    """Only the untrusted document portion of a prompt gets the shorter limit."""


_FIELDS = {
    "email": "EMAIL",
    "emails": "EMAIL",
    "emailaddress": "EMAIL",
    "phone": "PHONE",
    "phones": "PHONE",
    "phonenumber": "PHONE",
    "mobile": "PHONE",
    "links": "URL",
    "link": "URL",
    "url": "URL",
    "urls": "URL",
    "website": "URL",
    "credentialurl": "URL",
    "linkedin": "URL",
    "github": "URL",
    "portfolio": "URL",
    "telegramid": "TELEGRAM",
    "telegram": "TELEGRAM",
    "telegramhandle": "TELEGRAM",
    "name": "NAME",
    "fullname": "NAME",
    "address": "ADDRESS",
    "authorization": "SECRET",
    "apikey": "SECRET",
    "password": "SECRET",
}
_CONTACT = re.compile(
    r"(?P<EMAIL>[\w.+%-]{1,128}@[\w.-]+\.[a-z]{2,})"
    r"|(?P<URL>\b(?:https?://|www\.|(?:[\w-]+\.)+(?:com|net|org|io|dev|me|co|et)\b)[^\s<>\"']*)"
    r"|(?P<TELEGRAM>@[\w]+|\btelegram[ _-]*(?:user[ _-]*)?(?:id)?[ :=#]*-?\d+)"
    r"|(?P<PHONE>(?<![\w-])\+?\(?(?:\d[() .-]*){6,18}\d(?![\w-]))",
    re.IGNORECASE,
)
_MAX_BYTES = 32 * 1024


def _truncate(masked: str, original: str, limit: int) -> str:
    digest = hashlib.sha256(original.encode()).hexdigest()
    return (
        masked[:limit]
        + f"…[truncated {limit} of {len(original)} chars, sha256={digest}]"
    )


class Privacy:
    def __init__(self, key: bytes, trace_id: int):
        self.key = key
        self.prefix = trace_id.to_bytes(16, "big")
        self.name: re.Pattern[str] | None = None

    def register_name(self, name: str) -> None:
        if name.strip():
            self.name = re.compile(re.escape(name.strip()), re.IGNORECASE)

    def _placeholder(self, kind: str, value: str) -> str:
        normalized = value.strip().casefold()
        if kind == "PHONE" or (kind == "TELEGRAM" and not normalized.startswith("@")):
            normalized = re.sub(r"\D", "", normalized)
        digest = hmac.digest(self.key, self.prefix + normalized.encode(), "sha256")
        return f"[{kind}_{digest.hex()[:10]}]"

    def _text(self, value: str) -> str:
        masked = _CONTACT.sub(
            lambda m: self._placeholder(str(m.lastgroup), m[0]), value
        )
        if self.name:
            masked = self.name.sub(lambda m: self._placeholder("NAME", m[0]), masked)
        if isinstance(value, DocumentText) and (
            len(value) > 2000 or len(masked) > 2000
        ):
            return _truncate(masked, value, min(2000, len(masked)))
        return masked

    def _mask(self, value: Any, kind: str | None = None) -> Any:
        if isinstance(value, BaseModel):
            value = value.model_dump(mode="json")
        elif is_dataclass(value) and not isinstance(value, type):
            value = asdict(value)
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                field = str(key).replace("_", "").casefold()
                if field in {"embedding", "embeddings", "vector", "vectors"}:
                    continue
                result[self._text(str(key))] = self._mask(
                    item, kind or _FIELDS.get(field)
                )
            return result
        if isinstance(value, (list, tuple)):
            return [self._mask(item, kind) for item in value]
        if value is None:
            return None
        if kind:
            return self._placeholder(kind, str(value))
        if isinstance(value, (bool, int, float)):
            return value
        return (
            self._text(str(value)) if not isinstance(value, str) else self._text(value)
        )

    def __call__(self, value: object) -> str:
        encoded = json.dumps(
            self._mask(value), ensure_ascii=False, separators=(",", ":")
        )
        data = encoded.encode()
        if len(data) <= _MAX_BYTES:
            return encoded
        prefix = data[: _MAX_BYTES - 150].decode(errors="ignore")
        return _truncate(encoded, encoded, len(prefix))
