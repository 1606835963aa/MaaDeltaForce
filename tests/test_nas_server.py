from __future__ import annotations

import json
import math
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from cdp_controller import CdpCloudController
from server.scheduler import ALL_ACCOUNT_STATES, NasScheduler
from server.web_app import WebConsoleServer


def _make_bare_scheduler(tmp_dir: Path) -> NasScheduler:
    """构造不启动后台线程的 NasScheduler 实例，用于纯逻辑确定性测试。"""
    sched = NasScheduler.__new__(NasScheduler)
    sched.data_dir = tmp_dir
    sched.config_dir = tmp_dir / "config"
    sched.config_dir.mkdir(parents=True, exist_ok=True)
    sched.settings_path = tmp_dir / "web_settings.json"
    sched.state_path = tmp_dir / "web_state.json"
    sched.handoff_path = tmp_dir / "sleep_handoff.json"
    sched.preview_path = tmp_dir / "latest_preview.jpg"
    sched.run_timeout_sec = 1080.0
    sched._lock = threading.RLock()
    sched._wakeup_event = threading.Event()
    sched._shutdown_event = threading.Event()
    sched._logs = __import__("collections").deque(maxlen=400)
    sched._log_seq = 0
    sched.settings = dict(NasScheduler.DEFAULT_SETTINGS)
    sched.loop_enabled = False
    sched.paused = False
    sched.pause_reason = ""
    sched.next_wake_ts = 0.0
    sched.cycle_idx = 0
    sched.status = "idle"
    sched.status_note = "待命"
    sched.last_run_at = ""
    sched.last_run_result = ""
    sched.consecutive_errors = 0
    sched._one_shot_requested = False
    sched._runner_proc = None
    sched._vnc_deadline_ts = 0.0
    sched._account_phase = "offline"
    sched._account_cooldown_until = 0.0
    sched.browser = Mock()
    sched.browser.is_browser_running.return_value = False
    sched.browser.is_vnc_running.return_value = False
    sched.browser.vnc_port = 6080
    sched.log = lambda _msg: None  # type: ignore[assignment]
    return sched


