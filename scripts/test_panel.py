"""Use an ephemeral loopback port and a private fixture profile only."""

import http.client
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

import claude_cleanup as core
import panel


class PanelTests(unittest.TestCase):
    def setUp(self):
        raw = tempfile.TemporaryDirectory()
        self.addCleanup(raw.cleanup)
        self.base = Path(raw.name).resolve()
        self.home = self.base / "模拟配置"
        self.home.mkdir()
        self.ctx = core.Context(self.home, "Darwin", {})
        self.old = self.home / ".claude.json"
        self.old.write_text('{"oauthAccount":"PRIVATE_LOGIN","mcpServers":{"agent":"KEEP"}}')
        self.cache = self.home / ".claude/cache"
        self.cache.mkdir(parents=True)
        (self.cache / "data").write_text("discard")
        self.backup = self.base / "备份 文件夹"
        self.backup.mkdir()
        self.session = panel.Session(self.ctx, self.base / "reports")
        self.session.refresh()
        self.server = panel.server(self.session)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        stub = patch.object(core, "ensure_runtime_idle")
        stub.start()
        self.addCleanup(stub.stop)

    def call(self, endpoint, body=None, headers=None, path=None):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=8)
        try:
            req_headers = {
                "Origin": self.server.origin,
                "Content-Type": "application/json",
                "X-Panel": "1",
            }
            req_headers.update(headers or {})
            conn.request(
                "POST" if body is not None else "GET",
                path or self.server.prefix + endpoint,
                body=json.dumps(body) if body is not None else None,
                headers=req_headers,
            )
            response = conn.getresponse()
            payload = response.read().decode("utf8")
            self.assertNotIn("PRIVATE_LOGIN", payload)
            self.assertNotIn("KEEP", payload)
            return response.status, json.loads(payload) if body is not None else payload
        finally:
            conn.close()

    def choice(self, mode="env-reset", strategy="direct", folder=None):
        scan = self.session.audit
        item = next(i for i in scan["items"] if i["mode"] == mode and i["selectable"])
        return dict(audit_id=scan["audit_id"], ids=[item["id"]], strategy=strategy, folder=folder)

    def test_live_page_and_request_boundary(self):
        status, page = self.call("")
        self.assertEqual(status, 200)
        self.assertIn("connect-src 'self'", page)
        self.assertIn('"live":true', page)
        self.assertEqual(self.call("", path="/")[0], 404)
        for header in [
            {"Host": "elsewhere.test"},
            {"Origin": "https://elsewhere.test"},
            {"X-Panel": ""},
            {"Content-Type": "text/plain"},
        ]:
            self.assertGreaterEqual(self.call("prepare", self.choice(), header)[0], 400)
        self.assertEqual(self.call("execute", {"ticket": "fake", "apps_stopped": True})[0], 400)
        self.assertTrue(self.old.exists())

    def test_direct_edits_without_raw_backup_once(self):
        code, ready = self.call("prepare", self.choice())
        self.assertEqual(code, 200, ready)
        self.assertIn("PRIVATE_LOGIN", self.old.read_text())
        self.assertFalse(Path(ready["folder"]).exists())
        execute = dict(ticket=ready["ticket"], apps_stopped=True)
        status, done = self.call("execute", execute)
        self.assertEqual(status, 200, done)
        self.assertEqual(json.loads(self.old.read_text()), {"mcpServers": {"agent": "KEEP"}})
        self.assertIsNone(
            json.loads((Path(done["folder"]) / "cleanup-report.json").read_text())["backup"]
        )
        self.assertTrue(Path(done["report"]).is_file())
        self.assertFalse((Path(done["folder"]) / "full-backup").exists())
        for p in Path(done["folder"]).rglob("*"):
            if p.is_file():
                self.assertNotIn("PRIVATE_LOGIN", p.read_text())
        self.assertEqual(self.call("execute", execute)[0], 400)
        self.assertEqual(self.call("refresh", {})[0], 200)

    def test_folder_selection_only_via_native_picker(self):
        self.assertEqual(
            self.call("prepare", self.choice(strategy="full", folder=str(self.backup)))[0], 400
        )
        with patch.object(panel, "pick_directory", return_value=None):
            self.assertIsNone(self.call("choose", {})[1]["folder"])
        with patch.object(panel, "pick_directory", return_value=self.backup):
            folder = self.call("choose", {})[1]["folder"]
        self.assertEqual(folder, str(self.backup))
        _, preview = self.call("prepare", self.choice(strategy="full", folder=folder))
        self.assertEqual(Path(preview["folder"]).parent, self.backup)
        self.assertFalse(list(self.backup.iterdir()))
        status, result = self.call("execute", dict(ticket=preview["ticket"], apps_stopped=True))
        self.assertEqual(status, 200, result)
        batch = Path(result["folder"]) / "full-backup"
        self.assertEqual(core.vault.verify(self.home, batch)["files_verified"], 1)
        self.assertIn("PRIVATE_LOGIN", (batch / "data/1").read_text())
        self.assertNotIn("PRIVATE_LOGIN", self.old.read_text())

    def test_quarantine_then_recover(self):
        _, ready = self.call("prepare", self.choice("cache", "quarantine"))
        code, done = self.call("execute", dict(ticket=ready["ticket"], apps_stopped=True))
        self.assertEqual(code, 200, done)
        self.assertFalse(self.cache.exists())
        core.vault.restore(self.home, Path(done["folder"]), [1], True)
        self.assertEqual((self.cache / "data").read_text(), "discard")

    def test_refuse_path_injection_and_wrong_scope(self):
        for change in [
            dict(ids=["unknown"]),
            dict(path=str(self.home)),
            dict(strategy="quarantine"),
            dict(audit_id="old"),
            dict(strategy="lean"),
            dict(folder=str(self.backup)),
        ]:
            self.assertEqual(self.call("prepare", dict(self.choice(), **change))[0], 400)
        self.assertEqual(self.call("prepare", self.choice("cache", "direct"))[0], 400)
        self.assertEqual(self.call("prepare", self.choice("reset", "lean"))[0], 400)
        self.assertIn("PRIVATE_LOGIN", self.old.read_text())

    def test_second_plan_and_refresh_invalidate_ticket(self):
        _, one = self.call("prepare", self.choice())
        _, two = self.call("prepare", self.choice("cache", "lean"))
        self.assertEqual(self.call("execute", dict(ticket=one["ticket"], apps_stopped=True))[0], 400)
        self.call("refresh", {})
        self.assertEqual(self.call("execute", dict(ticket=two["ticket"], apps_stopped=True))[0], 400)

    def test_no_confirmation_or_expired_ticket(self):
        _, one = self.call("prepare", self.choice())
        self.assertEqual(self.call("execute", dict(ticket=one["ticket"], apps_stopped=False))[0], 400)
        _, ready = self.call("prepare", self.choice())
        with patch.object(panel.time, "monotonic", return_value=1e16):
            self.assertEqual(
                self.call("execute", dict(ticket=ready["ticket"], apps_stopped=True))[0], 400
            )
        self.assertIn("PRIVATE_LOGIN", self.old.read_text())

    def test_stale_login_snapshot_cannot_apply(self):
        _, ready = self.call("prepare", self.choice())
        self.old.write_text('{"oauthAccount":"current"}')
        self.assertGreaterEqual(
            self.call("execute", dict(ticket=ready["ticket"], apps_stopped=True))[0], 400
        )
        self.assertIn("current", self.old.read_text())

    def test_second_panel_cannot_run_an_overlapping_operation(self):
        _, ready = self.call("prepare", self.choice("cache", "lean"))
        with panel.operation_lock(self.ctx):
            code, result = self.call("execute", dict(ticket=ready["ticket"], apps_stopped=True))
        self.assertEqual(code, 400)
        self.assertTrue(self.cache.exists())

    def test_picked_folder_replaced_before_execution(self):
        with patch.object(panel, "pick_directory", return_value=self.backup):
            folder = self.call("choose", {})[1]["folder"]
        _, ready = self.call("prepare", self.choice(strategy="full", folder=folder))
        self.backup.rename(self.base / "previous")
        self.backup.mkdir()
        code, _ = self.call("execute", dict(ticket=ready["ticket"], apps_stopped=True))
        self.assertEqual(code, 400)
        self.assertFalse(list(self.backup.iterdir()))
        self.assertIn("PRIVATE_LOGIN", self.old.read_text())

    def test_cache_without_backup(self):
        _, ready = self.call("prepare", self.choice("cache", "lean"))
        code, done = self.call("execute", dict(ticket=ready["ticket"], apps_stopped=True))
        self.assertEqual(code, 200, done)
        self.assertFalse(self.cache.exists())
        self.assertTrue(self.old.exists())
        self.assertFalse((Path(done["folder"]) / "quarantine").exists())

    def test_choose_inside_app_refused(self):
        with patch.object(panel, "pick_directory", return_value=self.cache):
            self.assertEqual(self.call("choose", {})[0], 400)

    def test_desktop_workspace_protected_even_after_scan(self):
        desktop = self.home / "Library/Application Support/Claude"
        desktop.mkdir(parents=True)
        (desktop / "config.json").write_text("{}")
        self.session.refresh()
        row = next(
            i
            for i in self.session.audit["items"]
            if i["product"] == "desktop" and i["mode"] == "uninstall"
        )
        self.assertTrue(row["selectable"])
        source = desktop / "scratch-workspaces/job/myproject/index.py"
        source.parent.mkdir(parents=True)
        source.write_text("user content")
        self.session.refresh()
        row = next(
            i
            for i in self.session.audit["items"]
            if i["product"] == "desktop" and i["mode"] == "uninstall"
        )
        self.assertFalse(row["selectable"])
        self.assertTrue(source.exists())
        plan = self.ctx.plan("uninstall", "desktop", "quarantine")
        with self.assertRaises(ValueError):
            core.apply(self.ctx, plan, self.base / "denied", True, True)
        self.assertTrue(source.exists())
