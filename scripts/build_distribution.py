#!/usr/bin/env python3
"""Build an immutable MailCTL app with its matching Python runtime and CLI."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import plistlib
import posixpath
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile

from local_signing import identity as local_identity

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "MailCTL Capability Host.app"
INSTALLER_NAME = "Install MailCTL.app"
# The read engine's code, which the host hands to Python from memory, and the
# Swift file whose placeholder the build fills with the archive's SHA-256.
# See EngineArchive in native/Sources/MailCTLCapabilityHost/PythonRunner.swift.
ENGINE_ARCHIVE = "mailctl-engine.zip"
ENGINE_DIGEST_SOURCE = "Sources/MailCTLCapabilityHost/EngineDigest.swift"
ENGINE_DIGEST_PLACEHOLDER = 'let packagedEngineSHA256 = ""'
ENGINE_LEAVES_OUT = ("mailctl/mcp/",)
MACH_MAGIC = {b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"}
# Parts of the pinned runtime nothing can load: the interpreter is statically
# linked and starts with -I -S, and MailCTL imports only the standard library.
# The host checks every runtime file before each read, so unused files cost
# time on every command as well as space.
RUNTIME_UNUSED = (
    "include", "share", "lib/pkgconfig", "lib/libpython*.dylib",
    "lib/*tcl*", "lib/tk*", "lib/thread*",
    "lib/python3.13/site-packages", "lib/python3.13/ensurepip", "lib/python3.13/idlelib",
    "lib/python3.13/tkinter", "lib/python3.13/turtle*", "lib/python3.13/pydoc_data",
    "lib/python3.13/config-*", "lib/python3.13/lib-dynload/_tkinter*",
)
# Part of the prepared runtime's cache key. Raise it when `prepared_runtime`
# changes what it produces from the same archive.
RUNTIME_FORMAT = 1
IMPORT_EVERY_MODULE = (
    "import importlib, pkgutil, sys; sys.path.insert(0, sys.argv[1]); import mailctl; "
    "[importlib.import_module(m.name) for m in pkgutil.walk_packages(mailctl.__path__, 'mailctl.')]"
)


def run(*args, **kwargs):
    return subprocess.run([str(arg) for arg in args], check=True, **kwargs)


def sha(path: Path) -> str:
    with path.open("rb") as handle:
        digest = hashlib.sha256()
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def extract_runtime(archive: Path, destination: Path) -> Path:
    """Validate the complete archive before extracting; links stay within python/."""
    with tarfile.open(archive) as source:
        members = source.getmembers()
        links = {m.name.rstrip("/") for m in members if m.issym()}
        names = set()
        for member in members:
            name = member.name.rstrip("/")
            if (name in names or not (name == "python" or name.startswith("python/"))
                    or posixpath.normpath(name) != name or member.islnk()
                    or not (member.isdir() or member.isfile() or member.issym())
                    or any(name.startswith(link + "/") for link in links)):
                raise ValueError(f"Unsafe runtime archive member: {name}")
            names.add(name)
            if member.issym():
                target = posixpath.normpath(posixpath.join(posixpath.dirname(name), member.linkname))
                if member.linkname.startswith("/") or not target.startswith("python/"):
                    raise ValueError(f"Runtime symlink escapes its directory: {name}")
        for member in members:
            path = destination / member.name
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            elif member.issym():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(member.linkname)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(member) as incoming, path.open("xb") as outgoing:
                    shutil.copyfileobj(incoming, outgoing)
                path.chmod(0o755 if member.mode & 0o111 else 0o644)
    return destination / "python"


def runtime_archive(architecture: str, cache: Path) -> tuple[Path, dict]:
    config = json.loads((ROOT / "scripts/python-runtime.json").read_text())
    pin = config["architectures"][architecture]
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / (pin["sha256"] + ".tar.gz")
    if not archive.exists():
        with tempfile.NamedTemporaryFile(dir=cache, suffix=".download", delete=False) as handle:
            temporary = Path(handle.name)
        try:
            run("/usr/bin/curl", "--fail", "--location", "--silent", "--show-error", "--proto", "=https", "--tlsv1.2", pin["url"], "-o", temporary)
            if sha(temporary) != pin["sha256"]:
                raise ValueError("Downloaded Python runtime checksum does not match the pinned release")
            temporary.replace(archive)
        finally:
            temporary.unlink(missing_ok=True)
    if sha(archive) != pin["sha256"]:
        raise ValueError("Cached Python runtime checksum mismatch")
    return archive, config


def runtime_manifest(root: Path) -> bytes:
    """The manifest the app carries as python-manifest.json."""
    return json.dumps(tree_manifest(root), sort_keys=True, separators=(",", ":")).encode() + b"\n"


def runtime_id(root: Path) -> str:
    """The name the runtime gets under /Library/MailCTL/Python: its manifest's SHA-256."""
    return hashlib.sha256(runtime_manifest(root)).hexdigest()


