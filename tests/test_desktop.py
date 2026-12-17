"""desktop.py 中与 WebView2 配置相关的单元测试（不创建窗口）。"""

from __future__ import annotations

import os
import shutil
import unittest
import uuid
from pathlib import Path

from jwxt_ics import desktop

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEST_TMP_ROOT = PROJECT_ROOT / ".data" / "test-tmp"


def make_temp_dir(prefix: str) -> Path:
    directory = TEST_TMP_ROOT / f"{prefix}-{uuid.uuid4().hex[:8]}"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


class WebViewUserDataTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_env = {
            key: os.environ.get(key)
            for key in ("JWXT_DATA_DIR", "WEBVIEW2_USER_DATA_FOLDER")
        }
        self.addCleanup(self._restore_env)
        self.temp_dir = make_temp_dir("desktop")
        self.addCleanup(shutil.rmtree, self.temp_dir, True)
        os.environ["JWXT_DATA_DIR"] = str(self.temp_dir / "data")
        os.environ.pop("WEBVIEW2_USER_DATA_FOLDER", None)

    def _restore_env(self) -> None:
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_sets_profile_under_data_dir(self) -> None:
        desktop._configure_webview_user_data()
        expected = (self.temp_dir / "data" / "webview-profile").resolve()
        actual = Path(os.environ["WEBVIEW2_USER_DATA_FOLDER"]).resolve()
        self.assertEqual(actual, expected)
        self.assertTrue(expected.is_dir())

    def test_respects_existing_override(self) -> None:
        override = str(self.temp_dir / "custom-profile")
        os.environ["WEBVIEW2_USER_DATA_FOLDER"] = override
        desktop._configure_webview_user_data()
        self.assertEqual(os.environ["WEBVIEW2_USER_DATA_FOLDER"], override)


if __name__ == "__main__":
    unittest.main()
