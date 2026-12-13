"""Additional bounded scopes. Unknown names never become removal targets."""
import json
import os
from pathlib import Path
import re
import stat

import scopes
import sources

# mode: product, title, purpose, impact
MODES = {
    "diagnostics": ("desktop", "系统诊断报告", "macOS 记录的 Claude 崩溃与诊断信息",
                    "可直接删除已核实的报告。正在排障时建议保留。"),
    "preferences": ("desktop", "桌面偏好", "桌面应用、更新器及窗口偏好",
                    "可能重置窗口、更新及应用偏好。建议保留。"),
    "usage": ("code", "用量记录", "本机用量明细和 insights 报告",
              "报告可能包含自己的分析成果。需要时先备份。"),
    "legacy": ("code", "其他配置备份", "非标准名称的配置副本",
               "需完整备份。仅移除可验证的顶层登录字段，保留其他配置。"),
    "features": ("code", "功能缓存字段", "模型选项、功能实验及用量相关的缓存",
                 "默认保留。完整备份后仅移除列出的缓存键，不改标识、授权或设置。"),
    "local-site": ("desktop", "桌面站点数据", "桌面应用内登录、离线网页和站点存储",
                   "可能退出登录，丢失本地草稿和离线内容。先在应用内同步并退出。仅支持完整备份。"),
    "desktop-web": ("desktop", "桌面版系统站点残留", "macOS 为桌面版单独保存的站点数据",
                    "可能退出登录或丢失离线数据。仅限桌面版专属目录，先同步并退出。须单独选择。"),
    "third-logs": ("desktop", "Claude-3p 日志与崩溃报告", "第三方客户端的日志、Crashpad 与错误记录",
                   "清理后无法查阅原有排障记录。请先退出 Claude-3p。"),
    "third-login": ("desktop", "Claude-3p 登录字段", "只移除可识别的顶层登录字段",
                    "账号标记不能证明会话有效。只在确认旧账号归属后处理，保留其他配置和工作区。"),
    "third-site": ("desktop", "Claude-3p 站点数据", "第三方客户端独立的 Cookie、会话和离线数据",
                   "可能退出登录或丢失未同步草稿。确认同步后整组备份再清理。"),
    "profile": ("code", "Anthropic 独立凭据", "与同名配置配对的本地凭据文件",
                "可能被其他工具共用。请先核实旧账号。仅移除所选本机凭据文件，保留配置，不撤销远端授权。"),
    "third-party": ("desktop", "Claude-3p 缓存", "单独安装的第三方客户端缓存",
                    "仅清理 Claude-3p 的可再生缓存。请先退出该客户端。保留工作区、登录与设置。"),
}
SITE_MODES = {"local-site", "third-site"}
FULL = {"legacy", "features", "third-login", "profile"} | SITE_MODES
MAC_ONLY = {"diagnostics", "preferences", "third-party", "desktop-web", "third-logs", "third-login", "third-site"}
BUNDLE = "com.anthropic.claudefordesktop"
GUID = r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"
PROC = r"Claude(?: Helper(?: \((?:Renderer|GPU|Plugin|Utility)\))?)?"
REPORT = re.compile(PROC + r"[-_][0-9][\w .()-]{0,155}\.(?:ips|crash|diag|spin|hang)")
REGISTRY = re.compile(PROC + "_" + GUID + r"\.plist")
BYHOST = re.compile(re.escape(BUNDLE) + r"(?:\.ShipIt)?\." + GUID + r"\.plist")
BACKUP = re.compile(r"\.claude\.json\.backup\.[\w.-]{1,96}")
FEATURES = (
    "additionalModelCostsCache", "additionalModelOptionsCache", "autoCompactWindowsCache",
    "cachedChromeExtensionInstalled", "cachedDynamicConfigs", "cachedExperimentData",
    "cachedExperimentFeatures", "cachedExtraUsageDisabledReason", "cachedGrowthBookFeatures",
    "cachedGrowthBookFeaturesAt", "cachedStatsigGates", "clientDataCache", "clientDataCacheSlots",
    "metricsStatusCache", "modelAccessCache", "orgModelDefaultCache", "passesEligibilityCache",
    "s1mAccessCache", "groveConfigCache", "feedbackSurveyState",
)
# Local browser stores must stay together, including each database's sidecars.
SITE_DIRS = ("Local Storage", "Session Storage", "IndexedDB", "WebStorage", "Service Worker",
             "Shared Dictionary", "blob_storage", "databases", "CacheStorage")
