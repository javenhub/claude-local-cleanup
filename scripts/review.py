"""Offline review catalog. Only the private audit holds exact plan entries."""

import hashlib
import json
from pathlib import Path
import shutil
from datetime import datetime, timezone

import scopes
import sources
import expanded
import projects
import vault

PURPOSE = {
    "env-reset": "清除所选客户端的本地登录信息",
    "cache": "加速命令行运行和统计",
    "desktop-cache": "加速页面、图形和程序加载",
    "desktop-state": "记住窗口位置和兼容性检测结果",
    "logs": "排查崩溃和运行故障",
    "history": "查阅对话、历史输入和编辑记录",
    "account": "保存客户端账号信息及登录凭据",
    "device-records": "记录本地设备登记状态",
    "reset": "清空 Claude Code 用户目录及配置",
    "uninstall": "移除应用本地文件和安装残留",
}
ENV_KEEP = [
    "Skills、Hooks、MCP 配置和授权字段",
    "插件、命令、代理及项目记忆",
    "聊天、工作目录和项目源码",
]
ENV_MANUAL = {
    "code": "使用 Claude Code 的官方登出功能核实登录状态，另查系统凭据与外部认证来源。",
    "desktop": "在 Claude 桌面版核实已退出登录。网页和桌面会话需分别确认。",
}
LABELS = {
    "env-reset": (
        "本地环境重置",
        "本地环境重置",
        "high",
        "仅清理可识别的登录字段及配置副本中的对应字段，可能需要重新登录。",
    ),
    "cache": ("Claude Code", "可再生缓存", "low", "首次使用时可能重新下载或生成缓存。"),
    "desktop-cache": ("桌面版缓存", "桌面缓存", "low", "应用会按需重建缓存，首次启动可能稍慢。"),
    "desktop-state": (
        "窗口与兼容状态",
        "窗口与兼容状态",
        "medium",
        "可能重置窗口位置或重新检测虚拟化支持。",
    ),
    "logs": ("诊断日志", "诊断日志", "medium", "会丢失排查故障所需的日志或崩溃记录。"),
    "history": ("本地历史", "本地历史", "high", "清理已选历史，保留项目记忆、登录、配置与工具。"),
    "account": (
        "账号与设备",
        "旧账号信息",
        "high",
        "可能退出登录。仅改所列顶层字段，凭据文件和日志副本按整文件处理。",
    ),
    "device-records": (
        "账号与设备",
        "本地设备记录",
        "high",
        "本地记录可能重建。系统密钥和服务端登记由原平台管理。",
    ),
    "reset": (
        "重置与卸载",
        "完整重置 Claude Code（含工作资产）",
        "high",
        "清除 Code 本地配置、历史、记忆及插件状态，保留程序。",
    ),
    "uninstall": (
        "重置与卸载",
        "卸载相关文件",
        "high",
        "涵盖本地数据和已识别安装残留。程序包、系统凭据与扩展注册需另外核实。",
    ),
}
TITLES = {
    "cache": "运行缓存",
    "telemetry": "遥测待发送队列",
    "statsig": "功能实验缓存",
    "stats-cache.json": "统计缓存",
    "claude-cli-nodejs": "CLI 运行缓存",
    "Cache.noindex": "网页资源缓存",
    "Cache": "网页资源缓存",
    "Code Cache": "代码缓存",
    "GPUCache": "GPU 缓存",
    "Crashpad": "崩溃报告",
    "sentry": "错误报告",
    "history.jsonl": "命令输入记录",
    "file-history": "编辑历史",
    "paste-cache": "粘贴内容",
    "sessions": "本地会话",
    "debug": "调试日志",
    "config.json.journal": "桌面配置恢复日志",
    ".credentials.json": "CLI 凭据文件",
    "com.anthropic.claudefordesktop": "桌面网络缓存",
    "Claude": "桌面运行日志",
    "config.json": "桌面账号字段",
    ".claude.json": "Code 账号字段",
}
SCANS = [
    ("env-reset", "both"),
    ("env-reset", "code"),
    ("env-reset", "desktop"),
    ("cache", "code"),
    ("desktop-cache", "desktop"),
    ("desktop-state", "desktop"),
    ("logs", "both"),
    ("history", "code"),
    ("account", "code"),
    ("account", "desktop"),
    ("device-records", "desktop"),
    ("reset", "code"),
    ("uninstall", "code"),
    ("uninstall", "desktop"),
]
for scope, (client, title, purpose, impact) in expanded.MODES.items():
    SCANS.append((scope, client))
    PURPOSE[scope] = purpose
    level = "low" if scope == "third-party" else "medium" if scope in ("diagnostics", "preferences", "third-logs") else "high"
    LABELS[scope] = title, title, level, impact

