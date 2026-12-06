"""Locate and launch the DeepSeek Harness (DSH) web console.

DSH is an external Node client (`@deepseek-ai/dsh`), not part of Facet:
its `facet-web` profile points the provider at this gateway. The console
only needs to know whether the CLI is installed, which profile it runs, and
where to reach it, so this module reports that state and spawns the profile
when asked.

The CLI writes its tokenised URL to stdout (`dsh web: http://...?token=...`).
Nothing is persisted here: a URL obtained by another shell is not reusable,
so only a process spawned by this module is reported as openable.

The model picker inside DSH is built from the profile's *static* `models`
list, not from the gateway's GET /v1/models, so `sync_models` rewrites that
block before every launch: the router's auto ids stay selectable next to every
backend id the console currently routes to.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

WEB_PROFILE = "facet-web"
URL_LINE = re.compile(r"dsh web: (https?://\S+)")
BASE_URL_LINE = re.compile(r"^\s*baseURL:\s*(\S+)\s*$", re.MULTILINE)
MODELS_LINE = re.compile(r"^\s*models:\s*$")
PORT_IN_USE = re.compile(r"EADDRINUSE.*:(\d+)")
LOG_LINES = 80
START_TIMEOUT = 90.0
DEFAULT_BASE_URL = "http://127.0.0.1:8787"

# —— 按需安装（1.2.0 起：安装包不再捆绑 node + dsh）——
# 版本与 docker/Dockerfile 的 DSH_VERSION/NODE_VERSION、macOS install.sh
# 的对应常量保持一致，三处改动需同步。
DSH_INSTALL_VERSION = "0.2.2-rc.1"
NODE_INSTALL_VERSION = "22.23.5"
# 下载源：npmmirror 在国内稳定，nodejs.org 官方源兜底；失败提示手动路径。
_NODE_URLS = [
    (f"https://registry.npmmirror.com/-/binary/node/v{NODE_INSTALL_VERSION}"
     f"/node-v{NODE_INSTALL_VERSION}-win-x64.zip"),
    (f"https://nodejs.org/dist/v{NODE_INSTALL_VERSION}"
     f"/node-v{NODE_INSTALL_VERSION}-win-x64.zip"),
]
DOWNLOAD_TIMEOUT = 600.0
# npm 包源：npmmirror 国内镜像优先，npmjs.org 官方源兜底。npm install 不指定
# registry 时会直连官方源，国内常常超时——与 node 二进制下载同一个理由。
_NPM_REGISTRIES = [
    "https://registry.npmmirror.com",
    "https://registry.npmjs.org",
]


def registry_name(registry: str) -> str:
    """把 registry URL 转成给用户看的短名（进度文案用）。"""
    return "npmmirror" if "npmmirror" in registry else "npmjs.org"


def log_npm_failure(registry: str, result) -> None:
    """记录一次失败的 registry 尝试（调试用，不影响控制流）。"""
    try:
        _install_state["detail"] = (
            f"{registry_name(registry)} 失败，换下一个源重试")
    except Exception:
        pass


_INSTALL_LOCK = threading.Lock()
# 下载 opener 缓存：None 表示尚未探测。
_download_opener = None


def _windows_system_proxy() -> str:
    """读取 Windows 用户代理设置；PAC 里也尝试提取显式 PROXY。

    urllib 只认 HTTP(S)_PROXY 环境变量，不会执行系统 PAC 脚本。国内机器
    常见配置是「PAC + 本地代理端口」，直连会出现 DNS 失败或假 404，
    所以这里主动从注册表/PAC 文本里找出可用代理。
    """
    if sys.platform != "win32":
        return ""
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if enabled:
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
                if server:
                    return _normalize_proxy(str(server))
            pac, _ = winreg.QueryValueEx(key, "AutoConfigURL")
    except (OSError, ValueError):
        return ""
    try:
        req = urllib.request.Request(str(pac), headers={"User-Agent": "facet"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            text = resp.read(65536).decode("utf-8", "replace")
        # PAC 常见返回 "PROXY 127.0.0.1:10809; DIRECT"。
        match = re.search(r"PROXY\s+([A-Za-z0-9_.\-\[\]:]+)", text, re.I)
        if match:
            return _normalize_proxy(match.group(1))
    except (OSError, ValueError, urllib.error.URLError):
        pass
    return ""


def _normalize_proxy(server: str) -> str:
    value = server.strip()
    # ProxyServer 可能写成 "http=host:port;https=host:port"。
    if "=" in value and "://" not in value:
        parts = dict(item.split("=", 1) for item in value.split(";") if "=" in item)
        value = parts.get("https") or parts.get("http") or ""
    if value and "://" not in value:
        value = "http://" + value
    return value


def _build_download_opener():
    """选择下载代理并缓存。探测顺序：环境变量 → Windows 系统/PAC → 常见端口。

    每个候选只用一次轻量请求验证成本较高，这里仅按配置顺序构造 opener；
    真正下载失败时由 _download_file 清除缓存并尝试下一个候选。
    """
    global _download_opener
    if _download_opener is not None:
        return _download_opener
    candidates: list[str] = []
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(name, "").strip()
        if value:
            candidates.append(_normalize_proxy(value))
    system = _windows_system_proxy()
    if system:
        candidates.append(system)
    # 注册表 ProxyEnable=0 但 PAC 不可达时，常见本地代理仍可能在监听。
    candidates.extend(["http://127.0.0.1:10809", "http://127.0.0.1:7890",
                       "http://127.0.0.1:7897"])
    seen = set()
    proxies = [p for p in candidates if p and not (p in seen or seen.add(p))]
    _download_opener = (proxies, 0)
    return _download_opener


def _active_proxy() -> str:
    """最近一次成功下载使用的代理，供 npm install 复用。"""
    if _download_opener is None:
        return ""
    proxies, index = _download_opener
    return proxies[index] if index < len(proxies) else ""


def _download_url(url: str, dest: Path) -> None:
    """下载 URL，代理失败时自动轮换候选，最后回退直连。

    只对 node zip 等安装资源使用；网关自身的上游请求仍走原有网络配置。
    """
    global _download_opener
    proxies, index = _build_download_opener()
    attempts = list(proxies[index:]) + [""]
    last_error = None
    for proxy in attempts:
        try:
            handlers = ([urllib.request.ProxyHandler({"http": proxy, "https": proxy})]
                        if proxy else [])
            opener = urllib.request.build_opener(*handlers)
            req = urllib.request.Request(url, headers={"User-Agent": "facet"})
            with opener.open(req, timeout=DOWNLOAD_TIMEOUT) as resp, \
                    open(dest, "wb") as out:
                shutil.copyfileobj(resp, out)
            _download_opener = (proxies, max(0, proxies.index(proxy)) if proxy else 0)
            return proxy
        except (OSError, urllib.error.URLError) as exc:
            last_error = exc
            try:
                dest.unlink(missing_ok=True)
            except OSError:
                pass
            continue
    raise RuntimeError(f"下载失败（代理与直连均尝试过）：{last_error}")


# 安装进度单例：{"stage", "detail", "error", "done"}；stage ∈
# idle/download/extract/npm/done/error
_install_state: dict = {"stage": "idle", "detail": "", "error": "", "done": False}
_install_thread: threading.Thread | None = None

# 与 docker/dsh-profile 同款：provider "facet" 指向本机网关，
# apiKeyEnv 复用启动时透传的 ROUTER_API_KEY，无需用户把密钥复制进 profile。
# 官方 web 模板只启用 base + web-app，工具插件随 CLI 装好了却没挂上，
# 界面看着像空架子。追加的都是安装包里自带 patch 的官方 bundle，
# 无需联网安装，解析失败时 dsh 会跳过而不是启动失败。
_PROFILE_BUNDLES = [
    "@deepseek-ai/dsh-base",
    "@deepseek-ai/dsh-web-app",
    "@deepseek-ai/dsh-experimental-terminal-bundle",
    "@deepseek-ai/dsh-experimental-session-search",
    "@deepseek-ai/dsh-experimental-session-titles-bundle",
    "@deepseek-ai/dsh-experimental-plugin-market-bundle",
]
# 旧版本播种的 bundle 组合，用于升级已存在的 profile。
_SEEDED_BUNDLES_V1 = ["@deepseek-ai/dsh-base", "@deepseek-ai/dsh-web-app"]

_PROFILE_PACKAGE = {
    "name": "dsh-profile-facet-web",
    "private": True,
    "dependencies": {},
    "dsh": {"profile": {"bundles": _PROFILE_BUNDLES}},
}

_PROFILE_PATCH = (
    "# DSH profile seeded by the Facet gateway on first launch.\n"
    "# provider \"facet\" points at this gateway's loopback address;\n"
    "# apiKeyEnv reuses ROUTER_API_KEY handed over at launch.\n"
    "- id: agent-default-model\n"
    "  config:\n"
    "    provider: facet\n"
    "    model: facet-auto\n"
    "- id: llm-pi-ai\n"
    "  config:\n"
    "    providers:\n"
    "      facet:\n"
    "        apiKeyEnv: ROUTER_API_KEY\n"
    "        api: openai-completions\n"
    "        baseURL: {base_url}/v1\n"
    "        compat:\n"
    "          supportsDeveloperRole: false\n"
    "          maxTokensField: max_tokens\n"
    "        models:\n"
    "          - id: \"facet-auto\"\n"
    "            name: \"自动 · 默认链\"\n"
    "          - id: \"facet-cheap\"\n"
    "            name: \"自动 · 省钱链\"\n"
    "          - id: \"facet-free\"\n"
    "            name: \"自动 · 免费链\"\n"
    "- id: ui-settings-general\n"
    "  name: \"@deepseek-ai/dsh-client-ui-settings-general\"\n"
    "  config:\n"
    "    welcomeNoticeVersion: 2026-09-28.1\n"
)


def ensure_profile(profile: str = WEB_PROFILE,
                   base_url: str = DEFAULT_BASE_URL) -> None:
    """Create the facet-web profile on first launch, wired to this gateway.

    Mirrors docker/dsh-profile (seeded by the container entrypoint) so a
    Windows install works without a manual ``dsh --profile facet-web`` step.
    An existing profile is never overwritten; only the bundle list this
    module seeded itself is upgraded in place.
    """
    directory = profile_dir(profile)
    patch = directory / "cordis.patch.yml"
    manifest = directory / "package.json"
    if patch.is_file():
        # The operator (or dsh itself) already created this profile; never
        # overwrite a hand-edited patch layer with the generated wiring.
        _upgrade_bundles(manifest)
        # One thing does follow this gateway: the facet provider's baseURL.
        # A profile seeded while the gateway ran on another port (installer
        # port page, later wizard change) would otherwise keep sending DSH
        # to the dead address forever.
        _sync_base_url(base_url, profile)
        return
    directory.mkdir(parents=True, exist_ok=True)
    patch.write_text(_PROFILE_PATCH.format(base_url=base_url.rstrip("/")),
                     encoding="utf-8")
    if not manifest.is_file():
        manifest.write_text(json.dumps(_PROFILE_PACKAGE, indent=2) + "\n",
                            encoding="utf-8")


def _upgrade_bundles(manifest: Path) -> None:
    """Replace the exact bundle tuple an earlier release seeded.

    Profiles from older installs still list only base + web-app, so the
    console would stay bare after upgrading. Only a manifest that still
    carries the old tuple under our profile name is rewritten; any other
    bundle list is left alone.
    """
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict) or data.get("name") != _PROFILE_PACKAGE["name"]:
        return
    pkg = data.get("dsh")
    profile = pkg.get("profile") if isinstance(pkg, dict) else None
    if not isinstance(profile, dict) or profile.get("bundles") != _SEEDED_BUNDLES_V1:
        return
    profile["bundles"] = list(_PROFILE_BUNDLES)
    manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


# Friendly labels for the ids the router itself owns; a bare `auto:<route>`
# or `facet:<route>` falls back to the generic form below.
AUTO_LABELS = {
    "facet-auto": "自动 · 默认链",
    "facet-cheap": "自动 · 省钱链",
    "auto": "自动 · 默认链（auto）",
}

_lock = threading.Lock()
_start_lock = threading.Lock()
# profile name -> {"proc", "url", "log", "error"}
_runs: dict[str, dict] = {}


class DshError(RuntimeError):
    """Launch preconditions are not met (missing CLI/profile)."""


def home() -> Path:
    r"""DSH 的用户数据根（会话、配置档案、存储）。

    优先级：DSH_HOME 环境变量 → Facet 数据目录下的 dsh/ → ~/.dsh。
    「跟着 Facet 安装目录走」是 1.1.5 的产品决定：装到 D:\Facet115 就是
    全新环境，不会带出旧安装的聊天记录；卸载/清理 Facet 数据目录时一并对
    象。容器部署没有桌面数据目录概念，仍落 ~/.dsh（=/data/.dsh，随卷持久化）。
    """
    override = os.environ.get("DSH_HOME", "").strip()
    if override:
        return Path(override)
    data_root = os.environ.get("FACET_DATA_DIR", "").strip()
    if data_root and not _container_mode():
        return Path(data_root) / "dsh"
    return Path.home() / ".dsh"


def profile_dir(profile: str = WEB_PROFILE) -> Path:
    return home() / "profiles" / profile


def _package_bin(shim: Path) -> Path | None:
    """Resolve the package entry behind an npm shim, if it is reachable."""
    try:
        resolved = shim.resolve()
    except OSError:
        resolved = shim
    if resolved.name == "bin.js" and resolved.is_file():
        return resolved
    # npm install --prefix <dir> 把 shim 放在 <dir>/node_modules/.bin，
    # 包入口在 <dir>/node_modules/@deepseek-ai/dsh/lib/bin.js。
    if shim.parent.name.lower() == ".bin":
        nested = shim.parent.parent / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
        if nested.is_file():
            return nested
    sibling = (shim.parent / "node_modules" / "@deepseek-ai" / "dsh"
               / "lib" / "bin.js")
    if sibling.is_file():
        return sibling
    return None


def _bundled_node_name() -> str:
    """捆绑目录里 node 二进制的文件名：Windows 是 node.exe，其余平台是 node。"""
    return "node.exe" if sys.platform == "win32" else "node"


def _module_prefix() -> Path:
    """本模块所属的安装前缀（site-packages 的上一级）。

    安装包里是 <install>/runtime/Lib，脚本/venv 安装里是
    venv/lib/python3.x。按需下载的 node 与 dsh 就装到这里，保证它们属于
    Facet 自己的运行环境，而不是用户系统里的全局 Node。
    """
    return Path(__file__).resolve().parents[3]


def _container_mode() -> bool:
    """是否运行在官方容器镜像内。

    镜像构建时把 node + dsh 装到 /usr/local，属于部署环境预装的一部分，
    与用户本机 PATH 里的旧 DSH 不是一回事；只有容器模式允许从 PATH 发现。
    """
    if os.environ.get("FACET_CONTAINER") == "1":
        return True
    try:
        return Path("/.dockerenv").is_file()
    except OSError:
        return False


def _shim_name() -> str:
    return "dsh.cmd" if sys.platform == "win32" else "dsh"


def _bundle_root() -> Path | None:
    """Facet 安装前缀内的便携 node + @deepseek-ai/dsh 布局。

    安装包可能把 node 放在 <install>/node，也可能由按需安装放到
    <install>/runtime/Lib/node；macOS/venv 同理。向上遍历本模块的父目录
    即可覆盖这些布局。容器镜像的 /usr/local 不满足「node/node」结构，
    因此不会在这里被误认。
    """
    for parent in Path(__file__).resolve().parents:
        if ((parent / "node" / _bundled_node_name()).is_file()
                and (parent / "node_modules" / "@deepseek-ai" / "dsh"
                     / "lib" / "bin.js").is_file()):
            return parent
    return None


def find_cli() -> dict:
    """Return {"path", "bin", "version"}; path is the shim, bin the JS entry.

    桌面/脚本安装只搜索 Facet 自己的安装目录，**不读 PATH、%APPDATA%\\npm
    等系统全局位置**：那里可能装着旧版 DSH，曾导致控制台误报「已安装」、
    启动却跑到旧环境。找不到时由 start_web/install_client 下载到安装前缀。
    DSH_CLI 是显式覆盖（测试或高级用户指定），不属于自动搜索。
    """
    candidates: list[Path] = []
    override = os.environ.get("DSH_CLI")
    if override:
        candidates.append(Path(override))
    # 只认两个 Facet 自有位置：按需安装前缀（_install_bundle_dir）和完整
    # 捆绑根（_bundle_root，兼容旧安装包/venv 根）。不遍历盘符上层目录，
    # 也不搜索 PATH / APPDATA，避免捡到系统里的旧 DSH。
    install_dir = _install_bundle_dir()
    candidates.append(install_dir / _shim_name())
    # npm --prefix 安装的标准 shim 位置。
    candidates.append(install_dir / "node_modules" / ".bin" / _shim_name())
    # 某些 npm 版本/安装条件下不生成 .bin shim；包入口始终存在，直接作为
    # 候选（path 与 bin 都指向 bin.js，启动时用便携 node 执行）。
    package_entry = install_dir / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
    candidates.append(package_entry)
    bundle = _bundle_root()
    if bundle and bundle != install_dir:
        candidates.append(bundle / _shim_name())
        candidates.append(bundle / "node_modules" / ".bin" / _shim_name())
        candidates.append(bundle / "node_modules" / "@deepseek-ai" / "dsh"
                          / "lib" / "bin.js")
    if _container_mode():
        which = shutil.which("dsh")
        if which:
            candidates.append(Path(which))
        candidates.extend((Path("/usr/local/bin/dsh"), Path("/usr/bin/dsh")))
    for path in candidates:
        if not path.is_file():
            continue
        bin_path = _package_bin(path)
        if not _container_mode():
            # 桌面自包含：shim 必须能解析到自带包，且便携 node 存在。
            # 只有 dsh 包没有 node 时同样按未安装处理，交由安装流程补齐。
            if not bin_path or not _node():
                continue
        version = ""
        if bin_path:
            try:
                manifest = json.loads(
                    (bin_path.parents[1] / "package.json").read_text(encoding="utf-8"))
                version = str(manifest.get("version") or "")
            except (OSError, ValueError):
                version = ""
        return {"path": str(path), "bin": str(bin_path) if bin_path else "",
                "version": version}
    return {"path": "", "bin": "", "version": ""}


def _node() -> str:
    bundle = _bundle_root()
    if bundle:
        bundled = bundle / "node" / _bundled_node_name()
        if bundled.is_file():
            return str(bundled)
    # 按需安装时 node 与 dsh 都在 _install_bundle_dir()。
    installed = _install_bundle_dir() / "node" / _bundled_node_name()
    if installed.is_file():
        return str(installed)
    if _container_mode():
        return shutil.which("node") or ""
    # 桌面环境绝不借用系统 Node：缺失时由安装流程下载便携版。
    return ""


def _command(cli: dict, profile: str, port: int | None) -> list[str]:
    args = ["--profile", profile, "--no-open"]
    if port:
        args.extend(["--port", str(port)])
    # Container deployments: dsh rejects wildcard binds and its printed URL
    # would point at the container's own loopback instead of the published
    # host address, so the entrypoint passes both through the environment.
    host = os.environ.get("DSH_WEB_HOST", "").strip()
    if host:
        args.extend(["--host", host])
    public = os.environ.get("DSH_WEB_PUBLIC_URL", "").strip()
    if public:
        args.extend(["--public-url", public])
        authority = urlsplit(public).netloc
        if authority:
            args.extend(["--trusted-host", authority])
    if cli["bin"]:
        node = _node()
        if not node:
            raise DshError("找不到 node 可执行文件，无法启动 dsh")
        return [node, cli["bin"], *args]
    shim = cli["path"]
    if sys.platform == "win32" and shim.lower().endswith((".cmd", ".bat")):
        return ["cmd.exe", "/c", shim, *args]
    return [shim, *args]


def _alive(proc: subprocess.Popen) -> bool:
    return proc.poll() is None


def _kill_with_parent(proc: subprocess.Popen) -> object | None:
    """Tie a spawned dsh to the gateway's lifetime (Windows job object).

    The tray stops the gateway with TerminateProcess, so no Python cleanup
    runs; without a kill-on-close job the node child survives, keeps the web
    port, and the next launch dies with EADDRINUSE. Returns the job handle,
    which must stay referenced for as long as the child runs.
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount",
                "OtherOperationCount", "ReadTransferCount",
                "WriteTransferCount", "OtherTransferCount")]

        class _BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimits),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.argtypes = [
            wintypes.HANDLE, wintypes.HANDLE]
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
                job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            return None
        # Popen._handle is an int; anything else (tests hand in Mocks) must
        # never reach ctypes, whose HANDLE conversion recurses on it.
        handle = getattr(proc, "_handle", None)
        if not isinstance(handle, int):
            return None
        if not kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(handle)):
            return None
        return job
    except Exception:
        return None