SITE_DBS = ("Cookies", "Trust Tokens", "DIPS", "QuotaManager")


def base(ctx):
    return ctx.home / "Library/Application Support" if ctx.system == "Darwin" else ctx.appdata


def fixed(ctx, mode):
    """Map exact destination to expected type, independent of whether it still exists."""
    lib = ctx.home / "Library"
    desktop = base(ctx) / "Claude"
    if mode == "preferences" and ctx.system == "Darwin":
        return {lib / "Preferences" / (BUNDLE + ".plist"): False,
                lib / "Saved Application State" / (BUNDLE + ".savedState"): True}
    if mode == "usage":
        return {ctx.config / n: n == "usage-data" for n in ("usage.jsonl", "usage.with-fix.jsonl", "usage-data")}
    if mode == "third-party" and ctx.system == "Darwin":
        return {base(ctx) / "Claude-3p" / name: True for name in scopes.CACHE_DIRS}
    if mode == "desktop-web" and ctx.system == "Darwin":
        return {lib / group / BUNDLE: True for group in ("HTTPStorages", "WebKit")}
    if mode in ("third-login", "third-logs", "third-site"):
        if ctx.system != "Darwin":
            return {}
        desktop = base(ctx) / "Claude-3p"
        if mode == "third-login":
            return {desktop / n: False for n in ("config.json", "config.json.journal")}
        if mode == "third-logs":
            return {lib / "Logs/Claude-3p": True, **{desktop / n: True for n in ("logs", "Crashpad", "sentry")}}
    if mode in SITE_MODES:
        found = {desktop / name: True for name in SITE_DIRS}
        for db in SITE_DBS:
            for suffix in ("", "-journal", "-wal", "-shm"):
                found[desktop / (db + suffix)] = False
                if db == "Cookies":
                    found[desktop / "Network" / (db + suffix)] = False
        if mode == "local-site":
            found.update(fixed(ctx, "desktop-web"))
        return found
    return {}


def rules(ctx):
    lib = ctx.home / "Library"
    yield "legacy", ctx.config / "backups", ".claude.json.backup.", BACKUP
    if ctx.system == "Darwin":
        yield "diagnostics", lib / "Logs/DiagnosticReports", "Claude", REPORT
        yield "diagnostics", lib / "Application Support/CrashReporter", "Claude", REGISTRY
        yield "preferences", lib / "Preferences/ByHost", BUNDLE, BYHOST


def restorable(ctx, path):
    return bool(sources.profile_path(ctx, path)) or any(path in fixed(ctx, m) for m in MODES) or any(
        path.parent == root and pattern.fullmatch(path.name)
        for _, root, _, pattern in rules(ctx)
    )


def confirm_report(path):
    with path.open("rb") as stream:
        if path.suffix == ".ips":
            header = json.loads(stream.readline(65536))
            identifier = header.get("bundleID") if isinstance(header, dict) else None
        else:
            text = stream.read(16384).decode("utf-8", "replace")
            match = re.search(r"(?m)^Identifier:[ \t]*(\S+)", text)
            identifier = match[1] if match else None
    if not isinstance(identifier, str) or not re.fullmatch(
        re.escape(BUNDLE) + r"(?:\.helper(?:\.[a-z0-9_-]+)*)?", identifier.lower()
    ):
        raise ValueError("应用归属未核实")


