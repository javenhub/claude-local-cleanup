"""Scope tests use synthetic files in an isolated home on every platform."""

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import scopes


class ScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / "测试 home"
        self.home.mkdir()
        self.ctx = SimpleNamespace(
            home=self.home,
            config=self.home / ".claude",
            appdata=self.home / "Roaming",
            localappdata=self.home / "Local",
            system="Darwin",
        )
        self.desktop = self.home / "Library/Application Support/Claude"

    def write(self, path, text="sensitive"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path

    def link(self, path, target):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows symlink privilege unavailable")
            raise

    def test_cache_alias_is_deduplicated_and_links_outside_are_skipped(self):
        self.write(self.desktop / "Cache.noindex/data")
        self.link(self.desktop / "Cache", "Cache.noindex")
        self.link(self.desktop / "GPUCache", self.home)
        self.write(self.desktop / "local-agent-mode-sessions/keep")
        self.write(self.desktop / "logs/log")
        self.write(self.desktop / "config.json", "{}")
        entries, warnings = scopes.discover(self.ctx, "desktop-cache", "desktop")
        self.assertEqual([e["path"] for e in entries], [str(self.desktop / "Cache.noindex")])
        self.assertIn("Cache.noindex", entries[0]["note"])
        self.assertIn("悬空", entries[0]["note"])
        self.assertIn("GPUCache", str(warnings))

    def test_desktop_state_is_opt_in_and_disjoint_from_cache(self):
        for name in ("window-state.json", "vm-support-probe.json", "config.json"):
            self.write(self.desktop / name, "{}")
        self.assertEqual(scopes.discover(self.ctx, "desktop-cache", "desktop"), ([], []))
        entries, warnings = scopes.discover(self.ctx, "desktop-state", "desktop")
        self.assertFalse(warnings)
        self.assertEqual(
            {Path(e["path"]).name for e in entries}, {"window-state.json", "vm-support-probe.json"}
        )
        self.assertTrue(all(e["kind"] == "desktop-state" for e in entries))

    def test_linked_desktop_parent_is_refused(self):
        self.write(self.home / "outside/Claude/ant-did")
        self.link(self.home / "Library/Application Support", self.home / "outside")
        entries, warnings = scopes.discover(self.ctx, "device-records", "desktop")
        self.assertFalse(entries)
        self.assertTrue(warnings)

    def test_windows_scopes_are_independent(self):
        self.ctx.system = "Windows"
        root = self.ctx.appdata / "Claude"
        self.write(self.ctx.config / "debug/item")
        self.write(root / "logs/log")
        self.write(root / "Crashpad/crash")
        self.write(root / "ant-did")
        self.write(root / "ant-device-registry.json")
        self.write(root / "Cookies")
        self.write(root / "GPUCache/gpu")
        self.write(root / "claude-code-sessions/history")
        logs, _ = scopes.discover(self.ctx, "logs", "both")
        self.assertEqual({Path(e["path"]).name for e in logs}, {"debug", "logs", "Crashpad"})
        devices, _ = scopes.discover(self.ctx, "device-records", "desktop")
        self.assertEqual(
            {Path(e["path"]).name for e in devices}, {"ant-did", "ant-device-registry.json"}
        )
        cache, _ = scopes.discover(self.ctx, "desktop-cache", "desktop")
        self.assertEqual([Path(e["path"]).name for e in cache], ["GPUCache"])

    def test_account_targets_are_exact_and_secrets_are_not_reported(self):
        raw = '{"oauthAccount":"sensitive","projects":{"oauthAccount":"keep"}}'
        selected = [
            self.write(self.home / ".claude.json", raw),
            self.write(self.ctx.config / "backups/.claude.json.backup.1700000000000", raw),
            self.write(self.ctx.config / ".credentials.json"),
            self.write(self.desktop / "config.json", raw),
            self.write(self.desktop / "config.json.journal"),
        ]
        self.write(self.ctx.config / "backups/.claude.json.backup.1700000000000.copy", raw)
        self.write(self.ctx.config / "settings.json", raw)
        self.write(self.desktop / "claude_desktop_config.json", raw)
        self.write(self.home / ".claude.json.backup", '{"bad":"sensitive"')
        entries, warnings = scopes.discover(self.ctx, "account", "both")
        self.assertEqual({Path(e["path"]) for e in entries}, set(selected))
        self.assertEqual([e["keys"] for e in entries if "keys" in e], [["oauthAccount"]] * 3)
        self.assertTrue(warnings)
        self.assertNotIn("sensitive", str((entries, warnings)))
        self.assertEqual(selected[0].read_text(encoding="utf8"), raw)

    def test_custom_config_is_isolated(self):
        self.ctx.config = self.home / ".claude-work"
        raw = '{"accountUuid":"sensitive"}'
        self.write(self.home / ".claude.json", raw)
        self.write(self.desktop / "config.json", raw)
        selected = self.write(self.ctx.config / ".claude.json", raw)
        entries, _ = scopes.discover(self.ctx, "account", "code")
        self.assertEqual([Path(e["path"]) for e in entries], [selected])

    def test_account_edit_preserves_nested_objects_and_numeric_precision(self):
        raw = '{"oauthAccount": {}, "unknown": 1.234567890123456789, "mcp":{"accountUuid": "keep"}}'
        path = self.write(self.home / ".claude.json", raw)
        scopes.edit_account(path, ["oauthAccount"], hashlib.sha256(path.read_bytes()).hexdigest())
        result = path.read_text(encoding="utf8")
        self.assertIn("1.234567890123456789", result)
        self.assertEqual(json.loads(result)["mcp"], {"accountUuid": "keep"})
        self.assertNotIn("oauthAccount", json.loads(result))

    def test_invalid_account_edits_leave_original_intact(self):
        path = self.home / ".claude.json"
        for raw, key in [
            ('{"oauthAccount":1,"oauthAccount":2}', "oauthAccount"),
            ('{"other":true}', "other"),
            ("{}", "accountUuid"),
            ("[]", "accountUuid"),
            ('{"accountUuid":NaN}', "accountUuid"),
        ]:
            self.write(path, raw)
            with self.assertRaises(ValueError):
                scopes.edit_account(path, [key], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(path.read_bytes(), raw.encode())

    def test_account_change_while_writing_aborts_and_cleans_temp(self):
        path = self.write(self.home / ".claude.json", '{"accountUuid":1}')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        with patch.object(os, "fsync", side_effect=lambda fd: self.write(path, '{"new":1}')):
            with self.assertRaises(ValueError):
                scopes.edit_account(path, ["accountUuid"], digest)
        self.assertEqual(path.read_bytes(), b'{"new":1}')
        self.assertEqual(list(self.home.iterdir()), [path])

    def test_corrupted_staged_data_cannot_replace_config(self):
        path = self.write(self.home / ".claude.json", '{"accountUuid":1,"setting":true}')
        raw = path.read_bytes()

        def damage(fd):
            os.ftruncate(fd, 0)

        with patch.object(os, "fsync", side_effect=damage):
            with self.assertRaises(ValueError):
                scopes.edit_account(path, ["accountUuid"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(list(self.home.iterdir()), [path])

    def test_post_replace_verification_catches_later_change_without_content(self):
        path = self.write(self.home / ".claude.json", '{"accountUuid":1}')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        replace = os.replace

        def change_after_replace(src, dst):
            replace(src, dst)
            self.write(dst, '{"other":"sensitive"}')

        with patch.object(os, "replace", side_effect=change_after_replace):
            with self.assertRaises(ValueError) as caught:
                scopes.edit_account(path, ["accountUuid"], digest)
        self.assertNotIn("sensitive", str(caught.exception))

    def test_browser_uses_exact_origins_and_read_only_cookie_counts(self):
        chrome = self.home / "Library/Application Support/Google/Chrome"
        profile = chrome / "Profile 2"
        path = profile / "Network/Cookies"
        path.parent.mkdir(parents=True)
        db = sqlite3.connect(path)
        try:
            db.execute("CREATE TABLE cookies(host_key TEXT, value TEXT)")
            for host in [
                ".claude.ai",
                "x.claude.ai",
                "claude.ai.invalid",
                "fakeclaude.ai",
                ".withpersona.com",
            ]:
                db.execute("INSERT INTO cookies VALUES(?, ?)", (host, "sensitive"))
            db.commit()
        finally:
            db.close()
        self.write(profile / "IndexedDB/https_claude.ai_0.indexeddb.leveldb/LOG")
        self.write(profile / "IndexedDB/https_fakeclaude.ai_0.indexeddb.leveldb/LOG")
        self.write(chrome / "Default/Preferences", "sensitive")
        self.write(chrome / "System Profile/Preferences")
        before = {p: p.read_bytes() for p in chrome.rglob("*") if p.is_file()}
        result = "\n".join(scopes.browser(self.ctx))
        self.assertIn("Default", result)
        self.assertIn("Profile 2", result)
        self.assertIn("Cookie 2", result)
        self.assertIn("IndexedDB 1", result)
        self.assertNotIn("sensitive", result)
        self.assertNotIn("System Profile", result)
        self.assertEqual(before, {p: p.read_bytes() for p in chrome.rglob("*") if p.is_file()})

    def test_browser_skips_locked_or_unstable_databases_and_profile_links(self):
        self.ctx.system = "Windows"
        chrome = self.ctx.localappdata / "Google/Chrome/User Data"
        self.write(chrome / "Default/Cookies")
        self.write(chrome / "Default/Cookies-wal")
        self.link(chrome / "Profile 1", self.home)
        with patch.object(sqlite3, "connect", side_effect=AssertionError("unsafe SQL open")):
            result = " ".join(scopes.browser(self.ctx))
        self.assertIn("未核查", result)
        self.assertIn("Profile 1", result)

    def test_shared_links_and_hooks_without_documentation_or_secrets(self):
        asset = self.write(self.ctx.config / "skills/demo/SKILL.md")
        self.link(self.home / ".agents/skills/demo", asset.parent)
        self.write(self.home / ".codex/hooks.json", json.dumps({"command": f"{asset} sensitive"}))
        self.write(self.home / ".codex/skills/demo/SKILL.md", str(asset))
        self.write(self.home / ".codex/config.toml", "# " + str(asset))
        warnings = "\n".join(scopes.shared_consumers(self.ctx))
        self.assertIn(".agents", warnings)
        self.assertIn("hooks.json", warnings)
        self.assertNotIn("sensitive", warnings)
        self.assertNotIn("config.toml", warnings)
        self.assertNotIn("SKILL.md", warnings)


if __name__ == "__main__":
    unittest.main()
