"""升级通知按部署形态生成指引（T2.6 增强）。

四种部署形态（docker / windows / macos / linux）的升级方式完全不同，
通知必须按形态给正确的操作指引，而不是一律提示下载安装包。
"""
import json
import types

from facet.gateway import center


def _client(version="1.1.1"):
    client = center.CenterClient.__new__(center.CenterClient)
    client.version = version
    client._state = {"pending": []}
    client._save_state = lambda: None
    return client


def _releases(version="1.1.2"):
    return json.dumps({
        "version": version,
        "notes": "修复若干问题",
        "published_at": "2026-12-02T08:00:00Z",
        "url": "https://github.com/hsliuping/Facet/releases/tag/v1.1.2",
        "installer": {"platform": "windows", "format": "exe",
                      "url": "https://example.test/Facet-Setup-1.1.2.exe"},
    }).encode("utf-8")


def _check(client, monkeypatch, kind):
    monkeypatch.setattr(center, "deployment_kind", lambda: kind)
    monkeypatch.setattr(client, "_http_get", lambda url: (200, _releases(), ""))
    summary = {"updates": None, "errors": []}
    client._check_updates("https://center.test", {}, summary)
    return summary, client._state["pending"][0]


def test_guidance_per_deployment_kind():
    hint, label = center.update_guidance("docker", "1.1.2")
    assert "docker pull hsliup/facet:1.1.2" in hint
    assert label == "查看发布页"
    hint, label = center.update_guidance("windows", "1.1.2")
    assert "安装包" in hint and label == "下载安装包"
    hint, _ = center.update_guidance("macos", "1.1.2")
    assert "install.sh" in hint
    hint, _ = center.update_guidance("linux", "1.1.2")
    assert "pip install -U facet-models==1.1.2" in hint


def test_deployment_kind_detection(monkeypatch):
    monkeypatch.setattr(center, "Path",
                        lambda p: types.SimpleNamespace(exists=lambda: True))
    assert center.deployment_kind() == "docker"
    monkeypatch.setattr(center, "Path",
                        lambda p: types.SimpleNamespace(exists=lambda: False))
    monkeypatch.setattr(center.sys, "platform", "win32")
    assert center.deployment_kind() == "windows"
    monkeypatch.setattr(center.sys, "platform", "darwin")
    assert center.deployment_kind() == "macos"
    monkeypatch.setattr(center.sys, "platform", "linux")
    assert center.deployment_kind() == "linux"


def test_update_item_carries_kind_and_time(monkeypatch):
    summary, item = _check(_client(), monkeypatch, "docker")
    assert summary["updates"] == "1.1.2"
    assert item["deploy_kind"] == "docker"
    assert item["published_at"] == "2026-12-02T08:00:00Z"
    assert item["created_at"]
    assert "docker pull hsliup/facet:1.1.2" in item["summary"]
    assert item["action"]["label"] == "查看发布页"


def test_windows_item_keeps_installer_download(monkeypatch):
    """Windows 形态：按钮走 /api/center/installer 验签下载（不用 action.url），
    action.url 作为兜底发布页兜底，两种形态各得其所。"""
    _, item = _check(_client(), monkeypatch, "windows")
    assert item["deploy_kind"] == "windows"
    assert item["action"]["label"] == "下载安装包"
    assert item["action"]["url"] == "https://github.com/hsliuping/Facet/releases/tag/v1.1.2"
    assert "安装包" in item["summary"]


def test_newer_version_replaces_stale_update_item(monkeypatch):
    """连续发版：新版本通知替换旧版本通知，其他类型消息不受影响。"""
    client = _client()
    client._state = {"pending": [
        {"id": "update:1.1.2", "kind": "update", "unread": True},
        {"id": "vendor:foo", "kind": "vendor_new", "unread": True},
    ]}
    monkeypatch.setattr(center, "deployment_kind", lambda: "windows")
    monkeypatch.setattr(client, "_http_get",
                        lambda url: (200, _releases("1.1.3"), ""))
    summary = {"updates": None, "errors": []}
    client._check_updates("https://center.test", {}, summary)
    ids = [i["id"] for i in client._state["pending"]]
    assert "update:1.1.3" in ids
    assert "update:1.1.2" not in ids
    assert "vendor:foo" in ids
