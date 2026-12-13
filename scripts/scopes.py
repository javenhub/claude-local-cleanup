"""Narrow desktop, account and browser scopes. Discovery never modifies user data."""

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
from contextlib import closing


ACCOUNT_KEYS = (
    "oauthAccount",
    "accountUuid",
    "oauth:tokenCache",
    "oauth:tokenCacheV2",
    "lastKnownAccountUuid",
)
# The credential store can also hold MCP authorizations. Limit this key to that file.
LOGIN_KEYS = ACCOUNT_KEYS + ("claudeAiOauth",)
CACHE_DIRS = (
    "Cache",
    "Cache.noindex",
    "Code Cache",
    "GPUCache",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
    "GPUPersistentCache",
    "GraphiteDawnCache",
)
STATE_FILES = ("window-state.json", "vm-support-probe.json")
SITES = ("claude.ai", "claude.com", "anthropic.com")


def allowed_targets(ctx, mode, product):
    """Exact candidates, including missing paths so restore can use the same scope."""
    if product not in ("code", "desktop", "both"):
        raise ValueError("未知产品")
    if mode in ("device-records", "desktop-cache", "desktop-state") and product != "desktop":
        raise ValueError("该范围仅适用于桌面版")
    desktop = (
        ctx.home / "Library/Application Support" if ctx.system == "Darwin" else ctx.appdata
    ) / "Claude"
    targets = {}
    if mode == "desktop-cache":
        for name in CACHE_DIRS:
            targets[desktop / name] = mode
        if ctx.system == "Darwin":
            for name in ("com.anthropic.claudefordesktop", "com.anthropic.claudefordesktop.ShipIt"):
                targets[ctx.home / "Library/Caches" / name] = mode
    elif mode == "desktop-state":
        for name in STATE_FILES:
            targets[desktop / name] = mode
    elif mode == "logs":
        if product in ("code", "both"):
            targets[ctx.config / "debug"] = "code-logs"
        if product in ("desktop", "both"):
            for name in ("logs", "Crashpad", "sentry"):
                targets[desktop / name] = "desktop-logs"
            if ctx.system == "Darwin":
                targets[ctx.home / "Library/Logs/Claude"] = "desktop-logs"
    elif mode in ("account", "env-reset"):
        if product in ("code", "both"):
            root = ctx.home if ctx.config == ctx.home / ".claude" else ctx.config
            targets[root / ".claude.json"] = "account-json"
            targets[root / ".claude.json.backup"] = "account-json"
            targets[ctx.config / ".credentials.json"] = "code-credentials"
        if product in ("desktop", "both"):
            targets[desktop / "config.json"] = "account-json"
            targets[desktop / "config.json.journal"] = "desktop-journal"
    elif mode == "device-records":
        for name in ("ant-did", "ant-device-registry.json"):
            targets[desktop / name] = mode
    else:
        raise ValueError("未知清理范围")
    return targets


