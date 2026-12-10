from __future__ import annotations

import collections
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, TypedDict, get_args

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedSeq

from agent.craft_service import DEPARTMENTS, USER_CONFIG_PATH, load_user_config
from agent.profit_service import fetch_best_hourly_plan, load_cached_profit_plan
from server.browser_manager import LinuxBrowserManager

PROJECT_ROOT = Path(__file__).resolve().parent.parent

SchedulerStatus = Literal[
    "idle",
    "sleeping",
    "running",
    "paused",
    "quiet_hours",
    "login_desk",
    "login_required",
    "security_blocked",
]
AccountState = Literal[
    "offline",
    "launching",
    "in_game",
    "exiting",
    "login_desk",
    "cooldown",
]
ALL_SCHEDULER_STATUSES: tuple[str, ...] = get_args(SchedulerStatus)
ALL_ACCOUNT_STATES: tuple[str, ...] = get_args(AccountState)


class AccountStatusInfo(TypedDict):
    online: bool
    state: AccountState
    label: str
    note: str
    cooldown_sec: int


def _resolve_data_dir() -> Path:
    env_dir = os.environ.get("DFM_DATA_DIR", "").strip()
    if env_dir:
        p = Path(env_dir)
    else:
        p = PROJECT_ROOT / "data"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _read_cgroup_memory_mb() -> float | None:
    """读取容器实际工作集内存（剔除 Linux 内核可随时回收的 inactive_file 页缓存，与 Kubernetes/cAdvisor 口径一致）。"""
    cur_path = Path("/sys/fs/cgroup/memory.current")
    stat_path = Path("/sys/fs/cgroup/memory.stat")
    try:
        if cur_path.is_file():
            total = int(cur_path.read_text(encoding="utf-8").strip())
            reclaimable = 0
            if stat_path.is_file():
                for line in stat_path.read_text(encoding="utf-8").splitlines():
                    if line.startswith("inactive_file ") or line.startswith("file "):
                        parts = line.split()
                        if len(parts) == 2 and parts[0] == "file":
                            reclaimable = int(parts[1])
                            break
            used = max(0, total - reclaimable)
            return round(used / (1024 * 1024), 1)
    except Exception:
        pass
    try:
        v1 = Path("/sys/fs/cgroup/memory/memory.usage_in_bytes")
        if v1.is_file():
            val = int(v1.read_text(encoding="utf-8").strip())
            if val > 0:
                return round(val / (1024 * 1024), 1)
    except Exception:
        pass
    return None


def _read_self_rss_mb() -> float:
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                kb = int(line.split()[1])
                return round(kb / 1024.0, 1)
    except Exception:
        pass
    return 0.0


