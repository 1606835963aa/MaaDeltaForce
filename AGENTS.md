# AGENTS.md

Machine-oriented guide for coding agents working on `MaaDeltaForce`.
All checkable invariants (headless import guards, pipeline graph integrity, two-stage OCR structure, JS syntax, WebUI/backend state contracts, Docker layer order, repo hygiene) are enforced in code—**run the verification commands below instead of relying on memory**.

## Verification Harness (Run Before Finishing)

```bash
# 1. Static invariants, AST import guards, pipeline graph, JS syntax & schema contracts
python -X utf8 tools/ci_verify.py --mode ci

# 2. Full regression & NAS/WebUI test suite (runs on both Windows and Linux)
python -X utf8 -m unittest discover -s tests -v

# 3. Optional when ruff / mypy are installed (configured in pyproject.toml)
ruff check .
mypy
```

GitHub Actions (`.github/workflows/ci.yml`) runs steps 1–2 on both `windows-latest` and `ubuntu-latest`.

## Architecture Map

- **Core automation (shared Windows + Linux)**:
  - `maa_runner.py` — MaaFramework CLI task runner (`--controller cloud|cdp|native`, `--exit-on-sleep-file`, `--exit-cloud-on-finish`).
  - `agent/actions.py` — `BlackSiteCraftOrchestrator` (scans 4 workbenches, claims, crafts, writes `config/bench_state.json` & `config/stash_alert.json`).
  - `agent/craft_service.py`, `agent/profit_service.py`, `fetch_crafting_profits.py` — item catalog, `moligod.com` AES-GCM snapshot fetcher & hourly profit ranking.
  - `resource/pipeline/*.json` — 720p MaaFramework pipelines (`blacksite_craft.json`, `cloud_start.json`, `mode_select.json`, `popups.json`).
  - `cdp_controller.py` — CDP controller (`Page.captureScreenshot`, keyboard, tab-following) + Linux `X11-XTest` mouse/scroll driver.
  - `cloud-shell/start_inject.js` — injected into `start.qq.com` (visibility spoof, pointer-lock guard, same-tab `window.open`, exit-summary & disconnect modal dismissal).
- **NAS / Linux 7×24 headless mode**:
  - `server/web_app.py` — stdlib `ThreadingHTTPServer` Web Console (`:8080`, zero extra web deps).
  - `server/scheduler.py` — always-on low-RAM scheduler (`SchedulerStatus`, `AccountState`, cached-countdown reuse, pause/quiet-hours, child-process lifecycle).
  - `server/browser_manager.py` — on-demand `Xvfb` + `dbus-run-session` Chromium + on-demand `x11vnc/websockify` (`:6080`).
  - `server/static/index.html` — single-file Web Console UI.
  - `docker/Dockerfile`, `docker/entrypoint.sh`, `docker-compose.yml`, `requirements-linux.txt`.
- **Windows desktop mode (upstream)**:
  - `gui_app.py`, `gui/*`, `launch_cloud_shell.py`, `cloud-shell/maaend-cloud.exe`, `tools/build_release.py`.

## Non-Enforceable Domain & Runtime Facts

1. **Upstream compatibility**: Keep Windows desktop / portable release paths intact (`quensol/MaaDeltaForce` upstream). Linux/NAS additions belong in `server/`, `docker/`, guarded branches, or opt-in CLI flags.
2. **Product safety boundaries**:
   - Never add warehouse management, item sorting, or market selling automation.
   - Never auto-retry past `G.T.I. SECURITY` / trade-freeze verification prompts; abort immediately and exit cloud gaming to preserve time.
3. **ARM64 / Linux cloud-gaming runtime constraints** (verified on RK3588C NAS):
   - START web streaming renders via standard HTML5 `<video>`, not WebGL: keep Chromium in pure-2D `--disable-gpu` mode (SwiftShader burns ~600% CPU).
   - Cold-booting Chromium on NAS HDD hits a 15s `NetworkService` IPC timeout if navigated directly: always boot `dbus-run-session -- chromium ... about:blank`, then inject & `Page.navigate` via CDP.
   - `maafw` ONNX Runtime spawns threads for all visible CPUs and ignores `OMP_NUM_THREADS`; **do not pin `maa_runner` to 2 cores via `sched_setaffinity`** (causes 2.5× slowdown from 8-thread spin contention). Use `os.nice(10)` + staged OCR pipelines instead.
   - UE5 cloud menus ignore clicks when the cursor stays inside the target card/button and ignore zeroed `movementX/Y`: keep `X11-XTest` outside-approach moves (`>= 160px`) and register `__maaShellExpect` after hover, right before `mousedown`.
4. **Scratch files & secrets**: Put temporary debugging scripts/captures in `tmp/` and delete `tmp/` before finishing; never hardcode LAN IPs, SSH credentials, or tokens in repository files.