GROUPED = {"diagnostics", "third-logs", "third-party", "third-login"} | expanded.SITE_MODES
LIGHT = {"cache", "desktop-cache", "logs"}
RECOMMENDED = {"cache", "desktop-cache", "third-party"}
REMOVABLE = LIGHT | {"history", "desktop-state", "device-records", "diagnostics", "preferences",
                     "third-party", "desktop-web", "third-logs"}
WHOLE = {"reset", "uninstall"}
EXCLUSIVE = WHOLE | {"env-reset", "desktop-web"}
# Only these already audited rows can be selected by the desktop leftovers shortcut.
DESKTOP_REMAINS = {"desktop-cache", "desktop-state", "desktop-logs", "preferences", "diagnostics"}


def checksum(data):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def freeze(raw, mode, product, *, inventory_only=False):
    path = Path(raw["path"])
    info = path.lstat()
    entry = dict(
        raw,
        mode=mode,
        product=product,
        identity=[info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns],
    )
    if inventory_only and mode == "profile":
        # Plain inventory never opens a credential file. Hash only when the user selects it.
        entry["snapshot"] = dict(files=1, size=info.st_size, disk=info.st_blocks * 512
                                 if hasattr(info, "st_blocks") else info.st_size, ctime=info.st_ctime_ns)
        return entry
    entry["snapshot"] = vault.fingerprint(path)
    if entry["snapshot"]["links"] and (mode in LIGHT or mode in expanded.MODES):
        raise ValueError("可清理目录包含未知链接")
    if raw.get("keys"):
        entry["raw_hash"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return entry


def describe(ctx, mode, product, entries, blocked=False):
    first = entries[0]
    path = Path(first["path"])
    group, title, risk, detail = LABELS[mode]
    advice = {
        "low": "可直接清理，需要撤回时选隔离。",
        "medium": "排障中建议先备份或隔离。",
        "high": "完整备份或隔离，副本可能含个人数据。",
    }[risk]
    if mode == "desktop-state":
        advice = "先隔离或备份，以便恢复原来的窗口和检测状态。"
    if mode == "account" or mode in expanded.FULL:
        advice = "必须完整备份，原件可能包含登录令牌。"
    if mode == "env-reset":
        advice = "可直接移除登录字段，或先完整备份到所选目录。"
    if mode in ("history", "device-records", "desktop-state"):
        advice = "建议先备份或隔离。直接删除后无法通过工具恢复。"
    if mode in WHOLE:
        advice = "仅可单独处理。可先备份、隔离，或单独确认永久删除。"
    if mode == "desktop-web":
        advice = "可能影响登录和离线数据。建议先备份，永久删除后不可恢复。"
        title += " · " + path.parent.name
        display = "~/" + path.relative_to(ctx.home).as_posix()
    elif mode in GROUPED:
        display = f"{title} · {len(entries)} 个目标"
    elif mode in EXCLUSIVE:
        name = {"code": "Claude Code", "desktop": "Claude 桌面版", "both": "Claude Code 和桌面版"}[
            product
        ]
        if mode == "uninstall":
            title = name + " 卸载文件"
        display = f"{name} · {len(entries)} 个目标"
        if mode != "env-reset":
            detail += " 处理范围见下方列表。"
    elif first["kind"] == "transcript":
        title = "会话及子任务记录"
        display = f"~/{ctx.config.name}/projects/ · {len(entries)} 份记录"
    else:
        display = "~/" + path.relative_to(ctx.home).as_posix() if ctx.home in path.parents else str(path)
        if mode == "profile":
            title += " · " + path.name
        else:
            title = TITLES.get(path.name, title + " · " + path.name)
        if first.get("note"):
            detail += " " + first["note"]
    row = dict(
        id=checksum(entries)[:24],
        mode=mode,
        product=product,
        title=title,
        path=display,
        group=group,
        purpose=PURPOSE[mode],
        detail=detail,
        risk=risk,
        backup=advice,
        selectable=not blocked,
        desktop_remnant=not blocked and all(e["kind"] in DESKTOP_REMAINS for e in entries),
        permanent=None if blocked else "purge" if mode in WHOLE else "lean" if mode in REMOVABLE else None,
        keys=first.get("keys", []),
    )
    if mode in EXCLUSIVE or mode in GROUPED:
        row["targets"] = [
            "~/" + Path(e["path"]).relative_to(ctx.home).as_posix()
            if ctx.home in Path(e["path"]).parents
            else e["path"]
            for e in entries
        ]
    if mode == "env-reset":
        row["keep"] = ENV_KEEP
        row["manual"] = manual_steps(product)
    if mode in ("env-reset", "third-login"):
        row["changes"] = [
            dict(path=target, keys=e["keys"]) for target, e in zip(row["targets"], entries)
        ]
        row["keys"] = sorted({key for e in entries for key in e["keys"]})
    for key in ("size", "disk", "files"):
        row[key] = sum(e["snapshot"][key] for e in entries)
    return row


def manual_steps(product):
    return [note for name, note in ENV_MANUAL.items() if product in ("both", name)]


def audit(ctx, include_browser=False):
    items, warnings, catalog = [], [], {}
    shared = scopes.shared_consumers(ctx)
    coverage = []
    empty = []
    known = {}
    warnings.extend(shared)
    for mode, product in SCANS:
        if mode in expanded.MAC_ONLY and ctx.system != "Darwin":
            continue
        start = len(items)
        previous_warnings = len(warnings)
        previous_empty = len(empty)
        try:
            raw, notices = ctx.candidates(mode, product)
        except (OSError, ValueError, RuntimeError) as exc:
            warnings.append(f"{mode} / {product} 无法检查 · {type(exc).__name__}")
            coverage.append(dict(mode=mode, product=product, state="未核实", files=None))
            continue
        warnings.extend(notices)
        groups = {}
        conflicts = {}
        blocked = mode in WHOLE and (
            (bool(shared) and product == "code") or any(not w.startswith("INFO:") for w in notices)
        )
        exact_group = mode in ("env-reset", "third-login") or mode in expanded.SITE_MODES
        if exact_group:
            blocked = bool(notices)
        atomic = mode in WHOLE or exact_group
        for candidate in raw:
            if (
                mode == "history"
                and candidate["kind"] != "history"
                and candidate["kind"] != "transcript"
            ):
                continue
            if mode == "history" and Path(candidate["path"]).name == "debug":
                continue
            key = candidate["path"]
            issues = projects.inspect(ctx, [candidate])
            if issues:
                conflicts[key] = issues
                client = {"code": "Claude Code", "both": "所选客户端", "desktop": "桌面版"}[product]
                warnings.extend(client + " " + LABELS[mode][1] + " · " + warning for warning in issues)
                # Block and display the scope without reading project content.
                entry = dict(
                    candidate, mode=mode, product=product, snapshot={"size": 0, "disk": 0, "files": 0}
                )
                groups.setdefault("bundle" if atomic else key, []).append(entry)
                continue
            try:
                if mode in ("reset", "uninstall") and key in known:
                    entry = dict(known[key], mode=mode, product=product, kind=candidate["kind"])
                else:
                    entry = freeze(candidate, mode, product, inventory_only=True)
                    if mode in ("reset", "uninstall"):
                        known[key] = entry
            except (OSError, ValueError, RuntimeError) as exc:
                warnings.append(f"{mode} · 已跳过 {Path(candidate['path']).name} · {type(exc).__name__}")
                blocked = blocked or atomic
                continue
            if not atomic and not entry["snapshot"]["files"]:
                empty.append({"mode": mode, "name": TITLES.get(Path(key).name, LABELS[mode][1])})
                continue
            bundle = atomic or mode in GROUPED or entry["kind"] == "transcript"
            groups.setdefault("bundle" if bundle else entry["path"], []).append(entry)
        if mode == "env-reset" and not groups:
            items.append(
                dict(
                    id="empty-" + product,
                    mode=mode,
                    product=product,
                    group="本地环境重置",
                    title="本地环境重置",
                    detail="部分配置无法核实，请先查看扫描提示。"
                    if blocked
                    else "未发现可处理的登录字段。仍需在客户端核实登录状态。",
                    purpose=PURPOSE[mode],
                    keep=ENV_KEEP,
                    manual=manual_steps(product),
                    changes=[],
                    keys=[],
                    selectable=False,
                    files=0,
                    path="",
                    risk="high",
                    size=0,
                    disk=0,
                    backup="无可备份目标",
                )
            )
        for group in groups.values():
            if mode in expanded.SITE_MODES and not any(e["snapshot"]["files"] for e in group) and not conflicts:
                empty.append({"mode": mode, "name": LABELS[mode][1]})
                continue
            problems = [warning for e in group for warning in conflicts.get(e["path"], [])]
            disabled = blocked or bool(problems)
            row = describe(ctx, mode, product, group, disabled)
            if problems:
                row["detail"] = " ".join(problems) + " 未统计受保护目录的占用。"
            elif blocked:
                row["detail"] += " 需要先核对共享引用或扫描异常。"
            items.append(row)
            if not disabled:
                catalog[row["id"]] = group
        new_rows = items[start:]
        count = sum(i["files"] for i in new_rows if i["selectable"])
        if any(not i["selectable"] for i in new_rows) and (mode != "env-reset" or raw):
            state = "受保护或未核实"
        elif len(warnings) > previous_warnings:
            state = "部分未核实" if count else "未核实"
        elif count:
            state = "有可选项"
        elif len(empty) > previous_empty:
            state = "只有空目录"
        else:
            state = "未发现匹配项"
        coverage.append(dict(mode=mode, product=product, state=state, files=count))
    profiles = scopes.browser(ctx) if include_browser else ["尚未检查。可在「检查范围与保留项」中启用只读统计。"]
    for i, note in enumerate(profiles):
        items.append(
            dict(
                id=f"browser-{i}",
                mode="browser",
                product="browser",
                title="Chrome 站点数据",
                purpose="检查浏览器登录和站点存储",
                path="Chrome",
                detail=note,
                group="浏览器",
                risk="high",
                backup="按资料核实站点，单独授权。",
                selectable=False,
                keys=[],
                files=0,
                size=0,
                disk=0,
            )
        )
    inventory, gaps = expanded.inventory(ctx)
    warnings.extend(gaps)
    result = dict(
        inventory=inventory,
        authentication=sources.inventory(ctx),
        coverage=coverage,
        empty=empty,
        browser_scanned=include_browser,
        schema=2,
        created_at=datetime.now(timezone.utc).isoformat(),
        system=ctx.system,
        home=str(ctx.home),
        config=str(ctx.config),
        free=shutil.disk_usage(ctx.home).free,
        project_warning=projects.summary(ctx),
        items=items,
        warnings=list(dict.fromkeys(warnings)),
        catalog=catalog,
        protected=["项目源码与知识库", "系统钥匙串", "外部浏览器与其他应用", "第三方工作区和未勾选的登录数据"],
    )
    result["audit_id"] = checksum(result)
    return result


def public(data):
    visible = {k: v for k, v in data.items() if k not in ("catalog", "home", "config")}
    visible["warnings"] = [message.replace(data["home"], "~") for message in data["warnings"]]
    return visible


def check_strategy(modes, strategy):
    if strategy == "purge":
        if len(modes) != 1 or not modes <= WHOLE:
            raise ValueError("整项永久删除仅用于单独确认的重置或卸载")
        return
    if strategy == "direct":
        if modes != {"env-reset"}:
            raise ValueError("直接移除登录字段仅用于本地环境重置")
        return
    if strategy not in ("full", "lean", "quarantine"):
        raise ValueError("未知备份策略")
    if modes & ({"account", "env-reset"} | expanded.FULL) and strategy != "full":
        raise ValueError("账号修改需要完整备份")
    if strategy == "lean" and not modes.issubset(REMOVABLE):
        raise ValueError("敏感数据请选择完整备份或隔离")


def choose(ctx, data, choice):
    expected = checksum({k: v for k, v in data.items() if k != "audit_id"})
    if (
        data["audit_id"] != expected
        or choice["audit_id"] != expected
        or data["schema"] != 2
        or data["home"] != str(ctx.home)
        or data["system"] != ctx.system
        or data["config"] != str(ctx.config)
    ):
        raise ValueError("扫描文件已变更或选择与本次扫描不匹配")
    ids = choice["ids"]
    if (
        not isinstance(ids, list)
        or not ids
        or not all(isinstance(k, str) and k in data["catalog"] for k in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("清单为空、重复或包含扫描范围外的项目")
    entries = [e for key in ids for e in data["catalog"][key]]
    modes = {e["mode"] for e in entries}
    if modes & EXCLUSIVE and len(ids) != 1:
        raise ValueError("重置、卸载或系统站点残留需单独执行")
    check_strategy(modes, choice["strategy"])
    if "profile" in modes:
        candidates = {e["path"]: e for e in ctx.candidates("profile", "code")[0]}
        for i, entry in enumerate(entries):
            if entry["mode"] != "profile":
                continue
            raw = candidates.get(entry["path"])
            if not raw or entry != freeze(raw, "profile", "code", inventory_only=True):
                raise ValueError("独立认证配置自扫描后已变化，请重新核实")
            entries[i] = freeze(raw, "profile", "code")
    return entries
