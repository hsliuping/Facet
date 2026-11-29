"""Model capability store: verified per-channel model abilities.

Routing used to trust *config-declared* vision marks only; channels without
one were silently assumed capable, so a text-only model (电信 xing4.1-preview)
could swallow an image request and answer "I cannot see images" with a 200 —
no failure signal, no failover. The capability verification sweep closes that
loop: every enabled channel without a config mark gets one tiny solid-color
image probe; the judged verdict ("capable" / "text_only") is stored here and
the vision filter refuses unverified channels until the sweep fills their
data. Config marks always win over stored verdicts (operator override).
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

# 判定词表：模型真能看到图时，回答应包含目标颜色（中文或英文）。
BLIND_PHRASES = (
    "看不到", "无法看到", "无法识别", "无法查看", "无法处理", "无法分析图片",
    "不能看到", "不能识别", "不能查看", "不能处理",
    "没有图片", "未提供图片", "没有检测到图片", "收到图片",
    "无法直接", "文本模型", "纯文本",
    "no image", "cannot see", "can't see", "not able to see",
    "as a text", "text-based", "text model", "unable to",
)
# 上游明确拒绝图片输入 → 纯文本（要同时提到图片类词汇，泛泛的 400 不算）。
REJECT_IMAGE_MARKERS = ("不支持", "不支持图片", "不支持多模态", "unsupported",
                        "not support", "does not support", "invalid content type")
IMAGE_REJECT_CONTEXT = ("图片", "图像", "image", "vision", "multimodal",
                        "image_url", "content")
# 上游因为图片尺寸/格式报错 → 它真的在处理图（vision 可用）。
IMAGE_SIZE_MARKERS = ("尺寸", "像素", "分辨率", "宽", "高", "大小",
                      "width", "height", "pixel", "dimension", "resolution",
                      "image size", "too large", "too small", "minimum")

CAPABLE = "capable"
TEXT_ONLY = "text_only"


def judge_vision_probe(expected: list[str], status: int, content: str,
                       reasoning: str = "", error: str = "") -> str | None:
    """判读一次视觉探测的结果；无法判定返回 None（不写能力数据）。

    expected 是目标颜色的回答词表（如 ["红色", "red"]）。
    """
    text = f"{content or ''}\n{reasoning or ''}".lower()
    expected_low = [w.lower() for w in expected]
    if status == 200:
        if any(word in text for word in expected_low):
            return CAPABLE
        for phrase in BLIND_PHRASES:
            if phrase.lower() in text:
                return TEXT_ONLY
        # 有实质回答但既没说对颜色也没自称看不到 → 模型行为异常，不定论。
        return None
    if status in (400, 404, 413, 422):
        low_error = (error or "").lower()
        if any(marker.lower() in low_error for marker in IMAGE_SIZE_MARKERS) \
                and any(marker.lower() in low_error for marker in
                        ("image", "图片", "图像", "width", "height", "pixel",
                         "dimension", "size", "分辨率", "尺寸")):
            return CAPABLE
        if any(marker.lower() in low_error for marker in REJECT_IMAGE_MARKERS) \
                and any(marker.lower() in low_error for marker in IMAGE_REJECT_CONTEXT):
            return TEXT_ONLY
    return None


class CapabilityStore:
    """data/model-capabilities.json：渠道 × wire 模型 → 已验真的能力。"""

    def __init__(self, path, on_error=None, on_ok=None):
        self.path = Path(path) if path else None
        self.on_error = on_error
        self.on_ok = on_ok
        self._lock = threading.RLock()
        self._entries: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if not self.path:
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._entries = raw
        except (OSError, ValueError):
            self._entries = {}

    def _save(self) -> None:
        if not self.path:
            return
        try:
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self._entries, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            if self.on_error:
                self.on_error("capability", exc)
        else:
            if self.on_ok:
                self.on_ok("capability")

    @staticmethod
    def _key(channel: str, wire: str) -> str:
        return f"{channel}:{wire}"

    def verdict(self, channel: str, wire: str) -> str | None:
        """已验真的能力判定；无记录返回 None（未知）。"""
        with self._lock:
            entry = self._entries.get(self._key(channel, wire))
        if not isinstance(entry, dict):
            return None
        value = entry.get("vision")
        return value if value in (CAPABLE, TEXT_ONLY) else None

    def record(self, channel: str, wire: str, vision: str,
               evidence: str = "") -> None:
        if vision not in (CAPABLE, TEXT_ONLY):
            return
        with self._lock:
            self._entries[self._key(channel, wire)] = {
                "channel": channel, "wire_model": wire, "vision": vision,
                "evidence": str(evidence)[:200],
                "verified_at": time.time(),
            }
            self._save()

    def snapshot(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self._entries, ensure_ascii=False))
