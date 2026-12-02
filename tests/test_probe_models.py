"""probe_models 的瞬时网络错误重试语义。

Docker VM 的 NAT 路径会随机丢掉 TLS 握手（百炼实测约四成失败），控制台拉模型
用 attempts=3 自愈；HTTP 4xx/5xx 是上游的明确答复，不重试。
"""
from __future__ import annotations

import io
import json
from urllib.error import HTTPError, URLError

import pytest

from facet.gateway import probe


class _Resp:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def read(self, n=None):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _channel() -> dict:
    return {"name": "dash", "base_url": "https://example.test/v1",
            "protocol": "openai", "api_key": "sk-test",
            "models": {"auto": "*"}}


def test_transient_error_retried_then_succeeds(monkeypatch):
    calls = {"n": 0}

    def flaky(req, timeout, proxy=""):
        calls["n"] += 1
        if calls["n"] < 3:
            raise URLError("handshake timed out")
        return _Resp(200, json.dumps({"data": [{"id": "qwen3-max"}]}).encode())

    monkeypatch.setattr(probe, "open_with_proxy", flaky)
    result = probe.probe_models(_channel(), attempts=3)
    assert result["ok"] is True
    assert calls["n"] == 3
    assert result["http_status"] == 200
    assert result["models"] == ["qwen3-max"]


def test_transient_error_exhausted_returns_last_error(monkeypatch):
    def always_fails(req, timeout, proxy=""):
        raise URLError("The handshake operation timed out")

    monkeypatch.setattr(probe, "open_with_proxy", always_fails)
    result = probe.probe_models(_channel(), attempts=3)
    assert result["ok"] is False
    assert "handshake" in result["error"]
    assert result["hint"] == "无法连接或超时，检查 base_url、网络与代理"


def test_transient_error_single_attempt_by_default(monkeypatch):
    calls = {"n": 0}

    def once(req, timeout, proxy=""):
        calls["n"] += 1
        raise URLError("reset")

    monkeypatch.setattr(probe, "open_with_proxy", once)
    probe.probe_models(_channel())
    assert calls["n"] == 1


def test_http_error_never_retried(monkeypatch):
    calls = {"n": 0}

    def http_error(req, timeout, proxy=""):
        calls["n"] += 1
        raise HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b""))

    monkeypatch.setattr(probe, "open_with_proxy", http_error)
    result = probe.probe_models(_channel(), attempts=3)
    assert result["ok"] is False
    assert result["http_status"] == 401
    assert calls["n"] == 1
