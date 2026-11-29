"""channel_takes_images: vision 配置各形态的能力判定（bool 崩溃回归）。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from facet.gateway.core import Channel, Rate, channel_takes_images  # noqa: E402


def channel(vision, vision_model=""):
    return Channel(name="c", protocol="openai", base_url="https://x", api_key="k",
                   priority=0, cooldown_minutes=5, rate=Rate(), timeout=60,
                   models={"auto": "wire-a"}, vision=vision,
                   vision_model=vision_model)


class ChannelTakesImagesTests(unittest.TestCase):
    def test_unmarked_stays_in(self):
        self.assertTrue(channel_takes_images(channel(None), "wire-a"))

    def test_bool_true_is_capable(self):
        # 回归：vision: true（布尔）曾让 `wire in True` 抛 TypeError。
        self.assertTrue(channel_takes_images(channel(True), "wire-a"))

    def test_bool_false_excludes(self):
        self.assertFalse(channel_takes_images(channel(False), "wire-a"))

    def test_list_restricts_to_listed_wires(self):
        ch = channel(["glm-5.3-flash"])
        self.assertTrue(channel_takes_images(ch, "glm-5.3-flash"))
        self.assertFalse(channel_takes_images(ch, "deepseek-flash"))

    def test_vision_model_implies_capable(self):
        ch = channel(False, vision_model="omni-flash")
        self.assertTrue(channel_takes_images(ch, "wire-a"))


if __name__ == "__main__":
    unittest.main()
