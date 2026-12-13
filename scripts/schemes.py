"""Compile the user's chosen groups into one backup, without processing a shared file twice."""

import expanded
import guidance
import review

LOGIN = {"guided-login", "guided-merged"}
CREDENTIALS = LOGIN | {"profile", "third-login", "legacy"}
ALLOWED = review.RECOMMENDED | {"history", "logs", "third-logs", "diagnostics", "preferences",
                                "desktop-state", "features"} | expanded.SITE_MODES | CREDENTIALS


def merge(login, feature):
    if login["kind"] != "account-json" or set(login["keys"]) & set(feature["keys"]):
        raise ValueError("登录与功能字段冲突")
    return dict(login, keys=login["keys"] + feature["keys"])


def select(ctx, audit, payload, guide):
    ids, strategy = payload["ids"], payload["strategy"]
    guidance.check_preset(audit, guide, payload["preset"], ids)
    if strategy not in ("lean", "full"):
        raise ValueError("无效的方案处理方式")
    entries = []
    # Validate each original catalog row. env-reset remains exclusive in ordinary selections.
    for key in ids:
        entries.extend(review.choose(ctx, audit, dict(payload, ids=[key])))
    features = {e["path"]: e for e in entries if e["mode"] == "features"}
    chosen = []
    for entry in entries:
        name = entry["path"]
        if entry["mode"] == "features":
            continue
        if entry["mode"] == "env-reset":
            if strategy != "full":
                raise ValueError("组合方案的登录字段需要完整备份")
            feature = features.pop(name, None)
            if feature:
                if feature["snapshot"] != entry["snapshot"] or feature["identity"] != entry["identity"]:
                    raise ValueError("两次检查间配置已变化，请重新扫描")
                entry = dict(merge(entry, feature), mode="guided-merged")
            else:
                entry = dict(entry, mode="guided-login")
        chosen.append(entry)
    chosen.extend(features.values())
    if not {e["mode"] for e in chosen} <= ALLOWED:
        raise ValueError("含方案范围外项目")
    return chosen


def login_candidates(ctx, mode, product):
    if product not in ("desktop", "code"):
        raise ValueError("未核实登录范围")
    raw, issues = ctx.candidates("env-reset", product)
    if issues:
        raise ValueError("登录配置发生变化或无法核实")
    if mode == "guided-login":
        return raw
    if mode != "guided-merged" or product != "code":
        raise ValueError("合并字段仅支持 Code 配置")
    features, _ = ctx.candidates("features", "code")
    extra = {e["path"]: e for e in features}
    return [merge(e, extra[e["path"]]) for e in raw if e["path"] in extra]


def check_login(ctx, entries, strategy):
    modes = {e["mode"] for e in entries}
    if not modes & LOGIN:
        return
    if strategy != "full" or not modes <= ALLOWED:
        raise ValueError("组合登录清理需要完整备份和已核实的方案")
    for product in {e["product"] for e in entries if e["mode"] in LOGIN}:
        targets = {e["path"] for e in entries if e["mode"] in LOGIN and e["product"] == product}
        expected = {e["path"] for e in login_candidates(ctx, "guided-login", product)}
        if targets != expected:
            raise ValueError("组合登录清单不完整，请重新扫描")


def confirmations(plan):
    modes = {e["mode"] for e in plan["entries"]}
    required = set()
    if plan["strategy"] == "purge":
        required.add("confirm_loss")
    if modes & CREDENTIALS:
        required.add("confirm_account")
    if modes & expanded.SITE_MODES:
        required.add("confirm_sync")
    if "history" in modes and plan.get("preset") in ("account", "deep"):
        required.add("confirm_history")
    return required
