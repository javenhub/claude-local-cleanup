"""Minimized Agent brief, bounded recommendations and read-only postflight checks."""
from collections import Counter
from pathlib import Path
import stat

import review
import scopes


def eligible(item):
    return (
        item["mode"] in review.RECOMMENDED and item["risk"] == "low"
        and item["selectable"] and item["files"] > 0 and item["disk"] > 0
    )


def brief(data):
    items = data["items"]
    safe = sorted((i for i in items if eligible(i)), key=lambda i: -i["disk"])
    result = {
        "cache": [{"id": i["id"], "title": i["title"], "disk": i["disk"]} for i in safe],
        "cache_bytes": sum(i["disk"] for i in safe),
        "desktop_remnants": {
            "groups": sum(1 for i in items if i.get("desktop_remnant")),
            "disk": sum(i["disk"] for i in items if i.get("desktop_remnant")),
        },
        "selectable": dict(Counter(i["mode"] for i in items if i["selectable"])),
        "blocked": [i["mode"] for i in items if not i["selectable"] and i["mode"] != "env-reset"],
        "coverage": data["inventory"],
        "authentication": data.get("authentication", []),
        "logs": dict(files=sum(i["files"] for i in items if i["selectable"] and i["mode"] in ("third-logs", "diagnostics", "logs")),
                     disk=sum(i["disk"] for i in items if i["selectable"] and i["mode"] in ("third-logs", "diagnostics", "logs"))),
        "checks": data["coverage"],
        "top": [
            dict(mode=i["mode"], files=i["files"], disk=i["disk"])
            for i in sorted(items, key=lambda x: -x["disk"])
            if i["selectable"] and not i.get("keys") and i["mode"] not in review.EXCLUSIVE
        ][:5],
        "projects": data["project_warning"],
        "empty": len(data["empty"]),
        "warning_count": len(data["warnings"]),
        "browser_scanned": data["browser_scanned"],
    }
    # No paths, cookies or account values in the brief. Bind advice to the underlying scan.
    result["basis"] = review.checksum([result, [i["id"] for i in items], data["warnings"]])
    result["time"] = data["created_at"]
    return result


def recommendation(data, advice=None):
    facts = brief(data)
    allowed = [r["id"] for r in facts["cache"]]
    default = dict(source="local", ids=allowed, overview="", priorities=[])
    if advice is None:
        return default
    if not isinstance(advice, dict) or advice.get("basis") != facts["basis"]:
        return dict(default, stale=True)
    ids = advice.get("ids", allowed)
    priorities = advice.get("priorities")
    summary = advice.get("overview")
    if (
        set(advice) - {"basis", "overview", "priorities", "ids", "preset", "keep_logs"}
        or advice.get("preset", "daily") not in ("daily", "account", "deep")
        or type(advice.get("keep_logs", False)) is not bool
        or not isinstance(ids, list)
        or not all(isinstance(i, str) and i in allowed for i in ids)
        or len(ids) != len(set(ids))
        or not isinstance(priorities, list) or len(priorities) > 3
        or any(not isinstance(t, str) or not t.strip() or len(t) > 180 for t in [summary, *priorities])
    ):
        return dict(default, stale=True)
    return dict(source="agent", ids=ids, overview=summary, priorities=priorities,
                preset=advice.get("preset", "daily"), keep_logs=advice.get("keep_logs", False))


def verify(entries, result, audit):
    """Inspect only server-approved paths. An inaccessible path is never reported as gone."""
    finished = set(result["removed"] + result["edited"] + result.get("emptied", [])) | {e["source"] for e in result["quarantined"]}
    counts = Counter()
    rows = []
    for e in entries:
        path = Path(e["path"])
        state = "未完成"
        if e["path"] in finished:
            try:
                info = scopes._inspect(path, allow_leaf_link=True)
                if scopes._linked(info):
                    state = "未核实"
                elif e.get("keys"):
                    scopes._require(path, False)
                    obj = scopes._account_data(path.read_bytes())
                    state = "字段仍存在" if set(e["keys"]).intersection(obj) else "字段已清除"
                elif stat.S_ISDIR(info.st_mode) and not any(path.iterdir()):
                    state = "空目录"
                else:
                    state = "路径重新出现"
            except FileNotFoundError:
                state = "已移出原路径" if not e.get("keys") else "未核实"
            except (OSError, ValueError, RecursionError):
                state = "未核实"
        counts[state] += 1
        if state not in ("已移出原路径", "字段已清除"):
            rows.append({"mode": e["mode"], "state": state})
    return dict(
        at=audit["created_at"], counts=dict(counts), rows=rows[:20],
        attention=sum(v for k, v in counts.items() if k not in ("已移出原路径", "字段已清除", "空目录")),
        warnings=len(audit["warnings"]), empty=len(audit["empty"]),
        cache_bytes=sum(i["disk"] for i in audit["items"] if eligible(i)),
    )


def presets(data, guide):
    """Build groups of server-owned item IDs only. Advice cannot pre-authorize account or site data."""
    items = [r for r in data["items"] if r["selectable"] and r["files"]]
    cache_ids = set(guide["ids"])
    groups = []
    def group(key, title, rows, defaults, available=("daily", "account", "deep")):
        if rows:
            groups.append(dict(key=key, title=title, ids=[r["id"] for r in rows],
                               defaults=list(defaults), available=list(available)))
    all_three = ("daily", "account", "deep")
    sensitive = ("account", "deep")
    select = lambda *modes: [r for r in items if r["mode"] in modes]
    group("cache", "可再生缓存", [r for r in items if r["id"] in cache_ids], all_three)
    group("logs", "日志与崩溃报告", select("logs", "diagnostics", "third-logs"),
          () if guide.get("keep_logs") else all_three)
    group("history", "本地会话与输入历史", select("history"), ("deep",), sensitive)
    group("preferences", "桌面窗口状态与偏好", select("preferences", "desktop-state"), ("deep",), ("deep",))
    group("features", "功能缓存字段", select("features"), ("deep",), ("deep",))
    for product, title in (("code", "Claude Code 登录字段"), ("desktop", "桌面版登录字段")):
        group("login-" + product, title,
              [r for r in select("env-reset") if r["product"] == product], sensitive, sensitive)
    group("legacy", "旧配置副本的登录字段", select("legacy"), sensitive, sensitive)
    group("third-login", "Claude-3p 登录字段", select("third-login"), sensitive, sensitive)
    for i, row in enumerate(select("profile")):
        group("profile-" + str(i), row["title"], [row], (), sensitive)
    group("local-site", "桌面版 Cookies 和离线存储", select("local-site"), (), sensitive)
    group("third-site", "Claude-3p Cookies 和离线存储", select("third-site"), (), sensitive)
    return groups


def check_preset(data, guide, name, ids):
    if name not in ("daily", "account", "deep") or not isinstance(ids, list) or not ids:
        raise ValueError("请核对本次方案")
    allowed = set()
    for section in presets(data, guide):
        if name not in section["available"]:
            continue
        section_ids = set(section["ids"])
        if section_ids.intersection(ids) and not section_ids.issubset(ids):
            raise ValueError("方案分组已变化，请重扫")
        allowed.update(section_ids)
    if not set(ids) <= allowed or len(ids) != len(set(ids)):
        raise ValueError("方案所选项目不匹配")
