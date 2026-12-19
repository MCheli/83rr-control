import json

import httpx
import pytest
from test_data import make_board

from app import logs
from app.data import BadRequest

HITS = [
    {"_source": {"@timestamp": "2026-12-15T03:09:00Z", "container_name": "host-backup",
                 "level": "ERROR", "log": "ERROR: k3s volume asa/asa-data (rsync exit 11)\n",
                 "log_file": "/home/mcheli/83rr-poweredge/logs/backup.log", "offset": 900}},
    {"_source": {"@timestamp": "2026-12-15T03:08:59Z", "container_name": "host-backup",
                 "log": "pg_dump postgres://app:hunter2secret@db:5432/app ok",
                 "log_file": "/home/mcheli/83rr-poweredge/logs/backup.log", "offset": 800}},
]


def os_logs(seen):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/_search"), "OpenSearch client may only search"
        seen.append((request.url.path, json.loads(request.content)))
        body = json.loads(request.content)
        if "aggs" in body:
            return httpx.Response(200, json={"aggregations": {"app": {"buckets": [
                {"key": "host-backup", "doc_count": 1200,
                 "last": {"value_as_string": "2026-12-15T12:40:00.000Z"},
                 "family": {"buckets": [{"key": "logs-host-2026.12.15"}]},
                 "file": {"buckets": [
                     {"key": "/home/mcheli/83rr-poweredge/logs/backup.log"}]}},
                {"key": "tasks", "doc_count": 50, "last": {"value_as_string": None},
                 "family": {"buckets": [{"key": "logs-homelab-2026.12.15"}]},
                 "file": {"buckets": []}},
            ]}}})
        return httpx.Response(200, json={"hits": {"total": {"value": 2}, "hits": HITS}})
    return handler


@pytest.mark.parametrize("text,leak", [
    ("Authorization: Bearer abcdefghijklmnop1234", "abcdefghijklmnop1234"),
    ("curl -H 'authorization: token ghp_aaaaaaaaaaaaaaaaaaaaaaaaaaaa'", "ghp_aaaa"),
    ("password=s3cr3t-value next", "s3cr3t-value"),
    ('{"api_key": "k-123456789", "ok": 1}', "k-123456789"),
    ("DB_PASSWORD: 'quoted pass'", "quoted pass"),
    ("url=https://user:pa55word@nas.local/share", "pa55word"),
    # Token-shaped test values are built at run time so secret scanners don't flag them.
    ("key " + "AKIA" + "ABCDEFGHIJKLMNOP used", "ABCDEFGHIJKLMNOP"),
    ("jwt " + ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjM0In0", "c2lnbmF0dXJlMTIz"]),
     "eyJzdWIi"),
    ("ntfy tk_abcdefghijklmnopqrstuvwxyz12", "tk_abcdefghij"),
    ("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n-----END OPENSSH PRIVATE KEY-----",
     "b3BlbnNzaC1rZXk"),
    ("xoxb-1234567890-abcdefghij", "xoxb-1234567890"),
    ("Authorization: ApiKey zz-11223344", "zz-11223344"),
    ('{"authorization": "Token zz-55667788", "path": "/x"}', "zz-55667788"),
    ("authorization=zz66778899 user=sample", "zz66778899"),
    ("Authorization: zz77889900 from 10.0.0.1", "zz77889900"),
    ('{"authorization": "zz88990011 trailing", "path": "/x"}', "zz88990011"),
    ('Authorization: Digest username="u", response="zz99001122"', "zz99001122"),
    ("Authorization: Custom-V1 Credential=sample/2026, Signature=zz00112233", "zz00112233"),
    ("Cookie: theme=dark; sid=zz99aa88bb77", "zz99aa88bb77"),
    ("Set-Cookie: sid=zz11cc22dd33; Path=/; HttpOnly", "zz11cc22dd33"),
    ('{"cookie": "a=1; sid=zz44ee55ff66", "status": 200}', "zz44ee55ff66"),
])
def test_redact_removes_secrets(text, leak):
    out = logs.redact(text)
    assert leak not in out
    assert logs.REDACTED in out


def test_redact_keeps_ordinary_lines():
    line = "2026-12-15 03:09:00 ERROR rsync exit 23 for /data/k3s/storage (token count 4)"
    assert logs.redact(line) == line
    assert logs.redact("Errors: 0, passwords rotated") == "Errors: 0, passwords rotated"


