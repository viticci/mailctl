from __future__ import annotations

from mailctl.engine.bodyindex import BodyIndex, fts5_available
from mailctl.engine.store import EnvelopeStore
from mailctl.paths import body_index_path


def test_status_absent(mail_env):
    store = EnvelopeStore.open(mail_env)
    try:
        status = BodyIndex().status(store)
        assert status["exists"] is False
        assert status["index"] == "absent"
        assert status["current"] is False
    finally:
        store.close()


def test_build_update_drop_mode(mail_env):
    if not fts5_available():
        return
    store = EnvelopeStore.open(mail_env)
    try:
        index = BodyIndex()
        built = index.build(store)
        assert built["status"] == "ok"
        assert built["current"] is True
        assert built["count"] > 0
        path = body_index_path()
        assert path.exists()
        assert oct(path.stat().st_mode & 0o777) == "0o600"
        ids = index.search_ids(["widget"])
        assert 1 in ids
        updated = index.update(store)
        assert updated["incremental"] is True
        dropped = index.drop()
        assert dropped["index"] == "absent"
        assert not path.exists()
    finally:
        store.close()


def test_stale_when_generation_changes(mail_env):
    if not fts5_available():
        return
    store = EnvelopeStore.open(mail_env)
    try:
        index = BodyIndex()
        index.build(store)
        store.schema.properties["WriteTransactionGeneration"] = 99
        assert store.schema.write_generation == 99
        assert index.is_current(store) is False
    finally:
        store.close()


def test_update_removes_deleted_messages(mail_env):
    import sqlite3
    with EnvelopeStore.open(mail_env) as store:
        index = BodyIndex()
        index.build(store)
        assert 1 in index.search_ids(["widget"])
    with sqlite3.connect(mail_env / "MailData/Envelope Index") as connection:
        connection.execute("UPDATE messages SET deleted=1 WHERE ROWID=1")
    with EnvelopeStore.open(mail_env) as store:
        index.update(store)
        assert 1 not in index.search_ids(["widget"])


# --- The index is opened only as MailCTL's own file ------
#
# The engine builds the index with Full Disk Access, and any process of the
# user can write the support folder. A link planted at the index path made the
# engine add three tables and every mail body to the file it pointed at.

import os
import sqlite3

import pytest

from mailctl.engine.bodyindex import APPLICATION_ID
from mailctl.engine.errors import EngineError


def _victim(path) -> bytes:
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE history(url TEXT)")
        conn.execute("INSERT INTO history VALUES ('https://example.test/private')")
    os.chmod(path, 0o644)
    return path.read_bytes()


def _tables(path) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_a_link_at_the_index_path_is_refused_and_its_target_untouched(mail_env, tmp_path):
    victim = tmp_path / "protected.sqlite"
    before = _victim(victim)
    path = body_index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(victim)
    with EnvelopeStore.open(mail_env) as store:
        index = BodyIndex()
        with pytest.raises(EngineError) as raised:
            index.build(store)
        assert raised.value.code == "body_index_unavailable"
        with pytest.raises(EngineError):
            index.update(store)
        assert index.status(store)["index"] == "error"
    assert victim.read_bytes() == before
    assert _tables(victim) == {"history"}
    assert victim.stat().st_mode & 0o777 == 0o644
    index.drop()  # Removes the link, not the file it points at.
    assert not os.path.lexists(path) and victim.read_bytes() == before


def test_a_database_that_is_not_mailctls_is_refused(mail_env):
    path = body_index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    before = _victim(path)
    with EnvelopeStore.open(mail_env) as store:
        with pytest.raises(EngineError, match="not MailCTL's body index"):
            BodyIndex().build(store)
    assert path.read_bytes() == before


def test_a_database_that_is_not_mailctls_keeps_its_journal(mail_env, tmp_path):
    """Opening the index rolls back a journal a killed build left. That must
    not happen to a file that is not MailCTL's: it is refused untouched."""
    import shutil

    path = body_index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = tmp_path / "scratch.sqlite"
    _victim(scratch)
    conn = sqlite3.connect(scratch, isolation_level=None)
    conn.execute("PRAGMA cache_size = 1")
    conn.execute("BEGIN")
    conn.execute("INSERT INTO history VALUES (zeroblob(2000000))")  # Spills into the file.
    # A copy taken mid-change is a database with a journal SQLite would roll back.
    shutil.copy(scratch, path)
    shutil.copy(f"{scratch}-journal", f"{path}-journal")
    conn.execute("ROLLBACK")
    conn.close()
    before = path.read_bytes()
    with EnvelopeStore.open(mail_env) as store:
        assert BodyIndex().status(store)["index"] == "error"
        with pytest.raises(EngineError, match="not MailCTL's body index"):
            BodyIndex().build(store)
    assert path.read_bytes() == before
    assert os.path.exists(f"{path}-journal")


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_a_link_beside_the_index_is_refused(mail_env, tmp_path, suffix):
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    path = body_index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(victim, str(path) + suffix)
    with EnvelopeStore.open(mail_env) as store:
        with pytest.raises(EngineError, match="beside the body index is a link"):
            BodyIndex().build(store)
    assert victim.read_bytes() == b"keep"
    assert not path.exists()


