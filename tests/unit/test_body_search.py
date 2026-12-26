"""Body search applies scope before its candidate limit and searches body text."""
import sqlite3

import pytest

from mailctl.engine.bodyindex import BodyIndex
from tests.fixtures.builders import write_emlx
from mailctl.engine import load  # noqa: F401 - registers every command
from mailctl.engine.locator import messages_dir
from mailctl.engine.registry import COMMANDS
from mailctl.engine.store import EnvelopeStore
from tests.unit.conftest import _msg, LOCAL_UUID


def run(*args):
    return COMMANDS['search'](['search', *args])


@pytest.fixture(params=[False, True], ids=['scan', 'index'])
def body_store(mail_env, request):
    with sqlite3.connect(mail_env / 'MailData' / 'Envelope Index') as conn:
        # Keep two known messages with separate bodies, mailboxes, and read states.
        conn.execute('UPDATE messages SET deleted = 1 WHERE ROWID NOT IN (1, 4)')
        conn.execute('UPDATE messages SET read = 0, date_received = 1000, conversation_id = 100 WHERE ROWID = 1')
        conn.execute('UPDATE messages SET read = 1, date_received = 2000, conversation_id = 200 WHERE ROWID = 4')
    with EnvelopeStore.open(mail_env) as store:
        for row in store.execute('SELECT m.ROWID AS id, b.url FROM messages m JOIN mailboxes b ON b.ROWID=m.mailbox WHERE m.ROWID IN (1,4)'):
            path = messages_dir(mail_env, row['url'], store.schema.uuid, row['id']) / f"{row['id']}.emlx"
            text = 'bodyonlytoken keep' if row['id'] == 1 else 'bodyonlytoken excluded'
            write_emlx(path, _msg('sender@example.test', 'reader@example.test', 'Neutral subject', text))
        if request.param:
            BodyIndex().build(store)
    return request.param


def ids(result):
    return {m['id'] for m in result['messages']}


def test_body_only_match(body_store):
    assert ids(run('bodyonlytoken', '--body')) == {1, 4}
    assert ids(run('bodyonlytoken')) == set()


@pytest.mark.parametrize('flags,expected', [
    (['--mailbox', 'sent', '--body-limit', '1'], {4}),
    (['--mailbox', 'inbox', '--body-limit', '1'], {1}),
    (['--unread', '--body-limit', '1'], {1}),
    (['--account', LOCAL_UUID], set()),
    (['--since', '2026-01-01'], set()),
])
def test_scope_before_candidate_limit(body_store, flags, expected):
    assert ids(run('bodyonlytoken', '--body', *flags)) == expected


def test_explicit_subject_filter_still_applies(body_store):
    assert ids(run('bodyonlytoken subject:missing', '--body')) == set()


def test_negated_body_term(body_store):
    assert ids(run('bodyonlytoken -excluded', '--body')) == {1}
    assert ids(run('--body', '--', '-excluded')) == {1}


def test_threads_and_pagination(body_store):
    result = run('bodyonlytoken', '--body', '--threads', '--limit', '1', '--offset', '1')
    assert result['count'] == 2
    assert result['threads'][0]['conversationId'] == 100
    page = run('bodyonlytoken', '--body', '--limit', '1', '--offset', '1')
    assert page['count'] == 2
    assert ids(page) == {1}


@pytest.mark.parametrize("threads", [False, True])
def test_search_total_before_pagination(body_store, threads):
    flags = ["--threads"] if threads else []
    result = run("Hello", "--limit", "1", "--offset", "1", *flags)
    assert result["count"] == 2
    assert result["meta"]["returned"] == 1


def test_list_total_without_optional_deleted_column(mail_env):
    with sqlite3.connect(mail_env / 'MailData' / 'Envelope Index') as conn:
        conn.execute('ALTER TABLE messages DROP COLUMN deleted')
    result = run('--limit', '1')
    assert result['count'] > 1
    assert result['meta']['returned'] == 1


def test_broken_optional_index_falls_back_to_scan(mail_env):
    with EnvelopeStore.open(mail_env) as store:
        index = BodyIndex()
        index.build(store)
    with sqlite3.connect(index.path) as conn:
        conn.execute("DROP TABLE bodies")
    result = run("widget", "--body")
    assert 1 in ids(result)
    assert result["meta"]["bodyIndex"] == "scan"
    assert "body_index_unavailable" in result["warnings"]
