from __future__ import annotations

import hmac
import hashlib
import json
import os
import signal
import sys
import urllib.parse
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# 确保项目根目录在 sys.path 中（支持直接 python server/web_app.py 或 python -m server.web_app）
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from server.scheduler import NasScheduler

STATIC_DIR = Path(__file__).resolve().parent / "static"
COOKIE_NAME = "dfm_session"


def _make_auth_token(password: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), password.encode("utf-8"), hashlib.sha256).hexdigest()


class WebConsoleServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], scheduler: NasScheduler, password: str) -> None:
        self.scheduler = scheduler
        self.password = password
        self.auth_secret = os.environ.get("DFM_AUTH_SECRET") or "maadeltaforce-nas-console-v1"
        self.expected_token = _make_auth_token(password, self.auth_secret) if password else ""
        super().__init__(server_address, WebConsoleHandler)


class WebConsoleHandler(BaseHTTPRequestHandler):
    server: WebConsoleServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:
        # 静默常规 HTTP 轮询日志，保持控制台日志整洁
        return

    def _is_authenticated(self) -> bool:
        if not self.server.password:
            return True
        auth_header = self.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            provided = auth_header[7:].strip()
            if hmac.compare_digest(provided, self.server.password):
                return True
        cookie_hdr = self.headers.get("Cookie", "")
        if cookie_hdr:
            jar = SimpleCookie()
            try:
                jar.load(cookie_hdr)
                morsel = jar.get(COOKIE_NAME)
                if morsel and hmac.compare_digest(morsel.value, self.server.expected_token):
                    return True
            except Exception:
                pass
        return False

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK, extra_headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _send_bytes(self, data: bytes, content_type: str, status: int = HTTPStatus.OK) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length).decode("utf-8")
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path == "/healthz":
            self._send_json({"ok": True})
            return

        if path in ("/", "/index.html"):
            html_path = STATIC_DIR / "index.html"
            if not html_path.is_file():
                self._send_json({"error": "index.html missing"}, HTTPStatus.NOT_FOUND)
                return
            self._send_bytes(html_path.read_bytes(), "text/html; charset=utf-8")
            return

        if path == "/api/auth/state":
            self._send_json({
                "password_required": bool(self.server.password),
                "authenticated": self._is_authenticated(),
            })
            return

        if not self._is_authenticated():
            self._send_json({"error": "未登录，请先输入访问密码"}, HTTPStatus.UNAUTHORIZED)
            return

        if path == "/api/status":
            snap = self.server.scheduler.get_status_snapshot()
            snap["auth_enabled"] = bool(self.server.password)
            self._send_json(snap)
            return

        if path == "/api/logs":
            since = int((query.get("since") or ["0"])[0] or 0)
            self._send_json({"logs": self.server.scheduler.get_logs(since)})
            return

        if path == "/api/preview.jpg":
            p = self.server.scheduler.preview_path
            if not p.is_file():
                self._send_json({"error": "暂无预览截图"}, HTTPStatus.NOT_FOUND)
                return
            self._send_bytes(p.read_bytes(), "image/jpeg")
            return

        if path == "/api/settings":
            self._send_json(self.server.scheduler.settings)
            return

        if path == "/api/user_config":
            self._send_json(self.server.scheduler.get_user_config_data())
            return

        self._send_json({"error": "Not Found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json({"ok": False, "error": f"无效 JSON: {exc}"}, HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/auth/login":
            if not self.server.password:
                self._send_json({"ok": True})
                return
            pw = str(body.get("password") or "")
            if hmac.compare_digest(pw, self.server.password):
                cookie = f"{COOKIE_NAME}={self.server.expected_token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000"
                self._send_json({"ok": True}, extra_headers={"Set-Cookie": cookie})
            else:
                self._send_json({"ok": False, "error": "密码错误"}, HTTPStatus.UNAUTHORIZED)
            return

        if path == "/api/auth/logout":
            cookie = f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
            self._send_json({"ok": True}, extra_headers={"Set-Cookie": cookie})
            return

        if not self._is_authenticated():
            self._send_json({"ok": False, "error": "未登录"}, HTTPStatus.UNAUTHORIZED)
            return

        sched = self.server.scheduler

        if path == "/api/action":
            action = str(body.get("action") or "").strip()
            if action == "pause":
                reason = str(body.get("reason") or "手动暂停（防游玩顶号）")
                sched.pause(reason)
                self._send_json({"ok": True, "message": "已暂停自动收菜并释放云游戏"})
            elif action == "resume":
                sched.resume()
                self._send_json({"ok": True, "message": "已恢复自动调度"})
            elif action == "start_loop":
                sched.start_loop()
                self._send_json({"ok": True, "message": "已启动无人值守循环"})
            elif action == "stop_loop":
                sched.stop_loop()
                self._send_json({"ok": True, "message": "已停止循环并释放资源"})
            elif action == "run_once":
                ok, msg = sched.run_once()
                self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.CONFLICT)
            elif action == "open_login":
                ok, msg = sched.open_login_desktop()
                self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.INTERNAL_SERVER_ERROR)
            elif action == "close_login":
                ok, msg = sched.close_login_desktop()
                self._send_json({"ok": ok, "message": msg})
            elif action == "refresh_profits":
                ok, res = sched.refresh_profits_now()
                if ok:
                    self._send_json({"ok": True, "message": "实时时薪方案已刷新"})
                else:
                    self._send_json({"ok": False, "error": str(res)}, HTTPStatus.BAD_GATEWAY)
            else:
                self._send_json({"ok": False, "error": f"未知操作: {action}"}, HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/settings":
            updated = sched.update_settings(body)
            self._send_json({"ok": True, "settings": updated})
            return

        if path == "/api/user_config":
            try:
                updated = sched.save_user_config_data(body)
                self._send_json({"ok": True, "user_config": updated})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        self._send_json({"ok": False, "error": "Not Found"}, HTTPStatus.NOT_FOUND)


def main() -> int:
    host = os.environ.get("DFM_WEB_HOST", "0.0.0.0")
    port = int(os.environ.get("DFM_WEB_PORT", "8080"))
    password = os.environ.get("DFM_WEB_PASSWORD", "").strip()

    scheduler = NasScheduler()
    httpd = WebConsoleServer((host, port), scheduler, password=password)

    def _handle_exit(_signum: int, _frame: Any) -> None:
        print("\n[Server] 收到退出信号，正在回收子进程并退出...", flush=True)
        scheduler.shutdown()
        httpd.shutdown()

    signal.signal(signal.SIGTERM, _handle_exit)
    signal.signal(signal.SIGINT, _handle_exit)

    auth_hint = "已启用访问密码保护" if password else "未设置 DFM_WEB_PASSWORD（局域网直连免密模式）"
    print(f"[Server] MaaDeltaForce NAS 控制台已监听 http://{host}:{port} ({auth_hint})", flush=True)
    try:
        httpd.serve_forever()
    finally:
        scheduler.shutdown()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