def is_account_backup(ctx, path):
    return (
        path.parent == ctx.config / "backups"
        and re.fullmatch(r"\.claude\.json\.backup\.(?:[0-9]{10}|[0-9]{13})", path.name) is not None
    )


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _inspect(path, allow_leaf_link=False):
    """Check ancestors before probing any child, including Windows junctions."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("路径不安全")
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if _linked(info) and not (part == path and allow_leaf_link):
            raise ValueError("链接或重解析点")
    return info


def _require(path, directory):
    info = _inspect(path)
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("需要目录")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("需要独立普通文件")
    return info


def _children(path, warnings):
    try:
        _require(path, True)
        return sorted(path.iterdir())
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        warnings.append("目录不可访问或含链接，未核查 " + str(path))
        return []


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("JSON 含重复字段")
    return result


def _invalid_number(_):
    raise ValueError("无效 JSON 数字")


def _account_data(raw):
    try:
        data = json.loads(
            raw.decode("utf-8-sig"),
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_number,
            parse_float=str,
            parse_int=str,
        )
    except (ValueError, RecursionError):
        raise ValueError("无法无损解析账号配置") from None
    if not isinstance(data, dict):
        raise ValueError("账号配置顶层必须是对象")
    return data


def discover(ctx, mode, product):
    targets = allowed_targets(ctx, mode, product)
    warnings = []
    if mode in ("account", "env-reset") and product in ("code", "both"):
        for child in _children(ctx.config / "backups", warnings):
            if is_account_backup(ctx, child):
                targets[child] = "account-json"
    entries = {}
    for path, kind in targets.items():
        entry = {"kind": kind}
        alias = False
        try:
            if kind == "desktop-cache" and path.name == "Cache":
                info = _inspect(path, allow_leaf_link=True)
                if _linked(info):
                    sibling = path.with_name("Cache.noindex")
                    if not stat.S_ISLNK(info.st_mode) or Path(os.readlink(path)) not in (
                        Path(sibling.name),
                        sibling,
                    ):
                        raise ValueError("未核实的缓存链接")
                    alias = True
                    path = sibling
                    entry["preserve_root"] = True
                    entry["note"] = (
                        "直接清理保留 Cache.noindex 目录及链接。隔离或备份后移除整目录，"
                        "链接将在应用重建或恢复前暂时悬空。"
                    )
            directory = kind in ("desktop-logs", "code-logs", "desktop-cache")
            _require(path, directory)
            if kind == "account-json" or mode == "env-reset":
                data = _account_data(path.read_bytes())
                permitted = LOGIN_KEYS if kind == "code-credentials" else ACCOUNT_KEYS
                keys = [key for key in permitted if key in data]
                if not keys:
                    continue
                entry["keys"] = keys
            entry["path"] = str(path)
            entries.setdefault(path, entry)
        except FileNotFoundError:
            if alias:
                warnings.append("缓存链接目标缺失，跳过 " + str(path))
        except (OSError, ValueError):
            warnings.append("路径、类型或内容无法安全核实，跳过 " + str(path))
    return list(entries.values()), warnings


def _remove_members(raw, keys, allowed=LOGIN_KEYS):
    """Retain raw member text so large numbers and escapes survive the edit."""
    data = _account_data(raw)
    if not keys or not set(keys) <= set(allowed) or not set(keys) <= data.keys():
        raise ValueError("账号字段与清单不符")
    text = raw.decode("utf-8-sig")
    decoder = json.JSONDecoder(parse_int=str, parse_float=str)
    whitespace = re.compile(r"\s*")
    separator = re.compile(r"\s*:\s*")
    pos = text.index("{") + 1
    prefix = text[:pos]
    retained = []
    # The full parse above validated all delimiters and rejected duplicate names.
    for key in data:
        start = pos
        pos = whitespace.match(text, pos).end()
        _, pos = decoder.raw_decode(text, pos)
        pos = separator.match(text, pos).end()
        _, pos = decoder.raw_decode(text, pos)
        if key not in keys:
            retained.append(text[start:pos])
        end = pos
        pos = whitespace.match(text, pos).end() + 1
    result = (prefix + ",".join(retained) + text[end:]).encode("utf-8")
    if raw.startswith(b"\xef\xbb\xbf"):
        result = b"\xef\xbb\xbf" + result
    if _account_data(result) != {k: v for k, v in data.items() if k not in keys}:
        raise ValueError("账号编辑校验失败")
    return result


def edit_account(path, keys, expected_sha256, *, allowed=LOGIN_KEYS):
    """Only update selected top-level fields in a previously verified, backed-up file."""
    if "claudeAiOauth" in keys and path.name != ".credentials.json":
        raise ValueError("登录凭据字段仅限 Claude Code 凭据文件")
    original = _require(path, False)
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("账号配置自预览后已变动")
    result = _remove_members(raw, keys, allowed)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".claude-edit-")
    try:
        with os.fdopen(fd, "wb") as stream:
            staged = os.fstat(stream.fileno())
            stream.write(result)
            stream.flush()
            os.fsync(stream.fileno())
        temp = Path(name)
        if not os.path.samestat(staged, _require(temp, False)) or temp.read_bytes() != result:
            raise ValueError("临时文件校验失败，保留原配置")
        current = _require(path, False)
        if (
            not os.path.samestat(original, current)
            or hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha256
        ):
            raise ValueError("写入前账号配置已变动")
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    _require(path, False)
    if path.read_bytes() != result:
        raise ValueError("账号配置写入后复核失败，请核对备份及当前文件")


def _safe_query(path, read):
    """Only query a closed, rollback-mode SQLite file. Never open WAL or sidecars."""
    # SQLite may create shared-memory sidecars even on read-only WAL connections.
    _require(path, False)
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            continue
        raise ValueError("数据库存在未核实的附属文件")
    with path.open("rb") as stream:
        header = stream.read(20)
    if header[:16] != b"SQLite format 3\x00" or header[18:] != b"\x01\x01":
        raise ValueError("数据库格式或日志模式无法只读核实")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        return read(db)


def _cookie_count(path, include_partitions=False):
    def read(db):
        where = " OR ".join(["host_key = ? OR host_key LIKE ?"] * len(SITES))
        params = [v for site in SITES for v in (site, "%." + site)]
        total = db.execute("SELECT count(*) FROM cookies WHERE " + where, params).fetchone()[0]
        if not include_partitions:
            return total
        # Do not retrieve cookie names, values, top-frame site keys or third-party hosts.
        cols = {r[1] for r in db.execute("PRAGMA table_info(cookies)")}
        if "top_frame_site_key" not in cols:
            return total, None
        partitions = ["https://" + s for s in SITES]
        count = db.execute(
            "SELECT count(*) FROM cookies WHERE top_frame_site_key IN (?,?,?)", partitions
        ).fetchone()[0]
        return total, count
    return _safe_query(path, read)


def _quota_count(path):
    def read(db):
        columns = {c[1] for c in db.execute("PRAGMA table_info(buckets)")}
        if "host" not in columns:
            raise ValueError("配额格式未核实")
        where = " OR ".join(["host = ? OR host LIKE ?"] * len(SITES))
        params = [v for site in SITES for v in (site, "%." + site)]
        return db.execute("SELECT count(*) FROM buckets WHERE " + where, params).fetchone()[0]
    return _safe_query(path, read)


def _other_stores(profile):
    # Presence of a shared store is not proof of any particular site's data.
    shared = []
    details = []
    for name in ("Local Storage", "Session Storage", "Service Worker", "WebStorage",
                 "SharedStorage", "File System", "Storage/ext"):
        try:
            _inspect(profile / name)
            shared.append(name)
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            details.append(name + " 未核查（受限或链接）")
    if shared:
        details.append("共享存储存在，站点归属未核查 · " + "、".join(shared))
    for name in ("WebStorage/QuotaManager", "QuotaManager"):
        try:
            details.append("目标域配额登记 " + str(_quota_count(profile / name)) + " 条")
        except FileNotFoundError:
            continue
        except (OSError, ValueError, sqlite3.Error):
            details.append("配额登记未核查（锁定或版本差异）")
    extension = "fcoeoabgfenejglbffodgkkbkcdhcgfn"
    for folder in ("Extensions", "Local Extension Settings", "Sync Extension Settings",
                   "IndexedDB/chrome-extension_" + extension + "_0.indexeddb.leveldb"):
        target = profile / folder if "/" in folder else profile / folder / extension
        try:
            _require(target, True)
            details.append("发现候选扩展目录，需在扩展管理页确认 · " + folder.split("/")[0])
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            details.append("扩展存储未核查")
    return details


def _profile_summary(profile):
    details = []
    for relative in ("Network/Cookies", "Cookies"):
        try:
            count, partitions = _cookie_count(profile / relative, True)
            details.append(f"{relative} 的目标域 Cookie {count} 条")
            details.append("顶层站点分区未核查" if partitions is None else
                           f"已知顶层站点分区 {partitions} 条（可能重叠）")
        except FileNotFoundError:
            continue
        except (sqlite3.Error, OSError, ValueError):
            details.append(relative + " 未核查（锁定、日志模式、格式或路径受限）")
    if not details:
        details.append("未发现常用 Cookie 库")
    problem = []
    count = 0
    for item in _children(profile / "IndexedDB", problem):
        match = re.fullmatch(r"https?_([A-Za-z0-9.-]+)_[0-9]+\.indexeddb\.leveldb", item.name)
        if not match or not any(match[1] == s or match[1].endswith("." + s) for s in SITES):
            continue
        try:
            _require(item, True)
            count += 1
        except (OSError, ValueError):
            problem.append("未核查")
    details.append(f"目标域 IndexedDB {count} 个目录" + ("（部分未核查）" if problem else ""))
    details.extend(_other_stores(profile))
    return profile.name + "：" + "，".join(details)


def browser(ctx):
    root = (
        ctx.home / "Library/Application Support/Google/Chrome"
        if ctx.system == "Darwin"
        else ctx.localappdata / "Google/Chrome/User Data"
    )
    results = []
    for profile in _children(root, results):
        if not re.fullmatch(r"Default|Profile [0-9]+", profile.name):
            continue
        try:
            _require(profile, True)
            results.append(_profile_summary(profile))
        except (OSError, ValueError):
            results.append(profile.name + "：路径受限或含链接，未核查")
    if not results:
        results.append("未发现 Chrome 默认位置的常规资料目录。")
    results.append(
        "仅核对 Chrome 常规资料下的 claude.ai、claude.com、anthropic.com 及子域。"
        "第三方分区、共享存储、扩展与其他浏览器（含 Ego Lite）未完整核实。"
        "请在相应浏览器的站点数据设置内核对归属，保留其他站点数据。"
    )
    return results


def _config_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _config_strings(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key.lower() not in ("description", "example", "examples", "comment", "comments"):
                yield from _config_strings(item)


def _asset_reference(path, config):
    # Restrict scanning to short config files and immediate hook scripts.
    _require(path, False)
    with path.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("配置过大")
    text = raw.decode("utf-8-sig")
    if path.suffix == ".json":
        text = "\n".join(_config_strings(json.loads(text)))
    normalized = text.replace("\\\\", "/").replace("\\", "/")
    roots = [
        config.as_posix(),
        "~/" + config.name,
        "$HOME/" + config.name,
        "%USERPROFILE%/" + config.name,
    ]
    pattern = (
        r"(?:"
        + "|".join(re.escape(p) for p in roots)
        + r")/(?:skills|hooks|commands|agents|plugins|CLAUDE\.md)\b"
    )
    for line in normalized.splitlines():
        if not line.lstrip().startswith(("#", "//", ";")) and re.search(pattern, line, re.IGNORECASE):
            return True
    return False


def shared_consumers(ctx):
    """Advisory direct references only. Never follow a consumer's link or echo file content."""
    warnings = []
    for tool in (".agents", ".codex", ".cursor", ".gemini", ".config/opencode", ".hermes"):
        root = ctx.home / tool
        pending = [
            root / name
            for name in (
                "skills",
                "hooks",
                "commands",
                "agents",
                "hooks.json",
                "settings.json",
                "config.toml",
                "config.yaml",
            )
        ]
        for path in pending:
            try:
                info = _inspect(path, allow_leaf_link=True)
                if _linked(info):
                    target = Path(os.path.abspath(path.parent / os.readlink(path)))
                    if target == ctx.config or ctx.config in target.parents:
                        warnings.append("共享链接指向 Claude 配置，移除前请迁移并复核 " + str(path))
                elif stat.S_ISDIR(info.st_mode) and path.parent == root:
                    pending.extend(_children(path, warnings))
                elif stat.S_ISREG(info.st_mode) and (
                    path.parent == root
                    or (
                        path.parent.name == "hooks"
                        and path.suffix.lower() in (".sh", ".ps1", ".py", ".js", ".mjs")
                    )
                ):
                    if _asset_reference(path, ctx.config):
                        warnings.append("配置或钩子引用 Claude 资产，请核对 " + str(path))
            except FileNotFoundError:
                continue
            except (OSError, ValueError, RecursionError):
                warnings.append("共享引用未核查 " + str(path))
    return warnings