def engine_archive(library: Path) -> bytes:
    """MailCTL's code for the host's read engine, as one zip file.

    The same files give the same bytes: entries in name order, a fixed date
    and mode, stored uncompressed. The host reads this into memory, checks its
    SHA-256 against the one compiled into the executable, and hands it to
    Python, which imports from those bytes (PythonRunner.bootstrap).

    The MCP server is left out. It runs only in the client, and it reads its
    own files through `__file__`, which a module loaded from memory lacks.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for path in sorted(p for p in library.rglob("*") if p.is_file()):
            if path.relative_to(library).as_posix().startswith(ENGINE_LEAVES_OUT):
                continue
            entry = zipfile.ZipInfo(path.relative_to(library).as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, path.read_bytes())
    return buffer.getvalue()


def engine_digest_source(digest: str) -> str:
    """EngineDigest.swift with the archive's SHA-256 in place of the empty placeholder."""
    placeholder = (ROOT / "native" / ENGINE_DIGEST_SOURCE).read_text()
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or placeholder.count(ENGINE_DIGEST_PLACEHOLDER) != 1:
        raise ValueError("EngineDigest.swift no longer holds the engine digest placeholder")
    return placeholder.replace(ENGINE_DIGEST_PLACEHOLDER, f'let packagedEngineSHA256 = "{digest}"')


def build_host(engine_sha256: str, scratch: Path) -> Path:
    """Compile the host with the engine archive's SHA-256 inside it.

    The digest goes into a copy of the package, so the checkout keeps its
    placeholder and a plain `swift build` makes a host that runs no reads.
    """
    package = scratch / "native"
    shutil.copytree(ROOT / "native", package, ignore=shutil.ignore_patterns(".build", ".swiftpm"))
    (package / ENGINE_DIGEST_SOURCE).write_text(engine_digest_source(engine_sha256))
    swift = ["swift", "build", "-c", "release", "--package-path", package]
    run(*swift, "--product", "MailCTLCapabilityHost")
    built = Path(run(*swift, "--show-bin-path", stdout=subprocess.PIPE, text=True).stdout.strip()) / "MailCTLCapabilityHost"
    if engine_sha256.encode() not in built.read_bytes():
        raise ValueError("The built host does not carry the engine archive's digest")
    run("/usr/bin/strip", "-S", built)  # Debug symbols name folders on the build Mac.
    return built


def tree_manifest(root: Path) -> dict:
    entries = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            if not path.resolve().is_relative_to(root.resolve()):
                raise ValueError(f"Runtime symlink escapes bundle: {name}")
            entries[name] = {"type": "symlink", "target": os.readlink(path)}
        elif stat.S_ISDIR(mode):
            entries[name] = {"type": "directory"}
        elif stat.S_ISREG(mode):
            entries[name] = {"type": "file", "sha256": sha(path), "executable": bool(mode & 0o111)}
        else:
            raise ValueError(f"Unsupported runtime object: {name}")
    return entries


def prune_runtime(runtime: Path) -> None:
    for pattern in RUNTIME_UNUSED:
        for path in runtime.glob(pattern):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()


def compile_bytecode(python: Path, tree: Path) -> None:
    """Seal bytecode beside the source so no command compiles Python again.

    Every process starts with -B, which stops Python writing bytecode into the
    signed app. Without these files each command compiled the standard library
    and MailCTL from source. Hash-based files stay valid whatever the copied
    files' dates are; the app's seal and the runtime manifest cover them.
    `-s` keeps this Mac's build paths out of the shipped files.
    """
    run(python, "-I", "-S", "-B", "-m", "compileall", "-q", "-f", "--invalidation-mode", "unchecked-hash", "-s", tree.parent, tree)


def sign(path: Path, signing: dict, release: bool, *, executable=False, entitlements=None):
    args = ["/usr/bin/codesign", "--force", "--sign", signing["identity"], "--timestamp" if release else "--timestamp=none"]
    if signing.get("keychain"):
        args += ["--keychain", signing["keychain"]]
    if executable:
        args += ["--options", "runtime"]
    if entitlements:
        args += ["--entitlements", str(entitlements)]
    run(*args, path, stdout=subprocess.DEVNULL)


def recorded_runtime_id(config: dict, architecture: str, identity: str) -> str | None:
    """The runtime ID scripts/python-runtime.json records for this Mac type and certificate."""
    return config.get("runtimeIDs", {}).get(architecture, {}).get(identity)


