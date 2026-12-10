from __future__ import annotations

import argparse
import ast
import json
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 在 Linux / Docker 无头环境下也会加载的模块：禁止在顶层无守卫直接 import Windows / Qt 依赖
HEADLESS_LINUX_PATHS: tuple[str, ...] = (
    "maa_runner.py",
    "cdp_controller.py",
    "fetch_crafting_profits.py",
    "agent",
    "server",
)
FORBIDDEN_HEADLESS_IMPORTS: frozenset[str] = frozenset(
    {
        "PySide6",
        "qfluentwidgets",
        "win32api",
        "win32con",
        "win32gui",
        "win32process",
        "pywintypes",
        "winsound",
    }
)
# 必须在 EnterBlackSiteCloudStage 兜底阶段执行的全屏云游戏节点，禁止直接放回 EnterBlackSiteEntry.next
FULLSCREEN_CLOUD_NODES: frozenset[str] = frozenset(
    {
        "CloudDismissExitSummaryClickClose",
        "CloudDismissExitSummaryModal",
        "CloudStartClickLaunch",
        "CloudStartClickReconnect",
        "CloudStartWaitQueue",
        "CloudStartLoginRequired",
    }
)
_NODE_PREFIX_RE = re.compile(r"^(?:\[(?:JumpBack|Anchor|Interrupt)\])+")


def _iter_headless_py_files() -> list[Path]:
    files: list[Path] = []
    for rel in HEADLESS_LINUX_PATHS:
        target = PROJECT_ROOT / rel
        if target.is_file():
            files.append(target)
        elif target.is_dir():
            files.extend(sorted(target.rglob("*.py")))
    return files


def _verify_linux_headless_imports() -> int:
    """AST 检查：确保 Linux 无头运行链路不存在未加守卫的 Windows / GUI 顶层导入。"""
    checked = _iter_headless_py_files()
    violations: list[str] = []
    for path in checked:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".", 1)[0]
                    if root_mod in FORBIDDEN_HEADLESS_IMPORTS:
                        violations.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} unguarded import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                root_mod = node.module.split(".", 1)[0]
                if root_mod in FORBIDDEN_HEADLESS_IMPORTS:
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} unguarded from {node.module} import ..."
                    )
    assert not violations, "Unguarded Windows/GUI imports in Linux headless modules:\n  " + "\n  ".join(violations)
    return len(checked)


def _strip_node_prefix(name: str) -> str:
    return _NODE_PREFIX_RE.sub("", name.strip())


def _verify_pipeline_graph() -> tuple[int, int]:
    """校验所有 Pipeline JSON 节点引用完整，且 EnterBlackSiteEntry 保持两阶段 OCR 拆分。"""
    pipeline_files = sorted((PROJECT_ROOT / "resource" / "pipeline").glob("*.json"))
    assert pipeline_files, "No pipeline JSON files found"

    all_nodes: dict[str, dict] = {}
    for p in pipeline_files:
        data = json.loads(p.read_text(encoding="utf-8"))
        assert isinstance(data, dict) and data, f"Empty pipeline: {p}"
        for k, v in data.items():
            assert k not in all_nodes, f"Duplicate pipeline node {k!r} in {p.name}"
            assert isinstance(v, dict), f"Node {k!r} in {p.name} must be an object"
            all_nodes[k] = v

    dangling: list[str] = []
    for node_name, cfg in all_nodes.items():
        for field in ("next", "on_error", "all_of", "any_of"):
            refs = cfg.get(field)
            if not isinstance(refs, list):
                continue
            for item in refs:
                if isinstance(item, str):
                    target = _strip_node_prefix(item)
                    if target and target not in all_nodes:
                        dangling.append(f"{node_name}.{field} -> missing {target!r}")
    assert not dangling, "Dangling pipeline node references:\n  " + "\n  ".join(dangling)

    # 两阶段 OCR 性能契约：EnterBlackSiteEntry 第一阶段不可混入全屏云游戏网页节点
    enter_node = all_nodes.get("EnterBlackSiteEntry", {})
    enter_next = {_strip_node_prefix(n) for n in enter_node.get("next", []) if isinstance(n, str)}
    leaked = sorted(enter_next & FULLSCREEN_CLOUD_NODES)
    assert not leaked, (
        f"EnterBlackSiteEntry.next must not directly include fullscreen cloud nodes {leaked}; "
        "route them via EnterBlackSiteCloudStage to prevent ARM64 OCR starvation"
    )
    assert "EnterBlackSiteCloudStage" in enter_next, "EnterBlackSiteEntry.next must reference EnterBlackSiteCloudStage"

    cloud_stage = all_nodes.get("EnterBlackSiteCloudStage", {})
    max_hit = cloud_stage.get("max_hit")
    assert isinstance(max_hit, int) and 0 < max_hit <= 40, (
        "EnterBlackSiteCloudStage.max_hit must be in (0, 40] so unknown modals fail before START 15-min idle kick"
    )
    cloud_next = [_strip_node_prefix(n) for n in cloud_stage.get("next", []) if isinstance(n, str)]
    assert cloud_next and cloud_next[-1] == "EnterBlackSiteCloudStageMiss", (
        "EnterBlackSiteCloudStage.next must terminate with EnterBlackSiteCloudStageMiss fallback"
    )

    # 通用弹窗确认按钮正则必须严格锚定，防止误点“请确认是否购买”等长提示正文
    popup_confirm = all_nodes.get("BlackSiteDismissPopupConfirm", {})
    popup_exp = popup_confirm.get("expected", "")
    assert isinstance(popup_exp, str) and popup_exp.startswith("^") and popup_exp.endswith("$"), (
        f"BlackSiteDismissPopupConfirm.expected must be anchored (^...$), got {popup_exp!r}"
    )
    assert "BlackSitePriceChangeModal" in all_nodes, "BlackSitePriceChangeModal node is required"

    return len(pipeline_files), len(all_nodes)


