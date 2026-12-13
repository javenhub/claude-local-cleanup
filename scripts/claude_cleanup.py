#!/usr/bin/env python3
"""Claude local cleanup helper. Python 3.9+, stdlib only. Never invokes uninstallers."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import stat
import subprocess
import sys
from datetime import datetime, timezone

from contextlib import closing
import tempfile
import scopes
import expanded
import guidance
import schemes
import sources
import projects
import vault
import report as pages
import review
from review import audit

SCHEMA = 2
VERSION = "2.0.0"
EXTRA = ("env-reset", "desktop-cache", "desktop-state", "logs", "account", "device-records") + tuple(expanded.MODES)
MODES = ("cache", "history", "reset", "uninstall") + EXTRA
PRODUCTS = ("code", "desktop", "both")
DISPOSITIONS = ("delete", "quarantine")
ASSETS = ("CLAUDE.md", "skills", "hooks", "commands", "agents")


def stamp():
    return datetime.now(timezone.utc).isoformat()


def lexists(path):
    return os.path.lexists(str(path))


def linked(path):
    """Includes Windows junctions even on Python before Path.is_junction()."""
    if not lexists(path):
        return False
    s = path.lstat()
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s, "st_file_attributes", 0) & 0x400)


def absolute(path):
    return Path(os.path.abspath(os.path.expanduser(str(path))))


def contains(parent, child):
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def plain_parents(path):
    for parent in path.parents:
        if linked(parent):
            raise ValueError("Linked/reparse parent; manual review required: " + str(parent))


def identity(path):
    s = path.lstat()
    return [s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns]


def process_snapshot(system):
    """Read process metadata only: never request arguments, environment or credentials."""
    try:
        if system == "Darwin":
            r = subprocess.run(
                ["ps", "-axo", "pid=,ppid=,comm="],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            records = []
            for line in r.stdout.splitlines():
                parts = line.strip().split(maxsplit=2)
                if len(parts) != 3:
                    raise ValueError("Incomplete process metadata")
                records.append({"pid": int(parts[0]), "ppid": int(parts[1]), "executable": parts[2]})
        else:
            script = (
                "Get-CimInstance Win32_Process -ErrorAction Stop | "
                "Select-Object ProcessId,ParentProcessId,Name,ExecutablePath | "
                "ConvertTo-Json -Compress"
            )
            r = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=15,
                check=True,
            )
            data = json.loads(r.stdout)
            data = [data] if isinstance(data, dict) else data
            records = [
                {
                    "pid": int(p["ProcessId"]),
                    "ppid": int(p["ParentProcessId"]),
                    "executable": str(p.get("ExecutablePath") or p["Name"]),
                }
                for p in data
            ]
        if not records or os.getpid() not in {p["pid"] for p in records}:
            raise ValueError("Current process missing from process metadata")
        return records
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        raise ValueError("Cannot verify process state; no cleanup allowed") from None


def ensure_runtime_idle(ctx):
    records = process_snapshot(ctx.system)
    found = []
    native_versions = (
        str(ctx.home / ".local/share/claude/versions").replace("\\", "/").lower().rstrip("/") + "/"
    )
    for p in records:
        path = p["executable"].replace("\\", "/").lower()
        name = path.rsplit("/", 1)[-1]
        if (
            name
            in ("claude", "claude-code", "claude-3p", "claude.exe", "claude-code.exe", "claude-3p.exe")
            or "/claude.app/" in path
            or "/claude-3p.app/" in path
            or path.startswith(native_versions)
        ):
            found.append(p["pid"])
    if found:
        raise ValueError(
            "Claude runtime active; use preview and close it normally before writing. PIDs: "
            + ",".join(str(pid) for pid in sorted(set(found)))
        )


def write_json(path, data):
    path = absolute(path)
    plain_parents(path)
    if lexists(path):
        raise ValueError("Refusing to overwrite existing output: " + str(path))
    write_private(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


class Context:
    def __init__(self, home=None, system=None, env=None):
        self.home = absolute(home or Path.home())
        self.system = system or platform.system()
        self.env = dict(os.environ if env is None else env)
        if self.system not in ("Darwin", "Windows"):
            raise ValueError(
                "Supported hosts: macOS and native Windows; WSL/Linux require separate review"
            )
        self.appdata = absolute(self.env.get("APPDATA", self.home / "AppData/Roaming"))
        self.localappdata = absolute(self.env.get("LOCALAPPDATA", self.home / "AppData/Local"))
        raw = self.env.get("CLAUDE_CONFIG_DIR")
        if raw and not Path(os.path.expanduser(raw)).is_absolute():
            raise ValueError("CLAUDE_CONFIG_DIR must be an absolute verified path")
        self.config = absolute(raw) if raw else self.home / ".claude"
        # An arbitrary custom root is not a license to erase a project/shared vault.
        # Automatic custom roots must be direct home children named .claude-*.
        if self.config != self.home / ".claude":
            if self.config.parent != self.home or not self.config.name.startswith(".claude-"):
                raise ValueError(
                    "Custom config outside direct ~/.claude-* requires manual scoped review"
                )

    def code_user(self):
        if self.system == "Darwin":
            return self.home / "Library/Application Support/Code/User"
        return self.appdata / "Code/User"

    def candidates(self, mode, product):
        if mode not in MODES or product not in PRODUCTS:
            raise ValueError("Invalid scope")
        if mode in expanded.MODES:
            return expanded.discover(self, mode, product)
        if mode in EXTRA:
            return scopes.discover(self, mode, product)
        if mode != "uninstall" and product != "code":
            raise ValueError("history/reset require --product code")
        targets, warnings = {}, []

        def add(path, kind, allow_link=False):
            path = absolute(path)
            try:
                path.lstat()
            except FileNotFoundError:
                return
            except OSError:
                warnings.append("无法核查 " + str(path))
                return
            try:
                plain_parents(path)
                if linked(path) and not allow_link:
                    raise ValueError("Root is a link/reparse point: " + str(path))
                targets[str(path)] = {"path": str(path), "kind": kind, "identity": identity(path)}
            except (ValueError, OSError) as e:
                warnings.append(str(e))

        code = product in ("code", "both")
        if code:
            if mode == "history":
                for name in ("history.jsonl", "sessions", "paste-cache", "file-history", "debug"):
                    add(self.config / name, "history")
                # Only transcripts; never whole projects/ because it also contains memory.
                root = self.config / "projects"
                try:
                    scopes._require(root, True)
                except FileNotFoundError:
                    pass
                except (ValueError, OSError):
                    warnings.append("会话根目录未核查 · " + str(root))
                else:
                    for base, dirs, files in os.walk(
                        root, followlinks=False,
                        onerror=lambda err: warnings.append("会话目录未核查 · " + str(err.filename))
                    ):
                        safe_dirs = [d for d in dirs if not linked(Path(base) / d)]
                        if len(safe_dirs) != len(dirs):
                            warnings.append("会话子目录存在链接，未纳入扫描")
                        dirs[:] = safe_dirs
                        for name in files:
                            parts = (Path(base) / name).relative_to(root).parts
                            transcript = len(parts) == 2 or (
                                len(parts) == 4 and parts[2] == "subagents" and name.startswith("agent-")
                            )
                            if transcript and name.endswith(".jsonl"):
                                add(Path(base) / name, "transcript")
            elif mode != "cache":
                add(self.config, "code-data")
                # Default root JSON belongs to the default config only.
                if self.config == self.home / ".claude":
                    for name in (".claude.json", ".claude.json.backup"):
                        add(self.home / name, "code-config")
            if mode in ("cache", "history"):
                for name in ("cache", "telemetry", "statsig", "stats-cache.json"):
                    add(self.config / name, "code-cache")
                if self.system == "Darwin":
                    add(self.home / "Library/Caches/claude-cli-nodejs", "code-cache")
            if mode == "uninstall":
                exe = "claude.exe" if self.system == "Windows" else "claude"
                add(self.home / ".local/bin" / exe, "native-executable", allow_link=True)
                for name in ("share", "state"):
                    add(self.home / ".local" / name / "claude", "native-runtime")
                ext = self.home / ".vscode/extensions"
                cache = (
                    self.home / "Library/Application Support/Code/CachedExtensionVSIXs"
                    if self.system == "Darwin"
                    else self.appdata / "Code/CachedExtensionVSIXs"
                )
                for root in (ext, cache):
                    if root.is_dir() and not linked(root):
                        for p in root.iterdir():
                            if (
                                p.name.startswith("anthropic.claude-code-")
                                and p.name.removeprefix("anthropic.claude-code-")[:1].isdigit()
                            ):
                                add(p, "vscode-extension")
                if self.system == "Darwin":
                    add(self.home / "Library/Caches/claude-cli-nodejs", "code-cache")
        if mode == "uninstall" and product in ("desktop", "both"):
            if self.system == "Darwin":
                lib = self.home / "Library"
                for group, names in {
                    "Application Support": ("Claude",),
                    "Caches": ("com.anthropic.claudefordesktop",),
                    "Logs": ("Claude",),
                    "Preferences": ("com.anthropic.claudefordesktop.plist",),
                    "Saved Application State": ("com.anthropic.claudefordesktop.savedState",),
                    "HTTPStorages": ("com.anthropic.claudefordesktop",),
                    "WebKit": ("com.anthropic.claudefordesktop",),
                }.items():
                    for name in names:
                        add(lib / group / name, "desktop-data")
            else:
                add(self.appdata / "Claude", "desktop-data")

        if mode == "uninstall" and product in ("desktop", "both") and self.system == "Darwin":
            add(self.home / "Library/Caches/com.anthropic.claudefordesktop.ShipIt", "desktop-data")
        if self.config != self.home / ".claude" and lexists(self.home / ".claude"):
            warnings.append(
                "INFO: Default ~/.claude also exists; not selected under custom config scope"
            )
        return list(targets.values()), warnings

    def plan(self, mode, product, disposition="delete", strategy=None):
        if disposition not in DISPOSITIONS:
            raise ValueError("Invalid disposition")
        if strategy is None:
            strategy = "quarantine" if disposition == "quarantine" else "lean"
            if mode in ("account", "env-reset"):
                strategy = "full"
            if mode in expanded.MODES:
                strategy = "full" if mode in expanded.FULL else "quarantine"
            if mode in ("desktop-state", "device-records"):
                strategy = "quarantine"
        if mode == "env-reset":
            if disposition == "quarantine":
                raise ValueError("本地环境重置仅支持编辑字段或先备份再编辑")
            review.check_strategy({mode}, strategy)
        raw, warnings = self.candidates(mode, product)
        entries = []
        for candidate in raw:
            issues = projects.inspect(self, [candidate])
            if issues:
                warnings.extend(issues)
                if mode in review.EXCLUSIVE:
                    entries = []
                    break
                continue
            try:
                entries.append(review.freeze(candidate, mode, product))
            except (ValueError, OSError, RuntimeError) as exc:
                warnings.append(f"Skipped {candidate['path']} ({type(exc).__name__})")
        return make_plan(self, mode, product, entries, strategy, warnings)


def safe_output(out, entries):
    out = absolute(out)
    plain_parents(out)
    if lexists(out):
        raise ValueError("Output must be new: " + str(out))
    for e in entries:
        p = Path(e["path"])
        folded = Path(str(p).casefold())
        target = Path(str(out).casefold())
        if contains(folded, target) or contains(target, folded):
            raise ValueError("Output overlaps cleanup target")
    return out


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def backup(ctx, out):
    entries, _ = ctx.candidates("uninstall", "both")
    out = safe_output(out, entries + [{"path": str(ctx.config)}])
    estimate = sum(
        vault.fingerprint(ctx.config / name)["size"]
        for name in ASSETS
        if lexists(ctx.config / name) and not linked(ctx.config / name)
    )
    vault.preflight(out, estimate)
    out.mkdir(parents=True, mode=0o700)
    copied, skipped = [], []

    def copy(src, dst):
        if linked(src):
            skipped.append({"path": str(src), "reason": "link/reparse; target not followed"})
        elif src.name in (".trash", ".git", ".DS_Store", ".credentials.json") or src.name.startswith(
            ".env"
        ):
            skipped.append({"path": str(src), "reason": "excluded backup content"})
        elif src.is_dir():
            dst.mkdir(mode=0o700)
            for child in sorted(src.iterdir()):
                copy(child, dst / child.name)
        elif src.is_file():
            shutil.copyfile(src, dst)
            if os.name != "nt":
                dst.chmod(0o600)
            before = digest(src)
            if before != digest(dst):
                raise ValueError("Backup verification failed")
            copied.append({"relative_path": str(dst.relative_to(out)), "sha256": before})
        else:
            raise ValueError("Unsupported asset file type: " + str(src))

    if lexists(ctx.config):
        plain_parents(ctx.config)
        if linked(ctx.config):
            raise ValueError("Config root is linked; back up manually before cleanup")
        for name in ASSETS:
            src = ctx.config / name
            if lexists(src):
                copy(src, out / name)
        settings = ctx.config / "settings.json"
        if settings.is_file():
            if linked(settings):
                raise ValueError("Settings link requires manual review")
            data = json.loads(settings.read_text(encoding="utf-8"))
            # Do not copy arbitrary nested values just because their key looks safe.
            safe = {}
            if data.get("effortLevel") in ("low", "medium", "high", "max", "xhigh"):
                safe["effortLevel"] = data["effortLevel"]
            if type(data.get("includeCoAuthoredBy")) is bool:
                safe["includeCoAuthoredBy"] = data["includeCoAuthoredBy"]
            if isinstance(data.get("enabledPlugins"), dict):
                safe["enabledPlugins"] = {
                    k: v for k, v in data["enabledPlugins"].items() if type(v) is bool
                }
            write_json(out / "settings.safe.json", safe)
    write_json(
        out / "backup-manifest.json",
        {
            "created_at": stamp(),
            "files": copied,
            "skipped": skipped,
            "limits": "Reusable assets only; no full rollback. Raw env/MCP/hook settings, transcripts and credentials excluded. Custom asset content may be sensitive.",
        },
    )
    return {"directory": str(out), "files_verified": len(copied), "skipped": len(skipped)}


def make_plan(ctx, mode, product, entries, strategy, warnings):
    plan = dict(
        schema=SCHEMA,
        version=VERSION,
        created_at=stamp(),
        system=ctx.system,
        home=str(ctx.home),
        config=str(ctx.config),
        mode=mode,
        product=product,
        strategy=strategy,
        disposition="quarantine" if strategy == "quarantine" else "delete",
        entries=entries,
        warnings=warnings,
    )
    if mode == "env-reset":
        plan["manual"] = review.manual_steps(product)
        plan["preserved"] = review.ENV_KEEP
        plan["disposition"] = "edit"
    plan["plan_id"] = review.checksum(plan)
    return plan


def select(ctx, data, choice, guide=None):
    if guide is not None:
        entries = schemes.select(ctx, data, choice, guide)
    else:
        entries = review.choose(ctx, data, choice)
    modes = {e["mode"] for e in entries}
    products = {e["product"] for e in entries}
    mode = next(iter(modes)) if len(modes) == 1 else "selection"
    product = next(iter(products)) if len(products) == 1 else "both"
    plan = make_plan(ctx, mode, product, entries, choice["strategy"], [])
    if guide is not None:
        plan["preset"] = choice["preset"]
        plan["plan_id"] = review.checksum({k: v for k, v in plan.items() if k != "plan_id"})
    validate_plan(ctx, plan, require_present=True)
    return plan


def validate_plan(ctx, plan, require_present=False):
    if (
        plan.get("schema") != SCHEMA
        or plan.get("system") != ctx.system
        or plan.get("home") != str(ctx.home)
        or plan.get("config") != str(ctx.config)
    ):
        raise ValueError("清单版本或环境已改变，请重新扫描")
    if plan.get("plan_id") != review.checksum({k: v for k, v in plan.items() if k != "plan_id"}):
        raise ValueError("清单内容已改变，请重新生成")
    entries = plan["entries"]
    strategy = plan["strategy"]
    disposition = "quarantine" if strategy == "quarantine" else "delete"
    if plan["mode"] == "env-reset":
        disposition = "edit"
        review.check_strategy({"env-reset"}, strategy)
        require_present = True
        expected, notices = ctx.candidates("env-reset", plan["product"])
        if (
            notices
            or plan["warnings"]
            or any(e["product"] != plan["product"] or not e.get("keys") for e in entries)
            or {e["path"] for e in entries} != {e["path"] for e in expected}
        ):
            raise ValueError("登录文件清单不完整或已变化，请先核查所选客户端并重新扫描")
    if strategy == "direct" and plan["mode"] != "env-reset":
        raise ValueError("无备份的登录字段清理仅限本地环境重置")
    if strategy == "purge":
        review.check_strategy({plan["mode"]}, strategy)
        product = plan["product"]
        if product not in ("code", "desktop") or not entries:
            raise ValueError("整项永久删除需单独核对一个产品的非空清单")
        expected, notices = ctx.candidates(plan["mode"], product)
        if (any(not w.startswith("INFO:") for w in notices + plan["warnings"])
                or any(e["product"] != product or e["mode"] != plan["mode"] for e in entries)
                or {e["path"] for e in entries} != {e["path"] for e in expected}):
            raise ValueError("重置或卸载范围不完整或已变化，请重新扫描")
        require_present = True
    if strategy not in ("lean", "full", "quarantine", "direct", "purge") or plan["disposition"] != disposition:
        raise ValueError("无效备份策略")
    modes = {e["mode"] for e in entries}
    if modes.intersection(expanded.MODES):
        review.check_strategy(modes, strategy)
    schemes.check_login(ctx, entries, strategy)
    if modes & (schemes.CREDENTIALS | expanded.SITE_MODES):
        require_present = True
    for group_mode in modes & (expanded.SITE_MODES | {"third-login"}):
        group, problems = ctx.candidates(group_mode, "desktop")
        if problems or {e["path"] for e in group} != {e["path"] for e in entries if e["mode"] == group_mode}:
            raise ValueError("站点或第三方登录清单已变化或不完整，已停止，请重新扫描")
    if ("account" in modes and strategy != "full") or (modes & review.EXCLUSIVE and len(modes) > 1):
        raise ValueError("操作范围与备份策略不兼容")
    if modes and (plan["mode"] != (next(iter(modes)) if len(modes) == 1 else "selection")):
        raise ValueError("清单模式不匹配")
    if not entries and any(not w.startswith("INFO:") for w in plan["warnings"]):
        raise ValueError("没有可安全处理的目标，请先检查警告")
    allowed = {}
    present = []
    seen = set()
    for entry in entries:
        path = Path(entry["path"])
        if path in seen or any(parent in seen for parent in path.parents):
            raise ValueError("重复或嵌套目标")
        seen.add(path)
        plain_parents(path)
        key = entry["mode"], entry["product"]
        if key not in allowed:
            if key[0] in schemes.LOGIN:
                raw = schemes.login_candidates(ctx, *key)
            else:
                raw, warnings = ctx.candidates(*key)
            allowed[key] = {item["path"]: item for item in raw}
        if not lexists(path) and not require_present:
            continue
        raw = allowed[key].get(str(path))
        if raw:
            warnings = projects.inspect(ctx, [raw])
            if warnings:
                raise ValueError(" ".join(warnings))
        if not raw or entry != review.freeze(raw, *key):
            raise ValueError("目标范围或文件内容已改变，请重新扫描 · " + str(path))
        present.append(path)
    if any(any(parent in seen for parent in p.parents) for p in seen):
        raise ValueError("包含重叠目标")
    if any(e["kind"] == "code-data" for e in entries) and scopes.shared_consumers(ctx):
        raise ValueError("发现共享依赖，需先核实并迁移相关引用")
    return present


def write_private(path, text):
    plain_parents(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8"
    ) as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def checkpoint(out, result):
    path = out / "cleanup-report.json"
    plain_parents(path)
    fd, temp = tempfile.mkstemp(dir=out, prefix=".report-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def remove_entry(path, entry):
    if linked(path):
        if entry["kind"] != "native-executable":
            raise ValueError("Unexpected linked cleanup target")
        path.unlink()
    elif path.is_dir():
        if os.name == "nt":
            for base, dirs, files in os.walk(path, followlinks=False):
                if any(linked(Path(base) / name) for name in dirs + files):
                    raise ValueError("Nested reparse point requires manual handling")
        shutil.rmtree(path)
    elif path.is_file():
        path.unlink()
    else:
        raise ValueError("Unsupported target type")


def protect_outputs(ctx, out, entries=()):
    exclusions = list(entries) + [
        {"path": path} for path in
        (expanded.base(ctx) / "Claude-3p", ctx.config, ctx.home / ".claude", sources.profile_root(ctx))
    ]
    raw, _ = ctx.candidates("uninstall", "both")
    return safe_output(out, exclusions + raw)


def asset_snapshot(ctx, product):
    """Check independent assets without copying their contents into the reset backup."""
    paths = []
    if product in ("code", "both"):
        paths.extend(
            ctx.config / name
            for name in (
                *ASSETS,
                "plugins",
                "settings.json",
                "settings.local.json",
                ".mcp.json",
                "mcp.json",
            )
        )
    if product in ("desktop", "both"):
        desktop = (
            ctx.home / "Library/Application Support/Claude"
            if ctx.system == "Darwin"
            else ctx.appdata / "Claude"
        )
        for root in (desktop, desktop.with_name("Claude-3p")):
            paths.extend(root / name for name in ("claude_desktop_config.json", "mcp-user-tool-toggles.json"))
    snapshot = {}
    for path in paths:
        plain_parents(path)
        if lexists(path):
            name = "Claude-3p/" + path.name if path.parent.name == "Claude-3p" else path.name
            snapshot[name] = vault.fingerprint(path)["sha256"]
    return snapshot


def apply(ctx, plan, out, execute=False, apps_stopped=False):
    present = validate_plan(ctx, plan)
    if not execute:
        return dict(
            dry_run=True,
            mode=plan["mode"],
            product=plan["product"],
            manual=plan.get("manual", []),
            preserved=plan.get("preserved", []),
            disposition=plan["disposition"],
            strategy=plan["strategy"],
            entries=plan["entries"],
            warnings=plan["warnings"],
            plan_id=plan["plan_id"],
        )
    if not apps_stopped:
        raise ValueError("Verify apps/extensions stopped, then use --apps-stopped")
    ensure_runtime_idle(ctx)
    entries = plan["entries"]
    if any(contains(Path(e["path"]), absolute(__file__)) for e in entries):
        raise ValueError("Cleanup helper is inside cleanup scope; run a copy outside the targets")
    out = protect_outputs(ctx, out, entries)
    out.mkdir(parents=True, mode=0o700)
    sources = set(present)
    todo = [e for e in entries if Path(e["path"]) in sources]
    strategy = plan["strategy"]
    labels = {
        "direct": "仅移除已确认的登录字段，未创建原件副本",
        "lean": "直接删除 · 已删除的目标无完整副本",
        "purge": "整项永久删除 · 未保留原件或精简资产副本",
        "full": "完整备份 · full-backup",
        "quarantine": "同卷隔离 · quarantine",
    }
    result = dict(
        started_at=stamp(),
        mode=plan["mode"],
        product=plan["product"],
        plan_id=plan["plan_id"],
        disposition=plan["disposition"],
        strategy=strategy,
        quarantined=[],
        edited=[],
        removed=[],
        already_absent=[e["path"] for e in entries if Path(e["path"]) not in sources],
        errors=[],
        backup=None,
        backup_label=labels[strategy],
        warnings=plan["warnings"],
        before_bytes=sum(e["snapshot"]["disk"] for e in todo),
        after_bytes=None,
        remaining=[e["path"] for e in todo],
        status="preparing",
        native_steps="系统卸载、登出、钥匙串及其他应用操作需单独核实",
    )
    environment = plan["mode"] == "env-reset"
    if plan.get("preset"):
        result["preset"] = plan["preset"]
    watch = environment or any(e["mode"] in schemes.CREDENTIALS | expanded.SITE_MODES | {"features"}
                               for e in entries)
    baseline = None
    if watch:
        result["asset_check"] = dict(verified=False, protected=review.ENV_KEEP if environment else review.ENV_KEEP[:2])
    if environment:
        result["login_review"] = dict(remaining_files=None, manual=review.manual_steps(plan["product"]))
    write_json(out / "reviewed-plan.json", plan)
    checkpoint(out, result)
    moved = []
    try:
        if watch:
            baseline = asset_snapshot(ctx, plan["product"])
        if strategy == "full" and present:
            result["backup"] = vault.create(ctx.home, present, out / "full-backup")
            for saved, entry in zip(result["backup"]["entries"], todo):
                if saved["sha256"] != entry["snapshot"]["sha256"]:
                    raise ValueError("备份与已审核的快照不一致")
        if strategy != "purge" and any(e["kind"] == "code-data" for e in todo):
            assets = backup(ctx, out / "reusable-assets")
            result["assets"] = assets
            if not result["backup"]:
                result["backup"] = assets
        destinations = {}
        if strategy == "quarantine":
            folder = out / "quarantine"
            folder.mkdir(mode=0o700)
            for index, path in enumerate(present):
                if path.lstat().st_dev != folder.stat().st_dev:
                    raise ValueError("隔离必须使用同一文件系统")
                destinations[str(path)] = str(folder / ("%04d-" % index + path.name))
            write_json(
                out / "quarantine-map.json", dict(paths=destinations, notice="隔离副本可能含敏感数据")
            )
        if strategy == "full" and present:
            vault.verify(ctx.home, out / "full-backup")
        ensure_runtime_idle(ctx)
        if watch and asset_snapshot(ctx, plan["product"]) != baseline:
            raise ValueError("备份期间工作资产发生变化，重新核对后再处理")
        if validate_plan(ctx, plan) != present:
            raise ValueError("备份期间目标已改变，请重新扫描")
        result["status"] = "applying"
        for index, entry in enumerate(todo):
            name = entry["path"]
            path = Path(name)
            result["current"] = name
            checkpoint(out, result)
            plain_parents(path)
            if identity(path) != entry["identity"] or vault.fingerprint(path) != entry["snapshot"]:
                raise ValueError("目标在执行期间发生变化 · " + name)
            issues = projects.inspect(ctx, [entry])
            if issues:
                raise ValueError(" ".join(issues))
            if strategy == "quarantine":
                destination = Path(destinations[name])
                plain_parents(destination)
                if lexists(destination):
                    raise ValueError("Quarantine destination exists")
                os.rename(str(path), str(destination))
                moved.append((path, destination))
                result["quarantined"].append(dict(source=name, destination=str(destination)))
                if vault.fingerprint(destination)["sha256"] != entry["snapshot"]["sha256"]:
                    raise ValueError("隔离副本校验失败")
            elif entry.get("keys"):
                if entry["mode"] == "guided-merged":
                    scopes.edit_account(path, entry["keys"], entry["raw_hash"], allowed=scopes.ACCOUNT_KEYS + expanded.FEATURES)
                elif entry["mode"] == "features":
                    scopes.edit_account(path, entry["keys"], entry["raw_hash"], allowed=expanded.FEATURES)
                else:
                    scopes.edit_account(path, entry["keys"], entry["raw_hash"])
                result["edited"].append(name)
            elif entry.get("preserve_root") and strategy == "lean":
                # Cache -> Cache.noindex is the only supported cache alias.
                # Keep the directory inode and the link. Never descend into a new link.
                children = list(path.iterdir())
                if vault.fingerprint(path) != entry["snapshot"] or identity(path) != entry["identity"]:
                    raise ValueError("缓存已变化，请重新扫描")
                for child in children:
                    plain_parents(child)
                    remove_entry(child, entry)
                if any(path.iterdir()):
                    raise ValueError("缓存目录已重新出现内容，需复查")
                result.setdefault("emptied", []).append(name)
            else:
                remove_entry(path, entry)
                result["removed"].append(name)
            if not entry.get("keys") and name not in result.get("emptied", []) and lexists(path):
                raise ValueError("目标仍然存在 · " + name)
            result["remaining"] = [e["path"] for e in todo[index + 1 :]]
            result["current"] = None
            checkpoint(out, result)
    except Exception as exc:
        result["errors"].append(str(exc))
    if watch:
        try:
            check = result["asset_check"]
            check["verified"] = baseline is not None and baseline == asset_snapshot(ctx, plan["product"])
            check["checked"] = sorted(baseline or {})
            if not check["verified"] and not result["errors"]:
                result["errors"].append("工作资产发生变化，请核查执行记录")
        except (OSError, ValueError, RuntimeError) as exc:
            result["errors"].append("工作资产复核失败 · " + type(exc).__name__)
    if environment:
        try:
            remaining, notices = ctx.candidates("env-reset", plan["product"])
            result["login_review"]["remaining_files"] = len(remaining)
            if remaining or notices:
                result["warnings"].extend(notices)
                result["errors"].append("仍有登录字段或未能核实的配置，请重新扫描")
        except (OSError, ValueError, RuntimeError) as exc:
            result["errors"].append("环境复核失败 · " + type(exc).__name__)
    if moved:
        try:
            result["vault"] = vault.register(ctx.home, moved, out)
        except Exception as exc:
            result["errors"].append("隔离登记失败，请保留路径映射 · " + str(exc))
    result["remaining"] = [
        e["path"] for e in todo
        if lexists(Path(e["path"])) and e["path"] not in result["edited"]
        and e["path"] not in result.get("emptied", [])
    ]
    try:
        result["after_bytes"] = sum(vault.fingerprint(p)["disk"] for p in present if lexists(p))
    except (OSError, ValueError, RuntimeError) as exc:
        result["errors"].append("占用复查失败 · " + type(exc).__name__)
    if not todo:
        result["backup_label"] = "目标已不存在或清单为空，本次无需创建副本。"
    elif strategy == "full" and not result["backup"]:
        result["backup_label"] = "完整备份未通过，请核对错误记录。"
    elif strategy == "quarantine" and not moved:
        result["backup_label"] = "本次没有移入隔离区的文件。"
    result["status"] = "partial-or-stopped" if result["errors"] or result["remaining"] else "complete"
    result["finished_at"] = stamp()
    checkpoint(out, result)
    write_private(out / "result.html", pages.render_result(result))
    return result


def editor_state(ctx, execute=False, apps_stopped=False):
    if execute and not apps_stopped:
        raise ValueError("Close VS Code before --execute --apps-stopped")
    if execute:
        ensure_runtime_idle(ctx)
    root = ctx.code_user()
    dbs = [root / "globalStorage/state.vscdb", root / "globalStorage/state.vscdb.backup"]
    workspaces = root / "workspaceStorage"
    if workspaces.is_dir():
        plain_parents(workspaces / "_check")
        for d in workspaces.iterdir():
            if d.is_dir() and not linked(d):
                dbs += [d / "state.vscdb", d / "state.vscdb.backup"]
    result = {"dry_run": not execute, "databases_checked": 0, "matches": [], "errors": []}
    for db in dbs:
        if not lexists(db):
            continue
        try:
            plain_parents(db)
            if linked(db):
                raise ValueError("Linked database")
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=3)) as c:
                candidates = [
                    row[0]
                    for row in c.execute(
                        "SELECT key FROM ItemTable WHERE lower(key) LIKE '%anthropic.claude-code%'"
                    )
                ]
                keys = []
                for key in candidates:
                    if key.lower() == "anthropic.claude-code" or key.lower().startswith(
                        "secret://anthropic.claude-code/"
                    ):
                        keys.append(key)
                    elif key.startswith("secret://{"):
                        try:
                            meta = json.loads(key[len("secret://") :])
                            if str(meta.get("extensionId", "")).lower() == "anthropic.claude-code":
                                keys.append(key)
                        except (ValueError, TypeError, AttributeError):
                            pass
                count = len(keys)
            result["databases_checked"] += 1
            if count:
                if execute:
                    with closing(sqlite3.connect(str(db), timeout=3)) as c, c:
                        if c.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                            raise ValueError("Database integrity check failed before write")
                        c.execute("PRAGMA secure_delete=ON")
                        c.executemany("DELETE FROM ItemTable WHERE key = ?", [(key,) for key in keys])
                        c.commit()
                        remaining = any(
                            c.execute("SELECT 1 FROM ItemTable WHERE key = ?", (key,)).fetchone()
                            for key in keys
                        )
                        if remaining or c.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                            raise ValueError("Post-write verification failed")
                result["matches"].append({"database": str(db), "records": count, "removed": execute})
        except (ValueError, OSError, sqlite3.Error) as e:
            result["errors"].append({"database": str(db), "error_type": type(e).__name__})
    return result


def read_object(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("需要 JSON 对象")
    return data


def save_plan(ctx, plan, out):
    path = protect_outputs(ctx, out, plan["entries"])
    write_json(path, plan)
    return plan


def default_panel_folder(ctx):
    if ctx.system == "Darwin":
        return ctx.home / "Library/Application Support/Claude Local Cleanup/Batches"
    return ctx.localappdata / "Claude Local Cleanup/Batches"


def execute_cli(ctx, args):
    if args.command == "panel":
        import panel

        advice = read_object(absolute(args.advice)) if args.advice else None
        return panel.launch(ctx, args.out or default_panel_folder(ctx), args.browser, not args.no_open, advice)
    if args.command == "brief":
        return guidance.brief(audit(ctx, args.browser))
    if args.command in (None, "audit"):
        data = audit(ctx, getattr(args, "browser", False))
        if not getattr(args, "out", None):
            return review.public(data)
        folder = protect_outputs(ctx, args.out)
        folder.mkdir(mode=0o700, parents=True)
        write_json(folder / "audit.json", data)
        write_private(folder / "review.html", pages.render(review.public(data)))
        return dict(
            audit_id=data["audit_id"],
            items=len(data["items"]),
            warnings=data["warnings"],
            html=str(folder / "review.html"),
            audit=str(folder / "audit.json"),
        )
    if args.command == "browser":
        return dict(profiles=scopes.browser(ctx), dry_run=True)
    if args.command == "plan":
        product = args.product or (expanded.MODES.get(args.mode) or [None])[0] or (
            "both"
            if args.mode in ("uninstall", "logs", "account", "env-reset")
            else "desktop"
            if args.mode.startswith("desktop-") or args.mode == "device-records"
            else "code"
        )
        strategy = args.strategy
        if args.disposition == "quarantine":
            if strategy and strategy != "quarantine":
                raise ValueError("处理方式和备份策略冲突")
            strategy = "quarantine"
        if not strategy:
            strategy = (
                "lean"
                if args.mode in review.LIGHT
                else "full"
                if (args.mode in ("account", "env-reset") or args.mode in expanded.FULL or args.disposition == "delete")
                else "quarantine"
            )
        if args.disposition == "delete" and strategy == "quarantine":
            raise ValueError("处理方式和备份策略冲突")
        review.check_strategy({args.mode}, strategy)
        plan = ctx.plan(args.mode, product, strategy=strategy)
        if strategy == "purge":
            validate_plan(ctx, plan, require_present=True)
        return save_plan(ctx, plan, args.out)
    if args.command == "select":
        plan = select(ctx, read_object(args.audit), read_object(args.selection))
        return save_plan(ctx, plan, args.out)
    if args.command == "backup":
        ensure_runtime_idle(ctx)
        if args.plan:
            plan = read_object(args.plan)
            paths = validate_plan(ctx, plan, require_present=True)
            return vault.create(ctx.home, paths, protect_outputs(ctx, args.out, plan["entries"]))
        return backup(ctx, absolute(args.out))
    if args.command == "apply":
        file = absolute(args.plan)
        plan = read_object(file)
        if args.execute and "confirm_account" in schemes.confirmations(plan) and not args.confirm_account:
            raise ValueError("请确认所选本地凭据仅属于待清理账号 --confirm-account")
        if args.execute and "confirm_sync" in schemes.confirmations(plan) and not args.confirm_sync:
            raise ValueError("请确认离线内容已同步 --confirm-sync")
        if args.execute and plan["strategy"] == "purge" and not args.confirm_loss:
            raise ValueError("整项永久删除不留备份，需单独确认 --confirm-loss")
        if any(contains(Path(e["path"]), file) for e in plan["entries"]):
            raise ValueError("清单位于处理目标内")
        review.check_strategy({e["mode"] for e in plan["entries"]}, plan["strategy"])
        return apply(ctx, plan, absolute(args.out), args.execute, args.apps_stopped)
    if args.command == "verify":
        return vault.verify(ctx.home, absolute(args.batch))
    if args.command == "backups":
        return dict(batches=vault.batches(ctx.home, absolute(args.parent)))
    if args.command == "restore":
        if args.execute:
            if not args.apps_stopped:
                raise ValueError("需先核实相关应用已停止")
            ensure_runtime_idle(ctx)
        export = protect_outputs(ctx, args.export) if args.export else None
        return vault.restore(ctx.home, absolute(args.batch), args.index, args.execute, export)
    if args.command == "editor-state":
        output = protect_outputs(ctx, args.out, [{"path": str(ctx.code_user())}])
        result = editor_state(ctx, args.execute, args.apps_stopped)
        write_json(output, result)
        return result
    raise ValueError("Unknown command")


def main():
    parser = argparse.ArgumentParser(description="Claude Local Cleanup · 默认仅显示只读检查结果")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command")
    live = sub.add_parser("panel", help="打开仅限本机的交互式清理面板")
    live.add_argument("--advice", help="Agent 的本机建议 JSON，仅显示文字和筛选已核实缓存")
    brief = sub.add_parser("brief", help="输出给 Agent 的只读统计，不含原始路径和登录值")
    brief.add_argument("--browser", action="store_true", help="经用户选择，附带 Chrome 只读检查")
    live.add_argument("--out", help="隔离区与本地操作记录的父目录")
    live.add_argument("--browser", action="store_true", help="只读检查 Chrome")
    live.add_argument("--no-open", action="store_true", help="在终端显示本机临时链接，不自动打开浏览器")
    scan = sub.add_parser("audit", help="只读扫描，可输出离线 HTML 与私有清单")
    scan.add_argument("--out", help="新建的报告目录")
    scan.add_argument("--browser", action="store_true", help="同时只读检查 Chrome")
    sub.add_parser("browser", help="只读检查 Chrome 站点数据")
    plan = sub.add_parser("plan", help="生成单一范围清单")
    plan.add_argument("--mode", choices=MODES, required=True)
    plan.add_argument("--product", choices=PRODUCTS)
    plan.add_argument("--strategy", choices=("lean", "full", "quarantine", "direct", "purge"))
    plan.add_argument("--disposition", choices=DISPOSITIONS)
    selection = sub.add_parser("select", help="按已有选择文件核实并锁定范围（兼容旧版）")
    selection.add_argument("--audit", required=True)
    selection.add_argument("--selection", required=True)
    backup_cmd = sub.add_parser("backup", help="备份可复用资产，提供 --plan 时完整备份所选内容")
    backup_cmd.add_argument("--plan")
    run = sub.add_parser("apply", help="预览或执行已核实清单")
    run.add_argument("--plan", required=True)
    run.add_argument("--confirm-account", action="store_true", help="确认所选凭据和字段的账号归属")
    run.add_argument("--confirm-sync", action="store_true", help="确认站点离线内容已同步")
    run.add_argument("--confirm-loss", action="store_true", help="确认整项永久删除且不保留资产副本")
    editor = sub.add_parser("editor-state", help="仅用于已授权的编辑器卸载流程")
    sub.add_parser("backups", help="列出并校验批次").add_argument("--parent", required=True)
    sub.add_parser("verify", help="校验批次").add_argument("--batch", required=True)
    restore = sub.add_parser("restore", help="预览或恢复。目标冲突时使用 --export")
    restore.add_argument("--batch", required=True)
    restore.add_argument(
        "--index", action="append", type=int, default=[], help="从 1 开始，可重复。省略表示全部"
    )
    restore.add_argument("--export", help="将恢复内容导出到全新目录")
    for action in (run, editor, restore):
        action.add_argument("--execute", action="store_true")
        action.add_argument("--apps-stopped", action="store_true")
    for action in (plan, selection, backup_cmd, run, editor):
        action.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        result = execute_cli(Context(), args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if result.get("errors") or result.get("remaining") else 0
    except (
        ValueError,
        RuntimeError,
        OSError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
    ) as exc:
        message = (
            str(exc)
            if type(exc) in (ValueError, RuntimeError) or isinstance(exc, OSError)
            else "输入格式或字段无效"
        )
        print(
            json.dumps(dict(error_type=type(exc).__name__, message=message), ensure_ascii=False),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    if os.name != "nt":
        os.umask(0o077)
    sys.exit(main())
