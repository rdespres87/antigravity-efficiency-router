"""Unit tests for antigravity-efficiency-router."""
from __future__ import annotations

import json
import os
import sys
import time
import unicodedata
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import router  # noqa: E402


class TestRouterClassification(unittest.TestCase):
    """Tests for FR/EN router classification, Unicode normalization, and windows."""

    def test_raw_classify_english_tiers(self) -> None:
        self.assertEqual(router.raw_classify(""), 0)
        self.assertEqual(router.raw_classify("hi"), 0)
        self.assertEqual(router.raw_classify("architecture security audit"), 3)
        self.assertEqual(router.raw_classify("implement feature"), 2)
        self.assertEqual(router.raw_classify("list files"), 1)

    def test_raw_classify_french_tiers(self) -> None:
        self.assertEqual(router.raw_classify("audit de sécurité complet"), 3)
        self.assertEqual(router.raw_classify("grille le plan"), 3)
        self.assertEqual(router.raw_classify("corrige ce bug dans le parseur"), 2)
        self.assertEqual(router.raw_classify("ajoute des tests unitaires"), 2)
        self.assertEqual(router.raw_classify("résume ce fichier"), 1)
        self.assertEqual(router.raw_classify("cherche où est la fonction"), 1)

    def test_raw_classify_nfd_unicode_accents(self) -> None:
        nfd_securite = unicodedata.normalize("NFD", "sécurité")
        self.assertEqual(router.raw_classify(nfd_securite), 3)
        nfd_resume = unicodedata.normalize("NFD", "résume")
        self.assertEqual(router.raw_classify(nfd_resume), 1)

    def test_classify_task_inheritance_en_and_fr(self) -> None:
        self.assertEqual(
            router.classify_task("ok continue", prev_text="architecture security audit"),
            "T3(ctx)",
        )
        self.assertEqual(
            router.classify_task("oui vas-y", prev_text="corrige cette erreur"),
            "T2(ctx)",
        )
        self.assertEqual(router.classify_task(""), "T?")

    def test_window_usage_and_level_for(self) -> None:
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

    def test_hooks_json_has_no_post_tool_use(self) -> None:
        hooks_path = os.path.join(os.path.dirname(__file__), "..", "hooks.json")
        with open(hooks_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertNotIn("PostToolUse", data["efficiency-router"])
        self.assertIn("PreInvocation", data["efficiency-router"])


if __name__ == "__main__":
    unittest.main()
