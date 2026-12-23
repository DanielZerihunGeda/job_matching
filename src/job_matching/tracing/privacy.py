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
    "address": "ADDRESS",
    "authorization": "SECRET",
    "apikey": "SECRET",
    "password": "SECRET",
}
_CONTACT = re.compile(
    r"(?P<EMAIL>(?<![\w.+%-])[\w.+%-]+@[\w.-]+\.[a-z]{2,})"
    r"|(?P<URL>\b(?:https?://|www\.|(?:[\w-]{1,63}\.){1,10}(?:[a-z]{2,63}(?=/)|com|net|org|io|dev|me|co|et|design|test)\b)[^\s<>\"']*)"
    r"|(?P<TELEGRAM>(?<!\w)@[a-z]\w{4,}|\btelegram[ _-]*(?:user[ _-]*)?(?:id)?[\s:=#(]*-?\d+\)?)"
    r"|(?P<DATE>\b[12]\d{3}-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?\b"
    r"(?!-(?![12]\d{3}-\d{2}\b)\d))"
    r"|(?P<PHONE>(?<!\w)\+?\(?(?:\d[() .\t\u00a0\u202f‐‑–-]*){6,18}\d(?!\w))",
    re.IGNORECASE,
)
MAX_BYTES = 32 * 1024


def contains_contact(value: str) -> bool:
    """Keep dotted technology names searchable while excluding explicit contacts."""
    return any(
        match.lastgroup not in {"DATE","URL"}
        or (match.lastgroup == "URL" and ("/" in match[0] or match[0].lower().startswith("www.")))
        for match in _CONTACT.finditer(value)
    )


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

    def _contact(self, match: re.Match[str]) -> str:
        value = match[0]
        if match.lastgroup == "DATE":
            return value
        if match.lastgroup == "URL":
            url = value.rstrip(".,;:!?)")
            return self._placeholder("URL", url) + value[len(url) :]
        return self._placeholder(str(match.lastgroup), value)

    def _text(self, value: str) -> str:
        if re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", value, re.I):
            return value
        masked = _CONTACT.sub(self._contact, value)
        if self.name:
            masked = self.name.sub(lambda m: self._placeholder("NAME", m[0]), masked)
        if isinstance(value, DocumentText) and (
            len(value) > 2000 or len(masked) > 2000
        ):
            return _truncate(masked, value, min(2000, len(masked)))
        return masked

    def _mask(
        self, value: Any, kind: str | None = None, candidate: bool = False
    ) -> Any:
        if isinstance(value, BaseModel):
            candidate = candidate or type(value).__name__ in {
                "Candidate",
                "LLMCandidate",
                "SafeCandidate",
            }
            value = value.model_dump(mode="json")
        elif is_dataclass(value) and not isinstance(value, type):
            value = asdict(value)
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                field = str(key).replace("_", "").casefold()
                if field in {
                    "embedding",
                    "embeddings",
                    "vector",
                    "vectors",
                    "queryembedding",
                }:
                    continue
                result[self._text(str(key))] = self._mask(
                    item,
                    kind
                    or (
                        "NAME"
                        if candidate and field in {"name", "fullname"}
                        else _FIELDS.get(field)
                    ),
                    field == "candidate",
                )
            return result
        if isinstance(value, (list, tuple)):
            return [self._mask(item, kind, candidate) for item in value]
        if value is None:
            return None
        if kind:
            return self._placeholder(kind, str(value))
        if isinstance(value, (bool, int, float)):
            return value
        return (
            self._text(str(value)) if not isinstance(value, str) else self._text(value)
        )

    def __call__(self, value: object, field: str = "") -> str:
        field = field.replace("_", "").casefold()
        kind = "NAME" if field == "fullname" else _FIELDS.get(field)
        encoded = json.dumps(
            self._mask(value, kind, field == "candidate"),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        data = encoded.encode()
        if len(data) <= MAX_BYTES:
            return encoded
        # Keep the marker readable and the capped value valid JSON, including
        # when quotes, backslashes or multibyte characters straddle the cap.
        prefix = data[: MAX_BYTES - 150].decode(errors="ignore")
        while (
            excess := len(json.dumps(prefix, ensure_ascii=False).encode())
            - (MAX_BYTES - 150)
        ) > 0:
            prefix = prefix[: -max(1, excess // 2)]
        return json.dumps(_truncate(encoded, encoded, len(prefix)), ensure_ascii=False)
