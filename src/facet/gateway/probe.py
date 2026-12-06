"""One-shot upstream probes behind the console's test buttons.

Deliberately independent of App / StateStore: a probe must never change
cooldowns, usage counters, sticky sessions or the request audit log. It sends
one minimal non-streaming completion, so an unsaved channel or subscription
can be validated before it is applied.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .core import (ANTHROPIC, OPENAI, PROTOCOLS, VERSIONED_BASE, open_with_proxy,
                   resolve_secret, upstream_path_for, apply_upstream_headers)

DEFAULT_TIMEOUT = 8.0
# The console's test button is a single manual click, so it can afford to wait
# out a slow relay: foreign vendors reached through an outbound proxy inside a
# container routinely need 10-20s for the TLS handshake yet still succeed. The
# cyclic health prober keeps DEFAULT_TIMEOUT so a hung node cannot stall it.
TEST_TIMEOUT = 60.0
MAX_CHANNELS = 8
PING_PROMPT = "ping"
ENV_VAR_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

STATUS_HINTS = {
    400: "请求被上游拒绝，检查模型名与参数是否受支持",
    401: "密钥无效或权限不足，检查 api_key / env 变量",
    403: "密钥无效或权限不足，检查 api_key / env 变量",
    404: "上游路径不存在，检查 base_url 与 upstream_path 是否重复版本段",
    429: "上游额度或限流，渠道可能仍在冷却",
}


def hint_for(status: int) -> str:
    if status in STATUS_HINTS:
        return STATUS_HINTS[status]
    if 500 <= status < 600:
        return "上游服务异常，稍后重试"
    return "上游返回非 2xx 状态"


def _mask_secret(value) -> str:
    """Recognisable, but never persisted in plaintext."""
    text = str(value or "")
    if not text:
        return "<empty>"
    if text == "***":
        return "***"
    if len(text) <= 8:
        return f"<{len(text)} chars>"
    return f"{text[:4]}…{text[-4:]} ({len(text)} chars)"


def describe_key(raw) -> dict:
    """Explain how a draft api_key was interpreted; never expose the secret."""
    text = str(raw.get("api_key") or "") if isinstance(raw, dict) else ""
    if not text or text == "***":
        return {"raw": "<empty>" if not text else "***", "source": "none",
                "resolved": False,
                "note": "密钥字段为空或仍是 ***：新增渠道请直接粘贴明文 API Key"}
    if text.startswith("env:"):
        var = text[4:]
        legal = bool(ENV_VAR_NAME.fullmatch(var))
        shown = var if legal else _mask_secret(var)
        present = bool(legal and var in os.environ)
        if not legal:
            note = ("env: 后面不是合法变量名，看起来是把明文 API Key 误加到了 env: 后面；"
                    "请去掉 env: 前缀，直接粘贴密钥")
        elif not present:
            note = f"容器里没有环境变量 {var}；需在 compose.yaml 的 environment 注入并重建容器"
        else:
            note = f"已从环境变量 {var} 读取"
        return {"raw": "env:" + shown, "source": "env-ref", "env_var": shown,
                "env_var_valid_name": legal, "env_var_present": present,
                "resolved": bool(resolve_secret(text)), "note": note}
    return {"raw": _mask_secret(text), "source": "literal", "resolved": True,
            "note": "已使用明文密钥"}


def _usable(value) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    return bool(text) and text != "*" and not text.startswith("REPLACE_")


def pick_model(models, requested: str | None = None) -> str | None:
    """Resolve a concrete wire model from an exposed -> wire mapping."""
    if not isinstance(models, dict):
        return None
    if requested:
        mapped = models.get(requested)
        return mapped if _usable(mapped) else requested
    auto = models.get("auto")
    if _usable(auto):
        return auto
    for exposed, wire in models.items():
        if exposed in ("auto", "*") or not _usable(wire):
            continue
        return wire
    return None


def validate_channel(raw) -> dict:
    """Validate one draft channel; mirrors the single-channel rules in parse_config."""
    if not isinstance(raw, dict):
        raise ValueError("channel 必须是对象")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValueError("渠道名称不能为空")
    protocol = raw.get("protocol") or OPENAI
    if protocol not in PROTOCOLS:
        raise ValueError(f"protocol 必须是 {PROTOCOLS} 之一")
    base_url = str(raw.get("base_url") or "").strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise ValueError(f"渠道 {name}: base_url 必须是 http(s) URL")
    upstream_path = raw.get("upstream_path") or None
    if upstream_path is not None:
        if (not isinstance(upstream_path, str) or not upstream_path.startswith("/")
                or "://" in upstream_path):
            raise ValueError(f"渠道 {name}: upstream_path 必须是以 / 开头的路径")
        upstream_path = upstream_path.rstrip("/") or "/"
    models = raw.get("models") or {}
    if not isinstance(models, dict) or not models:
        raise ValueError(f"渠道 {name}: 至少配置一条模型映射")
    api_key = raw.get("api_key")
    if api_key in (None, "", "***"):
        api_key = None
    proxy = resolve_secret(str(raw.get("proxy") or "").strip()) or ""
    if proxy and not proxy.lower().startswith(("http://", "https://")):
        raise ValueError(f"渠道 {name}: 代理必须是 http(s):// 地址")
    return {
        "name": name,
        "protocol": protocol,
        "base_url": base_url,
        "api_key": resolve_secret(api_key),
        "models": dict(models),
        "upstream_path": upstream_path,
        "proxy": proxy,
    }


def _reply_excerpt(raw: bytes, protocol: str) -> str:
    try:
        data = json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace").strip()[:120]
    if protocol == OPENAI:
        choices = data.get("choices") or []
        first = choices[0] if choices and isinstance(choices[0], dict) else {}
        text = (first.get("message") or {}).get("content") or ""
    else:
        blocks = data.get("content") or []
        first = blocks[0] if blocks and isinstance(blocks[0], dict) else {}
        text = first.get("text") or ""
    return str(text).strip()[:120]


def _error_excerpt(raw: bytes) -> str:
    try:
        data = json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace").strip()[:300] or "上游未返回可读错误"
    if not isinstance(data, dict):
        return str(data)[:300]
    err = data.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or err)[:300]
    return str(err or data.get("message") or data)[:300]


# ---------- 视觉能力探测（capability.py 验真 sweep 使用） ----------

def _solid_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """纯 stdlib 生成纯色 PNG（验真用小色块图，不引 PIL 依赖）。"""
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        piece = struct.pack(">I", len(data)) + tag + data
        return piece + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


# 每次探测随机挑一种颜色，避免上游对固定请求做缓存作弊。
VISION_COLORS = [
    (("红色", "red"), (255, 0, 0)),
    (("蓝色", "blue"), (0, 0, 255)),
    (("绿色", "green"), (0, 128, 0)),
]
VISION_QUESTION = "这张图片的主色调是什么？只回答颜色名称。"
# 推理型模型会先烧掉大量 token 再输出正文；太小会让 finish_reason=length
# 的空正文被误判成「看不到图」。
VISION_MAX_TOKENS = 800


def probe_vision(raw, model: str | None = None,
                 timeout: float = TEST_TIMEOUT) -> dict:
    """发一条带小色块图的消息，探测渠道的视觉能力。

    返回 {ok, name, model, status, content, reasoning, error, latency_ms}；
    不改冷却/用量/审计，与 probe_channel 同样的独立性约束。
    """
    import random

    fallback_name = str(raw.get("name") or "") if isinstance(raw, dict) else ""
    try:
        channel = validate_channel(raw)
    except ValueError as exc:
        return {"ok": False, "name": fallback_name, "error": str(exc)}
    wire = pick_model(channel["models"], model)
    if not wire:
        return {"ok": False, "name": channel["name"],
                "error": "没有可用的探测模型（auto 映射为 * 或占位值）"}

    (expected, rgb) = random.choice(VISION_COLORS)
    image_b64 = base64.b64encode(_solid_png(64, 64, rgb)).decode("ascii")
    protocol = channel["protocol"]
    if protocol == OPENAI:
        content = [
            {"type": "text", "text": VISION_QUESTION},
            {"type": "image_url",
             "image_url": {"url": "data:image/png;base64," + image_b64}},
        ]
    else:  # ANTHROPIC
        content = [
            {"type": "image", "source": {"type": "base64",
                                         "media_type": "image/png",
                                         "data": image_b64}},
            {"type": "text", "text": VISION_QUESTION},
        ]
    payload = {"model": wire, "messages": [{"role": "user", "content": content}],
               "max_tokens": VISION_MAX_TOKENS}
    if protocol == OPENAI:
        payload["stream"] = False

    url = channel["base_url"] + upstream_path_for(
        channel["base_url"], channel["upstream_path"], protocol)
    headers = {"Content-Type": "application/json"}
    if channel["api_key"]:
        if protocol == OPENAI:
            headers["Authorization"] = "Bearer " + channel["api_key"]
        else:
            headers["x-api-key"] = channel["api_key"]
    if protocol == ANTHROPIC:
        headers["anthropic-version"] = "2023-06-01"
    apply_upstream_headers(headers, url, body=payload,
                           api_key=channel["api_key"] or "")

    result = {"ok": False, "name": channel["name"], "model": wire,
              "expected": list(expected), "status": 0,
              "content": "", "reasoning": "", "error": "", "latency_ms": 0}
    started = time.monotonic()
    try:
        req = Request(url, data=json.dumps(payload).encode("utf-8"),
                      headers=headers, method="POST")
        with open_with_proxy(req, timeout, channel.get("proxy") or "") as resp:
            raw_body = resp.read(65536)
        result["latency_ms"] = round((time.monotonic() - started) * 1000)
        try:
            data = json.loads(raw_body)
        except ValueError:
            result["error"] = raw_body.decode("utf-8", "replace")[:300]
            return result
        if protocol == OPENAI:
            choices = data.get("choices") or []
            first = choices[0] if choices and isinstance(choices[0], dict) else {}
            message = first.get("message") or {}
            result["content"] = str(message.get("content") or "").strip()
            result["reasoning"] = str(message.get("reasoning_content") or "").strip()
        else:
            blocks = data.get("content") or []
            parts = [b.get("text") or "" for b in blocks if isinstance(b, dict)]
            result["content"] = "\n".join(p for p in parts if p).strip()
        result["status"] = resp.status
        result["ok"] = True
    except HTTPError as exc:
        result["latency_ms"] = round((time.monotonic() - started) * 1000)
        result["status"] = exc.code
        result["error"] = _error_excerpt(exc.read(4096))
    except (URLError, TimeoutError, OSError) as exc:
        result["latency_ms"] = round((time.monotonic() - started) * 1000)
        result["error"] = str(exc)[:200]
    return result


def probe_channel(raw, model: str | None = None,
                  timeout: float = DEFAULT_TIMEOUT) -> dict:
    """Send one minimal completion to a draft channel and report the outcome."""
    fallback_name = str(raw.get("name") or "") if isinstance(raw, dict) else ""
    try:
        channel = validate_channel(raw)
    except ValueError as exc:
        return {"ok": False, "name": fallback_name, "error": str(exc),
                "hint": "请先补齐渠道配置"}

    name = channel["name"]
    wire = pick_model(channel["models"], model)
    if not wire:
        return {"ok": False, "name": name,
                "error": "没有可用的测试模型（auto 映射为 * 或仍是占位值）",
                "hint": "在「测试模型」里填一个该渠道支持的模型名"}

    protocol = channel["protocol"]
    path = upstream_path_for(channel["base_url"], channel["upstream_path"], protocol)
    url = channel["base_url"] + path

    payload = {"model": wire, "messages": [{"role": "user", "content": PING_PROMPT}],
               "max_tokens": 16}
    if protocol == OPENAI:
        payload["stream"] = False
    headers = {"Content-Type": "application/json"}
    auth = "none"
    if channel["api_key"]:
        if protocol == OPENAI:
            headers["Authorization"] = "Bearer " + channel["api_key"]
            auth = "bearer"
        else:
            headers["x-api-key"] = channel["api_key"]
            auth = "x-api-key"
    if protocol == ANTHROPIC:
        headers["anthropic-version"] = "2023-06-01"
    apply_upstream_headers(headers, url,
        body=payload, api_key=channel["api_key"] or "")

    safe_headers = dict(headers)
    if "Authorization" in safe_headers:
        safe_headers["Authorization"] = "Bearer " + _mask_secret(channel["api_key"])
    if "x-api-key" in safe_headers:
        safe_headers["x-api-key"] = _mask_secret(channel["api_key"])

    result = {
        "ok": False, "name": name, "model": wire, "path": path,
        "protocol": protocol, "url": url, "auth": auth,
        "key": describe_key(raw),
        "debug": {
            "request": {"method": "POST", "url": url,
                        "headers": safe_headers, "body": dict(payload)},
            "response": None,
        },
    }
    started = time.monotonic()
    try:
        req = Request(url, data=json.dumps(payload).encode("utf-8"),
                      headers=headers, method="POST")
        with open_with_proxy(req, timeout, channel.get("proxy") or "") as resp:
            body = resp.read(8192)
            reply = _reply_excerpt(body, protocol)
            result.update(ok=True, http_status=resp.status,
                          latency_ms=round((time.monotonic() - started) * 1000),
                          reply=reply)
            result["debug"]["response"] = {"http_status": resp.status, "body": reply}
    except HTTPError as exc:
        text = _error_excerpt(exc.read(4096))
        hint = hint_for(exc.code)
        if exc.code in (401, 403):
            hint = ("请求没有携带密钥：在「密钥」字段填明文 API Key；"
                    "若写 env:VAR，需把该变量注入容器环境变量"
                    if auth == "none" else
                    "密钥已发送但被上游拒绝：确认 API Key 正确、未过期，且对该模型有权限")
        elif exc.code == 404 and re.search(r"/v\d+/v\d+/", url):
            hint = ("URL 里出现了重复版本段（如 /v3/v1/）：清空「上游路径」让系统自动选择，"
                    "或只填 /chat/completions")
        result.update(http_status=exc.code,
                      latency_ms=round((time.monotonic() - started) * 1000),
                      error=text, hint=hint)
        result["debug"]["response"] = {"http_status": exc.code, "body": text[:600]}
    except (URLError, TimeoutError, OSError) as exc:
        result.update(latency_ms=round((time.monotonic() - started) * 1000),
                      error=str(exc)[:200],
                      hint="无法连接或超时，检查 base_url、网络与代理")
        result["debug"]["response"] = {"transport_error": str(exc)[:200]}
    except Exception as exc:  # keep the console alive on unexpected upstream shapes
        result.update(latency_ms=round((time.monotonic() - started) * 1000),
                      error=str(exc)[:200],
                      hint="探测出现未预期的异常：检查 base_url 是否可达、代理是否可用，或调大超时时间")
        result["debug"]["response"] = {"exception": repr(exc)[:200]}
    return result


def models_path_for(base_url: str, upstream_path: str | None) -> str:
    """Path of the upstream model listing (GET) for a channel."""
    if upstream_path:
        stem = re.sub(r"/(?:chat/completions|messages|responses)$", "", upstream_path)
        return stem + "/models"
    if VERSIONED_BASE.search(base_url.rstrip("/")):
        return "/models"
    return "/v1/models"


def parse_model_list(payload) -> list[str]:
    """Extract model ids from the many shapes /models endpoints return."""
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("data")
        if not isinstance(items, list):
            items = payload.get("models")
        if not isinstance(items, list):
            return []
    else:
        return []
    ids = set()
    for item in items:
        if isinstance(item, str):
            ids.add(item)
        elif isinstance(item, dict):
            name = item.get("id") or item.get("name") or item.get("model")
            if isinstance(name, str) and name:
                ids.add(name)
    return sorted(ids)


# Vendor catalogs list every registered id; ids matching these fragments are
# embedding/speech/OCR/guard utilities that cannot answer a chat completion.
NON_CHAT_PATTERNS = (
    "embed", "reward", "rerank", "clip", "riva", "guard", "content-safety",
    "parse", "detector", "diffusion", "kosmos", "deplot", "fuyu", "neva",
    "vila", "transcribe", "tts", "asr", "speech", "whisper", "ocr",
    "seedream", "seedance",
)


def is_chat_model(model: str) -> bool:
    """Heuristic: False for ids that cannot serve chat completions."""
    low = str(model).lower()
    return not any(p in low for p in NON_CHAT_PATTERNS)


def is_embedding_model(model) -> bool:
    """全系统唯一的 embedding 模型识别口径：目录 id 含 embed 片段。

    embeddings 路由按采集到的渠道目录发现向量后端（而非人工钉模型），
    渠道卡片与运行状态页复用此判断，避免各入口口径分裂。
    """
    return "embed" in str(model or "").lower()


# OpenRouter-style free variants end with ":free"; some vendors use "-free".
FREE_ID_RE = re.compile(r"(:free|-free)$", re.IGNORECASE)


def is_free_model(model) -> bool:
    """全系统唯一的免费模型识别口径：认 :free / -free 后缀。

    model_tier、免费基线 eligibility、免费候选池、渠道编辑器与向导前端
    均复用此判断；新增/调整免费后缀规则只改这一处，避免各入口口径分裂。
    """
    return bool(FREE_ID_RE.search(str(model or "")))


def pick_probe_model(models, prefer_free: bool = False) -> str:
    """First chat-capable id for a probe/wizard test.

    Catalogs come back sorted alphabetically, so speech or embedding ids
    (xiaomi's mimo-v2.5-asr, openrouter's MiniMax/speech-02-hd, ...) can lead
    the list and a chat-completion probe against them is rejected upstream.
    Falls back to the first id when nothing looks like a chat model.

    prefer_free picks the first chat-capable free-tier id (":free"/"-free")
    before falling back — a 免费 channel whose catalog leads with paid ids
    (openrouter's aion-labs/amazon block) must not get a paid default test
    model just because it sorts first.
    """
    ids = [str(m) for m in (models or []) if m]
    if prefer_free:
        for model in ids:
            if is_free_model(model) and is_chat_model(model):
                return model
    for model in ids:
        if is_chat_model(model):
            return model
    return ids[0] if ids else ""


def probe_models(raw, timeout: float = DEFAULT_TIMEOUT, attempts: int = 1) -> dict:
    """Fetch one channel's upstream model catalog (GET .../models).

    Read-only: sends no completion, touches no cooldown/usage/audit state.

    attempts > 1 retries transient transport errors only (handshake timeouts,
    connection resets). A Docker VM NAT path can drop random TLS handshakes
    (observed: dashscope inside Docker Desktop loses ~40-50% of handshakes
    while the host path is clean), so a probe retry is cheaper than surfacing
    "无法连接" for a channel that is actually reachable. HTTP errors (401/404)
    are definitive answers and never retried.
    """
    fallback_name = str(raw.get("name") or "") if isinstance(raw, dict) else ""
    try:
        channel = validate_channel(raw)
    except ValueError as exc:
        return {"ok": False, "name": fallback_name, "error": str(exc),
                "hint": "请先补齐渠道配置"}

    name = channel["name"]
    protocol = channel["protocol"]
    path = models_path_for(channel["base_url"], channel["upstream_path"])
    url = channel["base_url"] + path

    headers = {}
    if channel["api_key"]:
        if protocol == OPENAI:
            headers["Authorization"] = "Bearer " + channel["api_key"]
        else:
            headers["x-api-key"] = channel["api_key"]
    if protocol == ANTHROPIC:
        headers["anthropic-version"] = "2023-06-01"
    apply_upstream_headers(headers, url, api_key=channel["api_key"] or "")

    last: dict = {}
    for _ in range(max(1, attempts)):
        started = time.monotonic()
        try:
            req = Request(url, headers=headers, method="GET")
            with open_with_proxy(req, timeout, channel.get("proxy") or "") as resp:
                models = parse_model_list(json.loads(resp.read(2_000_000)))
                return {"ok": True, "name": name, "endpoint": url, "path": path,
                        "http_status": resp.status,
                        "latency_ms": round((time.monotonic() - started) * 1000),
                        "models": models, "count": len(models)}
        except HTTPError as exc:
            text = _error_excerpt(exc.read(4096))
            return {"ok": False, "name": name, "endpoint": url, "path": path,
                    "http_status": exc.code,
                    "latency_ms": round((time.monotonic() - started) * 1000),
                    "error": text, "hint": hint_for(exc.code)}
        except (URLError, TimeoutError, OSError) as exc:
            last = {"ok": False, "name": name, "endpoint": url, "path": path,
                    "latency_ms": round((time.monotonic() - started) * 1000),
                    "error": str(exc)[:200],
                    "hint": "无法连接或超时，检查 base_url、网络与代理"}
        except Exception as exc:  # keep the console alive on unexpected upstream shapes
            return {"ok": False, "name": name, "endpoint": url, "path": path,
                    "latency_ms": round((time.monotonic() - started) * 1000),
                    "error": repr(exc)[:200],
                    "hint": "上游响应不是可解析的模型清单"}
    return last
