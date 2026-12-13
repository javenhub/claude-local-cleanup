"""Bounded local authentication inventory. Never retrieve keychain values or call client wrappers."""
from pathlib import Path
import re
import subprocess
import sys

import scopes

SERVICES = ("Claude Code-credentials", "Claude Safe Storage")
PROFILE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\.json")
VARIABLES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
             "CLAUDE_CODE_OAUTH_TOKEN_FD", "ANTHROPIC_PROFILE", "ANTHROPIC_FEDERATION_RULE_ID")


def profile_root(ctx):
    return ctx.home / ".config/anthropic" if ctx.system == "Darwin" else ctx.appdata / "Anthropic"


def profile_path(ctx, path):
    return (path.parent == profile_root(ctx) / "credentials" and PROFILE.fullmatch(path.name)
            and not re.fullmatch(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])", path.stem, re.I))


def profiles(ctx):
    """An unpaired, redirected, empty or nonregular credential file is never a cleanup candidate."""
    warnings = []
    root = profile_root(ctx)
    env = getattr(ctx, "env", {})
    if env.get("ANTHROPIC_CONFIG_DIR") or (ctx.system == "Darwin" and env.get("XDG_CONFIG_HOME")):
        warnings.append("存在自定义配置目录。请在对应 CLI 中核实，未自动选取独立凭据。")
        return [], warnings
    result = []
    for path in scopes._children(root / "credentials", warnings):
        if not profile_path(ctx, path):
            if path.name != ".DS_Store":
                warnings.append("独立凭据目录有未识别的条目，已保留。")
            continue
        try:
            file = scopes._require(path, False)
            config = scopes._require(root / "configs" / path.name, False)
            if not file.st_size or not config.st_size or max(file.st_size, config.st_size) > 4 * 1024 * 1024:
                raise ValueError("unexpected profile size")
            # Link the preview to the paired config without reading any profile fields.
            identity = [config.st_dev, config.st_ino, config.st_mtime_ns, config.st_size]
            result.append(dict(path=str(path), kind="profile", paired=identity))
        except (ValueError, OSError):
            warnings.append("独立凭据与同名配置未能配对，或文件类型异常，已保留。")
    return result, warnings


def keychain(ctx):
    if ctx.system != "Darwin" or sys.platform != "darwin" or ctx.home != Path.home():
        return {}
    result = {}
    for service in SERVICES:
        try:
            code = subprocess.run(
                ["/usr/bin/security", "find-generic-password", "-s", service],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=4, check=False,
            ).returncode
            result[service] = {0: "发现条目", 44: "未发现同名条目"}.get(code, "未核实")
        except (OSError, subprocess.SubprocessError):
            result[service] = "未核实"
    return result


def inventory(ctx):
    env = getattr(ctx, "env", {})
    notes = []
    for name, state in keychain(ctx).items():
        advice = ("请在 Claude Code 核对账号，使用 /logout 退出后重扫。可能包含其他授权，不自动删除。"
                  if name == SERVICES[0] else "加密存储可能由多个会话使用，保持原状。")
        notes.append(f"{name} · {state}。{advice}")
    if ctx.system == "Darwin":
        notes.append("只查询两个确切的钥匙串服务名。自定义目录、其他客户端和变体仍需核实。")
    else:
        notes.append("未检查 Windows 系统凭据。请在原客户端核实退出状态。")
    if any(env.get(name) for name in VARIABLES):
        notes.append("进程环境中有独立认证或配置来源。请核实当前终端和启动器，不修改环境变量。")
    for name in ("settings.json", "settings.local.json"):
        path = ctx.config / name
        try:
            info = scopes._require(path, False)
            if info.st_size > 4 * 1024 * 1024:
                raise ValueError("oversize")
            settings = scopes._account_data(path.read_bytes())
            configured = settings.get("env") or {}
            if "apiKeyHelper" in settings or (isinstance(configured, dict) and set(VARIABLES) & set(configured)):
                notes.append("Code 设置中存在独立认证配置。保留设置和授权助手，请自行核实用途。")
        except FileNotFoundError:
            continue
        except (ValueError, OSError):
            notes.append("部分 Code 设置无法核实，已保留。")
    return list(dict.fromkeys(notes))