def prepared_runtime(archive: Path, pin: dict, signing: dict, release: bool, cache: Path,
                     expected_id: str | None = None) -> Path:
    """The pruned, compiled and signed interpreter, built once and then reused.

    No two signatures are byte-for-byte alike, and the runtime's ID is a hash of
    its files. Signing it again for every build gave every release a new ID: an
    administrator password on each upgrade and another copy under
    /Library/MailCTL. Builds that share an archive and a certificate now share
    this tree, so the ID changes only when Python does.

    The cache is a folder git ignores, so any process on the build Mac can
    change it. A release uses a cached tree only when its ID is the one
    scripts/python-runtime.json records (`expected_id`), and fails on any
    other. With no ID recorded, it ignores the cache and prepares the tree
    again from the checksummed archive.
    """
    inputs = [RUNTIME_FORMAT, pin["sha256"], RUNTIME_UNUSED, signing["identity"], release]
    prepared = cache / "runtimes" / hashlib.sha256(json.dumps(inputs).encode()).hexdigest()[:16]
    unrecorded = release and expected_id is None
    if unrecorded and prepared.exists():
        shutil.rmtree(prepared)
    if not prepared.exists():
        prepare_runtime(archive, signing, release, prepared, fresh=unrecorded)
    if release and expected_id is not None and (actual := runtime_id(prepared)) != expected_id:
        raise ValueError(
            f"The prepared Python runtime in {prepared} has the ID {actual}, but "
            f"scripts/python-runtime.json records {expected_id} for this certificate and Mac type. "
            "A changed cache must not ship. If the folder was lost, restore it from the last release "
            "(CONTRIBUTING.md). If this release changes Python on purpose, delete the folder, remove the "
            "recorded ID, build, and record the new one: every user is then asked for their password."
        )
    return prepared


def prepare_runtime(archive: Path, signing: dict, release: bool, prepared: Path, *, fresh: bool) -> None:
    """Extract, prune, compile and sign the runtime into `prepared`."""
    prepared.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".runtime-", dir=prepared.parent) as temporary:
        runtime = extract_runtime(archive, Path(temporary))
        for path in (runtime / "bin").iterdir():
            if path.name not in {"python", "python3", "python3.13"}:
                path.unlink()
        prune_runtime(runtime)
        compile_bytecode(runtime / "bin/python3.13", runtime / "lib/python3.13")
        for path in sorted(runtime.rglob("*")):
            if path.is_file() and not path.is_symlink():
                with path.open("rb") as handle:
                    magic = handle.read(4)
                if magic in MACH_MAGIC:
                    sign(path, signing, release, executable=True)
        try:
            runtime.rename(prepared)
        except OSError:
            # Another build with the same inputs published first; use its tree,
            # unless this build was told to trust no tree it did not make.
            if fresh or not prepared.is_dir():
                raise


def build_installer(output: Path, signing: dict, release: bool, target: str, version: str, icons: Path) -> Path:
    """The disk image's double-click entry point; see native/installer.swift.

    It carries the host's icon, compiled into `icons`."""
    app = output / INSTALLER_NAME
    (app / "Contents/MacOS").mkdir(parents=True)
    (app / "Contents/Resources").mkdir()
    for name in ("Assets.car", "MailCTL.icns"):
        shutil.copy2(icons / name, app / "Contents/Resources" / name)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": "net.macstories.mailctl.installer", "CFBundleName": "Install MailCTL",
        "CFBundleExecutable": "Install MailCTL", "CFBundlePackageType": "APPL",
        "CFBundleIconFile": "MailCTL", "CFBundleIconName": "MailCTL",
        "CFBundleShortVersionString": version, "CFBundleVersion": version,
        "LSMinimumSystemVersion": "26.0", "LSUIElement": True,
    }))
    run("swiftc", "-target", target, "-O", "-framework", "AppKit", "-framework", "Foundation",
        ROOT / "native/installer.swift", "-o", app / "Contents/MacOS/Install MailCTL")
    sign(app, signing, release, executable=True)
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)
    return app


