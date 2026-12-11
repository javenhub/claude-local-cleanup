"""Exercise local login reset in throwaway profiles only."""

import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import claude_cleanup as c
import review


class EnvironmentReset(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / "profile"
        self.home.mkdir()
        self.ctx = c.Context(self.home, "Darwin", {})
        self.out = self.base / "batch"
        guard = patch.object(c, "ensure_runtime_idle", return_value=None)
        guard.start()
        self.addCleanup(guard.stop)

    def file(self, name, data):
        p = self.home / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return p

    def plan(self, product="both"):
        return self.ctx.plan("env-reset", product)

    def apply(self, plan):
        return c.apply(self.ctx, plan, self.out, True, True)

    def test_mixed_files_preserve_assets_history_device_and_mcp_tokens(self):
        keep = {
            "projects": {"p": {"mcpServers": {"demo": {}}, "oauthAccount": "nested"}},
            "hooks": {"a": "b"},
            "mcpServers": {"server": {"env": {"K": "SECRET"}}},
            "machineID": "keep",
        }
        config = self.file(".claude.json", dict(keep, oauthAccount="SECRET", accountUuid="SECRET"))
        cred = self.file(
            ".claude/.credentials.json",
            {
                "claudeAiOauth": {"accessToken": "SECRET"},
                "mcpOAuth": {"server": "KEEP_MCP"},
                "future": 42,
            },
        )
        backup = self.file(
            ".claude/backups/.claude.json.backup.1796962429777",
            dict(keep, lastKnownAccountUuid="SECRET"),
        )
        desk = self.file(
            "Library/Application Support/Claude/config.json",
            {"oauth:tokenCacheV2": "SECRET", "mcp": True},
        )
        journal = self.file(
            "Library/Application Support/Claude/config.json.journal",
            {"accountUuid": "SECRET", "other": 1},
        )
        files = [
            self.file(n, "KEEP")
            for n in (
                ".claude/skills/foo/SKILL.md",
                ".claude/hooks/start.sh",
                ".claude/settings.json",
                ".claude/commands/tool",
                ".claude/plugins/tool",
                ".claude/agents/tool",
                ".claude/.mcp.json",
                ".claude/history.jsonl",
                ".claude/projects/x/memory/m.md",
                ".claude/cache/data",
                "Library/Application Support/Claude/claude_desktop_config.json",
                "Library/Application Support/Claude/ant-did",
                "Library/Application Support/Claude/Cookies",
            )
        ]
        plan = self.plan()
        self.assertEqual(plan["strategy"], "full")
        self.assertEqual(len(plan["entries"]), 5)
        self.assertNotIn("SECRET", json.dumps(plan))
        self.assertTrue(c.apply(self.ctx, plan, self.out)["dry_run"])
        self.assertFalse(self.out.exists())
        result = self.apply(plan)
        self.assertEqual(result["status"], "complete", result["errors"])
        self.assertEqual(result["removed"], [])
        self.assertTrue(result["asset_check"]["verified"])
        self.assertEqual(result["login_review"]["remaining_files"], 0)
        self.assertTrue(result["login_review"]["manual"])
        self.assertEqual(json.loads(config.read_text()), keep)
        self.assertEqual(json.loads(backup.read_text()), keep)
        self.assertEqual(
            json.loads(cred.read_text()), {"mcpOAuth": {"server": "KEEP_MCP"}, "future": 42}
        )
        self.assertEqual(json.loads(desk.read_text()), {"mcp": True})
        self.assertEqual(json.loads(journal.read_text()), {"other": 1})
        self.assertTrue(all(p.read_text() == "KEEP" for p in files))
        self.assertNotIn("SECRET", (self.out / "result.html").read_text())
        self.assertNotIn("KEEP_MCP", json.dumps(result))
        self.assertEqual(c.vault.verify(self.home, self.out / "full-backup")["files_verified"], 5)
        self.assertEqual(self.plan()["entries"], [])

    def test_empty_or_unrecognized_credentials_retained(self):
        self.file(".claude/.credentials.json", {"mcpOAuth": {"k": "s"}, "otherAuth": "x"})
        self.assertEqual(self.plan()["entries"], [])
        self.assertFalse(
            any(r["mode"] == "env-reset" and r["selectable"] for r in c.audit(self.ctx)["items"])
        )

    def test_unparseable_journal_blocks_desktop_not_code(self):
        self.file("Library/Application Support/Claude/config.json.journal", "opaque")
        self.file(".claude.json", {"accountUuid": "x"})
        data = c.audit(self.ctx)
        self.assertTrue(data["warnings"])
        self.assertFalse(
            any(
                x["mode"] == "env-reset" and x["product"] == "both" and x["selectable"]
                for x in data["items"]
            )
        )
        with self.assertRaises(ValueError):
            self.apply(self.plan())
        self.assertFalse(self.apply(self.plan("code"))["errors"])

    def test_env_reset_is_exclusive_and_fully_backed_up(self):
        self.file(".claude.json", {"accountUuid": "x"})
        self.file(".claude/cache/item", "cache")
        self.file("Library/Application Support/Claude/config.json", {"oauthAccount": "x"})
        audit = c.audit(self.ctx)
        row = next(r for r in audit["items"] if r["mode"] == "env-reset" and r["product"] == "both")
        self.assertEqual(row["risk"], "high")
        self.assertTrue(row["purpose"])
        self.assertEqual(len(row["targets"]), 2)
        choice = dict(audit_id=audit["audit_id"], ids=[row["id"]], strategy="full")
        for strategy in ("lean", "quarantine"):
            with self.assertRaises(ValueError):
                c.select(self.ctx, audit, dict(choice, strategy=strategy))
        cache = next(r for r in audit["items"] if r["mode"] == "cache")
        with self.assertRaises(ValueError):
            c.select(self.ctx, audit, dict(choice, ids=[row["id"], cache["id"]]))
        self.assertEqual(len(c.select(self.ctx, audit, choice)["entries"]), 2)

    def test_new_login_file_after_review_forces_new_scan(self):
        original = self.file(".claude.json", {"accountUuid": "x"})
        plan = self.plan()
        self.file(".claude/.credentials.json", {"claudeAiOauth": "new"})
        with self.assertRaises(ValueError):
            self.apply(plan)
        self.assertIn("accountUuid", original.read_text())

    def test_disappearing_file_fails_closed(self):
        first = self.file(".claude.json", {"accountUuid": "x"})
        second = self.file(".claude.json.backup", {"accountUuid": "old"})
        plan = self.plan()
        second.unlink()
        with self.assertRaises(ValueError):
            self.apply(plan)
        self.assertIn("accountUuid", first.read_text())

    def test_guard_detects_change_after_backup(self):
        original = self.file(".claude.json", {"accountUuid": "x"})
        asset = self.file(".claude/hooks/script", "original")

        def modify(ctx):
            if (self.out / "full-backup/vault.json").exists():
                asset.write_text("changed")

        with patch.object(c, "ensure_runtime_idle", side_effect=modify):
            result = self.apply(self.plan())
        self.assertTrue(result["errors"])
        self.assertIn("accountUuid", original.read_text())

    def test_asset_change_during_edit_is_reported(self):
        self.file(".claude.json", {"accountUuid": "x"})
        asset = self.file(".claude/skills/a/SKILL.md", "original")
        edit = c.scopes.edit_account

        def modify(*args):
            edit(*args)
            asset.write_text("changed")

        with patch.object(c.scopes, "edit_account", side_effect=modify):
            result = self.apply(self.plan())
        self.assertFalse(result["asset_check"]["verified"])
        self.assertTrue(result["errors"])

    def test_custom_root_and_windows(self):
        root = self.home / ".claude-dev"
        self.ctx = c.Context(self.home, "Windows", {"CLAUDE_CONFIG_DIR": str(root)})
        self.file(".claude.json", {"accountUuid": "other"})
        self.file(".claude-dev/.claude.json", {"accountUuid": "my"})
        self.file("AppData/Roaming/Claude/config.json", {"oauth:tokenCache": "desktop"})
        self.assertEqual(len(self.plan("both")["entries"]), 2)
        self.assertEqual(self.plan("code")["entries"][0]["path"], str(root / ".claude.json"))

    def test_synthetic_shared_config_does_not_block_field_edit(self):
        self.file(".claude.json", {"accountUuid": "x", "mcpServers": {"test": 1}})
        self.file(".claude/skills/test/SKILL.md", "hi")
        (self.home / ".codex").mkdir()
        (self.home / ".codex/skills").symlink_to(self.home / ".claude/skills", target_is_directory=True)
        data = c.audit(self.ctx)
        self.assertTrue(any(x["mode"] == "env-reset" and x["selectable"] for x in data["items"]))
        self.assertTrue(data["warnings"])
        self.assertTrue(self.apply(self.plan("code"))["asset_check"]["verified"])

    def test_reject_resealed_partial_bundle(self):
        self.file(".claude.json", {"accountUuid": "x"})
        self.file(".claude.json.backup", {"accountUuid": "y"})
        plan = self.plan()
        plan["entries"].pop()
        plan["plan_id"] = review.checksum({k: v for k, v in plan.items() if k != "plan_id"})
        with self.assertRaises(ValueError):
            self.apply(plan)
