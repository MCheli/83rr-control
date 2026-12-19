"""Log lines from OpenSearch for the control connector (control_logs_search /
control_logs_tail / control_logs_sources).

control_logs only counts errors and warnings. These read the lines themselves, from
both log families Fluent Bit writes (MCheli/homelab-k8s apps/fluent-bit):

- logs-homelab-*: k3s pods, the remaining Docker containers, Plex, Seafile, fail2ban.
- logs-host-*: the R630's own script and cron log files (backup.log and the other
  logs in mcheli's home, /data/backup-status, the AI Context jobs, the Let's Encrypt
  renewal, host-apply). container_name is "host-<file>", e.g. host-backup.

Every request is a `_search` (the cluster has no auth; OpenSearchSource refuses
nothing else). Lines are redacted before they leave (tokens, passwords, keys,
credentials in URLs), cut to MAX_LINE characters, and a whole answer stops at
MAX_CHARS characters of lines.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

INDEX = "logs-homelab-*,logs-host-*"
MAX_LINE = 2000
MAX_CHARS = 150_000
SEARCH_LIMIT = 200
TAIL_LIMIT = 500
MAX_SINCE_DAYS = 90
FIELDS = ["@timestamp", "log", "msg", "level", "container_name", "k8s_namespace", "k8s_pod",
          "log_file", "offset", "source"]

_SINCE = re.compile(r"^(\d{1,4})([mhd])$")
_NAME = re.compile(r"^[A-Za-z0-9_.@/:-]{1,200}$")
_UNIT_MINUTES = {"m": 1, "h": 60, "d": 1440}

REDACTED = "[REDACTED]"
_AUTH_SCHEMES = "bearer|basic|token|apikey|api-key"
# (pattern, replacement): keep the key or scheme so a reader still sees what it was.
_RULES: list[tuple[re.Pattern[str], str]] = [
    # PEM private keys, whole block (or the rest of the line if the block is cut).
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)",
                re.S), f"-----BEGIN PRIVATE KEY----- {REDACTED}"),
    # Authorization headers, plain or as a JSON field. A known one-word scheme (Bearer, Basic,
    # Token, ApiKey) stays and its credential goes. Anything else (a bare credential, Digest,
    # a signature with several parts, an unknown scheme) goes whole: the quoted value, or the
    # rest of the line, since nothing says which word is the credential.
    (re.compile(rf"(?i)\b(authorization\"?\s*[:=]\s*\"?(?:{_AUTH_SCHEMES})[ \t]+)[^\s\",;]+"),
     rf"\1{REDACTED}"),
    (re.compile(rf"(?i)\b(authorization\"?\s*[:=])"
                rf"(?!\s*\"?(?:{_AUTH_SCHEMES})[ \t]+{re.escape(REDACTED)})"
                rf"(\s*)(\"[^\"]*\"|[^\r\n]+)"),
     rf"\1\2{REDACTED}"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), rf"\1 {REDACTED}"),
    # Cookie and Set-Cookie headers: every pair, so the whole value (to the end of the line).
    (re.compile(r"(?i)\b((?:set-)?cookie\"?\s*[:=]\s*)(\"[^\"]*\"|[^\r\n]+)"),
     rf"\1{REDACTED}"),
    # Credentials inside URLs: scheme://user:secret@host
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@]+:)[^@\s/]+@"), rf"\1{REDACTED}@"),
    # key=value / key: value / "key": "value" for secret-looking keys.
    (re.compile(
        r"(?i)(\"?\b[A-Za-z0-9_.-]*(password|passwd|pwd|secret|token|api[_-]?key|apikey"
        r"|access[_-]?key|private[_-]?key|client[_-]?secret|session[_-]?id|cookie)"
        r"[A-Za-z0-9_.-]*\"?\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;&\"']+)"),
     rf"\1{REDACTED}"),
    # Well-known token shapes.
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), REDACTED),
    (re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b"), REDACTED),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), REDACTED),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), REDACTED),
    (re.compile(r"\btk_[A-Za-z0-9]{20,}\b"), REDACTED),
    (re.compile(r"\bops_[A-Za-z0-9_-]{20,}\b"), REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), REDACTED),
]


class LogQueryError(ValueError):
    """A parameter the log tools refuse."""


def redact(text: str) -> str:
    for pattern, repl in _RULES:
        text = pattern.sub(repl, text)
    return text


def since_range(since: str) -> str:
    """'30m' / '6h' / '7d' (at most 90 days) or an ISO 8601 time -> an OpenSearch gte."""
    since = (since or "").strip()
    m = _SINCE.match(since)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        if n <= 0 or n * _UNIT_MINUTES[unit] > MAX_SINCE_DAYS * 1440:
            raise LogQueryError(f"since must be between 1m and {MAX_SINCE_DAYS}d")
        return f"now-{n}{unit}"
    try:
        datetime.fromisoformat(since.replace("Z", "+00:00"))
    except ValueError:
        raise LogQueryError(
            "since must look like 30m, 6h or 7d, or be an ISO 8601 time") from None
    return since


def _name(value: str, what: str) -> str:
    value = (value or "").strip()
    if not _NAME.match(value):
        raise LogQueryError(f"{what} must be a plain name (letters, digits, - _ . / :)")
    return value


def _source_filter(source: str) -> dict:
    """One app or file: container_name, k8s namespace or the host file's path."""
    s = _name(source, "source")
    return {"bool": {"minimum_should_match": 1, "should": [
        {"term": {"container_name": s}},
        {"term": {"k8s_namespace": s}},
        {"term": {"log_file": s}},
    ]}}