def _verify_js_and_webui_contracts() -> None:
    """校验 start_inject.js、Web 控制台状态字面量与前后端契约一致；若本机有 node 则顺带做 JS 语法检查。"""
    inject_path = PROJECT_ROOT / "cloud-shell" / "start_inject.js"
    inject_js = inject_path.read_text(encoding="utf-8")
    for token in (
        "__maaCloudShellInjected",
        "__maaShellExpect",
        "dismissCloudDisconnectModal",
        "recoverEndedVideoStream",
        "关闭窗口",
        "requestPointerLock",
    ):
        assert token in inject_js, f"cloud-shell/start_inject.js missing required contract token: {token}"

    html_path = PROJECT_ROOT / "server" / "static" / "index.html"
    html = html_path.read_text(encoding="utf-8")

    from server.scheduler import ALL_ACCOUNT_STATES, ALL_SCHEDULER_STATUSES

    for st in ALL_SCHEDULER_STATUSES:
        assert f"{st}:" in html or f'"{st}"' in html, f"index.html missing SchedulerStatus handler for {st!r}"
    for acct in ALL_ACCOUNT_STATES:
        if acct != "offline":
            assert f'"{acct}"' in html, f"index.html missing AccountState handler for {acct!r}"

    actions_src = (PROJECT_ROOT / "agent" / "actions.py").read_text(encoding="utf-8")
    assert '"blocked_departments"' in actions_src
    assert "blocked_departments" in html, "index.html must read stash_alert.blocked_departments written by actions.py"

    node_bin = shutil.which("node")
    if node_bin:
        res = subprocess.run([node_bin, "--check", str(inject_path)], capture_output=True, text=True)
        assert res.returncode == 0, f"node --check failed on start_inject.js:\n{res.stderr}"

        scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, flags=re.S | re.I)
        assert scripts, "No <script> block found in server/static/index.html"
        with tempfile.TemporaryDirectory() as td:
            for idx, body in enumerate(scripts):
                js_tmp = Path(td) / f"inline_{idx}.js"
                js_tmp.write_text(body, encoding="utf-8")
                res = subprocess.run([node_bin, "--check", str(js_tmp)], capture_output=True, text=True)
                assert res.returncode == 0, f"node --check failed on index.html script #{idx}:\n{res.stderr}"


