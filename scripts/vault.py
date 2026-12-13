"""Verified, local Claude snapshots. Process and user consent checks belong to the CLI."""

import ctypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
from types import SimpleNamespace

import scopes
import expanded


def _has_reparse(info):
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _plain(path):
    """Check ancestors from the filesystem root, including path itself."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Expected an absolute path without traversal")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(info.st_mode) or _has_reparse(info):
            raise ValueError("Linked or non-directory parent: " + str(part))


def _unchanged(before, after):
    def key(s):
        return (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns)

    if key(before) != key(after):
        raise ValueError("File changed during snapshot")


def _read(path, info):
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags | getattr(os, "O_NONBLOCK", 0))
    stream = os.fdopen(fd, "rb")
    try:
        _unchanged(info, os.fstat(fd))
    except Exception:
        stream.close()
        raise
    return stream


def _snapshot(path, destination=None):
    """Copy while hashing length-delimited, name-sorted nodes. Never dereference a link."""
    _plain(path.parent)
    if destination is not None:
        _plain(destination.parent)
    digest = hashlib.sha256()
    totals = {"size": 0, "disk": 0, "files": 0, "links": 0}

    def visit(source, name, target):
        info = source.lstat()
        mode = info.st_mode
        link = stat.S_ISLNK(mode)
        if (_has_reparse(info) and not link) or not (link or stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise ValueError("Unsupported file or reparse point: " + str(source))
        if hasattr(info, "st_blocks"):
            totals["disk"] += info.st_blocks * 512
        elif not stat.S_ISDIR(mode):
            totals["disk"] += info.st_size
        size = info.st_size if stat.S_ISREG(mode) else 0
        link_target = os.readlink(source) if link else None
        is_dir_link = link and bool(getattr(info, "st_file_attributes", 0) & 0x10)
        header = [name, mode, size, link_target, is_dir_link]
        digest.update(json.dumps(header, ensure_ascii=True).encode("ascii") + b"\n")
        if link:
            totals["links"] += 1
            totals["files"] += 1
            if target is not None:
                target.symlink_to(link_target, target_is_directory=is_dir_link)
                # macOS applies the CLI umask even to the link itself.
                if os.chmod in os.supports_follow_symlinks and os.name != "nt":
                    os.chmod(target, stat.S_IMODE(mode), follow_symlinks=False)
        elif stat.S_ISDIR(mode):
            if target is not None:
                target.mkdir(mode=0o700)
            for child in sorted(source.iterdir(), key=lambda p: p.name):
                visit(child, name + "/" + child.name, target / child.name if target else None)
        else:
            totals["files"] += 1
            totals["size"] += size
            with _read(source, info) as reader:
                writer = target.open("xb") if target is not None else None
                try:
                    for block in iter(lambda: reader.read(1024 * 1024), b""):
                        digest.update(block)
                        if writer:
                            writer.write(block)
                    if reader.tell() != size:
                        raise ValueError("Incomplete snapshot read")
                    _unchanged(info, os.fstat(reader.fileno()))
                finally:
                    if writer:
                        writer.close()
        if target is not None and not link:
            shutil.copystat(source, target, follow_symlinks=False)
        _unchanged(info, source.lstat())

    visit(path, "", destination)
    return {"sha256": digest.hexdigest(), **totals}


def fingerprint(path):
    return _snapshot(path)


def preflight(out, size):
    """Check the nearest existing filesystem without creating a probe directory."""
    _plain(out.parent)
    if type(size) is not int or size < 0:
        raise ValueError("Invalid backup size")
    ancestor = next(p for p in out.parents if p.exists())
    free = shutil.disk_usage(ancestor).free
    required = size + 16 * 1024 * 1024
    if free < required:
        raise ValueError(f"Insufficient free space: need {required} bytes, have {free}")


def _allowed(home):
    config = home / ".claude"
    raw = os.environ.get("CLAUDE_CONFIG_DIR")
    if raw:
        candidate = Path(raw).expanduser()
        if candidate.parent == home and candidate.name.startswith(".claude-"):
            config = candidate
    appdata = home / "AppData/Roaming"
    if os.name == "nt" and os.environ.get("APPDATA"):
        appdata = Path(os.environ["APPDATA"])
    ctx = SimpleNamespace(
        home=home, system="Windows" if os.name == "nt" else "Darwin", config=config, appdata=appdata
    )
    allowed = {
        config,
        home / ".local/share/claude",
        home / ".local/state/claude",
        home / ".local/bin" / ("claude.exe" if os.name == "nt" else "claude"),
    }
    allowed.update(
        config / name
        for name in (
            "history.jsonl",
            "sessions",
            "paste-cache",
            "file-history",
            "debug",
            "cache",
            "telemetry",
            "statsig",
            "stats-cache.json",
        )
    )
    cache = appdata if os.name == "nt" else home / "Library/Application Support"
    extensions = {home / ".vscode/extensions", cache / "Code/CachedExtensionVSIXs"}
    if os.name == "nt":
        allowed.add(appdata / "Claude")
    else:
        allowed.update(
            home / "Library" / rel
            for rel in (
                "Caches/claude-cli-nodejs",
                "Application Support/Claude",
                "Logs/Claude",
                "Caches/com.anthropic.claudefordesktop",
                "Preferences/com.anthropic.claudefordesktop.plist",
                "Saved Application State/com.anthropic.claudefordesktop.savedState",
                "HTTPStorages/com.anthropic.claudefordesktop",
                "WebKit/com.anthropic.claudefordesktop",
            )
        )
    for mode, product in [
        ("desktop-cache", "desktop"),
        ("logs", "both"),
        ("account", "both"),
        ("device-records", "desktop"),
        ("desktop-state", "desktop"),
    ]:
        allowed.update(scopes.allowed_targets(ctx, mode, product))

    def accepts(path):
        if path in allowed or scopes.is_account_backup(ctx, path) or expanded.restorable(ctx, path):
            return True
        if path.parent in extensions and re.match(r"anthropic\.claude-code-[0-9]", path.name):
            return True
        if path.is_relative_to(config / "projects") and path.name.endswith(".jsonl"):
            parts = path.relative_to(config / "projects").parts
            return len(parts) == 2 or (
                len(parts) == 4 and parts[2] == "subagents" and path.name.startswith("agent-")
            )
        return False

    return accepts


def _safe_paths(home, paths, out):
    _plain(home)
    _plain(out)
    accepts = _allowed(home)
    roots = set()
    for path in paths:
        if not path.is_relative_to(home) or path == home or ".." in path.parts:
            raise ValueError("Backup path outside the profile")
        if os.name == "nt" and any(
            ":" in p or p.endswith((" ", ".")) or Path(p).is_reserved()
            for p in path.relative_to(home).parts
        ):
            raise ValueError("Unsafe Windows path")
        if not accepts(path):
            raise ValueError("Unsupported Claude backup target: " + str(path))
        # Case-insensitive volumes can otherwise hide output inside its source.
        path = Path(str(path).casefold())
        if path in roots:
            raise ValueError("Duplicate backup target")
        roots.add(path)
    out = Path(str(out).casefold())
    for path in roots:
        if roots.intersection(path.parents) or path.is_relative_to(out) or out.is_relative_to(path):
            raise ValueError("Overlapping backup paths")


def _summary(data, out):
    return {
        **data,
        "directory": str(out),
        "files_verified": sum(e["files"] for e in data["entries"]),
        "size": sum(e["size"] for e in data["entries"]),
        "disk": sum(e["disk"] for e in data["entries"]),
    }


def _manifest_hash(data):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def _commit(home, entries, out, strategy):
    data = {
        "schema": 1,
        "strategy": strategy,
        "home": str(home),
        "entries": entries,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    data["manifest_sha256"] = _manifest_hash(data)
    with tempfile.TemporaryDirectory(dir=out, prefix=".index-") as folder:
        staged = Path(folder) / "vault.json"
        with staged.open("x", encoding="utf-8") as stream:
            if os.name != "nt":
                os.fchmod(stream.fileno(), 0o600)
            json.dump(data, stream, ensure_ascii=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        _publish(staged, out / "vault.json")
    return _summary(data, out)


def _check(info, expected):
    if any(info[k] != expected.get(k) for k in ("sha256", "files", "size")):
        raise ValueError("Backup content or metadata changed")


def _payload(home, original, stored):
    _plain(stored.parent)
    native = home / ".local/bin" / ("claude.exe" if os.name == "nt" else "claude")
    if stored.is_symlink() and original != native:
        raise ValueError("Unexpected link at the backup root")
    return fingerprint(stored)


def create(home, paths, out):
    """Explicit full strategy. Directory mode protects the original permissions inside."""
    _safe_paths(home, paths, out)
    if os.path.lexists(out):
        raise ValueError("Backup output must be new")
    originals = [_payload(home, p, p) for p in paths]
    preflight(out, sum(max(e["size"], e["disk"]) for e in originals))
    out.mkdir(mode=0o700, parents=True)
    (out / "data").mkdir(mode=0o700)
    entries = []
    for index, (path, original) in enumerate(zip(paths, originals), 1):
        relative = Path("data") / str(index)
        _check(_snapshot(path, out / relative), original)
        copied = fingerprint(out / relative)
        _check(copied, original)
        entries.append({"index": index, "path": str(path), "relative_path": str(relative), **copied})
    for path, original in zip(paths, originals):
        _check(fingerprint(path), original)
    return _commit(home, entries, out, "full")


def register(home, pairs, out):
    """Index completed moves only, retaining the originals in quarantine."""
    _safe_paths(home, [path for path, _ in pairs], out)
    entries = []
    seen = set()
    for index, (path, moved) in enumerate(pairs, 1):
        if moved.parent != out / "quarantine" or moved.name == ".." or moved in seen:
            raise ValueError("Invalid quarantine destination")
        seen.add(moved)
        entries.append(
            {
                "index": index,
                "path": str(path),
                "relative_path": str(moved.relative_to(out)),
                **_payload(home, path, moved),
            }
        )
    return _commit(home, entries, out, "quarantine")


def verify(home, out):
    """Validate the manifest as untrusted input before reading any referenced path."""
    _plain(out)
    manifest = out / "vault.json"
    info = manifest.lstat()
    if not stat.S_ISREG(info.st_mode) or _has_reparse(info):
        raise ValueError("Invalid vault manifest")
    with _read(manifest, info) as stream:
        data = json.load(stream)
    _unchanged(info, manifest.lstat())
    if (
        not isinstance(data, dict)
        or data.get("schema") != 1
        or data.get("home") != str(home)
        or data.get("strategy") not in ("full", "quarantine")
        or not isinstance(data.get("created_at"), str)
        or not isinstance(data.get("entries"), list)
    ):
        raise ValueError("Invalid vault or wrong profile")
    checksum = data.pop("manifest_sha256", None)
    if checksum != _manifest_hash(data):
        raise ValueError("Vault manifest checksum mismatch")
    data["manifest_sha256"] = checksum
    paths, payloads = [], set()
    for index, entry in enumerate(data["entries"], 1):
        if (
            not isinstance(entry, dict)
            or entry.get("index") != index
            or not isinstance(entry.get("path"), str)
            or not isinstance(entry.get("relative_path"), str)
            or not all(type(entry.get(k)) is int and entry[k] >= 0 for k in ("files", "size", "disk"))
        ):
            raise ValueError("Invalid vault entry")
        path = Path(entry["path"])
        relative = Path(entry["relative_path"])
        if data["strategy"] == "full":
            valid = relative == Path("data") / str(index)
        else:
            valid = relative.parent == Path("quarantine") and relative.name != ".."
        if (
            not valid
            or relative in payloads
            or str(relative) != entry["relative_path"]
            or str(path) != entry["path"]
            or (os.name == "nt" and ":" in relative.name)
        ):
            raise ValueError("Invalid vault path")
        paths.append(path)
        payloads.add(relative)
    _safe_paths(home, paths, out)
    for entry in data["entries"]:
        _check(_payload(home, Path(entry["path"]), out / entry["relative_path"]), entry)
    return _summary(data, out)


def batches(home, parent):
    """List and verify direct vaults and completed cleanup batches only."""
    _plain(parent)
    result = []
    for child in sorted(parent.iterdir()):
        try:
            _plain(child)
        except ValueError:
            continue
        for out in (child, child / "full-backup"):
            try:
                _plain(out)
                if not os.path.lexists(out / "vault.json"):
                    continue
                meta = verify(home, out)
                count = len(meta.pop("entries"))
                meta.pop("home")
                result.append({**meta, "count": count, "valid": True})
            except (ValueError, OSError) as exc:
                result.append({"directory": str(out), "valid": False, "error": str(exc)})
    return result


def _publish(source, target):
    """Use an exclusive rename: a concurrent application restart cannot be overwritten."""
    if os.name == "nt":
        os.rename(source, target)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        # macOS renamex_np, RENAME_EXCL
        result = libc.renamex_np(os.fsencode(source), os.fsencode(target), 4)
    elif hasattr(libc, "renameat2"):
        # Linux test hosts, AT_FDCWD / RENAME_NOREPLACE
        result = libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1)
    else:
        raise ValueError("Exclusive rename unavailable on this host")
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(target))


def restore(home, out, indices, execute=False, export=None):
    """Preview or copy verified entries. Never merge, overwrite, or consume a backup."""
    meta = verify(home, out)
    entries = meta["entries"]
    if any(type(i) is not int or not 1 <= i <= len(entries) for i in indices) or len(indices) != len(
        set(indices)
    ):
        raise ValueError("Select unique, one-based entry numbers")
    selected = [entries[i - 1] for i in indices] if indices else entries
    if export is not None:
        _plain(export)
        if os.path.lexists(export) or export.is_relative_to(out):
            raise ValueError("Export must be a new directory outside the vault")
    rows = []
    for entry in selected:
        path = Path(entry["path"])
        target = path if export is None else export / path.relative_to(home)
        _plain(target.parent)
        rows.append(
            {
                "index": entry["index"],
                "path": str(path),
                "destination": str(target),
                "conflict": os.path.lexists(target),
            }
        )
    result = {"directory": str(out), "dry_run": not execute, "entries": rows, "restored": []}
    if not execute:
        return result
    if any(row["conflict"] for row in rows):
        raise ValueError("Destination exists. Select other entries or export to a new directory.")
    volumes = {}
    for row, entry in zip(rows, selected):
        target = Path(row["destination"])
        current = next(p for p in target.parents if p.exists())
        device = current.stat().st_dev
        volumes[device] = volumes.get(device, 0) + max(entry["size"], entry["disk"])
        preflight(target, volumes[device])
    if export is not None:
        export.mkdir(mode=0o700, parents=True)
    try:
        for row, entry in zip(rows, selected):
            target = Path(row["destination"])
            _plain(target.parent)
            for parent in reversed(target.parents):
                if not parent.exists():
                    parent.mkdir(mode=0o700)
            _plain(target.parent)
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=".restore-") as staging:
                staged = Path(staging) / "item"
                _check(_snapshot(out / entry["relative_path"], staged), entry)
                _check(fingerprint(staged), entry)
                _plain(target.parent)
                _publish(staged, target)
            result["restored"].append(str(target))
    except (OSError, ValueError) as exc:
        if result["restored"]:
            done = json.dumps(result["restored"], ensure_ascii=False)
            raise ValueError(f"Restore interrupted. Already restored {done}. {exc}") from exc
        raise
    return result