def _port_owner_pid(port: int) -> int | None:
    """PID currently listening on *port* (netstat keeps this dependency-free)."""
    try:
        result = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) < 5 or fields[0].upper() != "TCP":
            continue
        if fields[-2].upper() != "LISTENING":
            continue
        if fields[1].rsplit(":", 1)[-1] == str(port):
            return int(fields[-1]) if fields[-1].isdigit() else None
    return None


def _is_dsh_process(pid: int) -> bool:
    """True when *pid* is a node process running the dsh CLI."""
    script = ("(Get-CimInstance Win32_Process -Filter \"ProcessId={}\")"
              ".CommandLine").format(pid)
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    command = result.stdout.strip().lower()
    return "dsh" in command and "node" in command


def _release_port(port: int) -> bool:
    """Kill a stale dsh left listening on *port* by a previous Facet run.

    Only a node process whose command line runs dsh is touched, so an
    unrelated app that happens to use the port is left alone.
    """
    pid = _port_owner_pid(port)
    if pid is None or not _is_dsh_process(pid):
        return False
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    # Give Windows a moment to close the listening socket before retrying.
    time.sleep(0.5)
    return True


def _launch(cli: dict, profile: str, port: int | None,
            api_key: str | None) -> dict:
    """Spawn the profile and wait for its tokenised URL."""
    command = _command(cli, profile, port)
    env = dict(os.environ)
    if api_key and not env.get("ROUTER_API_KEY"):
        env["ROUTER_API_KEY"] = api_key
    node = _node()
    if node:
        # 让 dsh 及其子进程都使用 Facet 自带的便携 node，而不是系统 PATH
        # 里可能存在的旧版本。
        env["PATH"] = str(Path(node).parent) + os.pathsep + env.get("PATH", "")
    # 关键：把本实例的 DSH 数据根显式交给子进程。Facet 自己用 home() 算出
    # <数据目录>/dsh 并往那里写 profile，但 dsh 子进程没有这个环境变量时
    # 会回退到 ~/.dsh —— 结果是档案写在新目录、会话却读旧目录，装到新安装
    # 目录仍能看到上次安装的聊天记录。
    env["DSH_HOME"] = str(home())
    env["NO_COLOR"] = "1"
    kwargs = {}
    if sys.platform == "win32":
        # Detach from the console so closing the gateway shell does not
        # pop a window and keeps the agent process independent.
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    proc = subprocess.Popen(
        command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8",
        errors="replace", bufsize=1, **kwargs,
    )
    entry = {"proc": proc, "url": "", "log": [], "error": "",
             "job": _kill_with_parent(proc)}
    with _lock:
        _runs[profile] = entry
    thread = threading.Thread(target=_pump, args=(entry,), daemon=True)
    thread.start()
    deadline = time.time() + START_TIMEOUT
    while time.time() < deadline:
        if entry.get("url") or proc.poll() is not None:
            break
        time.sleep(0.2)
    return entry


