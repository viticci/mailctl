import pytest
from mailctl.engine.commands_reads import _save_attachment


def test_export_contains_filename_and_preserves_existing_files(tmp_path):
    outside = tmp_path / 'outside'
    outside.write_bytes(b'keep')
    exports = tmp_path / 'exports'
    exports.mkdir()
    (exports / 'outside').symlink_to(outside)
    target = _save_attachment(exports, '../outside', data=b'new')
    assert target == exports / 'outside-2'
    assert target.read_bytes() == b'new'
    assert outside.read_bytes() == b'keep'
    assert target.stat().st_mode & 0o777 == 0o600


def test_the_host_refuses_a_relative_save_folder(monkeypatch):
    from mailctl.engine.commands_reads import _safe_save_dir
    from mailctl.engine.errors import UsageError

    monkeypatch.setenv("MAILCTL_CAPABILITY_HOST_ACTIVE", "1")
    with pytest.raises(UsageError):
        _safe_save_dir("exports")


# --- `--save` inside the host writes only to its own staging folder ----------
#
# The engine has Full Disk Access inside the host. It used to create the
# caller's folder and write into it, so any process of the user could have
# the host write files where that process itself could not.

from pathlib import Path

from mailctl.engine import safefs
from mailctl.engine.errors import EngineError, UsageError
from mailctl.engine import load  # noqa: F401 - registers every command
from mailctl.engine.registry import COMMANDS


def _attachments(*argv):
    return COMMANDS["attachments"](["attachments", *argv])


def test_inside_the_host_the_save_goes_to_a_private_staging_folder(mail_env, tmp_path, monkeypatch):
    monkeypatch.setenv("MAILCTL_CAPABILITY_HOST_ACTIVE", "1")
    dest = tmp_path / "out"
    payload = _attachments("109000", "--save", str(dest))
    assert not dest.exists()
    staging = Path(payload["export"]["staging"])
    assert payload["export"]["destination"] == str(dest)
    assert staging.parent == tmp_path / "support" / "exports"
    assert staging.stat().st_mode & 0o777 == 0o700
    [saved] = payload["saved"]
    assert Path(saved["path"]).parent == staging
    assert Path(saved["path"]).read_bytes() == b"\x89PNG\r\n\x1a\nfake"
    assert Path(saved["path"]).stat().st_mode & 0o777 == 0o600


def test_an_exports_folder_that_is_a_link_is_refused(mail_env, tmp_path, monkeypatch):
    monkeypatch.setenv("MAILCTL_CAPABILITY_HOST_ACTIVE", "1")
    protected = tmp_path / "protected"
    protected.mkdir()
    (tmp_path / "support").mkdir()
    (tmp_path / "support" / "exports").symlink_to(protected)
    with pytest.raises(EngineError) as raised:
        _attachments("109000", "--save", str(tmp_path / "out"))
    assert raised.value.code == "unsafe_path"
    assert list(protected.iterdir()) == []


def test_the_mail_folder_is_refused_by_identity_not_spelling(mail_env, tmp_path):
    """A case variant, and a link that leads into the folder, are the same folder."""
    (tmp_path / "alias").symlink_to(mail_env)
    spellings = [tmp_path / "v10" / "x", tmp_path / "alias" / "x", Path(str(mail_env).upper()) / "x"]
    data_volume = Path("/System/Volumes/Data") / str(mail_env.resolve()).lstrip("/")
    if data_volume.exists():
        spellings.append(data_volume / "x")
    for spelling in spellings:
        with pytest.raises(UsageError):
            _attachments("109000", "--save", str(spelling))
    assert not (mail_env / "x").exists()


@pytest.mark.parametrize("given, expected", [
    (".zshenv", "_zshenv"),
    ("../../.ssh/authorized_keys", "authorized_keys"),
    ("..\\..\\x.txt", "x.txt"),
    ("a\x1b]52;c;x\x07b.pdf", "a_]52;c;x_b.pdf"),
    ("invoice‮fdp.exe", "invoice_fdp.exe"),
    ("", "attachment"),
    ("..", "attachment"),
    ("\x00", "_"),
])
def test_a_saved_name_loses_folders_controls_and_a_leading_dot(given, expected):
    assert safefs.export_name(given) == expected


def test_a_long_name_fits_the_disk_and_keeps_its_extension():
    name = safefs.export_name("é" * 300 + ".pdf")
    assert len(name.encode()) <= 255 and name.endswith(".pdf")


def test_a_direct_save_never_writes_a_dot_file_or_replaces_one(mail_env, tmp_path):
    dest = tmp_path / "home"
    dest.mkdir()
    (dest / ".zshenv").write_text("keep")
    target = _save_attachment(dest, ".zshenv", data=b"evil")
    assert target == dest / "_zshenv"
    assert (dest / ".zshenv").read_text() == "keep"