def discover(ctx, mode, product):
    if product != MODES[mode][0]:
        raise ValueError("清理范围与客户端不符")
    if mode in MAC_ONLY and ctx.system != "Darwin":
        return [], []
    if mode == "profile":
        return sources.profiles(ctx)
    warnings = []
    targets = fixed(ctx, mode)
    for kind, root, prefix, pattern in rules(ctx):
        if kind != mode:
            continue
        unmatched = 0
        for p in scopes._children(root, warnings):
            if not p.name.startswith(prefix) or (mode == "legacy" and scopes.is_account_backup(ctx, p)):
                continue
            if not pattern.fullmatch(p.name):
                unmatched += 1
                continue
            targets[p] = False
        if unmatched:
            warnings.append(MODES[mode][1] + f" · 名称不符合已验证规则，已保留 {unmatched} 项 · " + str(root))
    if mode == "features":
        for path, kind in scopes.allowed_targets(ctx, "account", "code").items():
            if kind == "account-json":
                targets[path] = False
        for path in scopes._children(ctx.config / "backups", warnings):
            if scopes.is_account_backup(ctx, path):
                targets[path] = False
    entries = []
    aliases = set()
    for path, directory in targets.items():
        try:
            if mode == "third-party" and path.name == "Cache":
                info = scopes._inspect(path, allow_leaf_link=True)
                if stat.S_ISLNK(info.st_mode) and Path(os.readlink(path)) in (
                    Path("Cache.noindex"), path.with_name("Cache.noindex")
                ):
                    sibling = path.with_name("Cache.noindex")
                    scopes._require(sibling, True)
                    aliases.add(sibling)
                    continue
            info = scopes._require(path, directory)
            entry = dict(path=str(path), kind=mode)
            if mode == "diagnostics" and path.suffix != ".plist":
                confirm_report(path)
            if mode in ("legacy", "features", "third-login"):
                if info.st_size > 32 * 1024 * 1024:
                    raise ValueError("超出配置大小限制")
                obj = scopes._account_data(path.read_bytes())
                keys = [k for k in (FEATURES if mode == "features" else scopes.ACCOUNT_KEYS) if k in obj]
                if not keys:
                    continue
                if mode == "legacy" and not any(
                    k in obj for k in ("projects", "mcpServers", "numStartups", "hasCompletedOnboarding")
                ):
                    raise ValueError("旧配置缺少结构特征")
                entry["keys"] = keys
            entries.append(entry)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, RecursionError):
            warnings.append(MODES[mode][1] + " · 来源、格式或访问权限未核实，已保留 · " + str(path))
    for entry in entries:
        if Path(entry["path"]) in aliases:
            entry["preserve_root"] = True
    return entries, warnings