def _pump(entry: dict) -> None:
    proc = entry["proc"]
    stream = proc.stdout
    if stream is None:
        return
    for line in stream:
        line = line.rstrip()
        with _lock:
            entry["log"].append(line)
            if len(entry["log"]) > LOG_LINES:
                del entry["log"][:len(entry["log"]) - LOG_LINES]
            found = URL_LINE.search(line)
            if found and not entry.get("url"):
                entry["url"] = found.group(1)


def _failure_reason(entry: dict, returncode: int | None) -> str:
    """Pick the useful line out of a crashed CLI log.

    Node prints a stack trace and a trailing version banner, so the last line
    says nothing; the leading `Error:`/`code:` line carries the real reason.
    """
    for line in entry["log"]:
        text = line.strip()
        if text.startswith("Error"):
            return _explain_failure(text)
    for line in reversed(entry["log"]):
        text = line.strip()
        if text and not text.startswith("at ") and "code:" not in text:
            return text
    return f"dsh 启动失败（退出码 {returncode}）"


def _explain_failure(text: str) -> str:
    """Translate the EADDRINUSE crash into what the operator should do.

    The raw English line is kept so start_web can still find the blocked
    port and clear the stale dsh before retrying.
    """
    busy = PORT_IN_USE.search(text)
    if busy:
        return (f"端口 {busy.group(1)} 被占用：上次退出时遗留的 dsh 还在运行，"
                f"点「启动 DSH」会自动结束它并重试（{text}）")
    return text


