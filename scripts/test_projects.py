"""Project safety checks against isolated macOS and Windows layouts."""

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import projects


class ProjectTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / "测试 home"
        self.home.mkdir()
        self.ctx = SimpleNamespace(
            home=self.home,
            config=self.home / ".claude",
            appdata=self.home / "Roaming",
            system="Darwin",
        )
        self.desktop = self.home / "Library/Application Support/Claude"

    def write(self, path, text="private"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def record(self, *paths):
        base = self.home if self.ctx.config == self.home / ".claude" else self.ctx.config
        data = {"projects": {str(path): {} for path in paths}}
        self.write(base / ".claude.json", json.dumps(data))

    def check(self, path, kind="code-data", **extra):
        return projects.inspect(self.ctx, [dict(path=str(path), kind=kind, **extra)])

    def test_recorded_root_or_ancestor_is_blocked_but_not_siblings_or_children(self):
        cache = self.ctx.config / "cache"
        project = self.write(cache / "private-project/src/file").parents[1]
        other = self.write(self.home / "src/private-project/file").parent
        self.record(self.home, project, other, cache / "missing")
        for target in (project, cache, self.ctx.config):
            warning = " ".join(self.check(target))
            self.assertIn("1", warning)
            self.assertNotIn("private", warning)
            self.assertNotIn(str(self.home), warning)
        self.assertEqual(self.check(project / "src"), [])
        self.assertEqual(self.check(self.write(self.ctx.config / "cache2/item").parent), [])

    def test_custom_config_uses_its_own_project_registry(self):
        self.ctx.config = self.home / ".claude-work"
        project = self.write(self.ctx.config / "debug/private/item").parent
        self.record(project)
        self.assertTrue(self.check(self.ctx.config / "debug", "code-logs"))

    def test_hidden_desktop_workspaces_without_registration_on_both_platforms(self):
        for system, root in (("Darwin", self.desktop), ("Windows", self.ctx.appdata / "Claude")):
            with self.subTest(system=system):
                self.ctx.system = system
                base = root / "scratch-workspaces/private-id/another-id"
                (base / "scratch-empty").mkdir(parents=True)
                self.write(root / "claude-code-sessions/id/metadata.json")
                self.assertEqual(self.check(root, "desktop-data"), [])
                self.write(base / "scratch-private/.hidden")
                self.write(base / "scratch-private/src/code.py")
                self.write(base / "scratch-other/notes.md")
                warning = " ".join(self.check(root, "desktop-data"))
                self.assertIn("2", warning)
                self.assertNotIn("private", warning)
                self.assertEqual(self.check(self.write(root / "Cache/item").parent, "desktop-cache"), [])

    def test_session_outputs_are_protected_even_without_git(self):
        self.write(self.desktop / "local-agent-mode-sessions/id/outputs/report.pdf")
        self.assertTrue(self.check(self.desktop, "desktop-data"))

    def test_git_dirs_and_worktree_files_but_not_automatic_marketplace_clones(self):
        marketplace = self.ctx.config / "plugins/marketplaces/automatic"
        (marketplace / ".git").mkdir(parents=True)
        self.assertEqual(self.check(self.ctx.config), [])
        self.record(marketplace)
        self.assertTrue(self.check(self.ctx.config))
        self.record()
        (self.ctx.config / "other/repo/.git").mkdir(parents=True)
        self.write(self.ctx.config / "cache/worktree/.git")
        self.assertIn("2", " ".join(self.check(self.ctx.config)))

    def test_links_do_not_expose_external_projects_or_count_them(self):
        external = self.write(self.home.parent / "outside/.git/config").parents[1]
        link = self.ctx.config / "cache/link"
        link.parent.mkdir(parents=True)
        try:
            link.symlink_to(external, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows symlink privilege unavailable")
            raise
        self.record(link / ".git", external)
        self.assertEqual(self.check(self.ctx.config), [])
        self.assertIn("已核实 0", projects.summary(self.ctx))
        self.assertTrue(self.check(link / ".git"))

    def test_cross_device_directory_is_blocked_before_descent(self):
        mount = self.write(self.ctx.config / "cache/mounted/private/.git").parents[1]
        original = os.scandir
        lstat = Path.lstat

        def guarded_scan(path):
            self.assertNotEqual(Path(path), mount)
            return original(path)

        def device_stat(path):
            info = lstat(path)
            if path == mount:
                return SimpleNamespace(st_mode=info.st_mode, st_dev=info.st_dev + 1)
            return info

        with patch.object(os, "scandir", guarded_scan), patch.object(Path, "lstat", device_stat):
            self.assertTrue(self.check(self.ctx.config))
            self.assertTrue(self.check(mount))

    def test_directory_at_executable_path_is_checked_for_projects(self):
        exe = self.home / ".local/bin/claude"
        self.write(exe / "repository/.git")
        self.assertTrue(self.check(exe, "native-executable"))

    def test_individually_selected_desktop_work_file_is_also_protected(self):
        file = self.write(self.desktop / "scratch-workspaces/a/b/scratch-user/project.txt")
        self.assertTrue(self.check(file, "desktop-data"))
        self.assertEqual(self.check(file, "account-json", keys=["oauthAccount"]), [])

    def test_invalid_registry_blocks_directory_scan_but_not_edits_or_transcripts(self):
        registry = self.write(self.home / ".claude.json", '{"private":')
        transcript = self.write(self.ctx.config / "projects/id/session.jsonl")
        self.assertEqual(self.check(registry, "account-json", keys=["oauthAccount"]), [])
        self.assertEqual(self.check(transcript, "transcript"), [])
        warning = " ".join(self.check(self.ctx.config))
        self.assertTrue(warning)
        self.assertNotIn("private", warning)

    def test_summary_counts_only_existing_local_roots_and_reports_overlap_privately(self):
        project = self.write(self.ctx.config / "cache/private-project/item").parent
        external = self.write(self.home / "src/private-project/item").parent
        scratch = self.write(self.desktop / "scratch-workspaces/a/b/scratch-private/file").parent
        self.record(project, external, scratch, self.ctx.config / "missing")
        note = projects.summary(self.ctx)
        self.assertIn("已核实 3", note)
        self.assertIn("重叠 2", note)
        self.assertIn("工作区 1", note)
        self.assertNotIn("private", note)
        self.assertNotIn(str(self.home), note)


if __name__ == "__main__":
    unittest.main()
