"""Regression probes for the review boundary, only against synthetic homes."""

import json
import io
from contextlib import redirect_stdout, redirect_stderr
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import claude_cleanup as c


class Workflow(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.home = self.base / "home"
        self.home.mkdir()
        self.ctx = c.Context(self.home, "Darwin", {})
        guard = patch.object(c, "ensure_runtime_idle", return_value=None)
        guard.start()
        self.addCleanup(guard.stop)

    def put(self, name, data="test"):
        path = self.home / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(data, encoding="utf-8")
        return path

    def run_plan(self, plan):
        return c.apply(self.ctx, plan, self.base / "batch", True, True)

    def test_after_backup_same_length_nested_change_stops(self):
        src = self.put(".claude/skills/test/SKILL.md", "first")
        plan = self.ctx.plan("reset", "code")

        def edit(ctx):
            if (self.base / "batch/reusable-assets/backup-manifest.json").exists():
                src.write_text("later")

        with patch.object(c, "ensure_runtime_idle", side_effect=edit):
            result = self.run_plan(plan)
        self.assertTrue(result["errors"])
        self.assertEqual(src.read_text(), "later")

    def test_third_party_client_excluded(self):
        self.put("Library/Application Support/Claude-3p/config.json")
        self.assertFalse(self.ctx.plan("uninstall", "desktop")["entries"])

    def test_legacy_manifest_requires_new_review(self):
        file = self.put(".claude/cache/item")
        plan = self.ctx.plan("cache", "code")
        plan["schema"] = 1
        with self.assertRaises(ValueError):
            self.run_plan(plan)
        self.assertTrue(file.exists())

    def cli(self, *args):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(c, "Context", return_value=self.ctx),
            patch.object(sys, "argv", ["cleanup", *map(str, args)]),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = c.main()
        self.assertEqual(code, 0, stderr.getvalue())
        return json.loads(stdout.getvalue())

    def test_cli_purge_needs_separate_confirmation(self):
        source = self.put(".claude/cache/data")
        plan = self.base / "plan.json"
        self.cli("plan", "--mode", "reset", "--strategy", "purge", "--out", plan)
        args = ("apply", "--plan", plan, "--out", self.base / "batch")
        self.assertTrue(self.cli(*args)["dry_run"])
        flags = ("--execute", "--apps-stopped")
        parsed = c.argparse.Namespace(command="apply", plan=plan, out=self.base / "batch",
                                      execute=True, apps_stopped=True, confirm_loss=False)
        with self.assertRaisesRegex(ValueError, "confirm-loss"):
            c.execute_cli(self.ctx, parsed)
        self.assertTrue(source.exists())
        result = self.cli(*args, *flags, "--confirm-loss")
        self.assertEqual(result["strategy"], "purge")
        self.assertFalse(source.exists())

    def test_default_cli_is_read_only(self):
        file = self.put(".claude/cache/data")
        self.assertIn("audit_id", self.cli())
        self.assertTrue(file.exists())
        self.assertEqual(list(self.home.iterdir()), [self.home / ".claude"])

    def test_cli_round_trip(self):
        file = self.put("Library/Application Support/Claude/Cache.noindex/data")
        alias = file.parent.with_name("Cache")
        alias.symlink_to("Cache.noindex", target_is_directory=True)
        self.put("Library/Application Support/Claude/window-state.json", "{}")
        scan = self.base / "scan"
        batch = self.base / "batch"
        self.cli("audit", "--out", scan)
        data = json.loads((scan / "audit.json").read_text())
        self.assertTrue((scan / "review.html").is_file())
        ids = [row["id"] for row in data["items"] if row["mode"] == "desktop-cache"]
        choice = self.base / "choice.json"
        choice.write_text(json.dumps(dict(audit_id=data["audit_id"], ids=ids, strategy="quarantine")))
        plan = self.base / "plan.json"
        self.cli("select", "--selection", choice, "--audit", scan / "audit.json", "--out", plan)
        args = ["apply", "--plan", plan, "--out", batch]
        self.assertTrue(self.cli(*args)["dry_run"])
        self.assertTrue(file.exists())
        self.assertFalse(batch.exists())
        self.assertEqual(self.cli(*args, "--execute", "--apps-stopped")["status"], "complete")
        self.assertTrue((batch / "result.html").exists())
        self.assertFalse(file.exists())
        self.assertTrue(alias.is_symlink())
        self.assertTrue(self.cli("backups", "--parent", self.base)["batches"][0]["valid"])
        self.assertEqual(self.cli("verify", "--batch", batch)["files_verified"], 1)
        args = ["restore", "--batch", batch, "--index", "1"]
        self.assertTrue(self.cli(*args)["dry_run"])
        self.cli(*args, "--execute", "--apps-stopped")
        self.assertEqual((alias / "data").read_text(), "test")

    def test_cli_environment_review_edit_and_export(self):
        source = self.put(".claude.json", '{"accountUuid":"AUTH_DATA","mcpServers":{"x":{"tools":[1]}}}')
        self.put("Library/Application Support/Claude/config.json", '{"oauthAccount":"desktop"}')
        scan = self.base / "scan"
        self.cli("audit", "--out", scan)
        data = json.loads((scan / "audit.json").read_text())
        row = next(r for r in data["items"] if r["mode"] == "env-reset" and r["product"] == "code")
        choice = self.base / "selection.json"
        choice.write_text(json.dumps(dict(audit_id=data["audit_id"], ids=[row["id"]], strategy="full")))
        plan = self.base / "plan.json"
        batch = self.base / "batch"
        self.cli("select", "--audit", scan / "audit.json", "--selection", choice, "--out", plan)
        preview = self.cli("apply", "--plan", plan, "--out", batch)
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["disposition"], "edit")
        self.assertEqual(preview["product"], "code")
        self.assertIn("AUTH_DATA", source.read_text())
        result = self.cli("apply", "--plan", plan, "--out", batch, "--execute", "--apps-stopped")
        self.assertTrue(result["asset_check"]["verified"])
        self.assertEqual(json.loads(source.read_text()), {"mcpServers": {"x": {"tools": [1]}}})
        self.assertIn(
            "oauthAccount", (self.home / "Library/Application Support/Claude/config.json").read_text()
        )
        export = self.base / "export"
        self.cli(
            "restore",
            "--batch",
            batch / "full-backup",
            "--index",
            "1",
            "--export",
            export,
            "--execute",
            "--apps-stopped",
        )
        self.assertIn("AUTH_DATA", (export / ".claude.json").read_text())
        for path in [
            scan / "review.html",
            scan / "audit.json",
            batch / "cleanup-report.json",
            batch / "result.html",
        ]:
            self.assertNotIn("AUTH_DATA", path.read_text())

    def test_cli_direct_plan_guards(self):
        self.put(".claude/history.jsonl")
        self.put(".claude.json", '{"accountUuid":"synthetic"}')
        for mode, strategy in [
            ("account", "full"),
            ("env-reset", "full"),
            ("history", "quarantine"),
            ("cache", "lean"),
            ("reset", "quarantine"),
        ]:
            plan = self.cli("plan", "--mode", mode, "--out", self.base / (mode + ".json"))
            self.assertEqual(plan["strategy"], strategy)
        self.assertTrue(self.cli("browser")["dry_run"])

    def test_scope_choice_frozen_and_private(self):
        cache = self.put(".claude/cache/item")
        keep = self.put(".claude/telemetry/item")
        self.put(".claude.json", '{"oauthAccount":{"token":"NEVER_SHOW"}}')
        audit = c.audit(self.ctx)
        self.assertNotIn("NEVER_SHOW", json.dumps(audit))
        row = next(x for x in audit["items"] if x["path"].endswith("/cache") and x["mode"] == "cache")
        choice = dict(audit_id=audit["audit_id"], ids=[row["id"]], strategy="lean")
        with self.assertRaises(ValueError):
            c.select(self.ctx, audit, dict(choice, ids=["outside"]))
        with self.assertRaises(ValueError):
            c.select(self.ctx, audit, dict(choice, audit_id="wrong"))
        plan = c.select(self.ctx, audit, choice)
        extra = self.put(".claude/statsig/new")
        self.assertFalse(self.run_plan(plan)["errors"])
        self.assertFalse(cache.exists())
        self.assertTrue(extra.exists() and keep.exists())

    def test_reject_drift_since_html(self):
        p = self.put(".claude/cache/inner/item")
        audit = c.audit(self.ctx)
        row = next(x for x in audit["items"] if x["mode"] == "cache")
        p.write_text("edit")
        with self.assertRaises(ValueError):
            c.select(self.ctx, audit, dict(audit_id=audit["audit_id"], ids=[row["id"]], strategy="lean"))

    def test_account_full_restore_conflict(self):
        p = self.put(".claude.json", '{"oauthAccount":"SECRET","other":{"keep":2}}')
        audit = c.audit(self.ctx)
        row = next(x for x in audit["items"] if x["mode"] == "account")
        choice = dict(audit_id=audit["audit_id"], ids=[row["id"]], strategy="full")
        with self.assertRaises(ValueError):
            c.select(self.ctx, audit, dict(choice, strategy="lean"))
        result = self.run_plan(c.select(self.ctx, audit, choice))
        self.assertFalse(result["errors"])
        self.assertEqual(json.loads(p.read_text()), {"other": {"keep": 2}})
        self.assertNotIn("SECRET", json.dumps(result))
        out = self.base / "batch"
        self.assertTrue((out / "result.html").exists())
        self.assertTrue(c.vault.verify(self.home, out / "full-backup")["entries"])
        with self.assertRaises((OSError, ValueError)):
            c.vault.restore(self.home, out / "full-backup", [1], True)
        self.assertNotIn("SECRET", p.read_text())

    def test_quarantine_can_restore(self):
        file = self.put(".claude/history.jsonl", "synthetic")
        plan = self.ctx.plan("history", "code", "quarantine")
        result = self.run_plan(plan)
        self.assertFalse(result["errors"])
        self.assertFalse(file.exists())
        c.vault.restore(self.home, self.base / "batch", [1], True)
        self.assertEqual(file.read_text(), "synthetic")

    def test_history_and_logs_are_disjoint_in_review(self):
        self.put(".claude/debug/trace")
        self.put(".claude/history.jsonl")
        self.put(".claude/projects/private-name/test.jsonl")
        audit = c.audit(self.ctx)
        rows = [r for r in audit["items"] if r["mode"] in ("logs", "history")]
        self.assertNotIn("private-name", json.dumps(rows))
        plan = c.select(
            self.ctx,
            audit,
            dict(audit_id=audit["audit_id"], ids=[r["id"] for r in rows], strategy="full"),
        )
        self.assertEqual(len(plan["entries"]), 3)

    def test_reject_mixed_reset(self):
        self.put(".claude/cache/item")
        audit = c.audit(self.ctx)
        ids = [r["id"] for r in audit["items"] if r["mode"] in ("cache", "reset")]
        with self.assertRaises(ValueError):
            c.select(self.ctx, audit, dict(audit_id=audit["audit_id"], ids=ids, strategy="full"))

    def test_failed_checkpoint_preserves_previous_progress(self):
        first = self.put(".claude/cache/item")
        second = self.put(".claude/telemetry/item")
        plan = self.ctx.plan("cache", "code")
        remove = c.shutil.rmtree

        def inspect(path):
            if Path(path) == second.parent:
                progress = json.loads((self.base / "batch/cleanup-report.json").read_text())
                self.assertIn(str(first.parent), progress["removed"])
                raise OSError("simulated lock")
            remove(path)

        with patch.object(c.shutil, "rmtree", side_effect=inspect):
            result = self.run_plan(plan)
        self.assertTrue(result["errors"])
        self.assertTrue(second.exists())

    def test_unsafe_cache_skipped_independently(self):
        link = self.put(".claude/cache/item")
        link.unlink()
        link.symlink_to(self.put("keep/source"))
        self.put(".claude/telemetry/ok")
        plan = self.ctx.plan("cache", "code")
        self.assertEqual(len(plan["entries"]), 1)
        self.assertTrue(plan["warnings"])
        self.assertFalse(self.run_plan(plan)["errors"])
        self.assertTrue(link.is_symlink())

    def test_linked_shared_skill_blocks_reset_only(self):
        asset = self.put(".claude/skills/test/SKILL.md")
        link = self.home / ".codex/skills/test"
        link.parent.mkdir(parents=True)
        link.symlink_to(asset.parent, target_is_directory=True)
        self.put(".claude/cache/item")
        data = c.audit(self.ctx)
        self.assertTrue(data["warnings"])
        for row in data["items"]:
            if row["mode"] == "reset":
                self.assertFalse(row["selectable"])
            if row["mode"] == "cache":
                self.assertTrue(row["selectable"])
        with self.assertRaises(ValueError):
            self.run_plan(self.ctx.plan("reset", "code", "quarantine"))
        self.assertTrue(asset.exists())

    def test_tampered_selection_plan_rejected(self):
        file = self.put(".claude/history.jsonl")
        plan = self.ctx.plan("history", "code", "quarantine")
        plan["strategy"] = "lean"
        plan["disposition"] = "delete"
        with self.assertRaises(ValueError):
            self.run_plan(plan)
        self.assertTrue(file.exists())

    def test_case_alias_cannot_hide_backup_in_config(self):
        self.put(".claude/skills/test/SKILL.md")
        with self.assertRaises(ValueError):
            c.protect_outputs(self.ctx, self.home / ".CLAUDE" / "out")

    def test_scope_revalidates_directory_when_file_appears(self):
        self.put(".claude/cache/data")
        plan = self.ctx.plan("cache", "code")
        src = self.put(".claude/cache/added")
        with self.assertRaises(ValueError):
            self.run_plan(plan)
        self.assertTrue(src.exists())

    def test_default_device_plan_is_recoverable(self):
        self.put("Library/Application Support/Claude/ant-did")
        plan = self.ctx.plan("device-records", "desktop")
        self.assertEqual(plan["strategy"], "quarantine")


if __name__ == "__main__":
    unittest.main()