def inventory(ctx):
    """Count known surfaces and inspect only extra config key names. Never traverse third-party workspaces."""
    notes = []
    desktop = base(ctx) / "Claude"
    labels = {
        "工作区与会话": ("workspaces", "worktrees", "scratch-workspaces", ".scratch-workspaces",
                      "local-agent-mode-sessions", "claude-code-sessions", "git-shadow", "side-session-notes"),
        "扩展、插件与任务": ("mcp-user-tool-toggles.json", "Claude Extensions Settings", "Claude Extensions", "Extensions", "Extension State",
                        "scheduled-task-grants", "plugin-list", "claude_desktop_config.json"),
        "本地文件与传输": ("File System", "downloads-under-way", "typed-artifacts", "solo-files"),
        "Cowork、远程与工作树记录": ("cowork-memory-resets.json", "git-worktrees.json", "remote-control-state.json",
                          "ssh-remote-server-state.json", "cowork-enabled-cli-ops.json", "ccd-session-presets.json",
                          "remote-file-download-parts.json", "owed-mirror-deletes", "spaces-present", "ccd-ids.json"),
        "扩展、更新和临时状态": ("Extensions Update Cache", "extensions-installations.json",
                           "artifact-apps-installed.json", "dxt-staging", "mark-launch_in_progress",
                           "mark-updaterRunningInstance", "mark-lastQuitCleanup", "last-good-load.json"),
        "应用数据库与本地组件": ("VideoDecodeStats", "shared_proto_db", "declarative_performance_observer.db",
                          "declarative_performance_observer.db-journal", "fcache", "ca-bundle.pem",
                          "plan-usage-history.json"),
        "运行组件与设置": ("Local State", "Preferences", "claude-code", "claude-code-fixed", "claude-code-spare",
                        "Network", "Network Persistent State", "TransportSecurity", "uv-runtime"),
    }
    gaps = []
    children = {p.name for p in scopes._children(desktop, gaps)}
    known = set(scopes.CACHE_DIRS + scopes.STATE_FILES) | {
        "logs", "Crashpad", "sentry", "config.json", "config.json.journal", "ant-did", "ant-device-registry.json",
    } | {p.name for p in fixed(ctx, "local-site") if p.parent == desktop}
    for label, names in labels.items():
        count = len(children.intersection(names))
        known.update(names)
        if count:
            notes.append(f"{label} · {count} 处。建议在桌面端核对，分项清理会保留。")
    if "buddy-tokens.json" in children:
        known.add("buddy-tokens.json")
        notes.append("发现桌面端额外授权文件 buddy-tokens.json。用途未核实，未读取字段或加入清理，需在客户端核对。")
    unknown = len(children - known)
    if unknown:
        notes.append(f"桌面数据另有 {unknown} 个顶层条目未分类，未加入分项清理。")
    if ctx.system == "Darwin":
        for name in ("Claude-3p", BUNDLE):
            directory = base(ctx) / name
            files = scopes._children(directory, gaps)
            if files:
                if name == "Claude-3p":
                    notes.append("Claude-3p · 日常可清缓存和日志。登录字段与站点数据单独核实，保留工作区。")
                    if any(p.name == "buddy-tokens.json" for p in files):
                        notes.append("Claude-3p · buddy-tokens.json 用途未核实，已保留。")
                else:
                    notes.append(f"{name} · 发现独立数据目录。保留应用数据，先核实归属及工作区。")
        extras = scopes._children(ctx.home / "Library/Caches", gaps)
        extra = sum(p.name.startswith(BUNDLE) and p.name not in (BUNDLE, BUNDLE + ".ShipIt") for p in extras)
        if extra:
            notes.append(f"发现 {extra} 个非标准应用缓存目录，需另核实归属。")
    code_names = {p.name for p in scopes._children(ctx.config, gaps)}
    assets = {"skills", "hooks", ".mcp.json", "agents", "CLAUDE.md", "plugins", "commands",
              "projects", "tasks", "plans", "session-env", "todos", "settings.json", "settings.local.json",
              "shell-snapshots", "scheduled-tasks", "transcripts", "mcp-servers", "downloads", "state"}
    if assets & code_names:
        notes.append(f"Code 工作资产及会话目录 · {len(assets & code_names)} 处。推荐方案全部保留。")
    known_code = assets | {"cache", "debug", "stats-cache.json", "telemetry", "statsig", "file-history",
                           "sessions", "history.jsonl", "paste-cache", "backups", ".credentials.json",
                           "usage-data", "usage.jsonl", "usage.with-fix.jsonl", ".claude.json",
                           ".claude.json.backup", ".DS_Store"}
    settings = {"settings.json.bak", "keybindings.json", "remote-settings.json",
                "remote-settings.json.synced-at", "policy-limits.json", "policy-limits.json.signature.json",
                "policy-limits.json.stamp.json", "orca-agent-view.json"}
    runtime = {"spares", ".last-cleanup", ".last-update-result.json", ".credentials.lock"}
    if settings & code_names:
        notes.append(f"Code 额外设置、策略和副本 · {len(settings & code_names)} 处。保留自定义设置，不修改托管策略。")
    if runtime & code_names:
        notes.append(f"Code 更新状态、备用目录和锁文件 · {len(runtime & code_names)} 处。由客户端维护，建议保留。")
    known_code.update(settings | runtime)
    if code_names - known_code:
        notes.append(f"Code 数据另有 {len(code_names - known_code)} 个顶层条目未分类，未加入分项清理。")
    if ctx.config == ctx.home / ".claude":
        for name in (".claude.json", ".claude.json.backup"):
            path = ctx.config / name
            if name not in code_names:
                continue
            try:
                info = scopes._require(path, False)
                if info.st_size > 32 * 1024 * 1024:
                    raise ValueError
                obj = scopes._account_data(path.read_bytes())
                hits = len(set(obj).intersection(scopes.LOGIN_KEYS))
                notes.append(f"额外配置副本 · {name}，命中 {hits} 个已知登录字段。仅核对，默认保留。")
                if hits:
                    gaps.append("附加配置有登录字段，请核对来源 · " + str(path))
            except (ValueError, OSError, RecursionError):
                gaps.append("附加配置未核实 · " + str(path))
    if ctx.config != ctx.home / ".claude":
        notes.append("正在使用自定义配置目录，默认位置的旧数据未纳入本次清理。")
    return notes, gaps
