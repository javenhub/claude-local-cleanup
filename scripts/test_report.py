"""Static previews and live cleanup controls with a mocked local service."""

import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import report


def example():
    items = []
    for mode in (
        "cache",
        "desktop-cache",
        "logs",
        "history",
        "device-records",
        "desktop-state",
        "account",
        "env-reset",
        "reset",
        "uninstall",
        "browser",
    ):
        items.append(
            dict(
                id=mode + "-1",
                mode=mode,
                product="Claude Code",
                group="本地数据",
                title=mode,
                path="/tmp/" + mode,
                detail="说明",
                backup="建议备份",
                size=4096,
                disk=8192,
                files=1,
                selectable=mode != "browser",
                permanent="purge" if mode in ("reset","uninstall") else None if mode in ("account","env-reset","browser") else "lean",
                risk="low" if mode in ("cache", "desktop-cache", "logs") else "high",
            )
        )
    return dict(
        audit_id="a-123",
        created_at="2026-08-10T10:12:00+08:00",
        system="macOS",
        items=items,
        warnings=[],
        protected=["项目源码"],
        free=123456,
    )


class ReportTests(unittest.TestCase):
    def test_untrusted_paths_and_messages_round_trip(self):
        payload = '</script><script>alert(1)</script>&\u2028"中文\udcff'
        audit = example()
        audit["items"][0]["path"] = payload
        result = dict(
            finished_at="",
            mode="cache",
            removed=[],
            edited=[],
            quarantined=[],
            errors=[payload],
            remaining=[],
            before_bytes=0,
            after_bytes=0,
            backup_label="",
        )
        for render, data in [(report.render, audit), (report.render_result, result)]:
            with self.subTest(renderer=render.__name__):
                html = render(data)
                self.assertNotIn("<script>alert(1)", html)
                self.assertNotIn(".innerHTML", html)
                self.assertNotIn("<script src=", html)
                self.assertIn("connect-src 'none'", html)
                match = re.search(r'<script id="data" type="application/json">(.*?)</script>', html)
                self.assertEqual(json.loads(match.group(1)), data)

    def check_page(self, html, assertions, *, width=1200):
        chrome = (
            shutil.which("chromium")
            or shutil.which("google-chrome")
            or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        )
        if not Path(chrome).is_file():
            self.skipTest("Chrome or Chromium is unavailable")
        script = (
            """<script>
            (async function() {
              function check(ok) { if (!ok) throw Error('Assertion failed'); }
              const get = id => document.getElementById(id);
              const find = selector => document.querySelector(selector);
              const box = mode => find('input[value="' + mode + '-1"]');
              const action = name => find('#review [data-strategy="' + name + '"]');
              const login = name => find('.resetPane:not([hidden]) [data-strategy="' + name + '"]');
              const tick = () => new Promise(resolve => setTimeout(resolve, 0));
              const calls = [];
              let pick = '/test/备份';
              let error = '';
              window.fetch = async (url, options) => {
                check(options.method === 'POST');
                check(options.headers['Content-Type'] === 'application/json');
                check(options.headers['X-Panel'] === '1');
                const body = JSON.parse(options.body);
                calls.push({url, body});
                const responses = {
                  choose: {folder:pick},
                  prepare: {ticket:'one-use', folder:'/test/备份/批次', files:3,
                            count:2, size:1024, summary:'核对 <img src=x>'},
                  execute: {folder:'/test/备份/批次', report:'/test/备份/批次/result.html', result:{
                    finished_at:'', mode:'env-reset', removed:[], edited:['/test/one'],
                    quarantined:[], errors:[], remaining:[], before_bytes:20, after_bytes:10,
                    backup_label:'未备份'}},
                  refresh: {ok:true}
                };
                check(Object.hasOwn(responses,url));
                return {ok:!error, json:async () => error ? {error} : responses[url]};
              };
              %s
              check(document.documentElement.scrollWidth <= innerWidth);
              document.body.setAttribute('data-test', 'passed');
            })().catch(err => document.body.setAttribute('data-error', err.stack));
        </script>"""
            % assertions
        )
        with tempfile.TemporaryDirectory() as directory:
            page = Path(directory).resolve() / "report.html"
            page.write_text(html.replace("</body>", script + "</body>"), encoding="utf-8")
            proc = subprocess.run(
                [
                    chrome,
                    "--headless",
                    "--disable-background-networking",
                    "--no-first-run",
                    "--disable-extensions",
                    "--user-data-dir=" + str(page.parent / "profile"),
                    "--window-size=" + str(width) + ",900",
                    "--virtual-time-budget=1500",
                    "--dump-dom",
                    page.as_uri(),
                ],
                capture_output=True,
                timeout=25,
            )
            body = proc.stdout.partition(b"<body")[2][:500]
            self.assertIn(b'data-test="passed"', body, body or proc.stderr[-800:])

    def test_category_navigation_preserves_selection_and_details(self):
        sample = dict(example(),live=True,project_warning="工作区受保护",warnings=["存在重叠项目"])
        sample['items'][0]['path'] = '~/a very long path/' + 'x'*600
        self.check_page(report.render(sample),"""
            const nav = kind => find('#overview [data-view-id="' + kind + '"]');
            nav('cache').click();
            check(!box('cache').closest('.group').hidden && box('history').closest('.group').hidden);
            box('cache').click();
            const row = box('cache').closest('.row');
            const details = row.querySelector('details');
            details.querySelector('summary').click();
            check(details.open && details.innerText.includes('a very long path'));
            check(get('count').innerText.includes('1'));
            nav('history').click();
            check(box('cache').checked && !box('history').closest('.group').hidden);
            check(get('chosenList').textContent.includes('cache'));
            nav('protection').click();
            check(document.body.innerText.includes('存在重叠项目') && !get('protected').hidden);
            nav('all').click();
            check(!get('environment').hidden);
            get('quick').click();
            check(box('desktop-cache').checked && get('chosenList').childElementCount === 2);
            get('clear').click();
            check(!box('cache').checked);
        """)

    def test_static_preview(self):
        data = example()
        data["items"][0]["path"] = "<img src=x onerror=alert(1)>"
        self.check_page(
            report.render(data),
            """
            check(!find('img') && !find('[data-strategy]') && !find('#rescan'));
            check(!find('#export, #copy, textarea') && document.body.innerText.includes('只读'));
            check(document.body.innerText.includes('打开清理面板.command'));
            check(document.querySelectorAll('#overview a[href^="#"]').length >= 2);
            get('quick').click();
            check(box('cache').checked && box('desktop-cache').checked);
            check(get('chosenList').childElementCount === 2 && !box('logs').checked);
            check(box('reset').disabled && box('uninstall').disabled);
            get('clear').click();
            box('history').click();
            check(get('chosenList').textContent.includes('history'));
            check(calls.length === 0);
            """,
            width=390,
        )

    def test_live_login_tabs_confirmation_and_result(self):
        data = dict(example(), live=True, project_warning="工作区受保护")
        row = next(r for r in data["items"] if r["mode"] == "env-reset")
        row.update(
            product="both",
            keys=["oauthAccount"],
            changes=[dict(path="~/.claude.json", keys=["oauthAccount"])],
        )
        data["items"].extend(
            [
                dict(row, product="code", id="code-only"),
                dict(row, product="desktop", id="none", selectable=False, detail="项目冲突"),
            ]
        )
        self.check_page(
            report.render(data),
            """
            const tabs = document.querySelectorAll('#clients button');
            check(tabs.length === 3 && document.body.innerText.includes('工作区受保护'));
            check(document.body.innerText.includes('MCP') && document.body.innerText.includes('Hooks'));
            find('details.changeList summary').click();
            check(document.body.innerText.includes('oauthAccount'));
            tabs[2].click();
            check(!login('direct') && !login('full') && document.body.innerText.includes('项目冲突'));
            tabs[1].click();
            box('history').click();
            login('direct').click();
            login('direct').click();
            await tick();
            check(calls.length === 1 && calls[0].url === 'prepare');
            const req = calls[0].body;
            check(req.audit_id === 'a-123' && req.ids.join() === 'code-only');
            check(req.strategy === 'direct' && req.folder === null);
            const dialog = get('confirmation');
            check(dialog.open && !find('img') && dialog.innerText.includes('Claude Code'));
            check(dialog.innerText.includes('当前登录') && dialog.innerText.includes('不备份'));
            check(get('confirm').disabled && !get('stopped').checked);
            get('confirm').click();
            check(calls.length === 1);
            get('stopped').click();
            check(!get('confirm').disabled);
            get('cancel').click();
            check(!dialog.open && calls.length === 1);
            login('full').click();
            await tick();
            check(calls[1].url === 'choose' && calls[2].url === 'prepare');
            check(calls[2].body.ids.join() === 'code-only' && calls[2].body.strategy === 'full');
            check(calls[2].body.folder === pick && dialog.innerText.includes('/test/备份/批次'));
            check(!get('stopped').checked && get('confirm').disabled);
            get('stopped').click();
            get('confirm').click();
            get('confirm').click();
            await tick();
            check(calls.length === 4 && calls[3].url === 'execute');
            check(calls[3].body.ticket === 'one-use' && calls[3].body.apps_stopped === true);
            check(get('reportPath').textContent === '/test/备份/批次/result.html');
            check(document.body.innerText.includes('/test/one') && get('rescan') && !get('review'));
            error = '重新扫描失败';
            get('rescan').click();
            await tick();
            check(calls[4].url === 'refresh' && dialog.innerText.includes(error));
            """,
            width=390,
        )

    def test_live_actions_and_failed_requests(self):
        self.check_page(
            report.render(dict(example(), live=True)),
            """
            get('quick').click();
            action('quarantine').click();
            await tick();
            check(calls[0].body.strategy === 'quarantine' && calls[0].body.folder === null);
            check(calls[0].body.ids.join() === 'cache-1,desktop-cache-1');
            get('cancel').click();
            for (const mode of ['history','device-records','desktop-state','logs']) box(mode).click();
            action('lean').click();
            await tick();
            check(calls[1].body.strategy === 'lean' && calls[1].body.ids.length === 6);
            check(get('confirmation').innerText.includes('永久删除'));
            get('cancel').click();
            box('account').click();
            const unavailable = name => !action(name) || action(name).disabled || action(name).hidden;
            check(unavailable('quarantine') && unavailable('lean'));
            pick = null;
            action('full').click();
            await tick();
            check(calls.length === 3 && calls[2].url === 'choose' && !get('confirmation').open);
            check(box('account').checked);
            get('clear').click();
            for (const mode of ['reset', 'uninstall']) {
              box(mode).click();
              check(box('cache').disabled && unavailable('lean') && !unavailable('purge') && !unavailable('quarantine'));
              box(mode).click();
            }
            check(!box('browser'));
            error = '文件已变化，请重新扫描';
            box('history').click();
            action('lean').click();
            await tick();
            check(get('confirmation').innerText.includes(error));
            check(get('confirm').hidden || get('confirm').disabled);
            get('cancel').click();
            check(box('history').checked && calls.length === 4);
            """,
        )

    def test_read_only_results(self):
        result = dict(
            finished_at="",
            mode="env-reset",
            removed=[],
            edited=["path"],
            quarantined=[],
            errors=[],
            remaining=[],
            before_bytes=20,
            after_bytes=10,
            backup_label="saved",
            asset_check=dict(verified=True, checked=["skills"]),
            login_review=dict(remaining_files=0, manual=["请另行核实登录"]),
        )
        self.check_page(
            report.render_result(result),
            """
            check(document.body.innerText.includes('工作资产复核通过'));
            check(document.body.innerText.includes('请另行核实登录'));
            check(!document.querySelector('button'));
        """,
        )

        result = dict(
            finished_at="2026-08-10",
            mode="cache",
            removed=["/a"],
            edited=["/b"],
            quarantined=[dict(source="/old", destination="/saved")],
            errors=["拒绝访问"],
            remaining=["/still"],
            before_bytes=4096,
            after_bytes=None,
            backup_label="隔离副本",
        )
        self.check_page(
            report.render_result(result),
            """
            const body = document.body.innerText;
            for (const entry of ['/a','/b','/old','/saved','拒绝访问','/still','隔离副本','未核实']) {
                check(body.includes(entry));
            }
            check(!document.querySelector('button'));
        """,
        )


if __name__ == "__main__":
    unittest.main()