@pytest.mark.parametrize("since,gte", [("30m", "now-30m"), ("6h", "now-6h"), ("90d", "now-90d"),
                                       ("2026-12-15T02:00:00Z", "2026-12-15T02:00:00Z")])
def test_since_range(since, gte):
    assert logs.since_range(since) == gte


@pytest.mark.parametrize("since", ["91d", "0h", "yesterday", "1y", "now-1d", ""])
def test_since_range_refuses(since):
    with pytest.raises(logs.LogQueryError):
        logs.since_range(since)


def test_search_body_filters():
    body = logs.search_body("rsync AND error", "host-backup", "warning", "12h", 20)
    f = body["query"]["bool"]["filter"]
    assert f[0] == {"range": {"@timestamp": {"gte": "now-12h"}}}
    assert {"term": {"container_name": "host-backup"}} in f[1]["bool"]["should"]
    assert "WARNING" in f[2]["terms"]["level"] and "ERROR" in f[2]["terms"]["level"]
    assert body["query"]["bool"]["must"][0]["simple_query_string"]["query"] == "rsync AND error"
    assert body["size"] == 20


@pytest.mark.parametrize("kwargs", [
    {"limit": 0}, {"limit": 201}, {"level": "loud"}, {"source": "a b"}, {"source": "x\"y"},
    {"query": "x" * 501},
])
def test_search_body_refuses(kwargs):
    args = {"query": None, "source": None, "level": None, "since": "1h", "limit": 10, **kwargs}
    with pytest.raises(logs.LogQueryError):
        logs.search_body(**args)


def test_board_search_reads_both_families_and_redacts(tmp_path):
    seen = []
    board = make_board(tmp_path, os_=os_logs(seen))
    out = board.logs_search("rsync", "host-backup", None, "24h", 50)
    assert seen[-1][0] == f"/{logs.INDEX}/_search"
    assert out["total"] == 2 and out["returned"] == 2 and out["order"] == "newest first"
    assert out["lines"][0]["line"] == "ERROR: k3s volume asa/asa-data (rsync exit 11)"
    assert out["lines"][0]["log_file"].endswith("/backup.log")
    assert "hunter2secret" not in out["lines"][1]["line"]


def test_board_tail_is_oldest_first(tmp_path):
    board = make_board(tmp_path, os_=os_logs([]))
    out = board.logs_tail("/home/mcheli/83rr-poweredge/logs/backup.log", 2, "7d")
    assert out["order"] == "oldest first"
    assert [r["time"] for r in out["lines"]] == ["2026-12-15T03:08:59Z", "2026-12-15T03:09:00Z"]


def test_board_sources(tmp_path):
    board = make_board(tmp_path, os_=os_logs([]))
    out = board.logs_sources("24h")
    assert out["sources"][0] == {
        "app": "host-backup", "lines": 1200, "last": "2026-12-15T12:40:00.000Z",
        "family": "host", "files": ["/home/mcheli/83rr-poweredge/logs/backup.log"]}
    assert out["sources"][1]["family"] == "homelab"


def test_board_refuses_bad_params_as_bad_request(tmp_path):
    board = make_board(tmp_path, os_=os_logs([]))
    with pytest.raises(BadRequest):
        board.logs_tail("host-backup", 501, "7d")
    with pytest.raises(BadRequest):
        board.logs_search(None, None, None, "100d", 10)


def test_long_lines_are_cut_and_answers_capped(tmp_path, monkeypatch):
    long = {"_source": {"@timestamp": "t", "container_name": "a", "log": "x" * 5000}}
    rows, capped = logs.lines_from({"hits": {"hits": [long]}}, oldest_first=False)
    assert len(rows[0]["line"]) < 2100 and rows[0]["line"].endswith("[cut]")
    monkeypatch.setattr(logs, "MAX_CHARS", 3000)
    rows, capped = logs.lines_from({"hits": {"hits": [long, long, long]}}, oldest_first=False)
    assert capped and len(rows) == 1


def test_query_syntax_error_is_bad_request(tmp_path):
    def handler(request):
        return httpx.Response(400, json={"error": {"type": "parse_exception"}})
    board = make_board(tmp_path, os_=handler)
    with pytest.raises(BadRequest):
        board.logs_search("((", None, None, "1h", 5)