def _profile_base_url(directory: Path) -> str:
    patch = directory / "cordis.patch.yml"
    try:
        text = patch.read_text(encoding="utf-8")
    except OSError:
        return ""
    matches = BASE_URL_LINE.findall(text)
    return matches[-1] if matches else ""


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _models_block(lines: list[str]) -> tuple[int, int] | None:
    """Locate the `models:` list of the facet provider.

    Returns the half-open range [first item line, first line after the list),
    or None when the profile carries no such block.
    """
    entry = next((i for i, line in enumerate(lines)
                  if line.strip() == "- id: llm-pi-ai"), None)
    if entry is None:
        return None
    key = next((i for i in range(entry + 1, len(lines))
                if MODELS_LINE.match(lines[i])), None)
    if key is None:
        return None
    key_indent = _indent(lines[key])
    end = key + 1
    while end < len(lines) and (not lines[end].strip()
                                or _indent(lines[end]) > key_indent):
        end += 1
    return key + 1, end


def _label(item: dict) -> str:
    """Picker text: which auto chain it is, or id plus its backend channel."""
    name = item.get("id") or ""
    if item.get("mode") == "auto":
        return AUTO_LABELS.get(name) or f"自动 · {name}"
    owner = item.get("owned_by") or ""
    return f"{name} · {owner}" if owner else name