def _levels(level: str | None) -> list[str] | None:
    if not level:
        return None
    lv = level.strip().upper()
    groups = {
        "ERROR": ["ERROR", "FATAL", "CRITICAL", "ALERT", "EMERG",
                  "error", "fatal", "critical"],
        "WARNING": ["WARNING", "WARN", "warning", "warn"],
        "INFO": ["INFO", "info", "NOTICE", "notice"],
        "DEBUG": ["DEBUG", "debug", "TRACE", "trace"],
    }
    if lv == "WARN":
        lv = "WARNING"
    if lv not in groups:
        raise LogQueryError("level must be error, warning, info or debug")
    out = list(groups[lv])
    if lv == "WARNING":  # "warning" means warnings and worse, like the page's counts
        out += groups["ERROR"]
    return out


def search_body(query: str | None, source: str | None, level: str | None, since: str,
                limit: int) -> dict:
    if not 1 <= limit <= SEARCH_LIMIT:
        raise LogQueryError(f"limit must be 1-{SEARCH_LIMIT}")
    filters: list[dict] = [{"range": {"@timestamp": {"gte": since_range(since)}}}]
    if source:
        filters.append(_source_filter(source))
    levels = _levels(level)
    if levels:
        filters.append({"terms": {"level": levels}})
    must: list[dict] = []
    if query and query.strip():
        if len(query) > 500:
            raise LogQueryError("query is limited to 500 characters")
        must.append({"simple_query_string": {
            "query": query, "fields": ["log", "msg"],
            "default_operator": "and", "lenient": True,
        }})
    return {
        "size": limit,
        "track_total_hits": True,
        "_source": FIELDS,
        "query": {"bool": {"filter": filters, "must": must}},
        "sort": [{"@timestamp": "desc"},
                 {"offset": {"order": "desc", "unmapped_type": "long"}}],
    }


def tail_body(source: str, lines: int, since: str) -> dict:
    if not 1 <= lines <= TAIL_LIMIT:
        raise LogQueryError(f"lines must be 1-{TAIL_LIMIT}")
    return {
        "size": lines,
        "_source": FIELDS,
        "query": {"bool": {"filter": [
            {"range": {"@timestamp": {"gte": since_range(since)}}},
            _source_filter(source),
        ]}},
        "sort": [{"@timestamp": "desc"},
                 {"offset": {"order": "desc", "unmapped_type": "long"}}],
    }


def sources_body(since: str) -> dict:
    return {
        "size": 0,
        "query": {"range": {"@timestamp": {"gte": since_range(since)}}},
        "aggs": {"app": {
            "terms": {"field": "container_name", "size": 500},
            "aggs": {
                "last": {"max": {"field": "@timestamp"}},
                "family": {"terms": {"field": "_index", "size": 1,
                                     "order": {"_key": "desc"}}},
                "file": {"terms": {"field": "log_file", "size": 3}},
            },
        }},
    }


def _line(hit: dict) -> dict:
    src = hit.get("_source") or {}
    text = src.get("log")
    if not text:
        text = src.get("msg")
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    text = redact(text.rstrip("\n"))
    cut = len(text) > MAX_LINE
    row: dict[str, Any] = {
        "time": src.get("@timestamp"),
        "app": src.get("container_name"),
        "level": src.get("level"),
        "line": text[:MAX_LINE] + (" …[cut]" if cut else ""),
    }
    for key in ("log_file", "k8s_namespace", "k8s_pod"):
        if src.get(key):
            row[key] = src[key]
    return row


def lines_from(out: dict, oldest_first: bool) -> tuple[list[dict], bool]:
    rows: list[dict] = []
    used = 0
    capped = False
    for hit in (out.get("hits") or {}).get("hits") or []:
        row = _line(hit)
        used += len(row["line"])
        if used > MAX_CHARS and rows:
            capped = True
            break
        rows.append(row)
    if oldest_first:
        rows.reverse()
    return rows, capped


def total_of(out: dict) -> int | None:
    total = (out.get("hits") or {}).get("total")
    if isinstance(total, dict):
        return total.get("value")
    return total if isinstance(total, int) else None


def sources_from(out: dict) -> list[dict]:
    rows = []
    for b in ((out.get("aggregations") or {}).get("app") or {}).get("buckets") or []:
        fam = ((b.get("family") or {}).get("buckets") or [{}])[0].get("key", "")
        rows.append({
            "app": b["key"],
            "lines": b["doc_count"],
            "last": (b.get("last") or {}).get("value_as_string"),
            "family": "host" if str(fam).startswith("logs-host") else "homelab",
            "files": [f["key"] for f in (b.get("file") or {}).get("buckets") or []],
        })
    return rows
