"""config.py 单元测试。

注意：DSH 沙箱下系统临时目录（%TEMP%）不可写，所以测试统一用项目内
``.data/test-tmp/`` 作为临时目录。
"""

from __future__ import annotations

import json
import os
import shutil
import unittest
import uuid
from pathlib import Path

from jwxt_ics import config

TEST_TMP_ROOT = Path(__file__).resolve().parent.parent / ".data" / "test-tmp"


def make_temp_dir() -> Path:
    directory = TEST_TMP_ROOT / f"cfg-{uuid.uuid4().hex[:8]}"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


class NormalizeCookieTest(unittest.TestCase):
    def test_basic(self) -> None:
        self.assertEqual(
            config.normalize_cookie("a=1; b=2"),
            "a=1; b=2",
        )

    def test_headers_and_newlines(self) -> None:
        raw = "Cookie: wengine_vpn_ticketvpn_syucu_edu_cn=abc;\r\n show_vpn=0;\n\nheartbeat=1 ;"
        self.assertEqual(
            config.normalize_cookie(raw),
            "wengine_vpn_ticketvpn_syucu_edu_cn=abc; show_vpn=0; heartbeat=1",
        )

    def test_duplicates_first_wins(self) -> None:
        self.assertEqual(config.normalize_cookie("a=1; a=2; b=3"), "a=1; b=3")

    def test_empty(self) -> None:
        for value in ("", "   ", "\n\n"):
            with self.assertRaises(ValueError):
                config.normalize_cookie(value)

    def test_no_valid_pair(self) -> None:
        with self.assertRaises(ValueError):
            config.normalize_cookie("not-a-cookie; still-not")

    def test_value_with_equals(self) -> None:
        self.assertEqual(config.normalize_cookie("token=a=b=c"), "token=a=b=c")


class CookieDictTest(unittest.TestCase):
    def test_parse(self) -> None:
        parsed = config.cookie_dict("a=1; b=2; c=")
        self.assertEqual(parsed, {"a": "1", "b": "2", "c": ""})

    def test_empty(self) -> None:
        self.assertEqual(config.cookie_dict(""), {})

    def test_mask_does_not_leak(self) -> None:
        raw = "wengine_vpn_ticketvpn_syucu_edu_cn=FAKETICKET_0123456789ABCDEF; show_vpn=0"
        masked = config.mask_cookie(raw)
        self.assertIn("wengine_vpn_ticketvpn_syucu_edu_cn", masked)
        self.assertNotIn("FAKETICKET_0123456789ABCDEF", masked)
        self.assertIn("共 2 项", masked)

    def test_mask_short_value_fully_hidden(self) -> None:
        masked = config.mask_cookie("test=1; token=abc")
        self.assertNotIn("=1", masked)
        self.assertNotIn("abc", masked)
        self.assertIn("***", masked)
        self.assertIn("共 2 项", masked)

    def test_mask_empty(self) -> None:
        self.assertEqual(config.mask_cookie(""), "")


class ConfigFileTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = make_temp_dir()
        self.addCleanup(shutil.rmtree, self.tmp_dir, True)
        self.old_env = os.environ.get("JWXT_CONFIG")
        os.environ["JWXT_CONFIG"] = str(self.tmp_dir / "config.json")

    def tearDown(self) -> None:
        if self.old_env is None:
            os.environ.pop("JWXT_CONFIG", None)
        else:
            os.environ["JWXT_CONFIG"] = self.old_env

    def test_defaults_when_missing(self) -> None:
        cfg = config.load_config()
        self.assertEqual(cfg["base_url"], config.DEFAULT_BASE_URL)
        self.assertEqual(cfg["sjms_value"], config.DEFAULT_SJMS_VALUE)
        self.assertEqual(cfg["cookie"], "")
        self.assertEqual(cfg["reminder_minutes"], config.DEFAULT_REMINDER_MINUTES)

    def test_save_and_load_roundtrip(self) -> None:
        saved = config.save_config({"cookie": "a=1; b=2", "student": {"name": "测试"}})
        self.assertTrue(saved["updated_at"])
        cfg = config.load_config()
        self.assertEqual(cfg["cookie"], "a=1; b=2")
        self.assertEqual(cfg["student"], {"name": "测试"})
        on_disk = json.loads(Path(os.environ["JWXT_CONFIG"]).read_text(encoding="utf-8"))
        self.assertEqual(on_disk["cookie"], "a=1; b=2")

    def test_save_merges(self) -> None:
        config.save_config({"cookie": "a=1"})
        config.save_config({"week": 11})
        cfg = config.load_config()
        self.assertEqual(cfg["cookie"], "a=1")
        self.assertEqual(cfg["week"], 11)

    def test_corrupt_file_returns_defaults(self) -> None:
        Path(os.environ["JWXT_CONFIG"]).write_text("not json", encoding="utf-8")
        cfg = config.load_config()
        self.assertEqual(cfg["base_url"], config.DEFAULT_BASE_URL)

    def test_reminder_minutes_roundtrip_and_fallback(self) -> None:
        config.save_config({"reminder_minutes": 30})
        self.assertEqual(config.load_config()["reminder_minutes"], 30)
        Path(os.environ["JWXT_CONFIG"]).write_text(
            json.dumps({"reminder_minutes": "bad"}), encoding="utf-8"
        )
        self.assertEqual(
            config.load_config()["reminder_minutes"], config.DEFAULT_REMINDER_MINUTES
        )
        self.assertEqual(config.normalize_reminder_minutes(0), 0)
        self.assertEqual(
            config.normalize_reminder_minutes(config.MAX_REMINDER_MINUTES),
            config.MAX_REMINDER_MINUTES,
        )
        self.assertEqual(
            config.normalize_reminder_minutes(config.MAX_REMINDER_MINUTES + 1),
            config.DEFAULT_REMINDER_MINUTES,
        )


if __name__ == "__main__":
    unittest.main()
