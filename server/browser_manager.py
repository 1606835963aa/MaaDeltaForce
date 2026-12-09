from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Callable

import websocket

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_START_URL = "https://start.qq.com/game/special-all/?ADTAG=10000000#/game/600185?pass=1"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/134.0.0.0 Safari/537.36"
)


def _find_chromium_bin() -> str:
    env_bin = os.environ.get("DFM_CHROMIUM_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin
    for candidate in (
        "/usr/lib/chromium/chromium",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome",
    ):
        if Path(candidate).is_file():
            return candidate
    found = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    if found:
        return found
    raise FileNotFoundError("未找到 Chromium 浏览器可执行文件，请安装 chromium 或设置 DFM_CHROMIUM_BIN")


def _terminate_proc_group(proc: subprocess.Popen | None, name: str, log: Callable[[str], None]) -> None:
    if proc is None:
        return
    if proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.15)
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=2.0)
    except Exception:
        pass
    log(f"[Browser] 已强制回收 {name} 进程组")


class LinuxBrowserManager:
    """
    管理 Linux / Docker 容器中的按需 Xvfb + Chromium + noVNC 生命周期：
    - 待机时全部进程退出，0 浏览器与 VNC 内存占用
    - 启动时先打开 about:blank，等待 CDP 与 NetworkService 稳定后再注入 start_inject.js 并导航，
      彻底规避机械盘冷启动触发 Chromium 15s IPC 超时白屏的问题
    - 支持按需开关 noVNC（仅首次登录或掉登录态扫码时拉起）
    """

    def __init__(
        self,
        profile_dir: Path,
        *,
        display: str = ":99",
        cdp_port: int = 9229,
        vnc_port: int = 6080,
        start_url: str = DEFAULT_START_URL,
        inject_js_path: Path | None = None,
        log_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.profile_dir = Path(profile_dir)
        self.display = display
        self.cdp_port = int(cdp_port)
        self.vnc_port = int(vnc_port)
        self.start_url = start_url
        self.inject_js_path = inject_js_path or (PROJECT_ROOT / "cloud-shell" / "start_inject.js")
        self._log = log_fn or (lambda msg: print(msg, flush=True))

        self._xvfb: subprocess.Popen | None = None
        self._chromium: subprocess.Popen | None = None
        self._x11vnc: subprocess.Popen | None = None
        self._websockify: subprocess.Popen | None = None

    def is_browser_running(self) -> bool:
        return self._chromium is not None and self._chromium.poll() is None

    def is_vnc_running(self) -> bool:
        return self._websockify is not None and self._websockify.poll() is None

    def _clean_profile_locks(self) -> None:
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie", "DevToolsActivePort"):
            p = self.profile_dir / lock_name
            try:
                if p.exists() or p.is_symlink():
                    p.unlink()
            except OSError:
                pass

    def _ensure_xvfb(self) -> None:
        if self._xvfb is not None and self._xvfb.poll() is None:
            return
        disp_num = self.display.lstrip(":").split(".")[0]
        lock_file = Path(f"/tmp/.X{disp_num}-lock")
        try:
            if lock_file.exists():
                lock_file.unlink()
        except OSError:
            pass
        cmd = [
            "Xvfb",
            self.display,
            "-screen",
            "0",
            "1280x720x24",
            "-ac",
            "+extension",
            "GLX",
            "+render",
            "-noreset",
        ]
        self._xvfb = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        time.sleep(0.8)
        if self._xvfb.poll() is not None:
            raise RuntimeError(f"Xvfb 启动失败 (exit={self._xvfb.returncode})")
        self._log(f"[Browser] Xvfb 虚拟显示器已启动 ({self.display}, 1280x720)")

    def _cdp_get_pages(self) -> list[dict]:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        raw = opener.open(f"http://127.0.0.1:{self.cdp_port}/json/list", timeout=2.0).read().decode("utf-8")
        targets = json.loads(raw)
        return [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]

    def _wait_cdp_page(self, timeout_sec: float = 45.0) -> dict:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            if not self.is_browser_running():
                raise RuntimeError("Chromium 在启动阶段意外退出")
            try:
                pages = self._cdp_get_pages()
                if pages:
                    return pages[0]
            except Exception:
                pass
            time.sleep(0.5)
        raise TimeoutError(f"等待 Chromium CDP 端口 127.0.0.1:{self.cdp_port} 超时 ({timeout_sec}s)")

    def _cdp_inject_and_navigate(self, ws_url: str, url: str) -> None:
        ws = websocket.create_connection(ws_url, timeout=20.0, http_proxy_host=None)
        msg_id = 0

        def call(method: str, params: dict | None = None) -> dict:
            nonlocal msg_id
            msg_id += 1
            rid = msg_id
            payload: dict = {"id": rid, "method": method}
            if params:
                payload["params"] = params
            ws.send(json.dumps(payload))
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                msg = json.loads(ws.recv())
                if msg.get("id") == rid:
                    if "error" in msg:
                        raise RuntimeError(f"CDP {method} 失败: {msg['error']}")
                    return msg.get("result", {})
            raise TimeoutError(f"CDP {method} 响应超时")

        try:
            call("Page.enable")
            if self.inject_js_path and self.inject_js_path.is_file():
                script = self.inject_js_path.read_text(encoding="utf-8")
                call("Page.addScriptToEvaluateOnNewDocument", {"source": script})
            call("Page.navigate", {"url": url})
        finally:
            try:
                ws.close()
            except Exception:
                pass

    def _verify_page_reached_start(self, timeout_sec: float = 25.0) -> bool:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            try:
                pages = self._cdp_get_pages()
                for p in pages:
                    if "start.qq.com" in (p.get("url") or "") and (p.get("title") or "").strip():
                        return True
            except Exception:
                pass
            time.sleep(1.0)
        return False

    def start_browser(self, *, for_login: bool = False) -> None:
        if self.is_browser_running():
            return
        self._ensure_xvfb()
        self._clean_profile_locks()

        chromium_bin = _find_chromium_bin()
        render_mode = os.environ.get("DFM_RENDER_MODE", "cpu").strip().lower()
        max_old_space = os.environ.get("DFM_CHROMIUM_MAX_JS_MB", "256").strip() or "256"

        args = [
            chromium_bin,
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--password-store=basic",
            "--use-mock-keychain",
            "--disable-features=NetworkServiceSandbox,Translate,OptimizationHints,MediaRouter",
            "--window-position=0,0",
            "--window-size=1280,720",
            "--force-device-scale-factor=1",
            "--kiosk",
            f"--remote-debugging-port={self.cdp_port}",
            f"--user-data-dir={self.profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--disable-translate",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-default-apps",
            "--metrics-recording-only",
            "--mute-audio",
            "--autoplay-policy=no-user-gesture-required",
            "--renderer-process-limit=1",
            f"--js-flags=--max-old-space-size={max_old_space}",
            f"--user-agent={os.environ.get('DFM_USER_AGENT', DEFAULT_UA)}",
        ]
        if render_mode == "swiftshader":
            args.extend(["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        else:
            # 纯 2D 软件合成模式：大幅降低 ARM64 NAS 的 CPU 与内存开销
            args.append("--disable-gpu")

        # 先打开 about:blank，等 CDP + NetworkService 就绪后再通过 CDP 导航，避免机械盘冷启动超时
        args.append("about:blank")

        dbus_run = shutil.which("dbus-run-session")
        cmd = [dbus_run, "--", *args] if dbus_run else args

        env = dict(os.environ)
        env["DISPLAY"] = self.display
        env.pop("DBUS_SESSION_BUS_ADDRESS", None)

        mode_label = "扫码登录模式" if for_login else "后台收菜模式"
        self._log(f"[Browser] 正在拉起 Chromium ({mode_label}, render={render_mode}, 1280x720)...")
        self._chromium = subprocess.Popen(
            cmd,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

        page = self._wait_cdp_page(timeout_sec=50.0)
        # 给 NetworkService 留一小段冷启动缓冲，避免首次导航触发重启丢弃
        time.sleep(2.5)

        for attempt in range(1, 4):
            try:
                pages = self._cdp_get_pages()
                ws_url = pages[0]["webSocketDebuggerUrl"] if pages else page["webSocketDebuggerUrl"]
                self._cdp_inject_and_navigate(ws_url, self.start_url)
                if self._verify_page_reached_start(timeout_sec=22.0):
                    self._log(f"[Browser] START 云游戏页面已加载就绪 (尝试 {attempt}/3)")
                    return
                self._log(f"[Browser] 页面尚在加载中，重试导航 ({attempt}/3)...")
            except Exception as exc:
                self._log(f"[Browser] CDP 导航尝试 {attempt}/3 异常: {exc}")
                time.sleep(2.0)

        self._log("[Browser] ⚠️ 已发出 START 导航请求，继续交由下游识别等待加载")

    def start_vnc(self) -> None:
        self._ensure_xvfb()
        if self._x11vnc is None or self._x11vnc.poll() is not None:
            self._x11vnc = subprocess.Popen(
                [
                    "x11vnc",
                    "-display",
                    self.display,
                    "-forever",
                    "-shared",
                    "-nopw",
                    "-rfbport",
                    "5900",
                    "-noxdamage",
                    "-wait",
                    "30",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            time.sleep(0.5)
        if self._websockify is None or self._websockify.poll() is not None:
            self._websockify = subprocess.Popen(
                [
                    "websockify",
                    "--web=/usr/share/novnc/",
                    str(self.vnc_port),
                    "localhost:5900",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            time.sleep(0.5)
        self._log(f"[Browser] 按需扫码登录桌面 (noVNC) 已开启，端口 :{self.vnc_port}")

    def stop_vnc(self) -> None:
        was_running = self.is_vnc_running() or (self._x11vnc is not None and self._x11vnc.poll() is None)
        _terminate_proc_group(self._websockify, "websockify", self._log)
        _terminate_proc_group(self._x11vnc, "x11vnc", self._log)
        self._websockify = None
        self._x11vnc = None
        if was_running:
            self._log("[Browser] 扫码登录桌面 (noVNC) 已关闭，已释放内存")

    def stop_browser(self) -> None:
        was_running = self.is_browser_running()
        _terminate_proc_group(self._chromium, "chromium", self._log)
        self._chromium = None
        if was_running:
            self._log("[Browser] Chromium 已关闭并回收内存")

    def stop_all(self) -> None:
        self.stop_vnc()
        self.stop_browser()
        _terminate_proc_group(self._xvfb, "xvfb", self._log)
        self._xvfb = None