def _read_json_safe(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _in_quiet_hours(now_dt: datetime, start_hhmm: str, end_hhmm: str) -> bool:
    try:
        sh, sm = (int(x) for x in start_hhmm.strip().split(":", 1))
        eh, em = (int(x) for x in end_hhmm.strip().split(":", 1))
    except Exception:
        return False
    cur = now_dt.hour * 60 + now_dt.minute
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    if start_m == end_m:
        return False
    if start_m < end_m:
        return start_m <= cur < end_m
    return cur >= start_m or cur < end_m


class NasScheduler:
    """
    NAS / Linux 服务器常驻极简调度器：
    - 常驻进程仅保留状态机与 HTTP 控制台（待机内存 < 50 MB）
    - 仅在到达收菜时间时拉起 Chromium + maa_runner 子进程，本轮完成后立刻销毁全部子进程释放内存
    - 支持一键暂停（防自己游玩顶号）、免打扰时段、单次收菜、按需开关 noVNC 扫码登录桌面
    """

    DEFAULT_SETTINGS: dict[str, Any] = {
        "mode": "profit",  # profit | static
        "profit_level": "all",  # all | 1 | 2 | 3
        "quiet_hours_enabled": False,
        "quiet_start": "20:00",
        "quiet_end": "23:59",
        "vnc_auto_close_minutes": 15,
        "cdp_screenshot_format": "jpeg",
        "auto_resume_on_boot": True,
    }

    def __init__(self) -> None:
        self.data_dir = _resolve_data_dir()
        self.config_dir = PROJECT_ROOT / "config"
        self.config_dir.mkdir(parents=True, exist_ok=True)

        self.settings_path = self.data_dir / "web_settings.json"
        self.state_path = self.data_dir / "web_state.json"
        self.handoff_path = self.data_dir / "sleep_handoff.json"
        self.preview_path = self.data_dir / "latest_preview.jpg"
        try:
            self.run_timeout_sec: float = max(60.0, float(os.environ.get("MAA_RUN_TIMEOUT_SEC", "1080") or "1080"))
        except ValueError:
            self.run_timeout_sec = 1080.0

        self._lock = threading.RLock()
        self._wakeup_event = threading.Event()
        self._shutdown_event = threading.Event()

        self._logs: collections.deque[dict[str, Any]] = collections.deque(maxlen=400)
        self._log_seq = 0

        self.settings = self._load_settings()
        saved_state = _read_json_safe(self.state_path)

        self.loop_enabled: bool = bool(
            saved_state.get("loop_enabled", False) and self.settings.get("auto_resume_on_boot", True)
        )
        self.paused: bool = bool(saved_state.get("paused", False))
        self.pause_reason: str = str(saved_state.get("pause_reason") or "")
        self.next_wake_ts: float = float(saved_state.get("next_wake_ts") or 0.0)
        self.cycle_idx: int = int(saved_state.get("cycle_idx") or 0)
        self.status: SchedulerStatus = "paused" if self.paused else ("sleeping" if self.loop_enabled else "idle")
        self.status_note: str = self.pause_reason if self.paused else ("等待下次收菜" if self.loop_enabled else "待命")
        self.last_run_at: str = str(saved_state.get("last_run_at") or "")
        self.last_run_result: str = str(saved_state.get("last_run_result") or "")
        self.consecutive_errors: int = 0

        self._one_shot_requested: bool = False
        self._runner_proc: subprocess.Popen | None = None
        self._vnc_deadline_ts: float = 0.0
        self._account_phase: AccountState = "offline"
        self._account_cooldown_until: float = 0.0

        self.browser = LinuxBrowserManager(
            profile_dir=self.data_dir / "chrome-profile",
            display=os.environ.get("DISPLAY", ":99") or ":99",
            cdp_port=int(os.environ.get("DFM_CDP_PORT", "9229")),
            vnc_port=int(os.environ.get("DFM_VNC_PORT", "6080")),
            log_fn=self.log,
        )

        self._thread = threading.Thread(target=self._main_loop, name="nas-scheduler", daemon=True)
        self._thread.start()
        self.log("[Server] MaaDeltaForce NAS 调度引擎已就绪（待机低内存模式）")

    # ---------- 日志 & 持久化 ----------

    def log(self, message: str) -> None:
        text = str(message).rstrip()
        if not text:
            return
        ts = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self._log_seq += 1
            self._logs.append({"id": self._log_seq, "ts": ts, "msg": text})
        print(f"[{ts}] {text}", flush=True)

    def get_logs(self, since_id: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            return [entry for entry in self._logs if entry["id"] > since_id]

    def _load_settings(self) -> dict[str, Any]:
        merged = dict(self.DEFAULT_SETTINGS)
        raw = _read_json_safe(self.settings_path)
        for k, v in raw.items():
            if k in merged:
                merged[k] = v
        return merged

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            for k, v in patch.items():
                if k in self.DEFAULT_SETTINGS:
                    self.settings[k] = v
            _write_json_atomic(self.settings_path, self.settings)
            self._wakeup_event.set()
            self.log("[Server] 已更新控制台设置")
            return dict(self.settings)

    def _persist_state(self) -> None:
        with self._lock:
            payload = {
                "loop_enabled": self.loop_enabled,
                "paused": self.paused,
                "pause_reason": self.pause_reason,
                "next_wake_ts": round(self.next_wake_ts, 2),
                "cycle_idx": self.cycle_idx,
                "last_run_at": self.last_run_at,
                "last_run_result": self.last_run_result,
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            }
        try:
            _write_json_atomic(self.state_path, payload)
        except Exception:
            pass

    def _send_webhook(self, title: str, content: str) -> None:
        try:
            user_cfg = load_user_config()
            url = str(user_cfg.get("notify_webhook_url") or "").strip()
            if not url:
                return
            if "feishu.cn" in url or "larksuite.com" in url:
                body = {"msg_type": "text", "content": {"text": f"[MaaDeltaForce NAS] {title}\n{content}"}}
            elif "dingtalk.com" in url:
                body = {"msgtype": "text", "text": {"content": f"[MaaDeltaForce NAS] {title}\n{content}"}}
            else:
                body = {"title": title, "content": content, "source": "MaaDeltaForce-NAS"}
            req = urllib.request.Request(
                url,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=8).read()
        except Exception as exc:
            self.log(f"[Notify] Webhook 推送失败（忽略）: {exc}")

    # ---------- 用户控制动作 ----------

    def _stop_active_runner(self) -> None:
        proc = self._runner_proc
        if proc is None or proc.poll() is not None:
            return
        self.log("[Server] 正在中止当前收菜进程...")
        try:
            proc.send_signal(signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            time.sleep(0.15)
        if proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass

    def pause(self, reason: str = "手动暂停（防游玩顶号）") -> None:
        with self._lock:
            self.paused = True
            self.pause_reason = reason
            self._one_shot_requested = False
            self.status = "paused"
            self.status_note = reason
            self._persist_state()
        self._stop_active_runner()
        if not self.browser.is_vnc_running():
            self.browser.stop_all()
        self._wakeup_event.set()
        self.log(f"[Server] ⏸ 已暂停自动收菜：{reason}（你可以安心上号游玩）")

    def _compute_wake_ts_from_benches(self, now: float | None = None) -> float:
        """
        根据本地缓存的 config/bench_state.json 推算下次唤醒时间戳：
        - 4 个工作台记录齐全且全部处于制造中（或满仓跳过），且最早唤醒时间仍在未来 -> 直接复用，无需重复上号
        - 任意工作台空闲 / 已完成 / 已到期 / 记录不全 -> 返回 0.0（立即上号处理）
        """
        cur = time.time() if now is None else float(now)
        bench_raw = _read_json_safe(self.config_dir / "bench_state.json")
        benches = bench_raw.get("benches") if isinstance(bench_raw, dict) else None
        if not isinstance(benches, dict):
            return 0.0

        try:
            user_cfg = load_user_config()
        except Exception:
            user_cfg = {}
        wake_lead = max(30, int(user_cfg.get("cloud_wake_lead_seconds") or 150))
        stash_retry = max(60, int(user_cfg.get("stash_full_retry_interval") or 1800))

        finish_times: list[float] = []
        has_stash_full = False
        for dep in DEPARTMENTS:
            item = benches.get(dep)
            if not isinstance(item, dict):
                return 0.0
            st = str(item.get("status") or "")
            if st == "crafting":
                ft = float(item.get("finish_ts") or 0.0)
                if ft <= cur:
                    return 0.0
                finish_times.append(ft)
            elif st == "stash_full":
                has_stash_full = True
            else:
                return 0.0

        candidates: list[float] = []
        if finish_times:
            candidates.append(min(finish_times) + 30.0 - float(wake_lead))
        if has_stash_full:
            updated_ts = 0.0
            upd_str = str(bench_raw.get("updated_at") or "").strip()
            if upd_str:
                try:
                    updated_ts = datetime.fromisoformat(upd_str).timestamp()
                except Exception:
                    updated_ts = 0.0
            if updated_ts > 0.0:
                candidates.append(updated_ts + float(stash_retry))
            elif not finish_times:
                return 0.0

        if not candidates:
            return 0.0
        target_wake = min(candidates)
        return target_wake if target_wake > cur + 30.0 else 0.0

    def _get_account_status_locked(self, now: float, *, browser_running: bool, vnc_running: bool) -> AccountStatusInfo:
        if vnc_running:
            return {
                "online": False,
                "state": "login_desk",
                "label": "扫码桌面开启（未自动上号）",
                "note": "仅打开了 START 网页供扫码，未自动启动游戏",
                "cooldown_sec": 0,
            }
        if browser_running or self.status == "running":
            if self._account_phase == "launching":
                return {
                    "online": True,
                    "state": "launching",
                    "label": "正在拉起云游戏（即将上号）",
                    "note": "正在启动浏览器并连接腾讯 START，此时请勿在电脑/手机顶号",
                    "cooldown_sec": 0,
                }
            if self._account_phase == "exiting":
                return {
                    "online": True,
                    "state": "exiting",
                    "label": "正在退游释放账号...",
                    "note": "本轮收菜已完成，正在执行优雅退游，马上释放账号",
                    "cooldown_sec": 0,
                }
            return {
                "online": True,
                "state": "in_game",
                "label": "后端已上号（云游戏运行中）",
                "note": "NAS 正在云游戏内执行收菜，此时自己上号会互相顶号（可点「暂停防顶号」中止）",
                "cooldown_sec": 0,
            }
        if self._account_phase == "cooldown" and self._account_cooldown_until > now:
            rem = max(1, int(self._account_cooldown_until - now))
            return {
                "online": False,
                "state": "cooldown",
                "label": "后端已关 · 云端残留释放中",
                "note": f"上次为中途强退，本地浏览器已释放；云端会话最长残留约 {rem} 秒（现在自玩会直接顶掉云端）",
                "cooldown_sec": rem,
            }
        self._account_phase = "offline"
        self._account_cooldown_until = 0.0
        return {
            "online": False,
            "state": "offline",
            "label": "后端未上号（可安心自玩）",
            "note": "当前无云游戏进程，不会占用你的游戏账号",
            "cooldown_sec": 0,
        }

    def resume(self) -> None:
        now = time.time()
        reused_wake_ts = 0.0
        with self._lock:
            self.paused = False
            self.pause_reason = ""
            self.consecutive_errors = 0
            if self.loop_enabled and self.next_wake_ts <= now:
                cached_wake = self._compute_wake_ts_from_benches(now)
                if cached_wake > now:
                    self.next_wake_ts = cached_wake
                    reused_wake_ts = cached_wake
            if self.status in ("paused", "login_required", "security_blocked"):
                self.status = "sleeping" if self.loop_enabled else "idle"
                if reused_wake_ts > 0:
                    wake_str = datetime.fromtimestamp(reused_wake_ts).strftime("%H:%M:%S")
                    self.status_note = f"已恢复调度并复用缓存倒计时，{wake_str} 自动唤醒"
                else:
                    self.status_note = "已恢复自动调度" if self.loop_enabled else "待命"
            self._persist_state()
        self._wakeup_event.set()
        if reused_wake_ts > 0:
            wake_full = datetime.fromtimestamp(reused_wake_ts).strftime("%Y-%m-%d %H:%M:%S")
            self.log(f"[Server] ▶ 已恢复自动收菜调度（复用已保存倒计时，将于 {wake_full} 自动唤醒）")
        else:
            self.log("[Server] ▶ 已恢复自动收菜调度")

    def start_loop(self) -> None:
        now = time.time()
        reused_wake_ts = 0.0
        with self._lock:
            self.loop_enabled = True
            self.paused = False
            self.pause_reason = ""
            self.consecutive_errors = 0
            if self.next_wake_ts <= now:
                cached_wake = self._compute_wake_ts_from_benches(now)
                if cached_wake > now:
                    self.next_wake_ts = cached_wake
                    reused_wake_ts = cached_wake
                else:
                    self.next_wake_ts = 0.0
            else:
                reused_wake_ts = self.next_wake_ts
            self.status = "sleeping"
            if reused_wake_ts > 0:
                wake_str = datetime.fromtimestamp(reused_wake_ts).strftime("%H:%M:%S")
                self.status_note = f"已复用缓存倒计时，{wake_str} 自动唤醒（如手动改过制造台请点「立即收一次」）"
            else:
                self.status_note = "无人值守循环已开启"
            self._persist_state()
        self._wakeup_event.set()
        if reused_wake_ts > 0:
            wake_full = datetime.fromtimestamp(reused_wake_ts).strftime("%Y-%m-%d %H:%M:%S")
            self.log(f"[Server] 🚀 已开启无人值守循环（复用已保存倒计时，无需重复上号，将于 {wake_full} 自动唤醒）")
        else:
            self.log("[Server] 🚀 已开启无人值守循环")

    def stop_loop(self) -> None:
        with self._lock:
            self.loop_enabled = False
            self._one_shot_requested = False
            self.next_wake_ts = 0.0
            self.status = "paused" if self.paused else "idle"
            self.status_note = "循环已停止"
            self._persist_state()
        self._stop_active_runner()
        if not self.browser.is_vnc_running():
            self.browser.stop_all()
        self._wakeup_event.set()
        self.log("[Server] ⏹ 已停止无人值守循环并回收全部工作进程")

    def run_once(self) -> tuple[bool, str]:
        with self._lock:
            if self.status == "running":
                return False, "当前已有收菜任务正在运行中"
            if self.browser.is_vnc_running():
                return False, "请先关闭扫码登录桌面后再触发收菜"
            self.paused = False
            self.pause_reason = ""
            self._one_shot_requested = True
            self._persist_state()
        self._wakeup_event.set()
        self.log("[Server] ⚡ 已提交单次收菜并制造任务")
        return True, "已开始执行单次收菜"

    def open_login_desktop(self) -> tuple[bool, str]:
        self._stop_active_runner()
        with self._lock:
            self.status = "login_desk"
            self.status_note = "扫码登录桌面运行中（扫码完成请及时关闭以释放内存）"
            minutes = max(3, int(self.settings.get("vnc_auto_close_minutes", 15) or 15))
            self._vnc_deadline_ts = time.time() + minutes * 60
        try:
            self.browser.start_vnc()
            # 异步或同步拉起浏览器供用户扫码
            threading.Thread(
                target=self._launch_login_browser_bg,
                name="login-browser-boot",
                daemon=True,
            ).start()
            return True, f"扫码登录桌面已开启（将在 {minutes} 分钟后自动关闭释放内存）"
        except Exception as exc:
            self.browser.stop_all()
            with self._lock:
                self.status = "idle"
                self.status_note = f"启动登录桌面失败: {exc}"
            return False, str(exc)

    def _launch_login_browser_bg(self) -> None:
        try:
            self.browser.start_browser(for_login=True)
            self.log("[Server] ✅ 扫码浏览器已就绪，请在 noVNC 页面完成腾讯 START 扫码登录，完成后点击「关闭登录桌面」")
        except Exception as exc:
            self.log(f"[Server] ❌ 登录浏览器启动失败: {exc}")

    def close_login_desktop(self) -> tuple[bool, str]:
        self.browser.stop_all()
        with self._lock:
            self._vnc_deadline_ts = 0.0
            if self.status in ("login_desk", "login_required", "security_blocked"):
                if self.paused:
                    self.status = "paused"
                    self.status_note = self.pause_reason or "已暂停"
                elif self.loop_enabled:
                    self.status = "sleeping"
                    self.status_note = "登录完成，等待调度唤醒"
                    self.next_wake_ts = 0.0
                else:
                    self.status = "idle"
                    self.status_note = "已关闭登录桌面，当前低内存待命"
            self._persist_state()
        self._wakeup_event.set()
        self.log("[Server] 🔒 登录桌面已关闭，登录态已持久化，浏览器内存已全部释放")
        return True, "登录桌面已关闭并释放内存"

    def refresh_profits_now(self) -> tuple[bool, Any]:
        try:
            level = str(self.settings.get("profit_level") or "all")
            plan = fetch_best_hourly_plan(level=level, top_n=5)
            self.log("[ProfitPlan] 已手动刷新最新特勤处时薪收益方案")
            return True, plan
        except Exception as exc:
            self.log(f"[ProfitPlan] 刷新行情失败: {exc}")
            return False, str(exc)

    # ---------- 核心调度循环 ----------

    def _main_loop(self) -> None:
        while not self._shutdown_event.is_set():
            try:
                self._tick()
            except Exception as exc:
                self.log(f"[Server] 调度器异常: {exc}")
                time.sleep(5)
            self._wakeup_event.wait(timeout=2.0)
            self._wakeup_event.clear()

    def _tick(self) -> None:
        now = time.time()

        # 1. 自动关闭忘记关掉的扫码登录桌面（防长时间占内存）
        if self.browser.is_vnc_running():
            if self._vnc_deadline_ts > 0 and now >= self._vnc_deadline_ts:
                self.log("[Server] ⏰ 扫码登录桌面已达自动超时时间，自动关闭以释放 NAS 内存")
                self.close_login_desktop()
            return

        with self._lock:
            one_shot = self._one_shot_requested
            if one_shot:
                self._one_shot_requested = False
            loop_on = self.loop_enabled
            is_paused = self.paused
            cur_status = self.status
            wake_ts = self.next_wake_ts
            q_enabled = bool(self.settings.get("quiet_hours_enabled", False))
            q_start = str(self.settings.get("quiet_start") or "20:00")
            q_end = str(self.settings.get("quiet_end") or "23:59")

        if one_shot:
            self._execute_harvest(is_loop_cycle=False)
            return

        if is_paused:
            with self._lock:
                self.status = "paused"
            return

        if cur_status in ("login_required", "security_blocked"):
            return

        if not loop_on:
            with self._lock:
                if self.status not in ("idle", "paused"):
                    self.status = "idle"
                    self.status_note = "待命"
            return

        if q_enabled and _in_quiet_hours(datetime.now(), q_start, q_end):
            with self._lock:
                if self.status != "quiet_hours":
                    self.log(f"[Server] 🌙 进入免打扰防顶号时段 ({q_start} - {q_end})，暂停自动唤醒")
                self.status = "quiet_hours"
                self.status_note = f"免打扰时段 ({q_start} - {q_end})，不主动登录云游戏"
            return

        if wake_ts > now:
            with self._lock:
                self.status = "sleeping"
                rem = int(wake_ts - now)
                h, r = divmod(rem, 3600)
                m, s = divmod(r, 60)
                self.status_note = f"低内存休眠中，{h:02d}:{m:02d}:{s:02d} 后自动唤醒"
            return

        # 到点执行一轮收菜！
        self._execute_harvest(is_loop_cycle=True)

    def _execute_harvest(self, *, is_loop_cycle: bool) -> None:
        with self._lock:
            self.status = "running"
            self.status_note = "正在拉起云游戏并执行特勤处收菜..."
            mode = str(self.settings.get("mode") or "profit")
            level = str(self.settings.get("profit_level") or "all")
            fmt = str(self.settings.get("cdp_screenshot_format") or "jpeg")
            cycle_idx = self.cycle_idx

        if self.handoff_path.exists():
            try:
                self.handoff_path.unlink()
            except OSError:
                pass

        login_required_hit = False
        security_verify_hit = False
        entered_cloud_session = False
        clean_cloud_exit = False
        timed_out = False
        exit_code = -1
        watchdog: threading.Timer | None = None

        try:
            with self._lock:
                self._account_phase = "launching"
                self._account_cooldown_until = 0.0
            self.browser.start_browser(for_login=False)

            if self.paused or self._shutdown_event.is_set():
                return

            entered_cloud_session = True
            with self._lock:
                self._account_phase = "in_game"

            if is_loop_cycle:
                task_name = "BlackSiteProfitLoopEntry" if mode == "profit" else "BlackSiteCraftLoopEntry"
            else:
                task_name = "BlackSiteProfitCraftEntry" if mode == "profit" else "BlackSiteAutoCraftEntry"

            cmd = [
                sys.executable,
                "-u",
                str(PROJECT_ROOT / "maa_runner.py"),
                "--controller",
                "cdp",
                "--no-auto-launch",
                "--cdp-port",
                str(self.browser.cdp_port),
                "--cdp-screenshot-format",
                fmt,
                "--preview-path",
                str(self.preview_path),
                "--task",
                task_name,
                "--level",
                level,
                "--cycle-idx",
                str(cycle_idx),
                "--no-save-draw",
            ]
            if mode == "profit":
                cmd.append("--profit")
            if is_loop_cycle:
                cmd.extend(["--loop", "--exit-on-sleep-file", str(self.handoff_path)])
            else:
                cmd.append("--exit-cloud-on-finish")

            runner_env = dict(os.environ)
            runner_env["DISPLAY"] = self.browser.display
            runner_env.setdefault("DFM_X11_INPUT", "1")

            def _lower_priority() -> None:
                try:
                    os.nice(10)
                except Exception:
                    pass

            self.log(f"[Runner] 启动收菜子进程: task={task_name}, mode={mode}, level={level}")
            proc = subprocess.Popen(
                cmd,
                cwd=str(PROJECT_ROOT),
                env=runner_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                preexec_fn=_lower_priority if os.name != "nt" else None,
            )
            self._runner_proc = proc

            timeout_sec = float(getattr(self, "run_timeout_sec", 1080.0) or 1080.0)
            if timeout_sec > 0:

                def _on_run_timeout() -> None:
                    nonlocal timed_out
                    if proc.poll() is not None:
                        return
                    timed_out = True
                    self.log(
                        f"[Server] ⚠️ 单轮收菜超过 {int(timeout_sec)} 秒仍未结束（疑似卡死或云游戏断流），"
                        "强制终止本轮并回收全部内存！"
                    )
                    self._stop_active_runner()

                watchdog = threading.Timer(timeout_sec, _on_run_timeout)
                watchdog.daemon = True
                watchdog.start()

            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.rstrip()
                if not line:
                    continue
                self.log(line)
                if "尚未登录" in line or "CloudStartLoginRequired" in line:
                    login_required_hit = True
                    clean_cloud_exit = True
                if "安全验证" in line or "G.T.I. SECURITY" in line:
                    security_verify_hit = True
                if (
                    "正在优雅退出 START 云游戏" in line
                    or "自动退出云游戏以节省时长" in line
                    or "正在安全退出云游戏以节省时长" in line
                ):
                    with self._lock:
                        self._account_phase = "exiting"
                if (
                    "退出云游戏结果: succeeded=True" in line
                    or "已将外部调度交接指令 (close_shell_and_sleep)" in line
                    or "已将外部调度交接指令 (close_shell_and_stop)" in line
                ):
                    clean_cloud_exit = True

            exit_code = proc.wait()
        except Exception as exc:
            self.log(f"[Server] ❌ 收菜执行异常: {exc}")
        finally:
            if watchdog is not None:
                watchdog.cancel()
            self._runner_proc = None
            # 无论成功失败，本轮结束立刻关闭 Chromium 与 Xvfb，把内存压回 < 50 MB！
            if not self.browser.is_vnc_running():
                self.browser.stop_all()
            with self._lock:
                if self.browser.is_vnc_running():
                    self._account_phase = "login_desk"
                    self._account_cooldown_until = 0.0
                elif entered_cloud_session and not clean_cloud_exit:
                    self._account_phase = "cooldown"
                    self._account_cooldown_until = time.time() + 180.0
                else:
                    self._account_phase = "offline"
                    self._account_cooldown_until = 0.0

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        handoff = _read_json_safe(self.handoff_path)
        if self.handoff_path.exists():
            try:
                self.handoff_path.unlink()
            except OSError:
                pass

        with self._lock:
            self.last_run_at = now_str

            if self.paused:
                self.status = "paused"
                self.status_note = self.pause_reason or "已手动暂停"
                self.last_run_result = "手动中止（防顶号）"
                self._persist_state()
                return

            if login_required_hit:
                self.status = "login_required"
                self.status_note = "云游戏登录态已失效，请点击「打开扫码登录桌面」重新扫码"
                self.last_run_result = "需要重新扫码登录"
                self._persist_state()
                self._send_webhook("需要重新扫码登录", "START 云游戏登录态已失效，请打开 NAS 控制台进行扫码登录。")
                return

            if security_verify_hit or handoff.get("action") == "close_shell_and_stop":
                reason = str(handoff.get("reason") or "触发账号安全验证")
                self.status = "security_blocked"
                self.status_note = f"已安全停止：{reason}"
                self.last_run_result = f"安全验证中止: {reason}"
                self._persist_state()
                self._send_webhook("触发安全验证已自动停机", f"原因：{reason}，已关闭云游戏等待人工处理。")
                return

            if not is_loop_cycle:
                if timed_out:
                    self.last_run_result = f"单次收菜超时强停（>{int(self.run_timeout_sec)}s）"
                else:
                    self.last_run_result = "单次收菜完成" if exit_code == 0 else f"单次收菜异常退出 (code={exit_code})"
                if self.loop_enabled and exit_code == 0 and not timed_out:
                    synced_wake = self._compute_wake_ts_from_benches()
                    if synced_wake > time.time():
                        self.next_wake_ts = synced_wake
                self.status = "sleeping" if self.loop_enabled else "idle"
                self.status_note = self.last_run_result
                self._persist_state()
                return

            action = handoff.get("action")
            if action == "close_shell_and_sleep":
                sleep_sec = max(30, int(handoff.get("sleep_sec") or 600))
                self.cycle_idx = int(handoff.get("cycle_idx") or (cycle_idx + 1))
                self.consecutive_errors = 0
                self.next_wake_ts = time.time() + sleep_sec
                wake_dt = datetime.fromtimestamp(self.next_wake_ts)
                self.status = "sleeping"
                self.status_note = f"收菜完成，预计 {wake_dt.strftime('%H:%M:%S')} 自动唤醒"
                self.last_run_result = f"成功，休眠 {sleep_sec // 60} 分钟"
                self.log(f"[Server] ✅ 本轮收菜完成并已释放全部内存，下次唤醒: {wake_dt.strftime('%Y-%m-%d %H:%M:%S')}")
                self._persist_state()
                return

            # 异常退出或 rebind_shell_and_retry：退避重试，避免死循环狂烧 CPU
            self.consecutive_errors += 1
            if self.consecutive_errors >= 5:
                self.loop_enabled = False
                self.status = "idle"
                self.status_note = "连续 5 次执行失败，已自动停止循环，请查看日志"
                self.last_run_result = "连续失败已停机"
                self._persist_state()
                self._send_webhook("连续失败已自动停机", "连续 5 轮收菜异常，请打开 NAS 控制台查看日志与登录状态。")
                return

            backoff = min(900, 60 * self.consecutive_errors)
            self.next_wake_ts = time.time() + backoff
            self.status = "sleeping"
            reason_label = (
                f"单轮执行超时>{int(self.run_timeout_sec)}s已强停"
                if timed_out
                else str(handoff.get("reason") or f"exit={exit_code}")
            )
            self.status_note = f"本轮异常 ({reason_label})，{backoff} 秒后重试 ({self.consecutive_errors}/5)"
            self.last_run_result = f"超时强停，{backoff}s 后重试" if timed_out else f"异常，{backoff}s 后重试"
            self.log(f"[Server] ⚠️ {self.status_note}")
            self._persist_state()

    # ---------- 状态快照 ----------

    def get_status_snapshot(self) -> dict[str, Any]:
        now = time.time()
        bench_raw = _read_json_safe(self.config_dir / "bench_state.json")
        stash_alert = _read_json_safe(self.config_dir / "stash_alert.json")
        profit_plan = load_cached_profit_plan() or {}

        with self._lock:
            browser_running = self.browser.is_browser_running()
            vnc_running = self.browser.is_vnc_running()
            acct = self._get_account_status_locked(
                now, browser_running=browser_running, vnc_running=vnc_running
            )
            rem_wake = max(0, int(self.next_wake_ts - now)) if self.next_wake_ts > now else 0
            vnc_rem = max(0, int(self._vnc_deadline_ts - now)) if vnc_running and self._vnc_deadline_ts > now else 0
            state = {
                "status": self.status,
                "status_note": self.status_note,
                "loop_enabled": self.loop_enabled,
                "paused": self.paused,
                "pause_reason": self.pause_reason,
                "next_wake_ts": self.next_wake_ts,
                "next_wake_in_sec": rem_wake,
                "cycle_idx": self.cycle_idx,
                "last_run_at": self.last_run_at,
                "last_run_result": self.last_run_result,
                "browser_running": browser_running,
                "vnc_running": vnc_running,
                "account_online": acct["online"],
                "account_state": acct["state"],
                "account_label": acct["label"],
                "account_note": acct["note"],
                "account_cooldown_sec": acct["cooldown_sec"],
                "vnc_port": int(os.environ.get("DFM_VNC_PUBLIC_PORT") or self.browser.vnc_port),
                "vnc_public_url": os.environ.get("DFM_VNC_PUBLIC_URL", "").strip(),
                "vnc_auto_close_in_sec": vnc_rem,
                "has_preview": self.preview_path.is_file(),
                "preview_mtime": int(self.preview_path.stat().st_mtime) if self.preview_path.is_file() else 0,
            }
            settings = dict(self.settings)

        # 精简 profit_plan 供前端展示 Top 3
        top_profits: dict[str, list[dict[str, Any]]] = {}
        plans_map = profit_plan.get("departments") if isinstance(profit_plan, dict) else None
        if isinstance(plans_map, dict):
            for dep in DEPARTMENTS:
                items = plans_map.get(dep)
                if isinstance(items, list):
                    top_profits[dep] = items[:3]

        return {
            "server_ts": round(now, 2),
            "state": state,
            "settings": settings,
            "benches": bench_raw.get("benches") or {},
            "benches_updated_at": bench_raw.get("updated_at") or "",
            "stash_alert": stash_alert,
            "profit_updated_at": (
                (profit_plan.get("fetched_at") or profit_plan.get("generated_at_text") or "")
                if isinstance(profit_plan, dict)
                else ""
            ),
            "top_profits": top_profits,
            "metrics": {
                "container_mem_mb": _read_cgroup_memory_mb(),
                "controller_rss_mb": _read_self_rss_mb(),
            },
        }

    def get_user_config_data(self) -> dict[str, Any]:
        return load_user_config()

    def save_user_config_data(self, payload: dict[str, Any]) -> dict[str, Any]:
        ryaml = YAML()
        ryaml.indent(mapping=2, sequence=4, offset=2)
        ryaml.preserve_quotes = True
        ryaml.width = 120

        with USER_CONFIG_PATH.open("r", encoding="utf-8") as f:
            ucfg = ryaml.load(f)
        if ucfg is None:
            ucfg = {}

        allowed_scalars = (
            "auto_exit_cloud_on_wait",
            "cloud_exit_min_wait",
            "cloud_wake_lead_seconds",
            "cloud_keepalive_interval",
            "stash_full_retry_interval",
            "notify_webhook_url",
        )
        for key in allowed_scalars:
            if key in payload:
                ucfg[key] = payload[key]
        for dep in DEPARTMENTS:
            if dep in payload and isinstance(payload[dep], list):
                seq = CommentedSeq()
                for row in payload[dep]:
                    if isinstance(row, list) and len(row) >= 2 and str(row[0]).strip():
                        entry = CommentedSeq([str(row[0]).strip(), int(row[1])])
                        entry.fa.set_flow_style()
                        seq.append(entry)
                if len(seq) > 0:
                    ucfg[dep] = seq

        tmp_path = USER_CONFIG_PATH.with_name(f"{USER_CONFIG_PATH.name}.{os.getpid()}.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            ryaml.dump(ucfg, f)
        os.replace(tmp_path, USER_CONFIG_PATH)
        self.log("[Server] 已保存 user_config.yaml 配置")
        return load_user_config()

    def shutdown(self) -> None:
        self._shutdown_event.set()
        self._wakeup_event.set()
        self._stop_active_runner()
        self.browser.stop_all()
        self._persist_state()