def build(output: Path, signing: dict, release: bool, cache: Path) -> Path:
    architecture = platform.machine()
    archive, config = runtime_archive(architecture, cache)
    output = output.absolute()
    if output.exists():
        raise ValueError(f"Output already exists: {output}")
    output.mkdir(parents=True)
    app = output / APP_NAME
    resources = app / "Contents/Resources"
    native = app / "Contents/MacOS"
    library = resources / "CapabilityRuntime/lib"
    library.mkdir(parents=True)
    native.mkdir(parents=True)
    runtime = resources / "Python"
    pin = config["architectures"][architecture]
    expected_id = recorded_runtime_id(config, architecture, signing["identity"]) if release else None
    shutil.copytree(prepared_runtime(archive, pin, signing, release, cache, expected_id), runtime, symlinks=True)
    # The client (the ~/.local/bin/mailctl shim) runs these files. The host never
    # imports them: it runs the same files from the archive below.
    shutil.copytree(ROOT / "mailctl", library / "mailctl", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    compile_bytecode(runtime / "bin/python3.13", library / "mailctl")
    # Fails the build if pruning removed something MailCTL imports.
    run(runtime / "bin/python3.13", "-I", "-S", "-B", "-c", IMPORT_EVERY_MODULE, library)
    engine = engine_archive(library)
    (resources / ENGINE_ARCHIVE).write_bytes(engine)
    info = plistlib.loads((ROOT / "native/Sources/MailCTLCapabilityHost/Info.plist").read_bytes())
    version = re.search(r'^__version__ = "([^"]+)"', (ROOT / "mailctl/__init__.py").read_text(), re.M).group(1)
    info.update(CFBundleShortVersionString=version, CFBundleVersion=version)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    shutil.copy2(ROOT / "LICENSE", resources / "LICENSE.txt")
    shutil.copy2(ROOT / "THIRD-PARTY-NOTICES.txt", resources / "THIRD-PARTY-NOTICES.txt")
    # The host's icon: Icon Composer's document, compiled to Assets.car and MailCTL.icns.
    # Only Xcode has actool. Your own build needs just the Command Line Tools, so it can go without.
    if release or subprocess.run(["xcrun", "--find", "actool"], capture_output=True).returncode == 0:
        run("xcrun", "actool", ROOT / "assets/MailCTL.icon", "--compile", resources,
            "--platform", "macosx", "--minimum-deployment-target", "26.0", "--app-icon", "MailCTL",
            "--output-partial-info-plist", output / "icon-partial.plist", stdout=subprocess.DEVNULL)
    else:
        print("Xcode's actool was not found, so MailCTL Capability Host gets a plain icon. Nothing else is different.")
    with tempfile.TemporaryDirectory(prefix=".host-", dir=cache) as scratch:
        host = build_host(hashlib.sha256(engine).hexdigest(), Path(scratch))
        shutil.copy2(host, native / "MailCTL Capability Host")
    manifest = runtime_manifest(runtime)
    (resources / "python-manifest.json").write_bytes(manifest)
    runtime_id = hashlib.sha256(manifest).hexdigest()
    if expected_id is not None and runtime_id != expected_id:
        raise ValueError(f"The app's Python has the ID {runtime_id}, not the recorded {expected_id}")
    if release and expected_id is None:
        print(f"No runtime ID is recorded for this certificate on {architecture}. Before notarizing, add "
              f'"{runtime_id}" to scripts/python-runtime.json under runtimeIDs.{architecture}, keyed by '
              f"{signing['identity']!r}, and keep .build/downloads/runtimes (CONTRIBUTING.md).")
    (resources / "mailctl-capability-python-path").write_text(f"/Library/MailCTL/Python/{runtime_id}/bin/python3.13\n")
    distribution = resources / "Distribution"
    distribution.mkdir()
    for name in ("install.sh", "uninstall.sh"):
        shutil.copy2(ROOT / name, distribution / name)
    shutil.copy2(ROOT / "scripts/install_distribution.py", distribution / "install_distribution.py")
    (resources / "distribution.json").write_text(json.dumps({"format": 1, "version": version, "architecture": architecture,
        "pythonVersion": config["version"], "pythonRuntimeID": runtime_id,
        "signing": "developer-id" if release else "local"}) + "\n")
    entitlements = output / "host-entitlements.plist"
    entitlements.write_bytes(plistlib.dumps({"com.apple.security.automation.apple-events": True}))
    sign(app, signing, release, executable=True, entitlements=entitlements)
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)
    if release:
        run("/usr/bin/codesign", "--verify", "--strict", "-R", '=identifier "net.macstories.mailctl.capability-host-2" and anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists and certificate leaf[subject.OU] = "4W35M4UN6R"', app)
        build_installer(output, signing, release, architecture + "-apple-macosx26.0", version, resources)
    print(app)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--identity")
    parser.add_argument("--release", action="store_true")
    parser.add_argument("--signing-directory", type=Path, default=Path.home() / "Library/Application Support/MailCTL Signing")
    parser.add_argument("--cache", type=Path, default=ROOT / ".build/downloads")
    args = parser.parse_args()
    if args.release and not args.identity:
        parser.error("--release requires a Developer ID Application identity")
    signing = {"identity": args.identity} if args.identity else local_identity(args.signing_directory)
    build(args.output, signing, args.release, args.cache)


if __name__ == "__main__":
    main()
