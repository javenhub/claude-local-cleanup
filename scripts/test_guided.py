"""Only synthetic home directories. No live account, browser profile or desktop is used."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import claude_cleanup as core
import expanded
import guidance
import panel
import report
import scopes
import test_report
import vault

DESKTOP = "Library/Application Support/Claude/"
D = "Library/Logs/DiagnosticReports/"
R = "Library/Application Support/CrashReporter/"
UUID = "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE"


class Guided(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / "user"
        self.home.mkdir()
        self.ctx = core.Context(self.home, "Darwin", {})
        self.batch = self.base / "batch"
        self.session = panel.Session(self.ctx, self.batch)
        guard = patch.object(core, "ensure_runtime_idle")
        guard.start()
        self.addCleanup(guard.stop)

    def put(self, name, value="sample"):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
        return path

    def rows(self, mode):
        return [r for r in self.session.audit["items"] if r["mode"] == mode and r["selectable"]]

    def plan(self, mode, strategy):
        data = self.session.audit
        return core.select(self.ctx, data, dict(audit_id=data["audit_id"], strategy=strategy,
                                                ids=[row["id"] for row in self.rows(mode)]))

    def execute(self, mode):
        d = self.session.audit
        ready = self.session.prepare(dict(ids=[r["id"] for r in self.rows(mode)],
                                          audit_id=d["audit_id"], strategy="lean", folder=None))
        return self.session.execute(dict(ticket=ready["ticket"], apps_stopped=True))

    def test_diagnostics_require_verified_header_and_constrained_name(self):
        valid = json.dumps({"bundleID": expanded.BUNDLE + ".helper.Renderer", "private": "PRIVATE"})
        target = self.put(D + "Claude Helper (Renderer)-2026-12-01-120100.ips", valid)
        other = self.put(D + "Claude_2026-unrelated.ips", '{"bundleID":"other"}')
        text = self.put(D + "Claude_2025-test.crash", "Identifier: " + expanded.BUNDLE)
        fake = self.put(D + "Claude_my-business.ips", valid)
        reg = self.put(R + "Claude Helper_" + UUID + ".plist")
        self.session.refresh()
        self.assertNotIn("PRIVATE", str(self.session.page()))
        plan = self.plan("diagnostics", "quarantine")
        self.assertEqual({target, reg, text}, {Path(e["path"]) for e in plan["entries"]})
        self.assertTrue(self.session.audit["warnings"])
        self.assertEqual(self.plan("diagnostics", "lean")["entries"], plan["entries"])
        r = core.apply(self.ctx, plan, self.batch, True, True)
        self.assertEqual(r["errors"], [])
        self.assertTrue(other.exists() and fake.exists())
        self.assertEqual(len(vault.restore(self.home, self.batch, [], True)["restored"]), 3)
        self.assertTrue(target.exists())

    def test_only_independent_cache_joins_recommendations(self):
        self.put(".claude/cache/good")
        self.put(".claude/usage.jsonl")
        self.put(".claude/usage.with-fix.jsonl")
        self.put(".claude/usage-data/report")
        self.put("Library/Preferences/ByHost/" + expanded.BUNDLE + ".ShipIt." + UUID + ".plist")
        self.put("Library/Preferences/ByHost/" + expanded.BUNDLE + ".other.plist")
        self.put("Library/Application Support/Claude-3p/GPUCache/test")
        self.put("Library/Application Support/Claude-3p/config.json")
        self.session.refresh()
        self.assertEqual(len(self.rows("usage")), 3)
        self.assertEqual(len(self.rows("preferences")), 1)
        self.assertEqual(len(self.rows("third-party")), 1)
        with self.assertRaises(ValueError):
            self.plan("usage", "lean")
        for mode in ("preferences", "third-party"):
            self.assertTrue(self.plan(mode, "lean")["entries"])
            self.assertTrue(self.plan(mode, "full")["entries"])
        self.assertEqual(set(self.session.page()["guide"]["ids"]),
                         {self.rows(mode)[0]["id"] for mode in ("cache", "third-party")})

    def test_protected_desktop_does_not_hide_siblings(self):
        self.put(DESKTOP + "scratch-workspaces/scratch-test/main.py")
        self.put(DESKTOP + "GPUCache/test")
        self.put(DESKTOP + "Local Storage/store/.git")
        self.put(DESKTOP + "Cookies")
        self.session.refresh()
        self.assertFalse(self.rows("local-site"))
        self.assertTrue(self.rows("desktop-cache"))
        self.assertFalse(any(i["product"] == "desktop" for i in self.rows("uninstall")))
        with self.assertRaises(ValueError):
            core.validate_plan(self.ctx, self.ctx.plan("local-site", "desktop"))

    def test_stale_or_partial_site_bundle_cannot_execute(self):
        cookie = self.put(DESKTOP + "Cookies")
        self.put(DESKTOP + "Cookies-journal")
        self.put(DESKTOP + "IndexedDB/sample")
        self.session.refresh()
        self.assertEqual(len(self.rows("local-site")), 1)
        for strategy in ("lean", "quarantine"):
            with self.assertRaises(ValueError):
                self.plan("local-site", strategy)
        plan = self.plan("local-site", "full")
        short = core.make_plan(self.ctx, "local-site", "desktop", plan["entries"][:1], "full", [])
        with self.assertRaises(ValueError):
            core.validate_plan(self.ctx, short)
        self.put(DESKTOP + "Cookies-wal")
        with self.assertRaises(ValueError):
            core.apply(self.ctx, plan, self.batch, True, True)
        self.assertTrue(cookie.exists())

    def test_site_verified_backup_and_restore(self):
        p = self.put(DESKTOP + "Cookies", "PRIVATE")
        self.put(DESKTOP + "Local Storage/db")
        self.session.refresh()
        result = core.apply(self.ctx, self.plan("local-site", "full"), self.batch, True, True)
        self.assertEqual(result["errors"], [])
        self.assertFalse(p.exists())
        vault.restore(self.home, self.batch / "full-backup", [], True)
        self.assertEqual(p.read_text(), "PRIVATE")

    def test_legacy_backups_are_independent_and_require_full(self):
        source = self.put(".claude/backups/.claude.json.backup.old",
                          '{"oauthAccount":"PRIVATE","projects":{},"mcpServers":{"keep":1}}')
        fake = self.put(".claude/backups/.claude.json.backup.mine", '{"oauthAccount":"PRIVATE"}')
        self.put(".claude/backups/.claude.json.backup.broken", "text")
        self.session.refresh()
        self.assertEqual(len(self.rows("legacy")), 1)
        self.assertFalse(self.rows("env-reset"))
        self.assertNotIn("PRIVATE", str(self.session.page()))
        with self.assertRaises(ValueError):
            self.plan("legacy", "quarantine")
        r = core.apply(self.ctx, self.plan("legacy", "full"), self.batch, True, True)
        self.assertEqual(r["errors"], [])
        self.assertEqual(json.loads(source.read_text()), {"projects": {}, "mcpServers": {"keep": 1}})
        self.assertIn("PRIVATE", fake.read_text())
        self.assertEqual(vault.verify(self.home, self.batch / "full-backup")["files_verified"], 1)

    def test_feature_cache_edit_preserves_auth_and_identity(self):
        raw = {"oauthAccount": "PRIVATE", "userID": 2, "machineID": 3, "anonymousId": 4,
               "cachedDynamicConfigs": {"k": "feature"}, "mcpServers": {"cachedDynamicConfigs": 1}}
        source = self.put(".claude.json", json.dumps(raw))
        self.session.refresh()
        plan = self.plan("features", "full")
        self.assertEqual(plan["entries"][0]["keys"], ["cachedDynamicConfigs"])
        r = core.apply(self.ctx, plan, self.batch, True, True)
        self.assertEqual(r["errors"], [])
        raw.pop("cachedDynamicConfigs")
        self.assertEqual(json.loads(source.read_text()), raw)

    def test_brief_stale_invalid_or_unsafe_advice(self):
        self.put(".claude/cache/a", "PRIVATE")
        self.put(".claude/history.jsonl", "PRIVATE")
        self.session.refresh()
        facts = guidance.brief(self.session.audit)
        self.assertNotIn("PRIVATE", str(facts))
        self.assertNotIn(str(self.home), str(facts))
        advice = dict(basis=facts["basis"], overview="建议", priorities=["说明"])
        self.session.advice = advice
        self.assertEqual(self.session.page()["guide"]["source"], "agent")
        for bad in (dict(basis="old"), dict(ids=[self.rows("history")[0]["id"]]),
                    dict(paths=["/"]), dict(overview=["injected"])):
            self.session.advice = dict(advice, **bad)
            guide = self.session.page()["guide"]
            self.assertEqual(guide["source"], "local")
            self.assertEqual(guide["ids"], [self.rows("cache")[0]["id"]])
        self.session.advice = advice
        self.put(".claude/cache/b")
        self.session.refresh()
        self.assertTrue(self.session.page()["guide"]["stale"])

    def test_rescan_recognizes_empty_and_regenerated(self):
        p = self.put(".claude/cache/data")
        self.session.refresh()
        result = self.execute("cache")
        self.assertEqual(result["result"]["postflight"]["counts"], {"已移出原路径": 1})
        self.assertIn("postflight", Path(result["report"]).read_text())
        self.assertFalse(self.rows("cache"))
        p.parent.mkdir()
        self.session.refresh()
        self.assertFalse(self.rows("cache"))
        self.assertEqual(self.session.page()["previous"]["counts"], {"空目录": 1})
        self.put(".claude/cache/data", "new")
        self.session.refresh()
        self.assertEqual(self.session.page()["previous"]["counts"], {"路径重新出现": 1})

    def test_rescan_failure_preserves_successful_receipt(self):
        self.put(".claude/cache/data")
        self.session.refresh()
        with patch.object(core, "audit", side_effect=OSError("test")):
            done = self.execute("cache")
        self.assertEqual(done["result"]["status"], "complete")
        self.assertIn("error", done["result"]["postflight"])
        self.assertIsNone(self.session.audit)

    def test_alias_direct_keeps_directory_and_link(self):
        f = self.put(DESKTOP + "Cache.noindex/sub/item")
        cache = self.home / DESKTOP / "Cache"
        cache.symlink_to("Cache.noindex", target_is_directory=True)
        inode = cache.stat().st_ino
        self.session.refresh()
        result = self.execute("desktop-cache")["result"]
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["postflight"]["counts"], {"空目录": 1})
        self.assertFalse(f.exists())
        self.assertEqual(cache.stat().st_ino, inode)
        self.assertFalse(self.rows("desktop-cache"))

    def test_reveal_is_bound_to_server_catalog(self):
        path = self.put(".claude/cache/item")
        self.session.refresh()
        req = dict(audit_id=self.session.audit["audit_id"], id=self.rows("cache")[0]["id"], index=0)
        with patch.object(panel.sys, "platform", "darwin"), patch.object(panel.subprocess, "run") as run:
            self.session.post("reveal", req)
            self.assertEqual(run.call_args.args[0], ["/usr/bin/open", "-R", str(path.parent)])
            for bad in (dict(path="/"), dict(index=-1), dict(id="any"), dict(audit_id="expired")):
                with self.assertRaises(ValueError):
                    self.session.post("reveal", dict(req, **bad))
            self.assertEqual(run.call_count, 1)

    def test_browser_only_after_opt_in(self):
        base = "Library/Application Support/Google/Chrome/Default/"
        self.put(base + "Service Worker/log", "PRIVATE")
        self.put(base + "Session Storage/log")
        self.put(base + "Local Storage/log")
        self.put(base + "Local Extension Settings/fcoeoabgfenejglbffodgkkbkcdhcgfn/file")
        path = self.home / base / "QuotaManager"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE buckets(host TEXT)")
            db.executemany("INSERT INTO buckets VALUES (?)", [("claude.ai",), ("otherclaude.ai",)])
        db.close()
        before = path.read_bytes()
        self.session.refresh()
        self.assertNotIn("配额登记", str(self.session.page()))
        self.session.post("browser", {})
        page = str(self.session.page()["items"])
        for value in ("Service Worker", "Session Storage", "Local Storage", "候选扩展", "配额登记 1 条"):
            self.assertIn(value, page)
        self.assertNotIn("PRIVATE", page)
        self.assertEqual(before, path.read_bytes())

    def test_permission_issue_reported(self):
        self.put(".claude/backups/.claude.json.backup.alternate", '{"projects":{},"accountUuid":"x"}')
        check = scopes._require
        def guard(p, folder):
            if p.name == "backups":
                raise PermissionError
            return check(p, folder)
        with patch.object(scopes, "_require", side_effect=guard):
            self.session.refresh()
        reports = self.session.audit["coverage"]
        self.assertTrue(any(r["mode"] == "legacy" and "未核实" in r["state"] for r in reports))

    def test_unrecognized_state_and_protected_settings_reported_without_values(self):
        self.put(DESKTOP + "buddy-tokens.json", "PRIVATE")
        self.put(DESKTOP + "mcp-user-tool-toggles.json", "PRIVATE")
        self.put(DESKTOP + "unknown-new-workspace/private", "PRIVATE")
        self.put(".claude/settings.json.bak", "PRIVATE")
        self.put(".claude/.credentials.lock", "PRIVATE")
        self.session.refresh()
        public = str(self.session.page())
        self.assertNotIn("PRIVATE", public)
        self.assertIn("用途未核实", public)
        self.assertIn("1 个顶层条目未分类", public)
        self.assertIn("mcp-user-tool-toggles.json", core.asset_snapshot(self.ctx, "desktop"))
        self.assertFalse(self.rows("local-site"))
        self.assertFalse(self.rows("cache"))

    def test_narrow_browser_guidance_and_confirmation(self):
        self.put(".claude/cache/item")
        self.put(".claude/history.jsonl")
        self.put(DESKTOP + "Cookies")
        self.session.refresh()
        self.session.advice = dict(basis=guidance.brief(self.session.audit)["basis"],
                                   overview="原文 <img src=x>", priorities=["保留会话"])
        sample = self.session.page()
        for width in [390, 1366]:
            test_report.ReportTests.check_page(self, report.render(sample), """
              check(!find('img') && get('guide').textContent.includes('原文 <img src=x>'));
              check(get('useGuide') && get('inspectChrome') && !find('#items input:checked') && find('[data-scope=cache]').checked);
              get('useGuide').click(); await tick();
              check(calls.length===1 && calls[0].url==='prepare');
              check(calls[0].body.ids.length===1 && calls[0].body.strategy==='lean');
              check(get('confirm').disabled && get('confirmation').open);
              get('cancel').click();get('clear').click();
              find('#guide .guide-foot button:last-child').click();
              check(!get('guide').offsetHeight);
              find('#overview [data-view-id=sites]').click();
              find('.group:not([hidden]) input').click();
              check(action('full') && !action('quarantine') && !action('lean'));
              check(calls.length===1);
            """, width=width)
