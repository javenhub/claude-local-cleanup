"""Ephemeral loopback UI. File targets always come from the server's own audit."""

from datetime import datetime
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time

import claude_cleanup as core
import report
import review
import vault
import guidance
import schemes


def pick_directory():
    """Ask the OS to pick a real folder. The browser cannot supply an arbitrary path."""
    if sys.platform == "darwin":
        command = [
            "osascript",
            "-e",
            """
        try
          set targetFolder to choose folder with prompt "请选择本次 Claude 清理的备份目录"
          return POSIX path of targetFolder
        on error number -128
          return ""
        end try
        """,
        ]
    elif os.name == "nt":
        command = [
            "powershell.exe",
            "-NoProfile",
            "-STA",
            "-NonInteractive",
            "-Command",
            """
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        Add-Type -AssemblyName System.Windows.Forms
        $picker = New-Object System.Windows.Forms.FolderBrowserDialog
        try {
          if ($picker.ShowDialog() -eq 'OK') { [Console]::WriteLine($picker.SelectedPath) }
        } finally { $picker.Dispose() }
        """,
        ]
    else:
        raise ValueError("当前系统不支持本机文件夹选择")
    try:
        output = subprocess.run(command, capture_output=True, encoding="utf-8", timeout=240, check=True)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise ValueError("无法打开系统文件夹选择器，请检查桌面权限并重试") from None
    name = output.stdout.rstrip("\r\n")
    return Path(name) if name else None


def directory_id(path):
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("请选择本机绝对路径")
    core.plain_parents(path)
    if core.linked(path) or not path.is_dir():
        raise ValueError("目录不可用或包含符号链接")
    info = path.stat()
    return info.st_dev, info.st_ino


