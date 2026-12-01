"""Unit tests for antigravity-efficiency-router."""
from __future__ import annotations

import io
import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import headroom_post_tool  # noqa: E402
import router  # noqa: E402


class TestRouterClassification(unittest.TestCase):
    """Tests for router classification and window logic."""

    def test_raw_classify_tiers(self) -> None:
        """Empty/short -> 0, audit -> 3, implement -> 2, list -> 1."""
        self.assertEqual(router.raw_classify(""), 0)
        self.assertEqual(router.raw_classify("hi"), 0)
        self.assertEqual(router.raw_classify("architecture security audit"), 3)
        self.assertEqual(router.raw_classify("implement feature"), 2)
        self.assertEqual(router.raw_classify("list files"), 1)

    def test_classify_task_inheritance(self) -> None:
        """Inherits tier from prev_text; empty input returns T?."""
        self.assertEqual(
            router.classify_task("ok continue", prev_text="architecture security audit"),
            "T3(ctx)",
        )
        self.assertEqual(router.classify_task(""), "T?")

    def test_window_usage_and_level_for(self) -> None:
        """window_usage sums t5/t7; level_for maps ratio to color."""
        now: float = time.time()
        entries: list[dict[str, object]] = [
            {"bucket": "premium", "ts": now - 100, "tok": 5},
            {"bucket": "premium", "ts": now - router.H5 - 100, "tok": 3},
            {"bucket": "cheap", "ts": now - 50, "tok": 99},
        ]
        usage = router.window_usage(entries, "premium", now)
        self.assertEqual(usage["t5"], 5)
        self.assertEqual(usage["t7"], 8)

        budgets: dict[str, int] = {"budget_5h": 100, "budget_7d": 1000}
        cfg: dict[str, dict[str, float]] = {"thresholds": {"yellow": 0.6, "red": 0.85}}
        self.assertEqual(router.level_for({"t5": 10, "t7": 0}, budgets, cfg)[0], "GREEN")
        self.assertEqual(router.level_for({"t5": 70, "t7": 0}, budgets, cfg)[0], "YELLOW")
        self.assertEqual(router.level_for({"t5": 90, "t7": 0}, budgets, cfg)[0], "RED")


class TestHeadroomPostTool(unittest.TestCase):
    """Tests for headroom_post_tool fail-open behavior."""

    def test_main_empty_stdin_fail_open(self) -> None:
        """Empty stdin yields empty JSON object."""
        with (
            patch("sys.stdin", io.StringIO("")),
            patch("sys.stdout", io.StringIO()) as out,
        ):
            headroom_post_tool.main()
        self.assertEqual(out.getvalue().strip(), "{}")

    def test_main_invalid_json_fail_open(self) -> None:
        """Malformed JSON yields empty JSON object."""
        with (
            patch("sys.stdin", io.StringIO("{bad json")),
            patch("sys.stdout", io.StringIO()) as out,
        ):
            headroom_post_tool.main()
        self.assertEqual(out.getvalue().strip(), "{}")

    def test_main_ignores_non_read_file(self) -> None:
        """Non-read_file tool calls are ignored (fail-open)."""
        payload = '{"toolCall": {"name": "write_file", "args": {}}}'
        with (
            patch("sys.stdin", io.StringIO(payload)),
            patch("sys.stdout", io.StringIO()) as out,
        ):
            headroom_post_tool.main()
        self.assertEqual(out.getvalue().strip(), "{}")

    def test_main_compresses_large_run_command_and_ignores_short(self) -> None:
        """run_command >= 80 lines records compressed state; < 80 lines is ignored."""
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            state_file = os.path.join(tmp, "state.json")
            short_payload = json.dumps({
                "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}},
                "toolResult": {"output": "line\n" * 10},
            })
            long_payload = json.dumps({
                "toolCall": {"name": "run_command", "args": {"CommandLine": "git diff"}},
                "toolResult": {"output": "line\n" * 85},
            })
            with (
                patch.object(headroom_post_tool, "DATA_DIR", tmp),
                patch.object(headroom_post_tool, "STATE_FILE", state_file),
                patch.object(
                    headroom_post_tool,
                    "compress_with_headroom",
                    return_value={"success": True, "hash": "abc", "original_tokens": 85, "compressed_tokens": 40, "tokens_saved": 45},
                ) as comp_mock,
            ):
                with patch("sys.stdin", io.StringIO(short_payload)), patch("sys.stdout", io.StringIO()):
                    headroom_post_tool.main()
                comp_mock.assert_not_called()

                with patch("sys.stdin", io.StringIO(long_payload)), patch("sys.stdout", io.StringIO()) as out:
                    headroom_post_tool.main()
                self.assertEqual(out.getvalue().strip(), "{}")
                comp_mock.assert_called_once()
                with open(state_file, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
                self.assertEqual(saved["file"], "cmd:git diff")
                self.assertEqual(saved["lines"], 85)


if __name__ == "__main__":
    unittest.main()