def _render_models(models: list[dict], indent: int) -> list[str]:
    pad = " " * indent
    out: list[str] = []
    for item in models:
        name = str(item.get("id") or "").strip()
        if not name:
            continue
        out.append(f"{pad}- id: {json.dumps(name, ensure_ascii=False)}")
        out.append(f"{pad}  name: {json.dumps(_label(item), ensure_ascii=False)}")
    return out


def sync_models(models: list[dict], profile: str = WEB_PROFILE) -> bool:
    """Rewrite the profile's provider model list to match the gateway.

    DSH only offers what its patch layer declares, so backend ids stay
    invisible in the picker until they appear here. Called before each launch,
    which keeps the list in step with channels enabled or disabled in the
    console; an unchanged list leaves the file untouched.
    """
    patch = profile_dir(profile) / "cordis.patch.yml"
    try:
        text = patch.read_text(encoding="utf-8")
    except OSError:
        return False
    lines = text.splitlines(keepends=True)
    block = _models_block(lines)
    if block is None:
        return False
    start, end = block
    indent = _indent(lines[start - 1]) + 2
    rendered = [line + "\n" for line in _render_models(models, indent)]
    if not rendered:
        return False
    updated = lines[:start] + rendered + lines[end:]
    updated_text = "".join(updated)
    if updated_text == text:
        return True
    tmp = patch.with_name(patch.name + ".tmp")
    try:
        tmp.write_text(updated_text, encoding="utf-8")
        os.replace(tmp, patch)
    except OSError:
        return False
    return True


