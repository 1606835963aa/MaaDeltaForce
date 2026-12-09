from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import time
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np
import websocket
from PIL import Image
from maa.controller import CustomController


VK_TO_CDP_KEY: dict[int, tuple[str, str, int]] = {
    9: ("Tab", "Tab", 9),
    13: ("Enter", "Enter", 13),
    16: ("Shift", "ShiftLeft", 16),
    17: ("Control", "ControlLeft", 17),
    18: ("Alt", "AltLeft", 18),
    27: ("Escape", "Escape", 27),
    32: (" ", "Space", 32),
    37: ("ArrowLeft", "ArrowLeft", 37),
    38: ("ArrowUp", "ArrowUp", 38),
    39: ("ArrowRight", "ArrowRight", 39),
    40: ("ArrowDown", "ArrowDown", 40),
    160: ("Shift", "ShiftLeft", 16),
    161: ("Shift", "ShiftRight", 16),
    162: ("Control", "ControlLeft", 17),
    163: ("Control", "ControlRight", 17),
    164: ("Alt", "AltLeft", 18),
    165: ("Alt", "AltRight", 18),
}

# CDP Input.dispatchKeyEvent modifiers bitmask: Alt=1, Ctrl=2, Meta=4, Shift=8
VK_TO_MODIFIER_BIT: dict[int, int] = {
    16: 8,
    160: 8,
    161: 8,
    17: 2,
    162: 2,
    163: 2,
    18: 1,
    164: 1,
    165: 1,
}

CONTACT_TO_BUTTON: dict[int, tuple[str, int]] = {
    0: ("left", 1),
    1: ("right", 2),
    2: ("middle", 4),
}

CONTACT_TO_X11_BUTTON: dict[int, int] = {
    0: 1,  # Left
    1: 3,  # Right
    2: 2,  # Middle
}


class _X11InputDriver:
    """Linux Xvfb 原生 X11 XTest 鼠标与滚轮驱动（与 noVNC 同源，彻底避免云游戏串流光标不同步问题）。"""

    def __init__(self, display_name: str) -> None:
        self._x11 = ctypes.CDLL("libX11.so.6")
        self._xtst = ctypes.CDLL("libXtst.so.6")
        self._x11.XOpenDisplay.restype = ctypes.c_void_p
        self._x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self._x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        self._x11.XFlush.argtypes = [ctypes.c_void_p]
        self._xtst.XTestFakeMotionEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_ulong,
        ]
        self._xtst.XTestFakeButtonEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_ulong,
        ]
        self._dpy = self._x11.XOpenDisplay(display_name.encode("utf-8"))
        if not self._dpy:
            raise RuntimeError(f"无法打开 X11 Display: {display_name}")

    def move(self, x: int, y: int) -> None:
        self._xtst.XTestFakeMotionEvent(self._dpy, -1, int(x), int(y), 0)
        self._x11.XFlush(self._dpy)

    def button(self, btn: int, down: bool) -> None:
        self._xtst.XTestFakeButtonEvent(self._dpy, int(btn), 1 if down else 0, 0)
        self._x11.XFlush(self._dpy)

    def close(self) -> None:
        if self._dpy:
            try:
                self._x11.XCloseDisplay(self._dpy)
            except Exception:
                pass
            self._dpy = None