@contextmanager
def operation_lock(ctx):
    """Serialize writes across multiple open panels for the same local profile."""
    root = core.default_panel_folder(ctx).parent
    filename = root / "panel.lock"
    core.plain_parents(filename)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if core.linked(filename) or (filename.exists() and not filename.is_file()):
        raise ValueError("面板锁路径异常")
    fd = os.open(filename, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("另一面板正在处理本机文件，请稍后重新扫描") from None
        yield
    finally:
        os.close(fd)


class Session:
    def __init__(self, ctx, base, include_browser=False, advice=None):
        self.ctx = ctx
        self.base = base
        self.include_browser = include_browser
        self.advice = advice
        self.last_operation = None
        self.audit = None
        self.pending = None
        self.picked = None
        self.lock = threading.Lock()
        self.last_used = time.monotonic()

    def refresh(self):
        self.pending = self.picked = self.audit = None
        self.audit = core.audit(self.ctx, self.include_browser)
        return {"ok": True}

    def page(self):
        data = review.public(self.audit)
        data["live"] = True
        data["guide"] = guidance.recommendation(self.audit, self.advice)
        data["presets"] = guidance.presets(self.audit, data["guide"])
        if self.last_operation:
            data["previous"] = guidance.verify(*self.last_operation, self.audit)
        return data

    def choose(self):
        self.pending = self.picked = None
        path = pick_directory()
        if path is None:
            return {"folder": None}
        identity = directory_id(path)
        core.protect_outputs(self.ctx, path / "Claude-backup-check")
        self.picked = (path, identity)
        return {"folder": str(path)}

    def prepare(self, payload):
        self.pending = None
        if self.audit is None:
            raise ValueError("请重新扫描")
        fields = {"audit_id", "ids", "strategy", "folder"}
        if set(payload) not in (fields, fields | {"preset"}):
            raise ValueError("请选择当前面板中的项目")
        strategy = payload["strategy"]
        parent = self.base
        identity = None
        if strategy == "full":
            if not self.picked or str(self.picked[0]) != payload["folder"]:
                raise ValueError("请通过系统对话框选择备份目录")
            parent, identity = self.picked
            if directory_id(parent) != identity:
                raise ValueError("备份目录已变更，请重新选择")
        elif payload["folder"] is not None:
            raise ValueError("仅完整备份接受选择的文件夹")
        guide = guidance.recommendation(self.audit, self.advice) if "preset" in payload else None
        plan = core.select(self.ctx, self.audit, payload, guide)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out = core.protect_outputs(
            self.ctx, parent / ("Claude-" + stamp + "-" + secrets.token_hex(4)), plan["entries"]
        )
        entries = plan["entries"]
        size = sum(e["snapshot"]["size"] for e in entries)
        if strategy == "full":
            vault.preflight(out, sum(max(e["snapshot"]["size"], e["snapshot"]["disk"]) for e in entries))
        summary = "、".join(
            item["title"] for item in self.audit["items"] if item["id"] in payload["ids"]
        )
        if plan["mode"] == "env-reset":
            summary += (
                " · "
                + {"both": "Claude Code 和桌面版", "code": "Claude Code", "desktop": "桌面版"}[
                    plan["product"]
                ]
            )
        elif len(summary) > 100:
            summary = f"自选清理，共 {len(payload['ids'])} 项"
        ticket = secrets.token_urlsafe(32)
        self.pending = (ticket, time.monotonic() + 300, plan, out, identity)
        return dict(
            ticket=ticket,
            folder=str(out),
            files=sum(e["snapshot"]["files"] for e in entries),
            count=len(entries),
            size=size,
            summary=summary,
            confirmations=sorted(schemes.confirmations(plan)),
        )

    def execute(self, payload):
        if payload.get("apps_stopped") is not True:
            raise ValueError("请先退出相关 Claude 应用并在面板中确认")
        if not self.pending or payload.get("ticket") != self.pending[0]:
            raise ValueError("操作已失效或已处理，请重新核对清单")
        _, expires, plan, out, identity = self.pending
        fields = {"ticket", "apps_stopped"}
        for field in schemes.confirmations(plan):
            fields.add(field)
            if payload.get(field) is not True:
                raise ValueError("请核对所选账号、离线内容及数据丢失风险")
        if set(payload) != fields:
            raise ValueError("确认信息与清单不匹配")
        self.pending = None
        if time.monotonic() > expires:
            raise ValueError("本次确认已过期，请重新核对")
        if identity is not None and directory_id(out.parent) != identity:
            raise ValueError("备份目录已变更，请重新选择")
        with operation_lock(self.ctx):
            core.validate_plan(self.ctx, plan, require_present=True)
            core.ensure_runtime_idle(self.ctx)
            # Consume the scan before writing so an interruption requires a fresh scan.
            self.audit = self.picked = None
            result = core.apply(self.ctx, plan, out, execute=True, apps_stopped=True)
            # Rebuild from disk, never reuse the pre-cleanup catalog or an earlier ticket.
            self.last_operation = (plan["entries"], result)
            try:
                self.refresh()
                result["postflight"] = guidance.verify(*self.last_operation, self.audit)
                if "confirm_account" in schemes.confirmations(plan) or plan.get("preset") in ("account", "deep"):
                    result["postflight"]["authentication"] = self.audit["authentication"]
                    result["postflight"]["pending_auth"] = sum(
                        i["files"] for i in self.audit["items"] if i["selectable"] and (
                            i["mode"] in ("third-login", "legacy", "profile") or
                            i["mode"] == "env-reset" and i["product"] != "both"
                        )
                    )
            except (ValueError, OSError, RuntimeError, RecursionError):
                result["postflight"] = {"error": "重新扫描失败。请核对批次报告，不要重复执行。"}
            try:
                core.checkpoint(out, result)
                fresh = out / "verified.html"
                core.write_private(fresh, report.render_result(result))
                os.replace(fresh, out / "result.html")
            except (ValueError, OSError):
                result["warnings"].append("复查信息写入失败，原处理报告仍需核实。")
        visible = {k: v for k, v in result.items() if k not in ("backup", "vault", "assets")}
        return dict(result=visible, folder=str(out), report=str(out / "result.html"))

    def reveal(self, data):
        if (not self.audit or set(data) != {"audit_id", "id", "index"}
                or self.audit["audit_id"] != data["audit_id"]):
            raise ValueError("请在当前清单中选择位置")
        entries = self.audit["catalog"].get(data["id"], [])
        i = data["index"]
        if type(i) is not int or i < 0 or i >= len(entries):
            raise ValueError("目标未核实")
        entry = entries[i]
        path = Path(entry["path"])
        if entry["mode"] in review.EXCLUSIVE or not path.is_relative_to(self.ctx.home):
            raise ValueError("此项不提供定位")
        core.plain_parents(path)
        if core.linked(path) or core.identity(path) != entry["identity"]:
            raise ValueError("文件已变化，请重新扫描")
        # Reveal in the file manager only. Never run or open the selected file.
        if sys.platform == "darwin":
            command = ["/usr/bin/open", "-R", str(path)]
        elif os.name == "nt":
            command = ["explorer.exe", "/select,", str(path)]
        else:
            raise ValueError("当前系统不支持定位")
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=15)
        except (subprocess.SubprocessError, OSError):
            raise ValueError("无法在文件管理器中定位，路径见详情") from None
        return {"ok": True}

    def post(self, action, data):
        if not isinstance(data, dict):
            raise ValueError("请求格式无效")
        if action == "reveal":
            return self.reveal(data)
        if action == "prepare":
            return self.prepare(data)
        if action == "execute":
            return self.execute(data)
        if data:
            raise ValueError("不接受额外参数")
        if action == "keychain":
            if sys.platform != "darwin" or self.ctx.system != "Darwin":
                raise ValueError("仅 macOS 支持钥匙串访问")
            try:
                subprocess.run(["/usr/bin/open", "-b", "com.apple.keychainaccess"],
                               check=True, capture_output=True, timeout=10)
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError("无法自动打开，请在 macOS 钥匙串访问中核对指定服务名。") from exc
            return {"ok": True}
        if action == "browser":
            self.include_browser = True
            return self.refresh()
        if action == "refresh":
            return self.refresh()
        if action == "choose":
            return self.choose()
        raise ValueError("未知操作")