def _sync_base_url(base_url: str, profile: str = WEB_PROFILE) -> bool:
    """Point the facet provider at this gateway when its address moved.

    The patch layer is seeded once and hand edits are preserved, so a
    profile created while the gateway listened on another port keeps
    sending DSH to that dead address long after the port changed. The
    facet provider's baseURL is functional wiring rather than a hand-edit
    surface: sync_models already rewrites the models block before every
    launch, and this keeps the address on the same footing. Only the
    baseURL inside the `llm-pi-ai` block is touched; anything else the
    operator edited stays as-is.
    """
    patch = profile_dir(profile) / "cordis.patch.yml"
    try:
        text = patch.read_text(encoding="utf-8")
    except OSError:
        return False
    lines = text.splitlines(keepends=True)
    entry = next((i for i, line in enumerate(lines)
                  if line.strip() == "- id: llm-pi-ai"), None)
    if entry is None:
        return False
    # Top-level entries start at column 0; the provider's list items are
    # indented, so `- id:` without leading spaces ends the block.
    end = next((i for i in range(entry + 1, len(lines))
                if lines[i].startswith("- id:")), len(lines))
    target = next((i for i in range(entry, end)
                   if BASE_URL_LINE.match(lines[i])), None)
    if target is None:
        return False
    # Keep the original line ending: the seeded patch carries CRLF on
    # Windows, and rewriting it as LF would flag an unchanged address as a
    # modification on every launch.
    eol = "\r\n" if lines[target].endswith("\r\n") else "\n"
    lines[target] = (f"{' ' * _indent(lines[target])}"
                     f"baseURL: {base_url.rstrip('/')}/v1{eol}")
    updated_text = "".join(lines)
    if updated_text == text:
        return True
    tmp = patch.with_name(patch.name + ".tmp")
    try:
        tmp.write_text(updated_text, encoding="utf-8")
        os.replace(tmp, patch)
    except OSError:
        return False
    return True


def _legacy_home_with_data() -> Path | None:
    """旧版 DSH 数据目录（~/.dsh）仍存在会话数据时返回它。

    1.1.5 起 DSH_HOME 跟着 Facet 数据目录走，旧安装的会话留在 ~/.dsh 不会
    自动搬过来。这里只做提示（返回路径让 UI 显示），不替用户自动复制——
    迁移是有损决策（旧新共存会产生两套会话列表），交给用户确认。
    """
    legacy = Path.home() / ".dsh"
    current = home()
    try:
        if legacy.resolve() == current.resolve():
            return None
    except OSError:
        return None
    if (legacy / "sessions").is_dir() and any((legacy / "sessions").iterdir()):
        return legacy
    return None


def status(profile: str = WEB_PROFILE) -> dict:
    """Describe the CLI, the profile wiring, and our own spawned process."""
    cli = find_cli()
    directory = profile_dir(profile)
    state = {
        "installed": bool(cli["path"]),
        "cli": cli["path"],
        "version": cli["version"],
        "home": str(home()),
        "profile": profile,
        "profile_exists": (directory / "package.json").is_file(),
        "base_url": _profile_base_url(directory),
        "running": False,
        "url": "",
        "pid": None,
        "log": [],
        "note": "",
    }
    legacy = _legacy_home_with_data()
    if legacy is not None:
        state["legacy_home"] = str(legacy)
    entry = None
    with _lock:
        entry = _runs.get(profile)
        if entry is not None:
            state["log"] = list(entry["log"])[-20:]
            if _alive(entry["proc"]):
                state["running"] = True
                state["url"] = entry.get("url") or ""
                state["pid"] = entry["proc"].pid
    if not state["installed"]:
        state["install_progress"] = install_progress()
        state["note"] = ("未安装：点「安装 DSH」下载到 Facet 安装目录"
                         "（约 40 MB，3~5 分钟），不影响系统里的其他 Node。")
    elif not state["profile_exists"]:
        state["note"] = (f"DSH 还没有配置档案 {profile}：点「启动 DSH」会自动创建"
                         f"并指向本网关，无需手动设置。")
    elif entry is not None and not state["running"]:
        state["note"] = entry.get("error") or "上次启动的 dsh 已退出。"
    elif state["running"] and not state["url"]:
        state["note"] = "DSH 正在启动，还没拿到访问地址；等几秒刷新本页即可。"
    return state