class CdpCloudController(CustomController):
    """
    开发调试用 MaaFramework CustomController：
    直接通过 localhost CDP (Chrome DevTools Protocol) 连接 maaend-cloud.exe (--debug-port)。
    完整实现 MaaFramework v5/v6 的 touch_down/move/up、key_down/up、scroll、input_text，
    并自动换算物理截图坐标与 CSS 视口坐标（兼容任意 Windows DPI 缩放）。
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9229,
        timeout: float = 15.0,
        inject_js_path: str | Path | None = None,
        screenshot_format: str | None = None,
        preview_path: str | Path | None = None,
    ) -> None:
        super().__init__()
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self.inject_js_path = Path(inject_js_path) if inject_js_path else None
        fmt = (screenshot_format or os.environ.get("DFM_CDP_SCREENSHOT_FORMAT") or "png").strip().lower()
        self.screenshot_format = "jpeg" if fmt in ("jpg", "jpeg") else "png"
        env_preview = os.environ.get("DFM_PREVIEW_PATH", "").strip()
        self.preview_path = Path(preview_path) if preview_path else (Path(env_preview) if env_preview else None)
        self._last_preview_ts: float = 0.0
        self._last_metrics_ts: float = 0.0
        self._last_tab_check_ts: float = 0.0
        default_hover = "140" if os.name != "nt" else "20"
        self.hover_delay_sec: float = max(0.02, float(os.environ.get("DFM_CDP_HOVER_DELAY_MS", default_hover)) / 1000.0)
        self.press_hold_sec: float = max(0.0, float(os.environ.get("DFM_CDP_PRESS_HOLD_MS", "70" if os.name != "nt" else "0")) / 1000.0)
        self._x11_input: _X11InputDriver | None = None
        use_x11 = os.environ.get("DFM_X11_INPUT", "1" if os.name != "nt" else "0").strip().lower() not in ("0", "false", "no")
        if use_x11 and os.name != "nt" and os.environ.get("DISPLAY"):
            try:
                self._x11_input = _X11InputDriver(os.environ["DISPLAY"])
            except Exception as exc:
                print(f"[CDP] X11 XTest 鼠标驱动不可用，将回退 CDP 鼠标模式: {exc}")
                self._x11_input = None
        self._ws: websocket.WebSocket | None = None
        self._msg_id: int = 0
        self._last_css_x: float = 100.0
        self._last_css_y: float = 100.0
        self._last_x11_x: int = 640
        self._last_x11_y: int = 360
        self._raw_w: int = 1280
        self._raw_h: int = 720
        self._css_w: float = 1280.0
        self._css_h: float = 720.0
        self._active_buttons: int = 0
        self._active_modifiers: int = 0
        self._target_id: str = ""
        self._target_url: str = ""
        self._target_title: str = ""

    def _pick_best_page(self) -> dict[str, Any]:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        url = f"http://{self.host}:{self.port}/json/list"
        raw = opener.open(url, timeout=5).read().decode("utf-8")
        targets = json.loads(raw)
        pages = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
        if not pages:
            raise RuntimeError(f"在 {url} 未找到可调试的 page 目标: {targets}")
        # 优先选择真正承载云游戏串流的 special-all 页面，其次才是普通 start.qq.com 详情页
        play_page = next((p for p in pages if "start.qq.com/game/" in (p.get("url") or "")), None)
        if play_page:
            return play_page
        start_page = next((p for p in pages if "start.qq.com" in (p.get("url") or "")), None)
        return start_page or pages[0]

    def _discover_ws_url(self) -> str:
        chosen = self._pick_best_page()
        self._target_id = chosen.get("id", "")
        self._target_url = chosen.get("url", "")
        self._target_title = chosen.get("title", "")
        return chosen["webSocketDebuggerUrl"]

    def _send_cdp(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._ws is None:
            raise RuntimeError("CDP WebSocket 尚未连接")
        self._msg_id += 1
        req_id = self._msg_id
        payload: dict[str, Any] = {"id": req_id, "method": method}
        if params:
            payload["params"] = params
        self._ws.send(json.dumps(payload))

        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            raw = self._ws.recv()
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} 失败: {msg['error']}")
                return msg.get("result", {})
        raise TimeoutError(f"CDP {method} 响应超时 ({self.timeout}s)")

    def _refresh_viewport_metrics(self) -> None:
        try:
            res = self._send_cdp(
                "Runtime.evaluate",
                {
                    "expression": "JSON.stringify({w: window.innerWidth, h: window.innerHeight, dpr: window.devicePixelRatio})",
                    "returnByValue": True,
                },
            )
            val = res.get("result", {}).get("value")
            if val:
                meta = json.loads(val)
                if meta.get("w") and meta.get("h"):
                    self._css_w = float(meta["w"])
                    self._css_h = float(meta["h"])
        except Exception:
            pass

    def _to_css(self, raw_x: int, raw_y: int) -> tuple[float, float]:
        if self._raw_w > 0 and self._raw_h > 0 and self._css_w > 0 and self._css_h > 0:
            cx = float(raw_x) * (self._css_w / float(self._raw_w))
            cy = float(raw_y) * (self._css_h / float(self._raw_h))
            return round(cx, 2), round(cy, 2)
        return float(raw_x), float(raw_y)

    def _notify_shell_expect(self, css_x: float | None = None, css_y: float | None = None) -> None:
        expr = (
            "window.__maaShellExpect&&window.__maaShellExpect()"
            if css_x is None or css_y is None
            else f"window.__maaShellExpect&&window.__maaShellExpect({int(round(css_x))},{int(round(css_y))})"
        )
        try:
            self._send_cdp("Runtime.evaluate", {"expression": expr})
        except Exception:
            pass

    def _inject_shell_script(self) -> None:
        if not self.inject_js_path or not self.inject_js_path.is_file():
            return
        try:
            script = self.inject_js_path.read_text(encoding="utf-8")
            # 始终在当前持久 CDP 会话上注册 NewDocument 注入，确保后续跳转后仍有效；
            # 脚本头部自带 __maaCloudShellInjected 幂等守卫，不会重复绑定监听器
            self._send_cdp("Page.enable")
            self._send_cdp("Page.addScriptToEvaluateOnNewDocument", {"source": script})
            self._send_cdp("Runtime.evaluate", {"expression": script})
            print(f"[CDP] 已确保外壳适配脚本生效: {self.inject_js_path.name}")
        except Exception as exc:
            print(f"[CDP] 注入外壳脚本失败（忽略继续）: {exc}")

    def _maybe_follow_active_game_tab(self) -> None:
        now = time.monotonic()
        if now - self._last_tab_check_ts < 4.0:
            return
        self._last_tab_check_ts = now
        try:
            best = self._pick_best_page()
            if best.get("id") and best.get("id") != self._target_id and "start.qq.com/game/" in (best.get("url") or ""):
                self.close()
                self._target_id = best.get("id", "")
                self._target_url = best.get("url", "")
                self._target_title = best.get("title", "")
                ws_url = best["webSocketDebuggerUrl"]
                self._ws = websocket.create_connection(ws_url, timeout=self.timeout, http_proxy_host=None)
                self._inject_shell_script()
                self._refresh_viewport_metrics()
                self._last_metrics_ts = time.monotonic()
                print(f"[CDP] 检测到新的云游戏播放标签页，已自动切换跟踪: {self._target_url}")
        except Exception:
            pass

    def connect(self) -> bool:
        try:
            ws_url = self._discover_ws_url()
            self._ws = websocket.create_connection(ws_url, timeout=self.timeout, http_proxy_host=None)
            self._inject_shell_script()
            self._refresh_viewport_metrics()
            self._last_metrics_ts = time.monotonic()
            print(
                f"[CDP] 已连接 {ws_url} | css={int(self._css_w)}x{int(self._css_h)} "
                f"| fmt={self.screenshot_format} | mouse={'X11-XTest' if self._x11_input else 'CDP'} "
                f"| title={self._target_title!r} | url={self._target_url}"
            )
            return True
        except Exception as exc:
            print(f"[CDP] 连接失败 ({self.host}:{self.port}): {exc}")
            return False

    def close(self) -> None:
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._x11_input is not None:
            self._x11_input.close()
            self._x11_input = None

    def request_uuid(self) -> str:
        return f"cdp-{self.host}-{self.port}"

    def _save_preview_frame(self, img_rgb: np.ndarray) -> None:
        if not self.preview_path:
            return
        now = time.monotonic()
        if now - self._last_preview_ts < 1.0:
            return
        self._last_preview_ts = now
        try:
            self.preview_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.preview_path.with_name(f"{self.preview_path.name}.{os.getpid()}.tmp")
            Image.fromarray(img_rgb).save(tmp_path, format="JPEG", quality=78)
            os.replace(tmp_path, self.preview_path)
        except Exception:
            pass

    def screencap(self) -> np.ndarray:
        self._maybe_follow_active_game_tab()
        now = time.monotonic()
        if now - self._last_metrics_ts > 10.0:
            self._refresh_viewport_metrics()
            self._last_metrics_ts = now
        params: dict[str, Any] = {"format": self.screenshot_format}
        if self.screenshot_format == "jpeg":
            params["quality"] = 92
        res = self._send_cdp("Page.captureScreenshot", params)
        data = base64.b64decode(res["data"])
        try:
            with Image.open(io.BytesIO(data)) as pil_img:
                rgb = np.asarray(pil_img.convert("RGB"), dtype=np.uint8)
            self._save_preview_frame(rgb)
            img = np.ascontiguousarray(rgb[:, :, ::-1])
        except Exception as exc:
            raise RuntimeError(f"CDP 截图解码失败: {exc}") from exc
        self._raw_h, self._raw_w = img.shape[:2]
        return img

    def touch_down(self, contact: int, x: int, y: int, pressure: int) -> bool:
        cx, cy = self._to_css(x, y)
        self._last_css_x, self._last_css_y = cx, cy
        if self._x11_input is not None:
            ix, iy = int(round(cx)), int(round(cy))
            # UE5 云游戏 UI 在光标已停留在同一按钮/卡片内部时直接点击可能不触发悬停态；
            # 若距上次光标位置不足 160px，先移出按钮区域再重新移入，确保触发完整的 Leave -> Enter -> Hover -> Click
            dx = ix - self._last_x11_x
            dy = iy - self._last_x11_y
            if dx * dx + dy * dy < 160 * 160:
                ax = min(1240, ix + 180) if ix < 640 else max(40, ix - 180)
                ay = max(40, iy - 160) if iy > 360 else min(680, iy + 160)
                self._x11_input.move(ax, ay)
                time.sleep(0.15)
            self._x11_input.move(ix, iy)
            self._last_x11_x, self._last_x11_y = ix, iy
            time.sleep(self.hover_delay_sec)
            # 在按下鼠标前向外壳脚本登记自动化坐标，防止 mousedown 放行 requestPointerLock 锁鼠
            self._notify_shell_expect(ix, iy)
            btn = CONTACT_TO_X11_BUTTON.get(int(contact), 1)
            self._x11_input.button(btn, True)
            if self.press_hold_sec > 0:
                time.sleep(self.press_hold_sec)
            return True

        button, mask = CONTACT_TO_BUTTON.get(int(contact), ("left", 1))
        self._notify_shell_expect(cx, cy)
        self._send_cdp(
            "Input.dispatchMouseEvent",
            {"type": "mouseMoved", "x": cx, "y": cy, "button": "none", "buttons": self._active_buttons},
        )
        time.sleep(self.hover_delay_sec)
        self._active_buttons |= mask
        self._notify_shell_expect(cx, cy)
        self._send_cdp(
            "Input.dispatchMouseEvent",
            {
                "type": "mousePressed",
                "x": cx,
                "y": cy,
                "button": button,
                "buttons": self._active_buttons,
                "clickCount": 1,
            },
        )
        if self.press_hold_sec > 0:
            time.sleep(self.press_hold_sec)
        return True

    def touch_move(self, contact: int, x: int, y: int, pressure: int) -> bool:
        cx, cy = self._to_css(x, y)
        self._last_css_x, self._last_css_y = cx, cy
        if self._x11_input is not None:
            ix, iy = int(round(cx)), int(round(cy))
            self._x11_input.move(ix, iy)
            self._last_x11_x, self._last_x11_y = ix, iy
            return True

        button, _ = CONTACT_TO_BUTTON.get(int(contact), ("left", 1))
        self._notify_shell_expect(cx, cy)
        self._send_cdp(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseMoved",
                "x": cx,
                "y": cy,
                "button": button if self._active_buttons else "none",
                "buttons": self._active_buttons,
            },
        )
        return True

    def touch_up(self, contact: int) -> bool:
        if self._x11_input is not None:
            btn = CONTACT_TO_X11_BUTTON.get(int(contact), 1)
            self._x11_input.button(btn, False)
            return True

        button, mask = CONTACT_TO_BUTTON.get(int(contact), ("left", 1))
        self._active_buttons &= ~mask
        self._notify_shell_expect(self._last_css_x, self._last_css_y)
        self._send_cdp(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseReleased",
                "x": self._last_css_x,
                "y": self._last_css_y,
                "button": button,
                "buttons": self._active_buttons,
                "clickCount": 1,
            },
        )
        return True

    def click(self, x: int, y: int) -> bool:
        self.touch_down(0, x, y, 1)
        time.sleep(0.05)
        self.touch_up(0)
        return True

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int) -> bool:
        steps = max(2, int(duration / 30))
        self.touch_down(0, x1, y1, 1)
        for i in range(1, steps + 1):
            t = i / steps
            self.touch_move(0, int(round(x1 + (x2 - x1) * t)), int(round(y1 + (y2 - y1) * t)), 1)
            time.sleep(max(0.01, (duration / 1000.0) / steps))
        self.touch_up(0)
        return True

    def scroll(self, dx: int, dy: int) -> bool:
        if self._x11_input is not None:
            self._x11_input.move(int(round(self._last_css_x)), int(round(self._last_css_y)))
            time.sleep(0.02)
            # Windows WHEEL_DELTA 负值向下滚(X11 button 5)，正值向上滚(X11 button 4)
            btn = 5 if int(dy) < 0 else 4
            notches = max(1, min(10, abs(int(dy)) // 120 or 1))
            for _ in range(notches):
                self._x11_input.button(btn, True)
                time.sleep(0.02)
                self._x11_input.button(btn, False)
                time.sleep(0.03)
            return True

        # Windows WHEEL_DELTA 负值向下滚；CDP mouseWheel deltaY 正值向下滚
        self._notify_shell_expect(self._last_css_x, self._last_css_y)
        self._send_cdp(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseWheel",
                "x": self._last_css_x,
                "y": self._last_css_y,
                "deltaX": int(-dx),
                "deltaY": int(-dy),
            },
        )
        return True

    def _resolve_key(self, keycode: int) -> tuple[str, str, int]:
        vk = int(keycode)
        if vk in VK_TO_CDP_KEY:
            return VK_TO_CDP_KEY[vk]
        ch = chr(vk) if 32 <= vk <= 126 else ""
        return ch, f"Key{ch.upper()}" if ch else "", vk

    def key_down(self, keycode: int) -> bool:
        vk = int(keycode)
        key_str, code_str, native_vk = self._resolve_key(vk)
        mod_bit = VK_TO_MODIFIER_BIT.get(vk, 0)
        if mod_bit:
            self._active_modifiers |= mod_bit
        self._notify_shell_expect()
        self._send_cdp(
            "Input.dispatchKeyEvent",
            {
                "type": "rawKeyDown",
                "modifiers": self._active_modifiers,
                "windowsVirtualKeyCode": native_vk,
                "nativeVirtualKeyCode": native_vk,
                "key": key_str,
                "code": code_str,
            },
        )
        return True

    def key_up(self, keycode: int) -> bool:
        vk = int(keycode)
        key_str, code_str, native_vk = self._resolve_key(vk)
        mod_bit = VK_TO_MODIFIER_BIT.get(vk, 0)
        if mod_bit:
            self._active_modifiers &= ~mod_bit
        self._send_cdp(
            "Input.dispatchKeyEvent",
            {
                "type": "keyUp",
                "modifiers": self._active_modifiers,
                "windowsVirtualKeyCode": native_vk,
                "nativeVirtualKeyCode": native_vk,
                "key": key_str,
                "code": code_str,
            },
        )
        return True

    def click_key(self, keycode: int) -> bool:
        self.key_down(keycode)
        time.sleep(0.05)
        self.key_up(keycode)
        return True

    def input_text(self, text: str) -> bool:
        self._notify_shell_expect()
        self._send_cdp("Input.insertText", {"text": str(text)})
        return True

    def start_app(self, intent: str) -> bool:
        if intent.startswith("http://") or intent.startswith("https://"):
            self._send_cdp("Page.navigate", {"url": intent})
        return True

    def stop_app(self, intent: str) -> bool:
        return True
