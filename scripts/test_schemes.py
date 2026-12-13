"""Isolated home fixtures for intent selection. No real client, credentials or keychain used."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import claude_cleanup as core
import guidance
import panel
import report
import sources
import test_report
import vault

MAIN = "Library/Application Support/Claude/"
THIRD = "Library/Application Support/Claude-3p/"
ANT = ".config/anthropic/"


class Schemes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / "user"
        self.home.mkdir()
        self.backup = self.base / "backups"
        self.backup.mkdir()
        self.ctx = core.Context(self.home, "Darwin", {})
        self.session = panel.Session(self.ctx, self.base / "batches")
        guard = patch.object(core, "ensure_runtime_idle")
        guard.start()
        self.addCleanup(guard.stop)

    def put(self, name, data="test"):
        p = self.home / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data, encoding="utf-8")
        return p

    def setup_profile(self, name="default"):
        config = self.put(ANT + "configs/" + name + ".json", '{"name":"ACCOUNT_VALUE"}')
        credential = self.put(ANT + "credentials/" + name + ".json", '{"token":"SECRET_VALUE"}')
        return config, credential

    def request(self, preset, keys=None, strategy="full"):
        page = self.session.page()
        ids = []
        for g in page["presets"]:
            if (g["key"] in keys if keys is not None else preset in g["defaults"]):
                ids.extend(g["ids"])
        folder = None
        if strategy == "full":
            with patch.object(panel, "pick_directory", return_value=self.backup):
                folder = self.session.choose()["folder"]
        return dict(audit_id=page["audit_id"], folder=folder, strategy=strategy, ids=ids, preset=preset)

    def execute(self, ready, **extra):
        return self.session.execute(dict(ticket=ready["ticket"], apps_stopped=True, **extra))

    def test_daily_only_logs_and_caches(self):
        logs = [self.put(path) for path in (
            "Library/Logs/Claude-3p/log", THIRD+"Crashpad/settings.dat", THIRD+"sentry/event",
            THIRD+"logs/example", ".claude/debug/log", THIRD+"Code Cache/document")]
        files = [self.put(path) for path in (
            THIRD+"scratch-workspaces/run/a", THIRD+"Cookies", MAIN+"Cookies",
            ".claude/history.jsonl", THIRD+"buddy-tokens.json")]
        acc = self.put(THIRD+"config.json", '{"lastKnownAccountUuid":"SECRET_VALUE"}')
        self.session.refresh()
        ready = self.session.prepare(self.request("daily", strategy="lean"))
        self.assertFalse(ready["confirmations"])
        result = self.execute(ready)["result"]
        self.assertEqual(result["status"], "complete")
        self.assertTrue(all(p.exists() for p in files))
        self.assertFalse(any(p.exists() for p in logs))
        self.assertIn("SECRET_VALUE", acc.read_text())
        self.assertEqual(self.request("daily", strategy="lean")["ids"], [])

    def test_account_changes_only_approved_fields_and_preserves_shared_credentials(self):
        cfg = self.put(".claude.json", '{"oauthAccount":"SECRET_VALUE","cachedDynamicConfigs":1,"projects":{},"mcpServers":{"x":1}}')
        cred = self.put(".claude/.credentials.json",'{"claudeAiOauth":{"accessToken":"SECRET_VALUE"},"mcpOAuth":{"demo":1}}')
        third = self.put(THIRD+"config.json", '{"lastKnownAccountUuid":"SECRET_VALUE","nested":{"lastKnownAccountUuid":1}}')
        journal = self.put(THIRD+"config.json.journal",'{"accountUuid":"SECRET_VALUE","keep":true}')
        desk = self.put(MAIN+"config.json", '{"accountUuid":"SECRET_VALUE","keep":2}')
        keep = [self.put(THIRD+n) for n in ("Cookies","IndexedDB/store","buddy-tokens.json","claude_desktop_config.json")]
        keep += [self.put(".claude/history.jsonl"), *self.setup_profile()]
        self.session.refresh()
        ready = self.session.prepare(self.request("account"))
        self.assertEqual(ready["confirmations"], ["confirm_account"])
        with self.assertRaises(ValueError):
            self.execute(ready)
        self.assertIn("SECRET_VALUE", cfg.read_text())
        res = self.execute(ready, confirm_account=True)
        self.assertEqual(res["result"]["errors"], [])
        self.assertEqual(res["result"]["postflight"]["pending_auth"], 1)
        self.assertTrue(res["result"]["asset_check"]["verified"])
        self.assertNotIn("SECRET_VALUE", json.dumps(res))
        self.assertTrue(all(p.exists() for p in keep))
        self.assertEqual(json.loads(cfg.read_text()), dict(cachedDynamicConfigs=1, projects={}, mcpServers={"x":1}))
        self.assertEqual(json.loads(cred.read_text()), {"mcpOAuth":{"demo":1}})
        self.assertEqual(json.loads(third.read_text()), {"nested":{"lastKnownAccountUuid":1}})
        self.assertEqual(json.loads(journal.read_text()), {"keep":True})
        self.assertEqual(json.loads(desk.read_text()), {"keep":2})

    def test_deep_merge_one_snapshot_and_rollback(self):
        original = '{"oauthAccount":"SECRET_VALUE","cachedDynamicConfigs":3,"machineID":"KEEP"}'
        cfg = self.put(".claude.json", original)
        history = self.put(".claude/history.jsonl")
        feature = self.put(".claude/backups/.claude.json.backup.1234567890", '{"cachedDynamicConfigs":1,"keep":true}')
        project = self.put(MAIN+"scratch-workspaces/example/file")
        kept = [project,self.put(".claude/skills/demo/SKILL.md"),self.put(".claude/projects/id/memory/memo"),self.put(MAIN+"Cookies")]
        self.session.refresh()
        ready = self.session.prepare(self.request("deep"))
        self.assertEqual(ready["count"], 3)
        self.assertEqual(set(ready["confirmations"]), {"confirm_history","confirm_account"})
        with self.assertRaises(ValueError):
            self.execute(ready, confirm_account=True)
        res = self.execute(ready, confirm_account=True, confirm_history=True)
        self.assertEqual(res["result"]["errors"], [])
        self.assertEqual(json.loads(cfg.read_text()), {"machineID":"KEEP"})
        self.assertEqual(json.loads(feature.read_text()), {"keep":True})
        self.assertFalse(history.exists())
        self.assertTrue(all(p.exists() for p in kept))
        batch = Path(res["folder"])/"full-backup"
        self.assertEqual(vault.verify(self.home,batch)["files_verified"], 3)
        export = self.base / "export"
        vault.restore(self.home,batch,[],True,export)
        self.assertEqual((export/".claude.json").read_text(),original)

    def test_changed_login_scope_invalidates_mixed_ticket(self):
        cfg=self.put(".claude.json",'{"oauthAccount":"x","cachedDynamicConfigs":1}')
        log=self.put(".claude/debug/log")
        self.session.refresh()
        ready=self.session.prepare(self.request("deep"))
        self.put(".claude.json.backup",'{"accountUuid":"new"}')
        with self.assertRaises(ValueError):
            self.execute(ready, confirm_account=True)
        self.assertIn("oauthAccount",cfg.read_text())
        self.assertTrue(log.exists())

    def test_third_login_new_journal_or_unknown_format_stops_edits(self):
        primary=self.put(THIRD+"config.json",'{"lastKnownAccountUuid":"x"}')
        self.session.refresh()
        ready=self.session.prepare(self.request("account"))
        journal=self.put(THIRD+"config.json.journal",'{"accountUuid":"changed"}')
        with self.assertRaises(ValueError):
            self.execute(ready,confirm_account=True)
        self.assertIn("lastKnownAccountUuid",primary.read_text())
        journal.write_text("{broken")
        self.session.refresh()
        self.assertFalse(self.request("account")["ids"])
        self.assertTrue(self.session.audit["warnings"])

    def test_custom_root_and_windows_profile_inventory(self):
        self.setup_profile()
        self.ctx.env["ANTHROPIC_CONFIG_DIR"]=str(self.home/"user-defined")
        self.session.refresh()
        self.assertFalse(self.request("account")["ids"])
        windows=core.Context(self.home,"Windows",{})
        self.put("AppData/Roaming/Anthropic/configs/default.json","{}")
        self.put("AppData/Roaming/Anthropic/credentials/default.json","{}")
        self.assertEqual(len(windows.candidates("profile","code")[0]),1)
        self.assertFalse(sources.keychain(windows))
        self.assertFalse(windows.candidates("third-site","desktop")[0])

    def test_profile_requires_explicit_choice_and_rechecks_paired_config(self):
        cfg,file=self.setup_profile()
        self.session.refresh()
        self.assertFalse(self.request("account")["ids"])
        with self.assertRaises(ValueError):
            self.session.prepare(self.request("daily", ["profile-0"]))
        ready=self.session.prepare(self.request("account", ["profile-0"]))
        self.assertEqual(ready["confirmations"],["confirm_account"])
        cfg.write_text('{"new":true}')
        with self.assertRaises(ValueError):
            self.execute(ready,confirm_account=True)
        self.assertTrue(file.exists())
        self.session.refresh()
        ready=self.session.prepare(self.request("account",["profile-0"]))
        res=self.execute(ready,confirm_account=True)
        self.assertFalse(file.exists())
        self.assertTrue(cfg.exists())
        self.assertNotIn("SECRET_VALUE",json.dumps(res))
        vault.restore(self.home,Path(res["folder"])/"full-backup",[],True)
        self.assertIn("SECRET_VALUE",file.read_text())

    def test_profile_metadata_only_inventory_and_no_secret_contents(self):
        cfg,cred=self.setup_profile("private-id")
        self.ctx.env["ANTHROPIC_API_KEY"]="SECRET_VALUE"
        finger=vault.fingerprint
        def forbid(p):
            self.assertNotIn(p,[cfg,cred])
            return finger(p)
        with patch.object(vault,"fingerprint",side_effect=forbid):
            self.session.refresh()
        page=self.session.page()
        self.assertNotIn("SECRET_VALUE",str(page))
        self.assertNotIn("ACCOUNT_VALUE",str(page))
        self.assertNotIn("private-id",str(guidance.brief(self.session.audit)))
        self.assertTrue(any("进程环境" in s for s in page["authentication"]))

    def test_unpaired_link_and_project_never_become_profile_targets(self):
        self.put(ANT+"credentials/lone.json")
        self.put(ANT+"configs/fake.json")
        (self.home/ANT/"credentials/fake.json").symlink_to(self.put("outside"))
        self.setup_profile()
        self.put(ANT+"credentials/.git/HEAD")
        self.session.refresh()
        self.assertFalse(any(g["key"].startswith("profile") for g in self.session.page()["presets"]))
        self.assertTrue(self.session.audit["warnings"])

    def test_third_site_sidecar_drift_and_project_protection(self):
        p=self.put(THIRD+"Cookies")
        self.put(THIRD+"Cookies-wal")
        self.put(THIRD+"Network/Cookies")
        self.put(THIRD+"IndexedDB/a")
        self.session.refresh()
        self.assertFalse(self.request("account")["ids"])
        ready=self.session.prepare(self.request("account",["third-site"]))
        self.assertEqual(ready["count"],4)
        with self.assertRaises(ValueError):
            self.execute(ready)
        self.put(THIRD+"Cookies-shm")
        with self.assertRaises(ValueError):
            self.execute(ready,confirm_sync=True)
        self.assertTrue(p.exists())
        self.put(THIRD+"IndexedDB/.git/HEAD")
        self.session.refresh()
        self.assertFalse(self.request("account",["third-site"])["ids"])

    def test_site_bundle_keeps_second_client_and_workspaces(self):
        p=self.put(THIRD+"Cookies")
        data=self.put(THIRD+"Local Storage/kv")
        project=self.put(THIRD+"scratch-workspaces/id/keep")
        other=self.put(MAIN+"Cookies")
        self.session.refresh()
        ready=self.session.prepare(self.request("account",["third-site"]))
        result=self.execute(ready,confirm_sync=True)["result"]
        self.assertEqual(result["errors"],[])
        self.assertFalse(p.exists() or data.exists())
        self.assertTrue(project.exists() and other.exists())

    def test_keychain_no_data_request_or_user_supplied_arguments(self):
        with patch.object(sources.sys,"platform","darwin"),patch.object(Path,"home",return_value=self.home), \
             patch.object(sources.subprocess,"run") as run:
            run.side_effect=[subprocess.CompletedProcess([],0),subprocess.CompletedProcess([],44)]
            values=sources.keychain(self.ctx)
            self.assertEqual(list(values.values()),["发现条目","未发现同名条目"])
            for call in run.call_args_list:
                self.assertEqual(call.args[0][:3],["/usr/bin/security","find-generic-password","-s"])
                self.assertIn(call.args[0][3], sources.SERVICES)
                self.assertEqual(len(call.args[0]),4)
                self.assertEqual(call.kwargs["stdout"],subprocess.DEVNULL)
                self.assertEqual(call.kwargs["stderr"],subprocess.DEVNULL)
            with self.assertRaises(ValueError):
                self.session.post("keychain",{"path":"bad"})
            run.side_effect=None
            self.session.post("keychain",{})
            self.assertEqual(run.call_args.args[0],["/usr/bin/open","-b","com.apple.keychainaccess"])

    def test_agent_cannot_choose_system_items_or_force_opt_in(self):
        self.put(THIRD+"Cookies")
        self.put(".claude/debug/log")
        self.setup_profile()
        self.session.refresh()
        brief=guidance.brief(self.session.audit)
        self.session.advice=dict(basis=brief["basis"],overview="保留日志",priorities=[],preset="account",keep_logs=True)
        self.assertEqual(self.session.page()["guide"]["preset"],"account")
        self.assertFalse(self.request("account")["ids"])
        for extra in (dict(preset="uninstall"),dict(keep_logs=1),dict(confirm_account=True)):
            old=self.session.advice
            self.session.advice=dict(old,**extra)
            self.assertTrue(self.session.page()["guide"]["stale"])
            self.session.advice=old

    def test_mobile_and_desktop_presets(self):
        self.put("Library/Logs/Claude-3p/log")
        self.put(THIRD+"Cookies")
        self.put(THIRD+"config.json",'{"lastKnownAccountUuid":"SECRET_VALUE"}')
        self.put(".claude/history.jsonl")
        self.setup_profile()
        self.session.refresh()
        for width in [390,1366]:
            test_report.ReportTests.check_page(self,report.render(self.session.page()),"""
              const tab=n=>find('[data-preset="'+n+'"]');
              const group=n=>find('[data-scope="'+n+'"]');
              check(group('logs').checked&&!group('third-login')&&!group('history'));
              check(get('selectionTitle').textContent==='日常清理' && get('count').textContent.includes('1 组'));
              tab('deep').click();
              check(get('selectionTitle').textContent==='深度清理');
              check(group('history').checked&&!group('profile-0').checked&&!group('third-site').checked);
              tab('account').click();
              check(!group('history').checked&&group('third-login').checked);
              group('third-site').click();
              group('profile-0').click();
              const handler=window.fetch;
              window.fetch=async (url,opts)=>{
                const response=await handler(url,opts);
                if(url!=='prepare')return response;
                const plan=await response.json();
                plan.confirmations=['confirm_account','confirm_sync'];
                return {ok:true,json:async()=>plan};
              };
              get('useGuide').click(); await tick();
              check(calls[1].url==='prepare' && calls[1].body.preset==='account' && calls[1].body.strategy==='full');
              get('stopped').click();check(get('confirm').disabled);
              find('[data-ack=confirm_account]').click();check(get('confirm').disabled);
              find('[data-ack=confirm_sync]').click();check(!get('confirm').disabled);
              get('confirm').click();await tick();
              check(calls[2].body.confirm_account && calls[2].body.confirm_sync);
            """,width=width)


if __name__=="__main__":
    unittest.main()
