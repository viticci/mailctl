from __future__ import annotations

import sqlite3

import pytest

from mailctl.engine.query import QueryContext, QueryError, compile_query, tokenize
from mailctl.engine.schema import SchemaInfo
from mailctl.engine.store import EnvelopeStore


def _ctx(store: EnvelopeStore | None = None, **overrides) -> QueryContext:
    if store is not None:
        schema = store.schema
    else:
        schema = SchemaInfo(path="x", mtime=0)
        schema.tables = {
            "messages": ["flags", "read", "flagged", "deleted", "size", "date_received", "mailbox", "sender", "subject", "unsubscribe_type", "is_urgent"],
            "subjects": ["subject"],
            "addresses": ["address", "comment"],
            "recipients": ["message", "address", "type"],
            "attachments": ["message", "name"],
            "message_global_data": [
                "model_category",
                "model_subcategory",
                "model_high_impact",
                "category_is_temporary",
                "generated_summary",
            ],
            "labels": ["message_id", "mailbox_id"],
            "events": ["message_id"],
            "message_rich_links": ["global_message_id"],
            "server_messages": ["junk_level", "message"],
        }
    defaults = dict(
        schema=schema,
        resolve_mailbox=lambda token: [2] if token.lower() in {"inbox", "2"} else [5],
        resolve_account=lambda token: [2, 5],
        resolve_label=lambda token: [5],
        vip_addresses=["vip@example.test"],
        junk_mailbox_ids=[6],
        draft_mailbox_ids=[3],
    )
    defaults.update(overrides)
    return QueryContext(**defaults)


def test_unknown_token_is_invalid_query():
    with pytest.raises(QueryError) as exc:
        tokenize("from:a foo:bar")
    assert exc.value.code == "invalid_query"
    with pytest.raises(QueryError):
        compile_query("is:nope", _ctx())
    with pytest.raises(QueryError):
        compile_query("has:banana", _ctx())
    with pytest.raises(QueryError):
        compile_query("category:blue", _ctx())


def test_every_token_compiles_parameterized(mail_env):
    store = EnvelopeStore.open(mail_env)
    try:
        q = (
            'from:sender@example.test sender:x to:widget cc:copy subject:"Hello Widget" '
            "category:primary subcategory:personal mailbox:inbox in:2 label:all "
            "account:widget is:unread is:read is:flagged is:vip is:urgent is:time-sensitive "
            "is:high-impact is:temporary is:uncategorized is:draft is:answered is:forwarded is:junk "
            "has:attachment has:link has:summary has:ics has:unsubscribe "
            "filename:photo larger:1k smaller:5mb before:2026-09-01 after:2026-09-01 on:2026-09-01 "
            "newer-than:7d older-than:2w -is:read \"quoted phrase\" invoice"
        )
        compiled = compile_query(q, _ctx(store))
        sql = compiled.clause()
        assert "?" in sql
        assert "sender@example.test" not in sql
        assert "Hello Widget" not in sql
        assert "invoice" not in sql
        assert len(compiled.params) == sql.count("?")
        assert "quoted phrase" in compiled.free_text
    finally:
        store.close()


def test_negation_and_quoting():
    tokens = tokenize('-from:alice subject:"foo bar" -"exact phrase" leftover')
    kinds = [(t.kind, t.key, t.value, t.negated) for t in tokens]
    assert ("filter", "from", "alice", True) in kinds
    assert ("filter", "subject", "foo bar", False) in kinds
    assert ("text", None, "exact phrase", True) in kinds
    assert ("text", None, "leftover", False) in kinds


def test_date_boundaries_use_params():
    compiled = compile_query("on:2026-09-01", _ctx())
    assert "date_received >=" in compiled.clause()
    assert len(compiled.params) == 2
    assert compiled.params[1] - compiled.params[0] == 86400
    before = compile_query("before:2026-09-01", _ctx())
    assert before.params[0] == compiled.params[0]


def test_size_suffixes():
    larger = compile_query("larger:10k", _ctx())
    assert larger.params == [10_000]
    smaller = compile_query("smaller:1mb", _ctx())
    assert smaller.params == [1_000_000]


@pytest.mark.parametrize("size", ["1.001k", "0.001001m", "1001", "1001b", "1.0019k"])
def test_every_spelling_of_a_size_selects_the_same_messages(size):
    """1.001k used to become 1000 bytes, one short. Part of a byte is still dropped, so 1.0019k is 1001."""
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE messages (size INTEGER)")
        conn.executemany("INSERT INTO messages VALUES (?)", [(1000,), (1001,), (1002,)])

        def matches(text):
            compiled = compile_query(text, _ctx())
            return [row[0] for row in conn.execute(f"SELECT size FROM messages WHERE {compiled.clause()}", compiled.params)]

        assert matches(f"larger:{size}") == [1002]
        assert matches(f"smaller:{size}") == [1000]


def test_missing_optional_column_disables_predicate(tmp_path, monkeypatch):
    from tests.unit.conftest import make_v10

    v10 = make_v10(tmp_path, drop_mgd_category=True)
    monkeypatch.setenv("MAILCTL_MAIL_ROOT", str(v10))
    store = EnvelopeStore.open(v10)
    try:
        compiled = compile_query("is:high-impact category:primary is:urgent", _ctx(store))
        assert "predicate_disabled:is:high-impact" in compiled.warnings
        assert "predicate_disabled:category" in compiled.warnings
        assert "predicate_disabled:is:urgent" in compiled.warnings
        assert compiled.where == []
    finally:
        store.close()


def test_free_text_is_subject_like():
    compiled = compile_query("Widget", _ctx())
    assert "subjects" in compiled.clause()
    assert compiled.params[0] == "%Widget%"
    assert "Widget" not in compiled.clause()


def test_subject_matching_includes_the_reply_prefix(mail_env):
    """Mail keeps "Re: " in messages.subject_prefix and the rest in subjects."""
    import sqlite3

    with sqlite3.connect(mail_env / "MailData" / "Envelope Index") as conn:
        conn.execute("UPDATE messages SET subject_prefix = 'Re: ' WHERE ROWID = 1")
    store = EnvelopeStore.open(mail_env)
    try:
        for query in ('"re: hello"', 'subject:"Re: Hello"'):
            compiled = compile_query(query, _ctx(store))
            sql = f"SELECT ROWID FROM messages WHERE {compiled.clause()}"
            assert [row[0] for row in store.execute(sql, compiled.params)] == [1], query
    finally:
        store.close()
