"""Read-only project checks. Report counts, never names or registry contents."""

import os
from pathlib import Path
import stat
import unicodedata

import scopes
import sources


def _desktop(ctx):
    base = ctx.home / "Library/Application Support" if ctx.system == "Darwin" else ctx.appdata
    return base / "Claude"


def _local_stat(ctx, path, allow_leaf_link=False):
    """Check each component before inspecting the next. Never probe an arbitrary registry path."""
    base = ctx.home
    if ctx.system == "Windows" and not path.is_relative_to(base):
        base = ctx.appdata
    if ".." in path.parts or base.drive.startswith("\\\\"):
        raise ValueError("非本地路径")
    parts = path.relative_to(base).parts
    info = scopes._inspect(base)
    device = info.st_dev
    for name in parts:
        base = base / name
        info = base.lstat()
        if allow_leaf_link and base == path and stat.S_ISLNK(info.st_mode):
            return info
        if scopes._linked(info) or info.st_dev != device:
            raise ValueError("链接或挂载点")
    return info


def _recorded(ctx):
    base = ctx.home if ctx.config == ctx.home / ".claude" else ctx.config
    path = base / ".claude.json"
    try:
        info = _local_stat(ctx, path)
    except FileNotFoundError:
        return set()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("无法核实项目配置")
    registry = scopes._account_data(path.read_bytes()).get("projects", {})
    if not isinstance(registry, dict):
        raise ValueError("项目记录格式异常")
    return {Path(name) for name in registry if Path(name).is_absolute()}


def _key(path):
    # APFS may return decomposed names. Windows and most macOS volumes ignore case.
    return unicodedata.normalize("NFC", str(path)).casefold()


def _workspace(desktop, directory):
    if not directory.is_relative_to(desktop):
        return None
    parts = directory.relative_to(desktop).parts
    if not parts:
        return None
    area = parts[0].casefold()
    if area in ("scratch-workspaces", ".scratch-workspaces"):
        for i, name in enumerate(parts[1:], 1):
            if name.casefold().startswith("scratch-"):
                return desktop.joinpath(*parts[: i + 1])
        return desktop.joinpath(*parts[:2])
    if area in ("workspaces", "worktrees"):
        return desktop.joinpath(*parts[:2])
    if area in ("local-agent-mode-sessions", "claude-code-sessions"):
        for i, name in enumerate(parts[1:], 1):
            if name.casefold() in ("workspace", "workspaces", "worktrees", "outputs"):
                return desktop.joinpath(*parts[: i + 1])
    return None


def _scan(ctx, root, device, recorded, projects, workspaces):
    """Visit selected directories only. No file contents or Git pointers are read."""
    desktop = _desktop(ctx)
    marketplaces = ctx.config / "plugins/marketplaces"
    pending = [root]
    while pending:
        directory = pending.pop()
        info = directory.lstat()
        if scopes._linked(info):
            continue
        if info.st_dev != device:
            raise ValueError("嵌套挂载点")
        if _key(directory) in recorded:
            projects.add(directory)
        area = _workspace(desktop, directory)
        with os.scandir(directory) as children:
            for child in children:
                if child.name.casefold() == ".git" and directory.parent != marketplaces:
                    projects.add(directory)
                if child.is_symlink():
                    continue
                if child.is_dir(follow_symlinks=False):
                    pending.append(Path(child.path))
                elif area and child.is_file(follow_symlinks=False):
                    workspaces.add(area)


def inspect(ctx, entries):
    """Block destructive directory operations that include a project or local work."""
    projects, workspaces = set(), set()
    unchecked = 0
    directories = {}
    app_roots = set()
    desktop = _desktop(ctx)
    profile = sources.profile_root(ctx)
    for entry in entries:
        if entry.get("keys") or entry["kind"] == "transcript":
            continue
        try:
            root = Path(entry["path"])
            info = _local_stat(ctx, root, allow_leaf_link=entry["kind"] == "native-executable")
            # A cleanup shortcut must not carve caches out of an app root that is itself a project.
            for app in (desktop, desktop.with_name("Claude-3p"), profile, profile / "credentials"):
                if app in root.parents:
                    app_roots.add(app)
            if stat.S_ISDIR(info.st_mode):
                directories[root] = info.st_dev
            elif stat.S_ISREG(info.st_mode):
                area = _workspace(_desktop(ctx), root.parent)
                if area:
                    workspaces.add(area)
        except (OSError, ValueError):
            unchecked += 1
    warnings = []
    if directories or app_roots:
        try:
            recorded = {_key(path) for path in _recorded(ctx)}
        except (OSError, ValueError):
            recorded = set()
            warnings.append("无法读取项目记录，已阻止清理。")
        for app in app_roots:
            try:
                if _key(app) in recorded or any(e.name.casefold() == ".git" for e in app.iterdir()):
                    projects.add(app)
            except OSError:
                unchecked += 1
        for root, device in directories.items():
            try:
                _scan(ctx, root, device, recorded, projects, workspaces)
            except (OSError, ValueError):
                unchecked += 1
    if projects:
        warnings.append(f"所选范围包含 {len(projects)} 个已登记项目或 Git 工作树，已阻止清理。")
    if workspaces:
        warnings.append(f"所选范围包含 {len(workspaces)} 个有文件的桌面工作区，已阻止清理。")
    if unchecked:
        warnings.append(f"有 {unchecked} 个目标无法核实项目范围，已阻止清理。")
    return warnings


def summary(ctx):
    """Count local registered roots and populated Desktop scratch workspaces only."""
    checked = set()
    unchecked = 0
    try:
        recorded = _recorded(ctx)
    except (OSError, ValueError):
        recorded = set()
        unchecked += 1
    for path in recorded:
        try:
            if stat.S_ISDIR(_local_stat(ctx, path).st_mode):
                checked.add(Path(_key(path)))
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ValueError):
            unchecked += 1
    desktop = _desktop(ctx)
    roots = [Path(_key(path)) for path in (ctx.config, desktop)]
    overlap = sum(any(path.is_relative_to(root) for root in roots) for path in checked)
    workspaces = set()
    for name in ("scratch-workspaces", ".scratch-workspaces"):
        area = desktop / name
        try:
            info = _local_stat(ctx, area)
            if stat.S_ISDIR(info.st_mode):
                _scan(ctx, area, info.st_dev, set(), set(), workspaces)
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            unchecked += 1
    note = (
        f"已核实 {len(checked)} 个本机登记项目，与 Code 或桌面版数据目录重叠 {overlap} 个。"
        f"有文件的桌面工作区 {len(workspaces)} 个，可能与项目重叠。"
    )
    if unchecked:
        note += f"有 {unchecked} 处未核实。"
    return note
