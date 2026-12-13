"""Exercise the desktop shortcuts, independent caches and explicit destructive choices in fake homes."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import claude_cleanup as core
import expanded
import guidance
import panel
import report
import test_report

DESKTOP = "Library/Application Support/Claude/"
OTHER = "Library/Application Support/Claude-3p/"
HTTP = "Library/HTTPStorages/" + expanded.BUNDLE + "/"
WEB = "Library/WebKit/" + expanded.BUNDLE + "/"


class Remnants(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / "user"
        self.home.mkdir()
        self.ctx = core.Context(self.home, "Darwin", {})
        self.session = panel.Session(self.ctx, self.base / "batch")
        guard = patch.object(core, "ensure_runtime_idle")
        guard.start()
        self.addCleanup(guard.stop)

    def put(self, name, data="test data"):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")
        return path

    def rows(self, mode):
        return [i for i in self.session.audit["items"] if i["mode"] == mode and i["selectable"]]

    def prepare(self, items, strategy="lean"):
        return self.session.prepare(dict(audit_id=self.session.audit["audit_id"],
                                         ids=[i["id"] for i in items], folder=None, strategy=strategy))

    def run_ticket(self, ready, **extra):
        reply = self.session.execute(dict(ticket=ready["ticket"], apps_stopped=True, **extra))
        batch = Path(reply["folder"])
        result = json.loads((batch / "cleanup-report.json").read_text())
        self.assertEqual(result["backup_label"], reply["result"]["backup_label"])
        if result["strategy"] in ("lean", "purge"):
            self.assertFalse(any((batch / sub).exists() for sub in ("full-backup", "reusable-assets", "quarantine")))
        return result

    def test_guide_removes_only_verified_caches_and_preserves_alias(self):
        cache = self.put(OTHER + "Cache.noindex/sub/item")
        alias = cache.parents[2] / "Cache"
        alias.symlink_to("Cache.noindex", target_is_directory=True)
        inode = alias.stat().st_ino
        gpu = self.put(OTHER + "GPUCache/item")
        other = self.put(DESKTOP + "Cache/data")
        keep = [self.put(OTHER + n) for n in ("workspaces/important/code", "config.json", "Cookies",
                                               "Code Cache/.git/HEAD", "Local Storage/token")]
        self.session.refresh()
        page = self.session.page()
        selected = [i for i in page["items"] if i["id"] in page["guide"]["ids"]]
        self.assertEqual({i["mode"] for i in selected}, {"third-party", "desktop-cache"})
        self.assertEqual(len(self.rows("third-party")[0]["targets"]), 2)
        done = self.run_ticket(self.prepare(selected))
        self.assertEqual(done["errors"], [])
        self.assertIsNone(done["backup"])
        self.assertTrue(alias.is_symlink())
        self.assertEqual(alias.stat().st_ino, inode)
        self.assertFalse(any(p.exists() for p in [cache, gpu, other]))
        self.assertTrue(all(p.exists() for p in keep))
        self.assertFalse(self.session.page()["guide"]["ids"])

    def test_app_root_is_project_or_alias_points_elsewhere(self):
        gpu = self.put(OTHER + "GPUCache/item")
        self.put(OTHER + ".git/HEAD")
        self.put(DESKTOP + "Cache/data")
        self.put(".claude.json", json.dumps({"projects": {str(self.home / DESKTOP): {}}}))
        ext = self.put("source/code")
        (self.home / OTHER / "Cache").symlink_to(ext.parent, target_is_directory=True)
        self.session.refresh()
        self.assertFalse(self.session.page()["guide"]["ids"])
        self.assertFalse(self.rows("third-party"))
        self.assertTrue(gpu.exists() and ext.exists())

    def test_desktop_shortcut_keeps_source_and_skips_entire_conflicted_cache(self):
        remove = [self.put(DESKTOP + "Code Cache/file"), self.put(DESKTOP + "logs/file"),
                  self.put(DESKTOP + "window-state.json"),
                  self.put("Library/Preferences/" + expanded.BUNDLE + ".plist"),
                  self.put("Library/Logs/DiagnosticReports/Claude_2026-12.ips",
                           json.dumps({"bundleID": expanded.BUNDLE}))]
        keep = [self.put(k) for k in (DESKTOP + "scratch-workspaces/scratch-abc/source.py",
                                      DESKTOP + "GPUCache/src/.git/config", DESKTOP + "Cookies",
                                      DESKTOP + "unknown/asset", DESKTOP + "Local Storage/offline",
                                      HTTP + "store", OTHER + "Cache/item", ".claude/debug/trace",
                                      ".claude/cache/file", ".claude/skills/demo/SKILL.md")]
        self.session.refresh()
        self.assertFalse(any(i["product"] == "desktop" for i in self.rows("uninstall")))
        rows = [i for i in self.session.audit["items"] if i.get("desktop_remnant")]
        self.assertEqual(len(rows), len(remove))
        self.assertTrue(all(i["permanent"] == "lean" for i in rows))
        self.assertEqual(self.run_ticket(self.prepare(rows))["errors"], [])
        self.assertTrue(all(p.exists() for p in keep))
        self.assertFalse(any(p.exists() for p in remove))

    def test_system_site_is_explicit_and_other_storage_survives(self):
        a = self.put(HTTP + "http.db")
        b = self.put(WEB + "store")
        c = self.put(DESKTOP + "Cookies")
        work = self.put(DESKTOP + "workspaces/id/repo/report")
        self.session.refresh()
        rows = self.rows("desktop-web")
        self.assertEqual(len(rows), 2)
        self.assertFalse(self.session.page()["guide"]["ids"])
        self.assertFalse(any(i.get("desktop_remnant") for i in rows))
        with self.assertRaises(ValueError):
            self.prepare(rows)
        with self.assertRaises(ValueError):
            self.prepare(self.rows("local-site"))
        item = next(i for i in rows if "HTTPStorages" in i["path"])
        done = self.run_ticket(self.prepare([item]))
        self.assertEqual(done["errors"], [])
        self.assertFalse(a.exists())
        self.assertTrue(b.exists() and c.exists() and work.exists())

    def test_reset_requires_loss_confirmation_and_cannot_share_ticket(self):
        p = self.put(".claude/skills/demo/SKILL.md")
        self.put(".claude/cache/log")
        self.session.refresh()
        with self.assertRaises(ValueError):
            self.prepare(self.rows("reset") + self.rows("cache"), "purge")
        with self.assertRaises(ValueError):
            self.prepare(self.rows("cache"), "purge")
        ready = self.prepare(self.rows("reset"), "purge")
        for extra in ({}, dict(confirm_loss=False), dict(confirm_loss=1)):
            with self.assertRaises(ValueError):
                self.run_ticket(ready, **extra)
            self.assertTrue(p.exists())
        done = self.run_ticket(ready, confirm_loss=True)
        self.assertEqual(done["errors"], [])
        self.assertIsNone(done["backup"])
        self.assertNotIn("assets", done)
        self.assertFalse(p.exists())
        with self.assertRaises(ValueError):
            self.run_ticket(ready, confirm_loss=True)

    def test_desktop_uninstall_explicit_without_project(self):
        remove = self.put(DESKTOP + "Cache/file")
        code = self.put(".claude/skills/kept/SKILL.md")
        self.session.refresh()
        item = next(i for i in self.rows("uninstall") if i["product"] == "desktop")
        ready = self.prepare([item], "purge")
        done = self.run_ticket(ready, confirm_loss=True)
        self.assertEqual(done["errors"], [])
        self.assertFalse(remove.exists())
        self.assertTrue(code.exists())

    def test_uninstall_changed_roots_or_new_project_stops_before_first_deletion(self):
        p = self.put(DESKTOP + "Cache/file")
        self.session.refresh()
        ready = self.prepare(self.rows("uninstall"), "purge")
        extra = self.put(HTTP + "http.db")
        with self.assertRaises(ValueError):
            self.run_ticket(ready, confirm_loss=True)
        self.assertTrue(p.exists() and extra.exists())
        self.session.refresh()
        ready = self.prepare(self.rows("uninstall"), "purge")
        self.put(".claude.json", json.dumps({"projects": {str(p.parent): {}}}))
        with self.assertRaises(ValueError):
            self.run_ticket(ready, confirm_loss=True)
        self.assertTrue(p.exists() and extra.exists())

    def test_new_registry_entry_blocks_third_party_after_preview(self):
        p = self.put(OTHER + "GPUCache/items")
        self.session.refresh()
        ready = self.prepare(self.rows("third-party"))
        self.put(".claude.json", json.dumps({"projects": {str(p.parent): {}}}))
        with self.assertRaises(ValueError):
            self.run_ticket(ready)
        self.assertTrue(p.exists())

    def test_partial_or_cross_product_purge_rejected(self):
        self.put(".claude/cache/log")
        self.put(".claude.json", "{}")
        self.put(DESKTOP + "config.json", "{}")
        plan = self.ctx.plan("reset", "code", strategy="purge")
        short = core.make_plan(self.ctx, "reset", "code", plan["entries"][:1], "purge", [])
        for candidate in (short, self.ctx.plan("uninstall", "both", strategy="purge")):
            with self.assertRaises(ValueError):
                core.validate_plan(self.ctx, candidate)

    def test_windows_desktop_cache_selected_despite_workspace(self):
        self.ctx = core.Context(self.home, "Windows", {})
        self.session = panel.Session(self.ctx, self.base / "batch")
        work = self.put("AppData/Roaming/Claude/workspaces/job/code.py")
        cache = self.put("AppData/Roaming/Claude/Code Cache/data")
        self.session.refresh()
        rows = [i for i in self.session.audit["items"] if i.get("desktop_remnant")]
        self.assertEqual(len(rows), 1)
        self.assertFalse(self.rows("uninstall"))
        self.assertFalse(self.rows("desktop-web"))
        self.assertEqual(self.run_ticket(self.prepare(rows))["errors"], [])
        self.assertTrue(work.exists() and not cache.exists())

    def test_panel_shows_shortcut_and_gates_purge(self):
        self.put(DESKTOP + "workspaces/id/notes")
        self.put(DESKTOP + "GPUCache/doc")
        self.put(DESKTOP + "window-state.json")
        self.put(OTHER + "GPUCache/doc")
        self.put(".claude/skills/demo/SKILL.md")
        self.session.refresh()
        sample = self.session.page()
        self.assertEqual(guidance.brief(self.session.audit)["desktop_remnants"]["groups"], 2)
        for width in (390, 1366):
            test_report.ReportTests.check_page(self, report.render(sample), """
              const input=mode=>find('input[value="'+data.items.find(i=>i.mode===mode&&i.selectable).id+'"]');
              check(get('guide').textContent.includes('Claude-3p'));
              get('useGuide').click();await tick();
              check(calls[0].body.ids.length===2 && calls[0].body.strategy==='lean');
              check(calls[0].body.ids.includes(input('third-party').value) && !calls[0].body.ids.includes(input('desktop-state').value));
              check(!find('#items input:checked'));
              check(get('confirmation').textContent.includes('第三方客户端'));
              get('cancel').click();get('clear').click();
              find('#overview [data-view-id=danger]').click();
              const group=find('.group:not([hidden])');
              check(group.innerText.includes('已拦截') && group.innerText.includes('保留项目'));
              get('desktopRemnants').click();
              check(action('lean') && input('desktop-cache').checked && input('desktop-state').checked);
              check(!input('third-party').checked && input('reset').disabled);
              action('lean').click();await tick();
              check(calls[1].body.ids.length===2 && get('lossCheck').hidden);
              get('cancel').click();get('clear').click();
              input('reset').click();
              check(!action('lean') && action('purge') && get('desktopRemnants').disabled);
              action('purge').click();await tick();
              check(calls[2].body.strategy==='purge' && !get('lossCheck').hidden);
              get('stopped').click();
              check(get('confirm').disabled);
              get('loss').click();
              check(!get('confirm').disabled);
              get('confirm').click();await tick();
              check(calls[3].url==='execute' && calls[3].body.confirm_loss===true);
            """, width=width)


if __name__ == "__main__":
    unittest.main()
