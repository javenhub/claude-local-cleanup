"""Synthetic backup and restore fixtures. Never use the real Claude profile."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
from unittest.mock import patch

import vault


class VaultTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.home = self.base / "测试 home"
        self.root = self.home / ".claude"
        self.root.mkdir(parents=True)
        self.settings = self.root / "settings.json"
        self.settings.write_bytes(b"private-sentinel")
        self.config = self.home / ".claude.json"
        self.config.write_bytes(b"original")
        self.out = self.base / "backups" / "first"
        env = patch.dict(
            os.environ,
            {
                "CLAUDE_CONFIG_DIR": "",
                "APPDATA": str(self.home / "AppData/Roaming"),
                "LOCALAPPDATA": str(self.home / "AppData/Local"),
            },
        )
        env.start()
        self.addCleanup(env.stop)

    def link(self, path, target, directory=False):
        try:
            path.symlink_to(target, target_is_directory=directory)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows symlink privilege unavailable")
            raise

    def test_fingerprint_covers_tree_names_bytes_empty_dirs_and_permissions(self):
        before = vault.fingerprint(self.root)
        self.assertEqual((before["size"], before["files"]), (16, 1))
        self.assertGreaterEqual(before["disk"], 0)
        copied = self.base / "renamed"
        shutil.copytree(self.root, copied)
        os.utime(copied / "settings.json", (1000, 1000))
        self.assertEqual(before["sha256"], vault.fingerprint(copied)["sha256"])
        self.settings.rename(self.root / "other")
        self.assertNotEqual(before["sha256"], vault.fingerprint(self.root)["sha256"])
        (self.root / "other").rename(self.settings)
        (self.root / "empty").mkdir()
        self.assertNotEqual(before["sha256"], vault.fingerprint(self.root)["sha256"])
        (self.root / "empty").rmdir()
        self.settings.write_bytes(b"PRIVATE-SENTINEL")
        self.assertNotEqual(before["sha256"], vault.fingerprint(self.root)["sha256"])
        if os.name != "nt":
            changed = vault.fingerprint(self.root)
            self.settings.chmod(0o711)
            self.assertNotEqual(changed["sha256"], vault.fingerprint(self.root)["sha256"])

    def test_links_are_preserved_without_reading_link_targets(self):
        link = self.root / "shared"
        self.link(link, self.config)
        sha = vault.fingerprint(self.root)["sha256"]
        self.config.unlink()
        self.assertEqual(sha, vault.fingerprint(self.root)["sha256"])
        vault.create(self.home, [self.root], self.out)
        shutil.rmtree(self.root)
        vault.restore(self.home, self.out, [], True)
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), str(self.config))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires FIFO support")
    def test_special_files_rejected_before_writing(self):
        os.mkfifo(self.root / "fifo")
        with self.assertRaises(ValueError):
            vault.create(self.home, [self.root], self.out)
        self.assertFalse(self.out.exists())

    @unittest.skipIf(os.name == "nt", "POSIX umask")
    def test_private_cli_umask_preserves_link_permissions(self):
        link = self.root / "external"
        old = os.umask(0o022)
        try:
            self.link(link, "../unavailable")
            original = link.lstat().st_mode
            os.umask(0o077)
            vault.create(self.home, [self.root], self.out)
            shutil.rmtree(self.root)
            vault.restore(self.home, self.out, [], True)
            self.assertEqual(link.lstat().st_mode, original)
        finally:
            os.umask(old)

    def test_space_check_creates_nothing(self):
        with self.assertRaises(ValueError):
            vault.preflight(self.out, 2**80)
        self.assertFalse(self.out.parent.exists())

    def test_full_backup_private_metadata_and_selective_restore(self):
        meta = vault.create(self.home, [self.root, self.config], self.out)
        self.assertEqual(meta["files_verified"], 2)
        self.assertEqual(meta["size"], 24)
        self.assertNotIn("private-sentinel", (self.out / "vault.json").read_text())
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((self.out / "vault.json").stat().st_mode), 0o600)
        shutil.rmtree(self.root)
        self.config.unlink()
        preview = vault.restore(self.home, self.out, [2])
        self.assertTrue(preview["dry_run"])
        self.assertFalse(self.config.exists())
        self.assertEqual(preview["entries"][0]["destination"], str(self.config))
        result = vault.restore(self.home, self.out, [2], True)
        self.assertEqual(result["restored"], [str(self.config)])
        self.assertEqual(self.config.read_bytes(), b"original")
        self.assertFalse(self.root.exists())
        self.assertEqual(vault.verify(self.home, self.out)["files_verified"], 2)

    def test_conflicts_rejected_before_any_write_and_can_export(self):
        vault.create(self.home, [self.root, self.config], self.out)
        self.config.write_bytes(b"new")
        shutil.rmtree(self.root)
        self.assertTrue(vault.restore(self.home, self.out, [])["entries"][1]["conflict"])
        with self.assertRaises(ValueError):
            vault.restore(self.home, self.out, [], True)
        self.assertFalse(self.root.exists())
        export = self.base / "recover"
        vault.restore(self.home, self.out, [2], True, export=export)
        self.assertEqual(self.config.read_bytes(), b"new")
        self.assertEqual((export / ".claude.json").read_bytes(), b"original")
        with self.assertRaises(ValueError):
            vault.restore(self.home, self.out, [1], True, export=export)

    def test_changed_payload_refuses_restore_and_lists_invalid_batch(self):
        info = vault.create(self.home, [self.config], self.out)
        self.config.unlink()
        self.assertEqual(len(vault.batches(self.home, self.out.parent)), 1)
        (self.out / info["entries"][0]["relative_path"]).write_bytes(b"altered!")
        with self.assertRaises(ValueError):
            vault.restore(self.home, self.out, [], True)
        self.assertFalse(self.config.exists())
        self.assertFalse(vault.batches(self.home, self.out.parent)[0]["valid"])

    def test_register_quarantine_preserves_original_move(self):
        moved = self.out / "quarantine" / "0001-.claude.json"
        moved.parent.mkdir(parents=True)
        self.out.chmod(0o700)
        self.config.rename(moved)
        inode = moved.lstat().st_ino
        vault.register(self.home, [(self.config, moved)], self.out)
        self.assertEqual(vault.verify(self.home, self.out)["strategy"], "quarantine")
        vault.restore(self.home, self.out, [1], True)
        self.assertEqual(self.config.read_bytes(), b"original")
        self.assertEqual(moved.lstat().st_ino, inode)

    def test_tampered_origin_and_source_refused(self):
        vault.create(self.home, [self.config], self.out)
        self.config.unlink()
        manifest = self.out / "vault.json"
        original = json.loads(manifest.read_text())
        for key, bad in [
            ("path", str(self.home / ".ssh/authorized_keys")),
            ("path", str(self.root / "../.zshrc")),
            ("relative_path", "../.claude.json"),
            ("relative_path", str(self.settings)),
        ]:
            data = json.loads(json.dumps(original))
            data["entries"][0][key] = bad
            data.pop("manifest_sha256")
            raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")
            data["manifest_sha256"] = hashlib.sha256(raw).hexdigest()
            manifest.write_text(json.dumps(data))
            with self.subTest(key=key, value=bad), self.assertRaises(ValueError):
                vault.restore(self.home, self.out, [1], True)
        self.assertFalse(self.config.exists())
        self.assertFalse((self.home / ".ssh").exists())

    def test_invalid_indices_and_overlap_rejected(self):
        for source in (
            [self.home],
            [self.base],
            [self.home / ".ssh"],
            [self.root, self.settings],
            [self.config, self.config],
        ):
            with self.assertRaises(ValueError):
                vault.create(self.home, source, self.out)
        with self.assertRaises(ValueError):
            vault.create(self.home, [self.root], self.root / "output")
        vault.create(self.home, [self.config], self.out)
        self.config.unlink()
        for indices in ([0], [-1], [1, 1], [2], [True]):
            with self.assertRaises(ValueError):
                vault.restore(self.home, self.out, indices, True)
        self.assertFalse(self.config.exists())

    def test_linked_source_storage_and_restore_parents_rejected(self):
        source = self.root / "history.jsonl"
        source.write_bytes(b"example")
        info = vault.create(self.home, [source], self.out)
        other = self.base / "other"
        self.root.rename(other)
        (other / source.name).unlink()
        self.link(self.root, other, True)
        with self.assertRaises(ValueError):
            vault.restore(self.home, self.out, [1], True)
        self.assertFalse((other / source.name).exists())
        self.root.unlink()
        data = (self.out / info["entries"][0]["relative_path"]).parent
        data.rename(self.base / "payload")
        self.link(data, self.base / "payload", True)
        with self.assertRaises(ValueError):
            vault.verify(self.home, self.out)

    def test_valid_but_redirected_manifest_target_is_rejected(self):
        vault.create(self.home, [self.config], self.out)
        manifest = self.out / "vault.json"
        changed = json.loads(manifest.read_text())
        target = self.home / ".claude.json.backup"
        changed["entries"][0]["path"] = str(target)
        manifest.write_text(json.dumps(changed))
        with self.assertRaises(ValueError):
            vault.restore(self.home, self.out, [1], True)
        self.assertFalse(target.exists())

    def test_symlinked_config_rejected_but_executable_link_restored(self):
        shutil.rmtree(self.root)
        self.link(self.root, self.base, True)
        with self.assertRaises(ValueError):
            vault.create(self.home, [self.root], self.out)
        exe = self.home / ".local/bin" / ("claude.exe" if os.name == "nt" else "claude")
        exe.parent.mkdir(parents=True)
        self.link(exe, "uninstalled-claude")
        vault.create(self.home, [exe], self.out)
        exe.unlink()
        vault.restore(self.home, self.out, [], True)
        self.assertTrue(exe.is_symlink())
        self.assertEqual(os.readlink(exe), "uninstalled-claude")

    def test_external_link_in_quarantine_does_not_become_config(self):
        moved = self.out / "quarantine" / "0000-.claude"
        moved.parent.mkdir(parents=True)
        self.link(moved, self.base, True)
        with self.assertRaises(ValueError):
            vault.register(self.home, [(self.root, moved)], self.out)

    def test_late_destination_creation_is_never_overwritten(self):
        vault.create(self.home, [self.config], self.out)
        self.config.unlink()
        publish = vault._publish

        def concurrent_create(staged, target):
            target.write_bytes(b"concurrent")
            publish(staged, target)

        with patch.object(vault, "_publish", side_effect=concurrent_create):
            with self.assertRaises(OSError):
                vault.restore(self.home, self.out, [], True)
        self.assertEqual(self.config.read_bytes(), b"concurrent")
        self.assertEqual(list(self.home.glob(".restore-*")), [])

    def test_source_changed_after_copy_never_commits_manifest(self):
        copy_stat = shutil.copystat

        def changed(source, target, **kwargs):
            copy_stat(source, target, **kwargs)
            source.write_bytes(b"modified")

        with patch.object(shutil, "copystat", side_effect=changed):
            with self.assertRaises(ValueError):
                vault.create(self.home, [self.config], self.out)
        self.assertFalse((self.out / "vault.json").exists())
        self.assertEqual(self.config.read_bytes(), b"modified")

    def test_partial_restore_identifies_previously_published_entries(self):
        vault.create(self.home, [self.root, self.config], self.out)
        shutil.rmtree(self.root)
        self.config.unlink()
        publish = vault._publish

        def interrupt(staged, target):
            if target == self.config:
                raise OSError("fixture interruption")
            publish(staged, target)

        with patch.object(vault, "_publish", side_effect=interrupt):
            with self.assertRaisesRegex(ValueError, "fixture interruption") as exc:
                vault.restore(self.home, self.out, [], True)
        self.assertIn(str(self.root), str(exc.exception))
        self.assertTrue(self.settings.exists())
        self.assertFalse(self.config.exists())
        vault.restore(self.home, self.out, [2], True)
        self.assertTrue(self.config.exists())

    def test_extension_version_prefix_and_desktop_state(self):
        base = self.home / ".vscode/extensions"
        invalid = base / "anthropic.claude-code-unrelated"
        invalid.mkdir(parents=True)
        with self.assertRaises(ValueError):
            vault.create(self.home, [invalid], self.out)
        extension = base / "anthropic.claude-code-1.2.3"
        extension.mkdir()
        desktop = "AppData/Roaming" if os.name == "nt" else "Library/Application Support"
        state = self.home / desktop / "Claude/window-state.json"
        state.parent.mkdir(parents=True)
        state.write_bytes(b"{}")
        vault.create(self.home, [extension, state], self.out)
        state.unlink()
        extension.rmdir()
        vault.restore(self.home, self.out, [], True)
        self.assertTrue(extension.exists())
        self.assertEqual(state.read_bytes(), b"{}")

    def test_custom_config_requires_current_explicit_scope(self):
        custom = self.home / ".claude-work"
        custom.mkdir()
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(custom)}):
            vault.create(self.home, [custom], self.out)
        custom.rmdir()
        with self.assertRaises(ValueError):
            vault.restore(self.home, self.out, [], True)
        self.assertFalse(custom.exists())


if __name__ == "__main__":
    unittest.main()