def test_a_support_folder_that_is_a_link_is_refused(mail_env, tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "linked-support").symlink_to(elsewhere)
    monkeypatch.setenv("MAILCTL_SUPPORT_DIR", str(tmp_path / "linked-support"))
    with EnvelopeStore.open(mail_env) as store:
        with pytest.raises(EngineError):
            BodyIndex().build(store)
    assert list(elsewhere.iterdir()) == []


def test_a_new_index_is_private_from_the_moment_it_is_made(mail_env, monkeypatch):
    """It used to be created 0644 and set to 0600 only once the build ended."""
    if not fts5_available():
        pytest.skip("no FTS5")
    seen = []
    original = BodyIndex._ensure_schema

    def spy(self, conn):
        seen.append(body_index_path().stat().st_mode & 0o777)
        return original(self, conn)

    monkeypatch.setattr(BodyIndex, "_ensure_schema", spy)
    with EnvelopeStore.open(mail_env) as store:
        BodyIndex().build(store)
    assert seen == [0o600]
    with sqlite3.connect(body_index_path()) as conn:
        assert conn.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID


def test_an_index_made_before_the_application_id_still_updates(mail_env):
    if not fts5_available():
        pytest.skip("no FTS5")
    with EnvelopeStore.open(mail_env) as store:
        BodyIndex().build(store)
        with sqlite3.connect(body_index_path()) as conn:
            conn.execute("PRAGMA application_id = 0")
        os.chmod(body_index_path(), 0o644)
        assert BodyIndex().update(store)["status"] == "ok"
    assert body_index_path().stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(body_index_path()) as conn:
        assert conn.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID



# --- A build cut off partway keeps what it saved ------
#
# A body index of a large mailbox takes many minutes, and the host stops a
# command after about three. The build used to save only at its end, so a run
# that was cut off lost everything, and its journal left `index status`
# broken until `index drop`.

import signal
import subprocess
import sys
import time
from pathlib import Path

_KILLED_BUILD = """
import sys, time
from pathlib import Path
from mailctl.engine import bodyindex
from mailctl.engine.store import EnvelopeStore

bodyindex.COMMIT_EVERY = 2
connect, parse, conns, calls = bodyindex._connect, bodyindex.parse_emlx_path, [], []

def remember(*args, **kwargs):
    conns.append(connect(*args, **kwargs))
    return conns[-1]

def parse_then_hang(*args, **kwargs):
    calls.append(1)
    if len(calls) == 6:  # Two saves of two, then one message not yet saved.
        # Spill the open transaction into the file, as a large mailbox does,
        # so the kill leaves a journal SQLite must roll back.
        conns[-1].execute("PRAGMA cache_size = 1")
        conns[-1].execute("INSERT OR REPLACE INTO meta VALUES ('pad', zeroblob(2000000))")
        Path(sys.argv[1]).touch()
        time.sleep(60)
    return parse(*args, **kwargs)

bodyindex._connect, bodyindex.parse_emlx_path = remember, parse_then_hang
with EnvelopeStore.open(Path(sys.argv[2])) as store:
    bodyindex.BodyIndex().build(store)
"""


def test_a_killed_build_keeps_its_saved_rows_and_update_finishes_it(mail_env, tmp_path):
    with EnvelopeStore.open(mail_env) as store:
        everything = BodyIndex(tmp_path / "support" / "reference.sqlite").build(store)["count"]
    assert everything > 5
    ready = tmp_path / "ready"
    build = subprocess.Popen([sys.executable, "-c", _KILLED_BUILD, str(ready), str(mail_env)])
    try:
        deadline = time.monotonic() + 30
        while not ready.exists() and build.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready.exists(), "the build never reached its sixth message"
    finally:
        build.send_signal(signal.SIGKILL)
        build.wait()
    assert Path(f"{body_index_path()}-journal").exists()

    with EnvelopeStore.open(mail_env) as store:
        index = BodyIndex()
        status = index.status(store)
        assert status["index"] == "incomplete"
        assert status["count"] == 4
        # Search never answers from a partial index, and says why.
        from mailctl.engine import load  # noqa: F401 - registers every command
        from mailctl.engine.registry import COMMANDS
        result = COMMANDS["search"](["search", "widget", "--body"])
        assert result["meta"]["bodyIndex"] == "scan"
        assert any(w.startswith("body_index_incomplete") for w in result["warnings"])
        updated = index.update(store)
        assert updated["incremental"] is True
        assert updated["built"] == everything - 4
        assert updated["count"] == everything
        assert updated["index"] == "ready"
