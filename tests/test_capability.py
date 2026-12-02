"""capability.py: 视觉验真判读、能力库、路由视觉门禁。"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from facet.gateway import capability  # noqa: E402
from facet.gateway import benchmarks as bench_mod  # noqa: E402
from facet.gateway.core import Channel, Rate  # noqa: E402
from facet.gateway.server import vision_gate  # noqa: E402


class RegistryVisionTests(unittest.TestCase):
    """model-registry.json 的模态数据直接给出视觉判定。"""

    def test_known_vision_model_is_capable(self):
        self.assertEqual(bench_mod.registry_vision("glm-5.3-flash"),
                         "capable")
        self.assertEqual(bench_mod.registry_vision("qwen3.8-omni-flash"),
                         "capable")

    def test_known_text_model_is_text_only(self):
        # glm-5.2 官方与社区副本全部 text-only；deepseek-v4.1-flash 主流
        # 副本（alibaba-cn/openrouter 等）都带 image，判 capable。
        self.assertEqual(bench_mod.registry_vision("glm-5.2"),
                         "text_only")
        self.assertEqual(bench_mod.registry_vision("deepseek-v4.1-flash"),
                         "capable")

    def test_niche_model_missing_is_unknown(self):
        self.assertIsNone(bench_mod.registry_vision("xing4.1-preview"))
        self.assertIsNone(bench_mod.registry_vision(""))

    def test_normalization_ignores_provider_and_case(self):
        self.assertEqual(bench_mod.registry_vision("alibaba-cn/qwen3.8-omni-flash"),
                         "capable")


class JudgeVisionProbeTests(unittest.TestCase):
    def test_color_in_content_is_capable(self):
        self.assertEqual(capability.judge_vision_probe(
            ["红色", "red"], 200, "红色", "", ""), capability.CAPABLE)

    def test_color_in_reasoning_is_capable(self):
        self.assertEqual(capability.judge_vision_probe(
            ["蓝色", "blue"], 200, "", "the image is blue", ""),
            capability.CAPABLE)

    def test_image_size_error_is_capable(self):
        self.assertEqual(capability.judge_vision_probe(
            ["红色", "red"], 400, "", "",
            "The image length and width do not meet the model restrictions."
            " [height:8 or width:8 must be >= 28]"), capability.CAPABLE)

    def test_empty_content_is_text_only(self):
        self.assertIsNone(capability.judge_vision_probe(
            ["红色", "red"], 200, "", "thinking hard...", ""))
        # 空正文且推理里自称看不到 → 纯文本
        self.assertEqual(capability.judge_vision_probe(
            ["红色", "red"], 200, "", "作为AI文本模型，我无法直接看图片", ""),
            capability.TEXT_ONLY)

    def test_blind_claim_is_text_only(self):
        self.assertEqual(capability.judge_vision_probe(
            ["红色", "red"], 200, "抱歉，我无法识别图片中的内容", "", ""),
            capability.TEXT_ONLY)

    def test_unsupported_image_error_is_text_only(self):
        self.assertEqual(capability.judge_vision_probe(
            ["红色", "red"], 400, "", "",
            "this model does not support image input"), capability.TEXT_ONLY)

    def test_auth_and_network_errors_are_unknown(self):
        self.assertIsNone(capability.judge_vision_probe(
            ["红色", "red"], 401, "", "", "invalid api key"))
        self.assertIsNone(capability.judge_vision_probe(
            ["红色", "red"], 0, "", "", "connection timed out"))

    def test_wrong_answer_is_unknown(self):
        self.assertIsNone(capability.judge_vision_probe(
            ["红色", "red"], 200, "绿色", "", ""))


class CapabilityStoreTests(unittest.TestCase):
    def test_record_and_verdict_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "model-capabilities.json"
            store = capability.CapabilityStore(path)
            self.assertIsNone(store.verdict("电信免费", "xing4.1-preview"))
            store.record("电信免费", "xing4.1-preview", capability.TEXT_ONLY,
                         "自称文本模型")
            store.record("百炼免费", "qwen3.8-omni-flash", capability.CAPABLE)
            self.assertEqual(store.verdict("电信免费", "xing4.1-preview"),
                             capability.TEXT_ONLY)
            # 重新加载（持久化）
            store2 = capability.CapabilityStore(path)
            self.assertEqual(store2.verdict("电信免费", "xing4.1-preview"),
                             capability.TEXT_ONLY)
            self.assertEqual(store2.verdict("百炼免费", "qwen3.8-omni-flash"),
                             capability.CAPABLE)

    def test_invalid_verdict_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            store = capability.CapabilityStore(Path(d) / "c.json")
            store.record("x", "y", "bogus")
            self.assertIsNone(store.verdict("x", "y"))


def _channel(name, vision=None, vision_model=""):
    return Channel(name=name, protocol="openai", base_url="https://x",
                   api_key="k", priority=0, cooldown_minutes=5, rate=Rate(),
                   timeout=60, models={"auto": "wire-a"}, vision=vision,
                   vision_model=vision_model)


class VisionGateTests(unittest.TestCase):
    def _store(self, tmp, entries):
        store = capability.CapabilityStore(Path(tmp) / "c.json")
        for (ch, wire, verdict) in entries:
            store.record(ch, wire, verdict)
        return store

    def test_unmarked_unverified_is_excluded(self):
        with tempfile.TemporaryDirectory() as d:
            kept, skipped = vision_gate(
                [(_channel("魔搭免费"), "wire-a")], self._store(d, []))
            self.assertEqual(kept, [])
            self.assertEqual(skipped[0]["reason"], "capability_unverified")

    def test_unmarked_verified_capable_passes(self):
        with tempfile.TemporaryDirectory() as d:
            store = self._store(d, [("魔搭免费", "wire-a", capability.CAPABLE)])
            kept, skipped = vision_gate([(_channel("魔搭免费"), "wire-a")], store)
            self.assertEqual([c.name for c, _ in kept], ["魔搭免费"])
            self.assertEqual(skipped, [])

    def test_unmarked_verified_text_only_excluded(self):
        with tempfile.TemporaryDirectory() as d:
            store = self._store(d, [("电信免费", "wire-a", capability.TEXT_ONLY)])
            kept, skipped = vision_gate([(_channel("电信免费"), "wire-a")], store)
            self.assertEqual(kept, [])
            self.assertEqual(skipped[0]["reason"], "capability_text_only")

    def test_config_mark_false_wins_over_store(self):
        with tempfile.TemporaryDirectory() as d:
            store = self._store(d, [("电信免费", "wire-a", capability.CAPABLE)])
            kept, skipped = vision_gate(
                [(_channel("电信免费", vision=False), "wire-a")], store)
            self.assertEqual(kept, [])
            self.assertEqual(skipped[0]["reason"], "channel_text_only")

    def test_no_store_blocks_unmarked(self):
        kept, skipped = vision_gate([(_channel("x"), "wire-a")], None)
        self.assertEqual(kept, [])
        self.assertEqual(skipped[0]["reason"], "capability_unverified")

    def test_registry_data_passes_without_store(self):
        # 已有采集数据的模型：注册表说了算，请求时不等 sweep。
        kept, skipped = vision_gate([(_channel("百炼收费"), "qwen3.7-flash")], None)
        self.assertEqual([c.name for c, _ in kept], ["百炼收费"])
        self.assertEqual(skipped, [])

    def test_registry_text_only_excluded_without_store(self):
        kept, skipped = vision_gate([(_channel("MiniMax"), "minimax-m2")], None)
        self.assertEqual(kept, [])
        self.assertEqual(skipped[0]["reason"], "registry_text_only")

    def test_registry_wins_over_probe_store(self):
        # 数据为主：注册表说 capable，即使探测结论不同也放行。
        with tempfile.TemporaryDirectory() as d:
            store = self._store(d, [("百炼收费", "qwen3.7-flash",
                                    capability.TEXT_ONLY)])
            kept, _ = vision_gate([(_channel("百炼收费"), "qwen3.7-flash")], store)
            self.assertEqual([c.name for c, _ in kept], ["百炼收费"])

    def test_unknown_id_falls_to_probe_store(self):
        # 注册表没有的小众 id 才走探测结论兜底。
        with tempfile.TemporaryDirectory() as d:
            store = self._store(d, [("电信免费", "xing4.1-preview",
                                     capability.TEXT_ONLY)])
            kept, skipped = vision_gate(
                [(_channel("电信免费"), "xing4.1-preview")], store)
            self.assertEqual(kept, [])
            self.assertEqual(skipped[0]["reason"], "capability_text_only")


if __name__ == "__main__":
    unittest.main()