class NasSchedulerAndWebTests(unittest.TestCase):
    def test_compute_wake_ts_from_benches_cases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sched = _make_bare_scheduler(Path(td))
            now = 1_700_000_000.0
            bench_file = sched.config_dir / "bench_state.json"

            # 1. 无缓存文件 -> 立即上号 (0.0)
            self.assertEqual(sched._compute_wake_ts_from_benches(now), 0.0)

            # 2. 四台均在制造中且最早完工在未来 -> earliest + 30 - wake_lead(150)
            bench_file.write_text(
                json.dumps(
                    {
                        "updated_at": datetime.fromtimestamp(now - 60).astimezone().isoformat(timespec="seconds"),
                        "benches": {
                            "tech": {"status": "crafting", "finish_ts": now + 3600},
                            "work": {"status": "crafting", "finish_ts": now + 7200},
                            "medical": {"status": "crafting", "finish_ts": now + 7200},
                            "armor": {"status": "crafting", "finish_ts": now + 7200},
                        },
                    }
                ),
                encoding="utf-8",
            )
            with patch(
                "server.scheduler.load_user_config",
                return_value={"cloud_wake_lead_seconds": 150, "stash_full_retry_interval": 1800},
            ):
                wake = sched._compute_wake_ts_from_benches(now)
                self.assertAlmostEqual(wake, now + 3600 + 30 - 150, delta=1.0)

                # 3. 任一台空闲 -> 0.0
                bench_file.write_text(
                    json.dumps(
                        {
                            "benches": {
                                "tech": {"status": "idle", "finish_ts": 0},
                                "work": {"status": "crafting", "finish_ts": now + 7200},
                                "medical": {"status": "crafting", "finish_ts": now + 7200},
                                "armor": {"status": "crafting", "finish_ts": now + 7200},
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                self.assertEqual(sched._compute_wake_ts_from_benches(now), 0.0)

                # 4. 任一台临近完工（不足 wake_lead）-> 0.0
                bench_file.write_text(
                    json.dumps(
                        {
                            "benches": {
                                "tech": {"status": "crafting", "finish_ts": now + 90},
                                "work": {"status": "crafting", "finish_ts": now + 7200},
                                "medical": {"status": "crafting", "finish_ts": now + 7200},
                                "armor": {"status": "crafting", "finish_ts": now + 7200},
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                self.assertEqual(sched._compute_wake_ts_from_benches(now), 0.0)

                # 5. 一台满仓 + 其余制造中 -> 取 min(最早完工唤醒, updated_at + stash_full_retry)
                bench_file.write_text(
                    json.dumps(
                        {
                            "updated_at": datetime.fromtimestamp(now - 100).astimezone().isoformat(timespec="seconds"),
                            "benches": {
                                "tech": {"status": "stash_full", "finish_ts": 0},
                                "work": {"status": "crafting", "finish_ts": now + 7200},
                                "medical": {"status": "crafting", "finish_ts": now + 7200},
                                "armor": {"status": "crafting", "finish_ts": now + 7200},
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                wake_stash = sched._compute_wake_ts_from_benches(now)
                self.assertAlmostEqual(wake_stash, (now - 100) + 1800, delta=2.0)

    def test_start_loop_and_resume_reuse_cached_countdown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sched = _make_bare_scheduler(Path(td))
            now = time.time()
            (sched.config_dir / "bench_state.json").write_text(
                json.dumps(
                    {
                        "benches": {
                            "tech": {"status": "crafting", "finish_ts": now + 4000},
                            "work": {"status": "crafting", "finish_ts": now + 6000},
                            "medical": {"status": "crafting", "finish_ts": now + 6000},
                            "armor": {"status": "crafting", "finish_ts": now + 6000},
                        }
                    }
                ),
                encoding="utf-8",
            )
            with patch("server.scheduler.load_user_config", return_value={"cloud_wake_lead_seconds": 150}):
                sched.start_loop()
                self.assertTrue(sched.loop_enabled)
                self.assertEqual(sched.status, "sleeping")
                self.assertGreater(sched.next_wake_ts, now + 3500)

                # 模拟暂停后重置 next_wake_ts，再 resume 应同样复用缓存而不重复上号
                sched.paused = True
                sched.status = "paused"
                sched.next_wake_ts = 0.0
                sched.resume()
                self.assertEqual(sched.status, "sleeping")
                self.assertGreater(sched.next_wake_ts, now + 3500)

    def test_account_status_state_machine_covers_all_states(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sched = _make_bare_scheduler(Path(td))
            now = 1_700_000_000.0
            observed: set[str] = set()

            s = sched._get_account_status_locked(now, browser_running=False, vnc_running=False)
            observed.add(s["state"])
            self.assertEqual(s["state"], "offline")
            self.assertFalse(s["online"])

            for phase in ("launching", "in_game", "exiting"):
                sched._account_phase = phase  # type: ignore[assignment]
                s = sched._get_account_status_locked(now, browser_running=True, vnc_running=False)
                observed.add(s["state"])
                self.assertEqual(s["state"], phase)
                self.assertTrue(s["online"])

            s = sched._get_account_status_locked(now, browser_running=True, vnc_running=True)
            observed.add(s["state"])
            self.assertEqual(s["state"], "login_desk")
            self.assertFalse(s["online"])

            sched._account_phase = "cooldown"
            sched._account_cooldown_until = now + 120.0
            s = sched._get_account_status_locked(now, browser_running=False, vnc_running=False)
            observed.add(s["state"])
            self.assertEqual(s["state"], "cooldown")
            self.assertFalse(s["online"])
            self.assertEqual(s["cooldown_sec"], 120)

            # 冷却结束后自动恢复 offline
            s_after = sched._get_account_status_locked(now + 181.0, browser_running=False, vnc_running=False)
            self.assertEqual(s_after["state"], "offline")
            self.assertEqual(sched._account_phase, "offline")
            self.assertEqual(observed, set(ALL_ACCOUNT_STATES))

    def test_cdp_x11_outside_approach_and_pointer_lock_guard_order(self) -> None:
        ctrl = CdpCloudController.__new__(CdpCloudController)
        ctrl._handle = None
        ctrl._own = False
        ctrl._raw_w, ctrl._raw_h = 1280, 720
        ctrl._css_w, ctrl._css_h = 1280.0, 720.0
        ctrl._last_css_x, ctrl._last_css_y = 124.0, 652.0
        ctrl._last_x11_x, ctrl._last_x11_y = 144, 623  # 距目标 (124, 652) 仅 ~35px (< 160px)
        ctrl.hover_delay_sec = 0.0
        ctrl.press_hold_sec = 0.0

        events: list[tuple] = []

        class _FakeX11:
            def move(self, x: int, y: int) -> None:
                events.append(("move", x, y))

            def button(self, btn: int, down: bool) -> None:
                events.append(("button", btn, down))

        ctrl._x11_input = _FakeX11()  # type: ignore[assignment]
        ctrl._notify_shell_expect = lambda x=None, y=None: events.append(("expect", x, y))  # type: ignore[assignment]

        with patch("cdp_controller.time.sleep"):
            self.assertTrue(ctrl.touch_down(0, 124, 652, 1))

        # 必须先移出 >= 160px，再移入 (124, 652)，再登记 __maaShellExpect，最后才按下鼠标左键
        self.assertEqual(len(events), 4)
        self.assertEqual(events[0][0], "move")
        approach_dist = math.hypot(events[0][1] - 124, events[0][2] - 652)
        self.assertGreaterEqual(approach_dist, 160.0)
        self.assertEqual(events[1], ("move", 124, 652))
        self.assertEqual(events[2], ("expect", 124, 652))
        self.assertEqual(events[3], ("button", 1, True))

        # scroll 前应先对齐 X11 光标位置
        events.clear()
        with patch("cdp_controller.time.sleep"):
            self.assertTrue(ctrl.scroll(0, -120))
        self.assertEqual(events[0], ("move", 124, 652))
        self.assertEqual(events[1], ("button", 5, True))
        self.assertEqual(events[2], ("button", 5, False))

    def test_web_console_http_contract_and_auth(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sched = _make_bare_scheduler(Path(td))
            server = WebConsoleServer(("127.0.0.1", 0), sched, password="test-secret-pw")
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                # 1. /healthz 无需鉴权
                with opener.open(f"http://127.0.0.1:{port}/healthz", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(json.loads(resp.read().decode("utf-8")), {"ok": True})

                # 2. /api/status 未鉴权返回 401
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(f"http://127.0.0.1:{port}/api/status", timeout=5)
                self.assertEqual(ctx.exception.code, 401)

                # 3. Bearer 鉴权通过并返回完整 account_* 状态字段
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/status",
                    headers={"Authorization": "Bearer test-secret-pw"},
                )
                with opener.open(req, timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                st = payload["state"]
                for key in ("account_online", "account_state", "account_label", "account_note", "account_cooldown_sec"):
                    self.assertIn(key, st)
                self.assertEqual(st["account_state"], "offline")
                self.assertFalse(st["account_online"])

                # 4. POST /api/action -> pause 生效
                act_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/action",
                    data=json.dumps({"action": "pause"}).encode("utf-8"),
                    headers={
                        "Authorization": "Bearer test-secret-pw",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with opener.open(act_req, timeout=5) as resp:
                    res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(res["ok"])
                self.assertTrue(sched.paused)
            finally:
                server.shutdown()
                server.server_close()

    def test_harvest_watchdog_kills_stalled_runner_and_reclaims_browser(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sched = _make_bare_scheduler(Path(td))
            sched.loop_enabled = True
            sched.run_timeout_sec = 0.25
            sched.browser.cdp_port = 9229
            sched.browser.display = ":99"

            killed = threading.Event()

            class _StalledProc:
                def __init__(self) -> None:
                    self._rc: int | None = None
                    self.stdout = self._iter_lines()

                def _iter_lines(self):
                    yield "[Runner] started\n"
                    killed.wait(timeout=3.0)

                def poll(self) -> int | None:
                    return self._rc

                def terminate(self) -> None:
                    self._rc = -15
                    killed.set()

                def kill(self) -> None:
                    self._rc = -9
                    killed.set()

                def wait(self, timeout: float | None = None) -> int:
                    killed.wait(timeout=timeout or 3.0)
                    return self._rc if self._rc is not None else -15

            fake_proc = _StalledProc()
            with patch("server.scheduler.subprocess.Popen", return_value=fake_proc):
                sched._execute_harvest(is_loop_cycle=True)

            self.assertTrue(killed.is_set())
            sched.browser.stop_all.assert_called_once()
            self.assertEqual(sched.status, "sleeping")
            self.assertEqual(sched.consecutive_errors, 1)
            self.assertIn("超时", sched.status_note)
            self.assertEqual(sched._account_phase, "cooldown")


if __name__ == "__main__":
    unittest.main()