def _verify_docker_contracts() -> None:
    """校验 Linux 依赖清单与 Dockerfile 缓存分层约束。"""
    req_linux = (PROJECT_ROOT / "requirements-linux.txt").read_text(encoding="utf-8")
    for pkg in ("maafw==", "cryptography", "ruamel.yaml", "websocket-client", "Pillow", "numpy", "rapidfuzz", "PyYAML"):
        assert pkg in req_linux, f"requirements-linux.txt missing required package: {pkg}"
    for forbidden in ("PySide6", "pywin32", "qfluentwidgets"):
        assert forbidden.lower() not in req_linux.lower(), f"requirements-linux.txt must not include {forbidden}"

    dockerfile = (PROJECT_ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    pip_pos = dockerfile.find("pip install")
    hover_env_pos = dockerfile.find("DFM_CDP_HOVER_DELAY_MS")
    assert pip_pos != -1 and hover_env_pos > pip_pos, (
        "docker/Dockerfile must declare DFM_CDP_HOVER_DELAY_MS after pip install to preserve layer cache"
    )
    assert "entrypoint.sh" in dockerfile and "s/\\r$//" in dockerfile, (
        "docker/Dockerfile must strip CRLF from docker/entrypoint.sh"
    )


def _verify_repo_hygiene() -> None:
    """防止临时目录或私钥被误提交到 Git 跟踪文件。"""
    git_bin = shutil.which("git")
    if not git_bin or not (PROJECT_ROOT / ".git").exists():
        return
    res = subprocess.run(
        [git_bin, "-C", str(PROJECT_ROOT), "ls-files"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0:
        return
    tracked = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    tmp_tracked = [p for p in tracked if p.startswith("tmp/") or "/tmp/" in p]
    assert not tmp_tracked, f"Temporary files must not be tracked in Git: {tmp_tracked}"

    secret_re = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
    for rel in tracked:
        p = PROJECT_ROOT / rel
        if not p.is_file() or p.suffix.lower() in {".png", ".jpg", ".ico", ".exe", ".onnx", ".zip", ".pyc"}:
            continue
        if p.stat().st_size > 1_000_000:
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        if rel != "tools/ci_verify.py":
            assert not secret_re.search(text), f"Private key material detected in tracked file: {rel}"


def run_ci_checks() -> int:
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    # 1. Compile all Python source files
    py_files = [
        p
        for p in PROJECT_ROOT.rglob("*.py")
        if ".venv" not in p.parts
        and "release" not in p.parts
        and "build_cache" not in p.parts
        and "tmp" not in p.parts
    ]
    for f in py_files:
        py_compile.compile(str(f), doraise=True)
    print(f"[CI] py_compile passed ({len(py_files)} files)")

    # 2. Linux headless AST import guard
    headless_cnt = _verify_linux_headless_imports()
    print(f"[CI] Linux headless import guard passed ({headless_cnt} files)")

    # 3. Validate JSON pipelines, node graph, two-stage OCR invariant & manifests
    pipe_cnt, node_cnt = _verify_pipeline_graph()
    for rel in (
        "interface.json",
        "resource/default_pipeline.json",
        "config/maa_option.json",
        "config/profit_exclude.json",
    ):
        json.loads((PROJECT_ROOT / rel).read_text(encoding="utf-8"))
    print(f"[CI] Pipeline graph & manifests passed ({pipe_cnt} pipelines, {node_cnt} nodes + 4 manifests)")

    # 4. Validate JS, WebUI & Docker contracts
    _verify_js_and_webui_contracts()
    _verify_docker_contracts()
    _verify_repo_hygiene()
    print("[CI] JS / WebUI / Docker / repo hygiene checks passed")

    # 5. Validate YAML configs & core helpers
    from agent.craft_service import (
        best_match_item,
        load_static_config,
        load_user_config,
        parse_remain_seconds,
    )
    from agent.profit_service import clean_recipe_name
    from gui.log_formatter import format_log_entry

    cfg = load_static_config()
    ucfg = load_user_config()
    assert set(cfg["departments"].keys()) == {"tech", "work", "medical", "armor"}
    assert "auto_exit_cloud_on_wait" in ucfg

    assert clean_recipe_name(".45 ACP Super\u200b") == ".45 ACP Super"
    assert best_match_item(".45 ACP Super", [".45 ACP Super\u200b"])[1] == 100.0
    assert parse_remain_seconds("07:59:44") == 7 * 3600 + 59 * 60 + 44

    e1 = format_log_entry("[Runner][PROD] 日志目录: foo | save_draw=False")
    assert e1.user_text is None
    e2 = format_log_entry("  - 工作台(work   ): Top1=.45 ACP Super (+31,424/h, 净利+251,396, 耗时8h)")
    assert "+31,424/h" in (e2.user_text or "")

    print("[CI] ALL_CI_CHECKS_PASSED")
    return 0


def run_portable_smoke(portable_dir: Path) -> int:
    root = portable_dir.resolve()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    bat_files = list(root.rglob("*.bat"))
    assert not bat_files, f"Unexpected .bat files in portable release: {bat_files}"
    assert (root / "DeltaForceMaa.exe").is_file(), "Missing DeltaForceMaa.exe"
    assert (root / "config" / "release_mode.json").is_file(), "Missing config/release_mode.json"
    assert not (root / "cloud-shell" / "cache").exists(), "Unexpected cloud-shell/cache in release"

    from PIL import Image  # noqa: F401
    import numpy  # noqa: F401
    import rapidfuzz  # noqa: F401
    import websocket  # noqa: F401
    import win32gui  # noqa: F401
    import yaml  # noqa: F401
    from maa.resource import Resource
    from maa.toolkit import Toolkit

    # 先于 Qt 加载 MaaFramework 原生 DLL，避免 PySide6 预加载自带 C++ 运行库掩盖 runner 独立运行缺依赖问题
    Toolkit.init_option(str(root))
    res = Resource()
    assert res.post_bundle(str(root / "resource")).wait().succeeded, "Failed to load resource bundle"

    import qfluentwidgets  # noqa: F401
    from gui.state import load_release_info

    is_rel, ver = load_release_info()
    assert is_rel is True, f"Expected release mode=True, got {is_rel}"
    print(f"[PortableSmoke] OK: nodes={len(res.node_list)}, release_ver={ver}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="MaaDeltaForce CI & Portable Release Verifier")
    parser.add_argument("--mode", choices=["ci", "portable"], default="ci")
    parser.add_argument("--portable-dir", default="", help="Path to built portable folder (for --mode portable)")
    args = parser.parse_args()

    if args.mode == "portable":
        target = Path(args.portable_dir) if args.portable_dir else PROJECT_ROOT
        return run_portable_smoke(target)
    return run_ci_checks()


if __name__ == "__main__":
    sys.exit(main())