def start_web(api_key: str | None = None, profile: str = WEB_PROFILE,
              port: int | None = None, base_url: str | None = None) -> dict:
    """Spawn the DSH web profile and return the tokenised URL.

    The profile prints the URL after its loader settles, so the caller waits
    for it instead of guessing the port. A previously spawned process is
    reused; nothing is opened in a browser here, the console decides that.
    A missing profile is seeded on the spot (ensure_profile), so a fresh
    Windows install can launch DSH without a manual profile step.
    """
    with _start_lock:
        cli = find_cli()
        if not cli["path"]:
            if _container_mode():
                raise DshError("容器镜像未预装 dsh：请使用官方 facet 镜像，"
                               "或重新构建包含 DSH 的镜像")
            # 桌面/脚本安装：点「启动 DSH」即检查 Facet 自己的运行目录，
            # 缺 node/dsh 就直接下载安装，不查找也不复用系统全局版本。
            result = install_client()
            progress = result.get("progress") or install_progress()
            return {**status(profile), "ok": False, "installing": True,
                     "progress": progress,
                     "error": ("DSH 运行环境缺失，已开始下载安装到 Facet 安装目录；"
                               "完成后会自动启动")}
        try:
            ensure_profile(profile, base_url or DEFAULT_BASE_URL)
        except OSError as exc:
            raise DshError(f"无法创建 dsh profile {profile}：{exc}") from exc
        with _lock:
            existing = _runs.get(profile)
            already = existing is not None and _alive(existing["proc"])
        if already:
            return {**status(profile), "ok": bool(existing.get("url"))}
        entry = _launch(cli, profile, port, api_key)
        if not entry.get("url") and entry["proc"].poll() is not None:
            # A dsh left behind by a previous exit still holds the web port;
            # kill it and retry once so the console's 启动 button self-heals.
            busy = PORT_IN_USE.search(_failure_reason(entry,
                                                      entry["proc"].returncode))
            if busy and _release_port(int(busy.group(1))):
                entry = _launch(cli, profile, port, api_key)
        if not entry.get("url"):
            if entry["proc"].poll() is None:
                entry["error"] = ("dsh 仍在启动中（冷启动较慢），进程已驻留；"
                                  "稍后点上角「刷新」即可看到访问地址")
            else:
                entry["error"] = _failure_reason(entry, entry["proc"].returncode)
            result = {**status(profile), "ok": False}
            result["error"] = entry["error"]
            return result
        return {**status(profile), "ok": True}


# —— 按需安装：安装包不再捆绑 node + dsh，控制台「安装 DSH」触发 ——

def _install_bundle_dir() -> Path:
    """安装目标目录：Facet 自有的 Python 运行时前缀。

    本模块在 <install>/runtime/Lib/site-packages/facet/gateway/（安装包）或
    venv/lib/python3.x/site-packages/...（脚本装），parents[3] 即
    site-packages 的父级（安装包里是 <install>/runtime/Lib，venv 里是
    venv/lib/python3.x）。node 与 dsh 下载到这里，与系统全局 Node 完全
    隔离；_bundle_root 仍兼容旧版把它们放在 <install> 根/venv 根的布局。
    DSH_INSTALL_TARGET 供测试或高级部署显式指定。
    """
    override = os.environ.get("DSH_INSTALL_TARGET")
    return Path(override) if override else _module_prefix()


def _node_urls() -> list[tuple[str, str]]:
    """node 下载候选：(url, 源名)。非 Windows 平台按架构拼文件名。

    URL 形如：
      npmmirror：https://registry.npmmirror.com/-/binary/node/v<ver>/<file>
      nodejs.org：https://nodejs.org/dist/v<ver>/<file>
    两处路径前缀不同，各自写全，不要用共享的 paths 数组拼接（曾因少写
    斜杠/重复 /dist 产生 com-/binary 与 /dist/dist 两个坏 URL）。
    """
    machine = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64",
               "aarch64": "arm64"}.get(
                   os.uname().machine if hasattr(os, "uname") else "", "x64")
    if sys.platform == "win32":
        filename = f"node-v{NODE_INSTALL_VERSION}-win-x64.zip"
    else:
        suffix = "tar.gz"
        plat = "darwin" if sys.platform == "darwin" else "linux"
        filename = f"node-v{NODE_INSTALL_VERSION}-{plat}-{machine}.{suffix}"
    return [
        (f"https://registry.npmmirror.com/-/binary/node/v{NODE_INSTALL_VERSION}"
         f"/{filename}", "npmmirror"),
        (f"https://nodejs.org/dist/v{NODE_INSTALL_VERSION}/{filename}",
         "nodejs.org"),
    ]


def install_progress() -> dict:
    """当前安装状态快照，控制台轮询用。

    自愈：安装线程已结束但状态还停在 download/extract/npm 时（异常退出、
    被强杀、daemon 线程没来得及收敛），这里把状态收敛成 error，避免前端
    永远显示「安装中…」。已安装成功的情况，find_cli() 会先命中，UI 直接
    走「已安装」分支，不受这个判定影响。
    """
    global _install_thread
    with _lock:
        state = dict(_install_state)
        running = state["stage"] in ("download", "extract", "npm")
        thread_alive = _install_thread is not None and _install_thread.is_alive()
    if running and not thread_alive and not find_cli()["path"]:
        with _lock:
            _install_state.update({
                "stage": "error",
                "detail": "",
                "error": "安装线程已中断（可能被系统或进程退出打断），点「重试安装 DSH」再试",
                "done": False,
            })
            state = dict(_install_state)
    return state