LOADING = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Claude 本机清理</title>
<style>
body {display:grid; place-items:center; min-height:91vh; margin:0; color:#1c1b18; background:#f5f4f0; font:14px/1.65 -apple-system,"PingFang SC",sans-serif}
main {width:min(86%,480px); text-align:center}
h1 {font-size:23px; font-weight:650; margin:16px 0 10px}
p {color:#5a574f}
progress {width:80%; height:8px; accent-color:#1f5c4e}
button {font:inherit; background:#1f5c4e; border:0; color:white; padding:8px 16px; border-radius:9px; cursor:pointer}
.mark {position:relative; width:48px; height:34px; border-radius:7px; border:3px solid #1f5c4e; margin:auto; background:#e1ede6}
.mark:before {content:""; position:absolute; top:-10px; left:-3px; width:19px; height:7px; border:3px solid #1f5c4e; border-bottom:0; border-radius:5px 5px 0 0}
</style>
<main><div class="mark" aria-hidden="true"></div>
<h1>正在检查 Claude 本地数据</h1><progress></progress>
<p>正在核对项目位置、登录字段和文件占用。文件较多时可能需要一分钟。</p>
<button hidden onclick="location.reload()">重新扫描</button></main>
<script>
fetch('refresh',{method:'POST',headers:{'Content-Type':'application/json','X-Panel':'1'},body:'{}'})
.then(async r=>{const payload=await r.json();if(!r.ok)throw Error(payload.error);location.reload()})
.catch(e=>{document.querySelector('h1').textContent='本机扫描未完成';
document.querySelector('progress').hidden=true;document.querySelector('p').textContent=e.message;
document.querySelector('button').hidden=false});
</script></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # Do not log the session URL or request payloads.
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def send(self, status, data):
        is_page = isinstance(data, str)
        raw = (data if is_page else json.dumps(data, ensure_ascii=False)).encode("utf-8")
        self.send_response(status)
        mime = "text/html" if is_page else "application/json"
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (ConnectionError, TimeoutError):
            pass

    def handle_panel(self, post):
        if self.headers.get_all("Host") != [self.server.origin[7:]]:
            return self.send(403, {"error": "本机地址无效"})
        if not self.path.startswith(self.server.prefix):
            return self.send(404, {"error": "无效入口"})
        action = self.path[len(self.server.prefix) :]
        if post:
            if (
                self.headers.get_all("Origin") != [self.server.origin]
                or self.headers.get_all("X-Panel") != ["1"]
                or self.headers.get_content_type() != "application/json"
                or self.headers.get("Transfer-Encoding")
            ):
                return self.send(403, {"error": "只接受当前面板的操作"})
        elif action:
            return self.send(404, {"error": "未找到页面"})
        session = self.server.session
        if not session.lock.acquire(blocking=False):
            return self.send(409, {"error": "已有操作进行中，请稍后再试"})
        try:
            if not post:
                if session.audit is None:
                    return self.send(200, LOADING)
                data = session.page()
                page = report.render(data).replace("connect-src 'none'", "connect-src 'self'")
                self.send(200, page)
                if getattr(self.server, "announce", False):
                    self.server.announce = False
                    source = "Agent 建议" if data["guide"]["source"] == "agent" else "本机建议"
                    print(f"已向本机浏览器提供确认页 · {source} · 推荐缓存 {len(data['guide']['ids'])} 项", flush=True)
                return
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 256 * 1024:
                raise ValueError("请求大小无效")
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            return self.send(200, session.post(action, data))
        except (ValueError, TypeError, KeyError, RuntimeError, OSError, RecursionError) as exc:
            message = str(exc) if type(exc) is ValueError else "操作未完成，请检查文件权限及扫描状态"
            if message.startswith("Claude runtime active"):
                message = "Claude 仍在运行。请先正常退出相关应用和终端会话，再重试。"
            return self.send(400, {"error": message})
        finally:
            session.last_used = time.monotonic()
            session.lock.release()

    def do_GET(self):
        self.handle_panel(False)

    def do_POST(self):
        self.handle_panel(True)


class LocalServer(ThreadingHTTPServer):
    # Allow ongoing operations to finish normally on shutdown.
    daemon_threads = False


def server(session):
    httpd = LocalServer(("127.0.0.1", 0), Handler)
    httpd.origin = "http://127.0.0.1:" + str(httpd.server_port)
    httpd.prefix = "/" + secrets.token_urlsafe(32) + "/"
    httpd.session = session
    return httpd


def launch(ctx, out, include_browser=False, open_page=True, advice=None):
    session = Session(ctx, core.absolute(out), include_browser, advice)
    with server(session) as httpd:
        url = httpd.origin + httpd.prefix
        httpd.timeout = 1
        httpd.announce = True
        print("面板仅限本机访问。空闲 30 分钟自动退出，结束时可按 Ctrl+C。", flush=True)
        if open_page:
            if sys.platform == "darwin":
                subprocess.run(["open", url], check=True)
            elif os.name == "nt":
                os.startfile(url)
        else:
            print(url, flush=True)
        try:
            while session.lock.locked() or time.monotonic() - session.last_used < 1800:
                httpd.handle_request()
        except KeyboardInterrupt:
            pass
    return {"closed": True}
