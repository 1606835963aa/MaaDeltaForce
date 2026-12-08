from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import numpy as np
from PIL import Image

from agent.feedback import (
    _sanitize_screenshot_to_jpeg,
    build_maafw_digest,
    sanitize_text,
)
from maa_runner import _check_cloud_shell_black_border
from tools.build_release import bundle_msvc_runtime


class FeedbackAndRuntimeTests(unittest.TestCase):
    def test_bundle_msvc_runtime_preserves_python_vcruntime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp)
            qt_dir = runtime / "Lib" / "site-packages" / "PySide6"
            maa_bin = runtime / "Lib" / "site-packages" / "maa" / "bin"
            qt_dir.mkdir(parents=True)
            maa_bin.mkdir(parents=True)
            for name in ("msvcp140.dll", "msvcp140_1.dll", "concrt140.dll"):
                (qt_dir / name).write_bytes(name.encode())
            # 嵌入式 Python 自带的 vcruntime140.dll 不可被覆盖
            (runtime / "vcruntime140.dll").write_bytes(b"python-vcruntime")
            (qt_dir / "vcruntime140.dll").write_bytes(b"qt-vcruntime")

            bundle_msvc_runtime(runtime, search_system32=False)
            for name in ("msvcp140.dll", "msvcp140_1.dll", "concrt140.dll"):
                self.assertEqual((runtime / name).read_bytes(), name.encode())
                self.assertEqual((maa_bin / name).read_bytes(), name.encode())
            self.assertEqual((runtime / "vcruntime140.dll").read_bytes(), b"python-vcruntime")

    def test_bundle_msvc_runtime_fails_when_msvcp140_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                bundle_msvc_runtime(Path(tmp), search_system32=False)

    def test_sanitize_text_redacts_cnuid_variants_and_secrets(self) -> None:
        raw = (
            '{"text":"CN-UID:27160033857713745689_202612080804"} '
            "CNUID=987654321 C:\\Users\\tester\\Desktop "
            "notify_webhook_url: https://open.feishu.cn/open-apis/bot/v2/hook/abc"
        )
        out = sanitize_text(raw)
        self.assertNotIn("27160033857713745689", out)
        self.assertNotIn("987654321", out)
        self.assertNotIn("tester", out)
        self.assertNotIn("open.feishu.cn", out)

    def test_maafw_digest_filters_noise_and_folds_repeats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_p = Path(tmp) / "maafw.log"
            lines = [
                "[2026-12-08 10:00:01.000][TRC][Px1][Tx1][TaskBase.cpp] enter",
                "[2026-12-08 10:00:01.050][WRN][Px1][Tx1][OCRer.cpp] handle_cached] cache is empty",
                "[2026-12-08 10:00:01.100][INF][Px1][Tx1][PipelineTask.cpp] reco hit [result.name=PopupDismissEventContinue]",
                "[2026-12-08 10:00:02.100][INF][Px1][Tx1][PipelineTask.cpp] reco hit [result.name=PopupDismissEventContinue]",
                "[2026-12-08 10:00:03.100][INF][Px1][Tx1][PipelineTask.cpp] reco hit [result.name=PopupDismissEventContinue]",
                "[2026-12-08 10:00:04.000][ERR][Px1][Tx1][Actuator.cpp] failed to click",
            ]
            log_p.write_text("\n".join(lines), encoding="utf-8")
            dig = build_maafw_digest([log_p])
            self.assertNotIn("cache is empty", dig)
            self.assertIn("failed to click", dig)
            self.assertIn("连续重复 2 次", dig)

    def test_pillow_screenshot_sanitization_masks_cnuid_and_chat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img_p = Path(tmp) / "frame.png"
            Image.new("RGB", (1280, 720), color=(200, 200, 200)).save(str(img_p), format="PNG")
            jpg = _sanitize_screenshot_to_jpeg(img_p)
            self.assertIsNotNone(jpg)
            arr = np.asarray(Image.open(io.BytesIO(jpg)).convert("RGB"))
            # 左上角 CN-UID 与左下角聊天区域均应被涂黑
            self.assertLess(arr[2:20, 2:200].mean(), 5.0)
            self.assertLess(arr[620:715, 2:300].mean(), 5.0)
            # 画面中心正常内容保留
            self.assertGreater(arr[300:420, 550:730].mean(), 180.0)

    def test_black_border_detector(self) -> None:
        class _Job:
            def __init__(self, img):
                self._img = img

            def wait(self):
                return self

            def get(self):
                return self._img

        class _Ctrl:
            def __init__(self, img):
                self._img = img

            def post_screencap(self):
                return _Job(self._img)

        normal = np.full((720, 1280, 3), 70, dtype=np.uint8)
        buf_ok = io.StringIO()
        with redirect_stdout(buf_ok):
            _check_cloud_shell_black_border(_Ctrl(normal))
        self.assertEqual(buf_ok.getvalue().strip(), "")

        letterboxed = np.zeros((720, 1280, 3), dtype=np.uint8)
        letterboxed[:480, :853] = 80
        buf_warn = io.StringIO()
        with redirect_stdout(buf_warn):
            _check_cloud_shell_black_border(_Ctrl(letterboxed))
        self.assertIn("高 DPI 缩放错位", buf_warn.getvalue())


if __name__ == "__main__":
    unittest.main()