def install_client() -> dict:
    """同步入口：已在装就返回进度，否则起后台线程装。"""
    global _install_thread
    with _INSTALL_LOCK:
        cli = find_cli()
        if cli["path"]:
            return {"ok": True, "already": True, "progress": install_progress(),
                    "status": status()}
        if _install_thread is not None and _install_thread.is_alive():
            return {"ok": False, "running": True, "progress": install_progress()}
        _install_state.update({"stage": "download", "detail": "",
                               "error": "", "done": False})
        _install_thread = threading.Thread(target=_install_worker, daemon=True)
        _install_thread.start()
        return {"ok": False, "running": True, "progress": install_progress()}


def _set_stage(stage: str, detail: str = "") -> None:
    with _lock:
        _install_state.update({"stage": stage, "detail": detail})


def _install_worker() -> None:
    """下载便携 node → 解压 → npm 装 dsh → 清 npm 残留 → 完成报告。

    任一步失败置 error 并停住；控制台下次点「安装 DSH」从当前失败步骤
    重试（node 解压和 npm install 都幂等）。
    """
    try:
        target = _install_bundle_dir()
        node_dir = target / "node"
        zip_path = target / "data" / "dsh-node.zip"
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        # 1. 下载（候选源依次试）；data/dsh-node.zip 已存在时直接用它
        #    ——离线机器的手动兜底路径（错误提示里写明）。
        if not zip_path.is_file():
            last_err = ""
            for url, source in _node_urls():
                try:
                    _set_stage("download", f"从 {source} 下载 node "
                               f"v{NODE_INSTALL_VERSION}（约 36 MB）…")
                    _download_url(url, zip_path)
                    break
                except (OSError, urllib.error.URLError, RuntimeError) as exc:
                    last_err = f"{source}: {exc}"
            else:
                raise RuntimeError(f"node 下载失败（npmmirror 与官方源均不可达）：{last_err}；"
                                   "可手动下载 node zip 放到 data/dsh-node.zip 后重试")
        # 2. 解压。官方 zip 顶层带 node-v*-win-x64/ 前缀，手动兜底的 zip 可能
        #    没有——按内容自动识别：有前缀剥前缀，无前缀原样解。
        _set_stage("extract", "解压 node…")
        if node_dir.is_dir():
            shutil.rmtree(node_dir, ignore_errors=True)
        node_dir.mkdir(parents=True)
        official_prefix = f"node-v{NODE_INSTALL_VERSION}-win-x64/"
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            has_prefix = all(n.startswith(official_prefix) or n == official_prefix.rstrip("/")
                             for n in names if n.strip())
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rel = info.filename
                if has_prefix and rel.startswith(official_prefix):
                    rel = rel[len(official_prefix):]
                if not rel or rel.startswith(("..", "/")) or (len(rel) > 1 and rel[1] == ":"):
                    # zip slip 防护：手动兜底的 zip 不可信路径直接跳过
                    continue
                dest = node_dir / rel
                if not str(dest.resolve()).startswith(str(node_dir.resolve())):
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as member, open(dest, "wb") as out:
                    shutil.copyfileobj(member, out)
        zip_path.unlink(missing_ok=True)
        # 3. npm 安装 dsh（复用下载来的 node 自带 npm）。registry 必须显式
        #    指定国内镜像：npm 默认 registry.npmjs.org 在国内常常超时/失败，
        #    与 node 二进制走 npmmirror 是同一个理由。镜像失败再回退官方源。
        npm_js = node_dir / "node_modules" / "npm" / "bin" / "npm-cli.js"
        npm_node = str(node_dir / ("node.exe" if sys.platform == "win32" else "node"))
        creation = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
        # npm 的生命周期脚本可能再调 node；显式把便携 node 放到 PATH 首位，
        # 避免落到系统里版本不明的 Node。
        npm_env = dict(os.environ)
        npm_env["PATH"] = str(node_dir) + os.pathsep + npm_env.get("PATH", "")
        proxy = _active_proxy()
        if proxy:
            npm_env["HTTPS_PROXY"] = proxy
            npm_env["HTTP_PROXY"] = proxy
        last_err = ""
        for registry in _NPM_REGISTRIES:
            _set_stage("npm", f"从 {registry_name(registry)} 安装 "
                              f"@deepseek-ai/dsh {DSH_INSTALL_VERSION}…")
            npm = [npm_node, str(npm_js), "install", "--prefix", str(target),
                   "--registry", registry,
                   f"@deepseek-ai/dsh@{DSH_INSTALL_VERSION}"]
            result = subprocess.run(npm, capture_output=True, text=True, env=npm_env,
                                    encoding="utf-8", errors="replace",
                                    timeout=900, **creation)
            if result.returncode == 0:
                break
            last_err = f"{registry}: 退出码 {result.returncode}；" \
                       f"{(result.stderr or result.stdout).strip()[-400:]}"
            log_npm_failure(registry, result)
        else:
            raise RuntimeError(f"npm install 失败（npmmirror 与官方源均不可达）：{last_err}")
        # npm 的 .dsh-* 原子安装残留在安装机上也该清掉
        for stale in (target / "node_modules" / "@deepseek-ai").glob(".dsh-*"):
            shutil.rmtree(stale, ignore_errors=True)
        package = target / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
        if not package.is_file():
            raise RuntimeError("安装后未找到 dsh package.json，安装不完整")
        with _lock:
            _install_state.update({"stage": "done", "detail": "安装完成，点「启动 DSH」即可使用",
                                   "error": "", "done": True})
    except Exception as exc:  # noqa: BLE001 —— 进度必须收敛到 error，不能让线程静默死掉
        with _lock:
            _install_state.update({"stage": "error", "detail": "",
                                   "error": str(exc), "done": False})
