"""DSH integration: profile wiring detection and launch preconditions."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from facet.gateway import dsh
from facet.gateway.core import parse_config
from facet.gateway.server import App


class DshProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"DSH_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        runs = mock.patch.object(dsh, "_runs", {})
        runs.start()
        self.addCleanup(runs.stop)

    def _profile(self, name="facet-web", patch_text=None):
        directory = self.home / "profiles" / name
        directory.mkdir(parents=True)
        (directory / "package.json").write_text("{}", encoding="utf-8")
        if patch_text is not None:
            (directory / "cordis.patch.yml").write_text(patch_text,
                                                        encoding="utf-8")
        return directory

    def test_status_reads_the_effective_gateway_url(self):
        self._profile(patch_text=(
            "baseURL: http://127.0.0.1:8787/v1\n"
            "baseURL: http://127.0.0.1:8010/v1\n"))
        with mock.patch.object(dsh, "find_cli", return_value={
                "path": "C:/npm/dsh.cmd", "bin": "C:/npm/dsh.js",
                "version": "0.2.2-rc.1"}):
            state = dsh.status()
        self.assertTrue(state["installed"])
        self.assertTrue(state["profile_exists"])
        self.assertEqual(state["base_url"], "http://127.0.0.1:8010/v1")
        self.assertFalse(state["running"])
        self.assertEqual(state["version"], "0.2.2-rc.1")
        self.assertEqual(state["note"], "")

    def test_status_explains_a_missing_client(self):
        self._profile()
        with mock.patch.object(dsh, "find_cli", return_value={
                "path": "", "bin": "", "version": ""}):
            state = dsh.status()
        self.assertFalse(state["installed"])
        self.assertIn("安装 DSH", state["note"])

    def test_status_carries_install_progress_when_missing(self):
        with mock.patch.object(dsh, "find_cli", return_value={
                "path": "", "bin": "", "version": ""}):
            state = dsh.status()
        self.assertIn("install_progress", state)
        self.assertEqual(state["install_progress"]["stage"], "idle")

    def test_status_explains_a_missing_profile(self):
        with mock.patch.object(dsh, "find_cli", return_value={
                "path": "C:/npm/dsh.cmd", "bin": "", "version": ""}):
            state = dsh.status()
        self.assertTrue(state["installed"])
        self.assertFalse(state["profile_exists"])
        self.assertIn("facet-web", state["note"])
        self.assertIn("自动创建", state["note"])

    def test_start_web_refuses_without_the_client(self):
        # 容器内无法按需下载（没有 Windows/macOS 便携包），应明确报错；
        # 桌面缺失时则会转入自动安装，由单独用例覆盖。
        with mock.patch.object(dsh, "find_cli", return_value={
                "path": "", "bin": "", "version": ""}), \
                mock.patch.object(dsh, "_container_mode", return_value=True):
            with self.assertRaises(dsh.DshError):
                dsh.start_web()

    def test_start_web_auto_installs_when_missing_on_desktop(self):
        with mock.patch.object(dsh, "find_cli", return_value={
                "path": "", "bin": "", "version": ""}), \
                mock.patch.object(dsh, "_container_mode", return_value=False), \
                mock.patch.object(dsh, "install_client", return_value={
                    "ok": False, "running": True,
                    "progress": {"stage": "download", "error": ""}}) as installer:
            result = dsh.start_web()
        installer.assert_called_once()
        self.assertTrue(result["installing"])
        self.assertEqual(result["progress"]["stage"], "download")

    def test_start_web_seeds_a_missing_profile(self):
        # A fresh install has no profile: start_web must create it pointing at
        # the gateway instead of refusing with "run dsh --profile facet-web".
        cli = {"path": "C:/npm/dsh.cmd",
               "bin": "C:/npm/lib/node_modules/@deepseek-ai/dsh/lib/bin.js",
               "version": "0.2.2-rc.1"}
        fake_proc = mock.Mock()
        # Exit immediately with no URL: start_web must still have seeded the
        # profile files; the runtime failure is out of scope here.
        fake_proc.poll.return_value = 1
        fake_proc.returncode = 1
        fake_proc.stdout = iter([])
        with mock.patch.object(dsh, "find_cli", return_value=cli), \
                mock.patch.object(dsh, "_node", return_value="C:/node/node.exe"), \
                mock.patch.object(dsh.subprocess, "Popen", return_value=fake_proc):
            dsh.start_web()
        directory = self.home / "profiles" / "facet-web"
        self.assertTrue((directory / "package.json").is_file())
        manifest = json.loads(
            (directory / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["dsh"]["profile"]["bundles"],
                         dsh._PROFILE_BUNDLES)
        patch = (directory / "cordis.patch.yml").read_text(encoding="utf-8")
        self.assertIn("baseURL: http://127.0.0.1:8787/v1", patch)
        self.assertIn("apiKeyEnv: ROUTER_API_KEY", patch)

    def test_start_web_clears_a_stale_dsh_and_retries(self):
        # Exiting Facet used to leave the node child holding 127.0.0.1:3080;
        # the next launch must kill that orphan and retry instead of failing.
        cli = {"path": "C:/npm/dsh.cmd",
               "bin": "C:/npm/lib/node_modules/@deepseek-ai/dsh/lib/bin.js",
               "version": "0.2.2-rc.1"}
        dead = mock.Mock()
        dead.poll.return_value = 1
        dead.returncode = 1
        dead.pid = 100
        live = mock.Mock()
        live.poll.return_value = None
        live.pid = 101
        launches = [
            {"proc": dead, "url": "", "error": "", "job": None,
             "log": ["Error: listen EADDRINUSE: address already in use "
                     "127.0.0.1:3080"]},
            {"proc": live, "url": "http://127.0.0.1:3080/?token=t",
             "error": "", "job": None, "log": []},
        ]
        with mock.patch.object(dsh, "find_cli", return_value=cli), \
                mock.patch.object(dsh, "_launch", side_effect=launches) as launch, \
                mock.patch.object(dsh, "_release_port", return_value=True) as release:
            result = dsh.start_web(api_key="k")
        self.assertTrue(result["ok"])
        release.assert_called_once_with(3080)
        self.assertEqual(launch.call_count, 2)

    def test_start_web_keeps_the_conflict_when_the_port_stays_taken(self):
        cli = {"path": "C:/npm/dsh.cmd", "bin": "", "version": ""}
        dead = mock.Mock()
        dead.poll.return_value = 1
        dead.returncode = 1
        launches = [{"proc": dead, "url": "", "error": "", "job": None,
                     "log": ["Error: listen EADDRINUSE: address already in use "
                             "127.0.0.1:3080"]}]
        with mock.patch.object(dsh, "find_cli", return_value=cli), \
                mock.patch.object(dsh, "_launch", side_effect=launches) as launch, \
                mock.patch.object(dsh, "_release_port", return_value=False):
            result = dsh.start_web(api_key="k")
        self.assertFalse(result["ok"])
        self.assertIn("端口 3080", result["error"])
        self.assertEqual(launch.call_count, 1)

    def test_ensure_profile_upgrades_the_seeded_bundle_list(self):
        # Profiles seeded by an earlier release still carry the bare base +
        # web-app tuple: a Facet upgrade must fill in the bundles itself.
        directory = self.home / "profiles" / "facet-web"
        directory.mkdir(parents=True)
        manifest = {"name": "dsh-profile-facet-web", "private": True,
                    "dependencies": {},
                    "dsh": {"profile": {"bundles": dsh._SEEDED_BUNDLES_V1}}}
        (directory / "package.json").write_text(json.dumps(manifest),
                                                encoding="utf-8")
        (directory / "cordis.patch.yml").write_text("keep: true\n",
                                                    encoding="utf-8")
        dsh.ensure_profile()
        data = json.loads(
            (directory / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(data["dsh"]["profile"]["bundles"],
                         dsh._PROFILE_BUNDLES)
        self.assertEqual((directory / "cordis.patch.yml").read_text(
            encoding="utf-8"), "keep: true\n")

    def test_ensure_profile_keeps_a_hand_edited_bundle_list(self):
        directory = self.home / "profiles" / "facet-web"
        directory.mkdir(parents=True)
        manifest = {"name": "dsh-profile-facet-web",
                    "dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-base"]}}}
        (directory / "package.json").write_text(json.dumps(manifest),
                                                encoding="utf-8")
        (directory / "cordis.patch.yml").write_text("keep: true\n",
                                                    encoding="utf-8")
        dsh.ensure_profile()
        data = json.loads(
            (directory / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(data["dsh"]["profile"]["bundles"],
                         ["@deepseek-ai/dsh-base"])

    def test_ensure_profile_moves_a_stale_base_url_to_this_gateway(self):
        # The profile is seeded once and never rewritten wholesale, so a
        # gateway whose port changed (installer port page) kept DSH pointing
        # at the old address forever. The facet provider's baseURL is
        # functional wiring: ensure_profile rewrites just that one line.
        directory = self.home / "profiles" / "facet-web"
        directory.mkdir(parents=True)
        (directory / "cordis.patch.yml").write_text(
            "- id: agent-default-model\n"
            "  config:\n"
            "    provider: facet\n"
            "    model: facet-auto\n"
            "- id: llm-pi-ai\n"
            "  config:\n"
            "    providers:\n"
            "      facet:\n"
            "        apiKeyEnv: ROUTER_API_KEY\n"
            "        baseURL: http://127.0.0.1:8784/v1\n"
            "        models:\n"
            "          - id: \"facet-auto\"\n"
            "            name: \"自动 · 默认链\"\n"
            "- id: ui-settings-general\n"
            "  config:\n"
            "    welcomeNoticeVersion: 2026-09-28.1\n",
            encoding="utf-8")
        dsh.ensure_profile(base_url="http://127.0.0.1:8788")
        text = (directory / "cordis.patch.yml").read_text(encoding="utf-8")
        self.assertIn("baseURL: http://127.0.0.1:8788/v1", text)
        self.assertNotIn("8784", text)
        # Everything the operator may have touched stays as-is.
        self.assertIn("welcomeNoticeVersion: 2026-09-28.1", text)
        self.assertIn('name: "自动 · 默认链"', text)
        self.assertIn("- id: agent-default-model", text)
        self.assertIn("apiKeyEnv: ROUTER_API_KEY", text)

    def test_ensure_profile_leaves_a_patch_without_the_facet_provider_alone(self):
        directory = self.home / "profiles" / "facet-web"
        directory.mkdir(parents=True)
        (directory / "cordis.patch.yml").write_text("keep: true\n",
                                                    encoding="utf-8")
        dsh.ensure_profile(base_url="http://127.0.0.1:8788")
        self.assertEqual(
            (directory / "cordis.patch.yml").read_text(encoding="utf-8"),
            "keep: true\n")


class DshModelsTest(unittest.TestCase):
    """The picker is fed from the profile's static list, not GET /v1/models."""

    PATCH = (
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
        "        baseURL: http://127.0.0.1:8010/v1\n"
        "        models:\n"
        "          - id: facet-auto\n"
        "          - id: facet-cheap\n"
        "- id: ui-settings-general\n"
        "  config:\n"
        "    welcomeNoticeVersion: 2026-09-28.1\n"
    )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"DSH_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def _profile(self, patch_text=PATCH):
        directory = self.home / "profiles" / "facet-web"
        directory.mkdir(parents=True)
        (directory / "package.json").write_text("{}", encoding="utf-8")
        (directory / "cordis.patch.yml").write_text(patch_text, encoding="utf-8")
        return directory

    def test_sync_adds_backend_models_beside_auto_modes(self):
        directory = self._profile()
        models = [
            {"id": "facet-auto", "mode": "auto", "owned_by": "facet"},
            {"id": "deepseek-v4-pro", "mode": "exact", "owned_by": "deepseek"},
        ]
        self.assertTrue(dsh.sync_models(models))
        text = (directory / "cordis.patch.yml").read_text(encoding="utf-8")
        self.assertIn('"自动 · 默认链"', text)
        self.assertIn('"deepseek-v4-pro · deepseek"', text)
        # The rest of the patch layer survives the rewrite.
        self.assertIn("baseURL: http://127.0.0.1:8010/v1", text)
        self.assertIn("- id: ui-settings-general", text)
        self.assertIn("model: facet-auto", text)

    def test_sync_keeps_ids_dsh_only_accepts_quoted(self):
        directory = self._profile()
        models = [{"id": "cohere/north-mini-code:free", "mode": "exact",
                   "owned_by": "free-tier"}]
        self.assertTrue(dsh.sync_models(models))
        self.assertIn('id: "cohere/north-mini-code:free"',
                      (directory / "cordis.patch.yml").read_text(encoding="utf-8"))

    def test_repeated_sync_is_idempotent(self):
        directory = self._profile()
        models = [{"id": "facet-auto", "mode": "auto", "owned_by": "facet"}]
        dsh.sync_models(models)
        once = (directory / "cordis.patch.yml").read_text(encoding="utf-8")
        dsh.sync_models(models)
        self.assertEqual((directory / "cordis.patch.yml").read_text(encoding="utf-8"),
                         once)

    def test_missing_profile_is_ignored(self):
        self.assertFalse(dsh.sync_models([{"id": "facet-auto", "mode": "auto"}]))


class DshCatalogTest(unittest.TestCase):
    """The picker offers the branded auto ids plus real backends, no aliases."""

    def _app(self):
        config = {
            "listen": {"host": "127.0.0.1", "port": 0},
            "channels": [{"name": "ark-free", "base_url": "https://ark.example/v3",
                          "api_key": "k",
                          "models": {"m": "m-wire", "dead": "dead-wire",
                                     "ok": "ok-wire"}},
                         {"name": "claude", "protocol": "anthropic",
                          "base_url": "https://claude.example/v1", "api_key": "k",
                          "models": {"claude-x": "claude-x"}}],
            "routes": [{"name": "default", "protocol": "openai",
                        "channels": ["ark-free"]},
                       {"name": "cheap", "protocol": "openai",
                        "channels": ["ark-free"]},
                       {"name": "default", "protocol": "anthropic",
                        "channels": ["claude"]}],
        }
        return App(parse_config(config))

    def test_router_internal_aliases_stay_out_of_the_picker(self):
        ids = [item["id"] for item in self._app().dsh_models()]
        self.assertEqual(ids[:2], ["facet-auto", "facet-cheap"])
        self.assertIn("m", ids)
        for alias in ("auto", "auto:cheap", "facet:cheap"):
            self.assertNotIn(alias, ids)

    def test_failed_probe_models_are_hidden_but_passing_ones_stay(self):
        app = self._app()
        # Probe results are keyed by the upstream id, not the exposed key.
        app.maintenance_pool["tests"] = {"dead-wire": {"ok": False, "error": "404"},
                                         "ok-wire": {"ok": True}}
        ids = [item["id"] for item in app.dsh_models()]
        self.assertNotIn("dead", ids)
        self.assertIn("ok", ids)

    def test_free_tier_models_need_a_passing_probe(self):
        config = {
            "listen": {"host": "127.0.0.1", "port": 0},
            "channels": [{"name": "nim", "base_url": "https://nim.example/v1",
                          "api_key": "k", "tier": "free",
                          "models": {"untested": "untested-wire",
                                     "checked": "checked-wire"}},
                         {"name": "claude", "protocol": "anthropic",
                          "base_url": "https://claude.example/v1", "api_key": "k",
                          "models": {"claude-x": "claude-x"}}],
            "routes": [{"name": "default", "protocol": "openai",
                        "channels": ["nim"]},
                       {"name": "cheap", "protocol": "openai",
                        "channels": ["nim"]},
                       {"name": "default", "protocol": "anthropic",
                        "channels": ["claude"]}],
        }
        app = App(parse_config(config))
        app.maintenance_pool["tests"] = {"checked-wire": {"ok": True}}
        ids = [item["id"] for item in app.dsh_models()]
        self.assertNotIn("untested", ids)
        self.assertIn("checked", ids)
        # Paid channels are not probed, so an untested id has to stay usable.
        self.assertIn("claude-x", ids)


class DshCommandTest(unittest.TestCase):
    CLI = {"path": "/usr/local/bin/dsh",
           "bin": "/usr/local/lib/node_modules/@deepseek-ai/dsh/lib/bin.js"}

    def _command(self, env: dict) -> list[str]:
        with mock.patch.object(dsh, "_node", return_value="/usr/local/bin/node"), \
                mock.patch.dict(os.environ, env):
            return dsh._command(self.CLI, "facet-web", None)

    def test_container_launch_binds_the_interface_and_advertises_the_host_url(self):
        command = self._command({"DSH_WEB_HOST": "172.17.0.2",
                                 "DSH_WEB_PUBLIC_URL": "http://127.0.0.1:3081/"})
        self.assertEqual(command[:2], ["/usr/local/bin/node", self.CLI["bin"]])
        self.assertEqual(command[command.index("--host") + 1], "172.17.0.2")
        self.assertEqual(command[command.index("--public-url") + 1],
                         "http://127.0.0.1:3081/")
        # The fence has to trust the advertised authority, not the bind one.
        self.assertEqual(command[command.index("--trusted-host") + 1],
                         "127.0.0.1:3081")

    def test_host_launch_adds_no_bind_flags(self):
        command = self._command({"DSH_WEB_HOST": "", "DSH_WEB_PUBLIC_URL": ""})
        self.assertNotIn("--host", command)
        self.assertNotIn("--public-url", command)
        self.assertNotIn("--trusted-host", command)

    def test_launch_hands_dsh_home_to_the_child(self):
        """回归：子进程必须收到 DSH_HOME，否则会回退 ~/.dsh 读到旧会话。

        Facet 自己按 home() 把 profile 写进 <数据目录>/dsh，若启动 dsh 时不
        传 DSH_HOME，dsh 会用用户 home 下的旧数据——装到新安装目录照样能
        看到上次的聊天记录。
        """
        data = Path(self._tmp()) / "data"
        data.mkdir(parents=True)
        captured = {}

        class FakeProc:
            pid = 1234
            _handle = None
            returncode = None

            def poll(self):
                return None

        def fake_popen(cmd, **kwargs):
            captured.update(kwargs)
            return FakeProc()

        with mock.patch.dict(os.environ, {"FACET_DATA_DIR": str(data)}), \
                mock.patch.object(dsh, "_node", return_value=""), \
                mock.patch.object(dsh, "_command", return_value=["dsh"]), \
                mock.patch.object(dsh, "_kill_with_parent", return_value=None), \
                mock.patch.object(dsh.subprocess, "Popen", side_effect=fake_popen), \
                mock.patch.object(dsh, "_runs", {}), \
                mock.patch.object(dsh, "_pump", return_value=None), \
                mock.patch.object(dsh, "START_TIMEOUT", 0):
            try:
                dsh._launch(self.CLI, "facet-web", None, None)
            except Exception:
                pass
        self.assertEqual(captured.get("env", {}).get("DSH_HOME"),
                         str(data / "dsh"))

    def _tmp(self):
        self._tmpdir = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self._tmpdir, True))
        return self._tmpdir


class DshUrlTest(unittest.TestCase):
    def test_startup_line_yields_the_tokenised_url(self):
        line = "dsh web: http://127.0.0.1:3080/?token=abc123"
        self.assertEqual(dsh.URL_LINE.search(line).group(1),
                         "http://127.0.0.1:3080/?token=abc123")

    def test_startup_line_accepts_https_public_url(self):
        line = "dsh web: https://facet.skillgo.cn/dsh/?token=abc123"
        self.assertEqual(dsh.URL_LINE.search(line).group(1),
                         "https://facet.skillgo.cn/dsh/?token=abc123")

    def test_unrelated_lines_are_ignored(self):
        self.assertIsNone(dsh.URL_LINE.search("dsh: loaded 12 plugins"))

    def test_port_conflict_is_explained_and_keeps_the_port(self):
        entry = {"log": ["Error: listen EADDRINUSE: address already in use "
                         "127.0.0.1:3080"]}
        reason = dsh._failure_reason(entry, 1)
        self.assertIn("端口 3080", reason)
        self.assertEqual(dsh.PORT_IN_USE.search(reason).group(1), "3080")


class BundleRootTest(unittest.TestCase):
    """install.sh 的 venv 内捆绑布局：macOS 装到 venv/node + venv/node_modules。

    Windows 安装器布局（node/node.exe）走同一条 _bundle_root 路径，平台差异
    只是二进制文件名；容器/Linux 的 /usr/local/bin/dsh 不在模块路径上游，
    不会被这条查找误命中。
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)

    def _venv(self, node_name):
        venv = self.home / "venv"
        (venv / "node").mkdir(parents=True)
        (venv / "node" / node_name).write_bytes(b"")
        pkg = venv / "node_modules" / "@deepseek-ai" / "dsh" / "lib"
        pkg.mkdir(parents=True)
        (pkg / "bin.js").write_bytes(b"")
        (pkg.parent / "package.json").write_text(
            json.dumps({"name": "@deepseek-ai/dsh", "version": "0.2.2-rc.1"}),
            encoding="utf-8")
        # find_cli 按平台选 shim 名（win32 → dsh.cmd，其余 → dsh），两种都铺上，
        # 用例即可在任意 CI 平台模拟对方平台的布局。
        (venv / "dsh").write_text("#!/bin/sh\n", encoding="utf-8")
        (venv / "dsh.cmd").write_text("@echo off\r\n", encoding="utf-8")
        module = (venv / "lib" / "python3.12" / "site-packages"
                  / "facet" / "gateway" / "dsh.py")
        module.parent.mkdir(parents=True)
        module.write_bytes(b"")
        return venv, module

    def _find(self, venv, module, platform):
        # Python 3.13 的 shutil.which 在 sys.platform 被模拟成 win32 时会走
        # 引用 nt 模块的分支，非 Windows 宿主上没有 nt 直接 AttributeError。
        # 桌面模式本就不读 which；这里显式固定为 False，确保用例验证的是
        # 「只认 Facet 自有目录」而不是宿主机器上的真实安装。
        with mock.patch.object(dsh, "__file__", str(module)), \
                mock.patch.object(sys, "platform", platform), \
                mock.patch.object(dsh, "_container_mode", return_value=False), \
                mock.patch.dict(os.environ, {"DSH_INSTALL_TARGET": str(venv)}), \
                mock.patch.object(dsh.shutil, "which", return_value=""):
            root = dsh._bundle_root()
            cli = dsh.find_cli()
            node = dsh._node()
        return root, cli, node

    def test_darwin_venv_bundle_is_discovered(self):
        venv, module = self._venv("node")
        root, cli, node = self._find(venv, module, "darwin")
        self.assertEqual(root, venv)
        self.assertEqual(node, str(venv / "node" / "node"))
        self.assertEqual(Path(cli["path"]), venv / "dsh")
        self.assertEqual(Path(cli["bin"]),
                         venv / "node_modules" / "@deepseek-ai" / "dsh"
                         / "lib" / "bin.js")
        self.assertEqual(cli["version"], "0.2.2-rc.1")

    def test_windows_bundle_still_uses_node_exe(self):
        venv, module = self._venv("node.exe")
        root, cli, node = self._find(venv, module, "win32")
        self.assertEqual(root, venv)
        self.assertEqual(node, str(venv / "node" / "node.exe"))
        self.assertEqual(cli["version"], "0.2.2-rc.1")

    def test_windows_ignores_a_posix_style_node_binary(self):
        venv, module = self._venv("node")
        root, cli, node = self._find(venv, module, "win32")
        self.assertIsNone(root)
        # 即使假 venv 里存在 POSIX node，也不能被 Windows 当作可用运行时；
        # 桌面模式不会退回去找系统 node，因此必须为空，等待按需下载。
        self.assertEqual(cli["path"], "")
        self.assertEqual(node, "")

    def test_npm_prefix_dot_bin_shim_is_discovered(self):
        # 按需安装使用 npm --prefix <install_dir>，shim 位于
        # node_modules/.bin/dsh.cmd；必须能解析到同 prefix 下的包入口。
        target = Path(self.tmp.name) / "facet-root"
        node_name = "node.exe" if sys.platform == "win32" else "node"
        (target / "node").mkdir(parents=True)
        (target / "node" / node_name).write_bytes(b"")
        pkg = target / "node_modules" / "@deepseek-ai" / "dsh"
        (pkg / "lib").mkdir(parents=True)
        (pkg / "lib" / "bin.js").write_bytes(b"")
        (pkg / "package.json").write_text(
            json.dumps({"name": "@deepseek-ai/dsh", "version": "0.2.2-rc.1"}),
            encoding="utf-8")
        shim = target / "node_modules" / ".bin" / (
            "dsh.cmd" if sys.platform == "win32" else "dsh")
        shim.parent.mkdir(parents=True)
        shim.write_text("", encoding="utf-8")
        with mock.patch.object(dsh, "__file__", str(target / "runtime" / "Lib"
                                                    / "site-packages" / "facet"
                                                    / "gateway" / "dsh.py")), \
                mock.patch.object(dsh, "_container_mode", return_value=False), \
                mock.patch.dict(os.environ, {"DSH_INSTALL_TARGET": str(target)}):
            cli = dsh.find_cli()
            node = dsh._node()
        self.assertEqual(Path(cli["path"]), shim)
        self.assertEqual(Path(cli["bin"]), pkg / "lib" / "bin.js")
        self.assertEqual(cli["version"], "0.2.2-rc.1")
        self.assertEqual(Path(node), target / "node" / node_name)

    def test_package_entry_without_bin_shim_is_discovered(self):
        # 实测某些 npm 安装过程中/结束后 .bin/dsh.cmd 可能缺失，但包入口
        # 始终存在；find_cli 必须直接识别 bin.js，否则会误报未安装并重复下载。
        target = Path(self.tmp.name) / "facet-root-nobin"
        node_name = "node.exe" if sys.platform == "win32" else "node"
        (target / "node").mkdir(parents=True)
        (target / "node" / node_name).write_bytes(b"")
        pkg = target / "node_modules" / "@deepseek-ai" / "dsh"
        (pkg / "lib").mkdir(parents=True)
        entry = pkg / "lib" / "bin.js"
        entry.write_bytes(b"")
        (pkg / "package.json").write_text(
            json.dumps({"name": "@deepseek-ai/dsh", "version": "0.2.2-rc.1"}),
            encoding="utf-8")
        with mock.patch.object(dsh, "_container_mode", return_value=False), \
                mock.patch.dict(os.environ, {"DSH_INSTALL_TARGET": str(target)}):
            cli = dsh.find_cli()
        self.assertEqual(Path(cli["path"]), entry)
        self.assertEqual(Path(cli["bin"]), entry)

    def test_normalize_proxy_server_expression(self):
        self.assertEqual(
            dsh._normalize_proxy("http=127.0.0.1:10809;https=127.0.0.1:10809"),
            "http://127.0.0.1:10809")
        self.assertEqual(dsh._normalize_proxy("127.0.0.1:7890"),
                         "http://127.0.0.1:7890")

    def test_download_url_rotates_proxy_on_failure(self):
        # 第一个代理失败后应删除残文件并尝试下一个候选；第二个成功。
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        dest = Path(self.tmp.name) / "node.zip"
        dsh._download_opener = (["http://bad:1", "http://good:2"], 0)

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, *args):
                return b""

        def _open(req, timeout=None):
            # 第一次走 bad 代理失败，第二次走 good 成功。
            if opener.return_value.open.call_count == 1:
                raise OSError("proxy down")
            return _Resp()

        with mock.patch.object(dsh.urllib.request, "build_opener") as opener:
            opener.return_value.open.side_effect = _open
            with mock.patch.object(dsh.shutil, "copyfileobj"):
                proxy = dsh._download_url("https://example.com/node.zip", dest)
        self.assertEqual(proxy, "http://good:2")

    def test_desktop_ignores_system_global_dsh(self):
        # 回归：旧实现会继续搜 PATH / %APPDATA%\\npm，把用户系统里的旧 DSH
        # 当成 Facet 的客户端。现在项目目录没有时就应判定未安装。
        with mock.patch.object(dsh, "__file__", str(self.home / "x" / "dsh.py")), \
                mock.patch.object(dsh, "_container_mode", return_value=False), \
                mock.patch.dict(os.environ, {"DSH_INSTALL_TARGET": str(self.home)}), \
                mock.patch.object(dsh.shutil, "which",
                                  return_value="C:/Users/old/AppData/Roaming/npm/dsh.cmd") as which, \
                mock.patch.dict(os.environ, {"APPDATA": "C:/Users/old/AppData/Roaming"}):
            cli = dsh.find_cli()
            node = dsh._node()
        self.assertEqual(cli["path"], "")
        self.assertEqual(node, "")
        which.assert_not_called()


class DshOnDemandInstallTest(unittest.TestCase):
    """按需安装（1.2.0 起安装包不再捆绑 node + dsh）的进度与重试语义。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"DSH_INSTALL_TARGET": str(self.target)})
        env.start()
        self.addCleanup(env.stop)
        self._reset()

    def _reset(self):
        dsh._install_state.update({"stage": "idle", "detail": "", "error": "",
                                   "done": False})
        dsh._install_thread = None
        dsh._download_opener = None

    def tearDown(self):
        self._reset()

    def test_install_client_reports_already_installed(self):
        with mock.patch.object(dsh, "find_cli", return_value={
                "path": "dsh.cmd", "bin": "bin.js", "version": "0.2.2-rc.1"}):
            result = dsh.install_client()
        self.assertTrue(result["ok"])
        self.assertTrue(result["already"])

    def test_install_client_starts_a_thread_and_reports_progress(self):
        started = mock.patch.object(dsh, "_node_urls",
                                    side_effect=AssertionError("不应同步下载"))
        with started, mock.patch.object(dsh, "find_cli", return_value={
                "path": "", "bin": "", "version": ""}):
            result = dsh.install_client()
        self.assertFalse(result["ok"])
        self.assertTrue(result["running"])
        self.assertEqual(result["progress"]["stage"], "download")

    def test_node_download_urls_are_well_formed(self):
        """回归：曾因路径拼接 bug 产生 com-/binary 与 /dist/dist 两个坏 URL。"""
        urls = dsh._node_urls()
        self.assertEqual(len(urls), 2)
        mirror, official = urls[0][0], urls[1][0]
        self.assertTrue(mirror.startswith(
            f"https://registry.npmmirror.com/-/binary/node/v"
            f"{dsh.NODE_INSTALL_VERSION}/"), mirror)
        self.assertTrue(official.startswith(
            f"https://nodejs.org/dist/v{dsh.NODE_INSTALL_VERSION}/"), official)
        for url in (mirror, official):
            self.assertNotIn(".com-", url)
            self.assertNotIn("/dist/dist", url)
            self.assertRegex(url, r"node-v[\d.]+-(win-x64\.zip|(darwin|linux)-[a-z0-9_]+\.tar\.gz)$")

    def test_npm_registries_put_the_domestic_mirror_first(self):
        self.assertTrue(dsh._NPM_REGISTRIES[0].startswith(
            "https://registry.npmmirror.com"))
        self.assertEqual(dsh.registry_name(dsh._NPM_REGISTRIES[0]), "npmmirror")
        self.assertEqual(dsh.registry_name("https://registry.npmjs.org"), "npmjs.org")

    def test_install_passes_the_registry_explicitly(self):
        """npm install 必须显式 --registry：默认官方源在国内常超时。"""
        seen = []

        def fake_run(cmd, **kwargs):
            seen.append(cmd)
            return mock.Mock(returncode=0, stderr="", stdout="")

        zip_path = self.target / "data" / "dsh-node.zip"
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        import zipfile as zf
        with zf.ZipFile(zip_path, "w") as z:
            z.writestr("node_modules/npm/bin/npm-cli.js", "")
            z.writestr("node.exe" if sys.platform == "win32" else "node", b"")
        package = self.target / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
        package.parent.mkdir(parents=True)
        package.write_text('{"version": "0.2.2-rc.1"}', encoding="utf-8")
        with mock.patch.object(dsh.subprocess, "run", side_effect=fake_run):
            dsh._install_worker()
        self.assertEqual(dsh.install_progress()["stage"], "done")
        self.assertTrue(seen, "npm install 未被调用")
        cmd = seen[0]
        self.assertIn("--registry", cmd)
        self.assertIn(dsh._NPM_REGISTRIES[0], cmd)

    def test_npm_falls_back_to_the_official_registry(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            # 第一次（npmmirror）失败，第二次（官方源）成功
            return mock.Mock(returncode=1 if len(calls) == 1 else 0,
                             stderr="ECONNRESET", stdout="")

        zip_path = self.target / "data" / "dsh-node.zip"
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        import zipfile as zf
        with zf.ZipFile(zip_path, "w") as z:
            z.writestr("node_modules/npm/bin/npm-cli.js", "")
            z.writestr("node.exe" if sys.platform == "win32" else "node", b"")
        package = self.target / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
        package.parent.mkdir(parents=True)
        package.write_text('{"version": "0.2.2-rc.1"}', encoding="utf-8")
        with mock.patch.object(dsh.subprocess, "run", side_effect=fake_run):
            dsh._install_worker()
        self.assertEqual(dsh.install_progress()["stage"], "done")
        self.assertEqual(len(calls), 2)
        self.assertIn(dsh._NPM_REGISTRIES[0], calls[0])
        self.assertIn(dsh._NPM_REGISTRIES[1], calls[1])

    def test_progress_self_heals_when_worker_died_mid_install(self):
        """线程死了但状态停在 download：应自愈成 error，前端才不会永久转圈。"""
        dsh._install_state.update({"stage": "download", "detail": "",
                                   "error": "", "done": False})
        dsh._install_thread = None
        with mock.patch.object(dsh, "find_cli",
                               return_value={"path": "", "bin": "", "version": ""}):
            state = dsh.install_progress()
        self.assertEqual(state["stage"], "error")
        self.assertIn("中断", state["error"])

    def test_progress_keeps_running_while_thread_alive(self):
        dsh._install_state.update({"stage": "npm", "detail": "",
                                   "error": "", "done": False})
        alive = mock.Mock()
        alive.is_alive.return_value = True
        dsh._install_thread = alive
        state = dsh.install_progress()
        self.assertEqual(state["stage"], "npm")

    def test_progress_prefers_installed_over_stale_stage(self):
        """已装好但状态残留 download：UI 走已安装分支，不改写成 error。"""
        dsh._install_state.update({"stage": "download", "detail": "",
                                   "error": "", "done": False})
        dsh._install_thread = None
        with mock.patch.object(dsh, "find_cli",
                               return_value={"path": "dsh.cmd", "bin": "b.js",
                                             "version": "0.2.2-rc.1"}):
            state = dsh.install_progress()
        self.assertEqual(state["stage"], "download")

    def test_install_progress_snapshot_is_a_copy(self):
        snap = dsh.install_progress()
        snap["stage"] = "tampered"
        self.assertEqual(dsh.install_progress()["stage"], "idle")

    def test_worker_failure_lands_in_error_stage(self):
        # 让下载源不可达（非法协议），worker 应收敛到 error 并带手动指引
        with mock.patch.object(dsh, "_node_urls",
                               return_value=[("file:///nonexistent.zip", "test")]):
            dsh._install_worker()
        state = dsh.install_progress()
        self.assertEqual(state["stage"], "error")
        self.assertIn("下载失败", state["error"])
        self.assertIn("data/dsh-node.zip", state["error"])

    def test_worker_sweeps_npm_scratch_and_verifies_package(self):
        # 预置解压产物 + 跳过下载（_node_urls 返回不存在的 zip 会让 worker 在
        # 下载步就失败，所以让下载直接命中预置 zip：worker 只要有 zip 就解压），
        # npm 返回非零时校验收敛到 error 且错误带 npm install 失败字样。
        node_dir = self.target / "node"
        (node_dir / "node_modules" / "npm" / "bin").mkdir(parents=True)
        (node_dir / ("node.exe" if sys.platform == "win32" else "node")).write_bytes(b"")
        (node_dir / "node_modules" / "npm" / "bin" / "npm-cli.js").write_text("")
        zip_path = self.target / "data" / "dsh-node.zip"
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        import zipfile as zf
        with zf.ZipFile(zip_path, "w") as z:
            z.writestr("dummy.txt", "placeholder")
        fake_run = mock.patch.object(
            dsh.subprocess, "run",
            return_value=mock.Mock(returncode=1, stderr="boom", stdout=""))
        with fake_run:
            dsh._install_worker()
        state = dsh.install_progress()
        self.assertEqual(state["stage"], "error")
        self.assertIn("npm install 失败", state["error"])

    def test_worker_extracts_node_from_local_zip(self):
        # data/dsh-node.zip（手动兜底路径）解压出 node：无 prefix 布局也要能装
        zip_path = self.target / "data" / "dsh-node.zip"
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        import zipfile as zf
        with zf.ZipFile(zip_path, "w") as z:
            z.writestr("node_modules/npm/bin/npm-cli.js", "")
            z.writestr("node.exe" if sys.platform == "win32" else "node", b"")
        # npm 步骤直接成功（不实际执行），并预置 dsh package 让校验通过
        package = self.target / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
        package.parent.mkdir(parents=True)
        package.write_text('{"version": "0.2.2-rc.1"}', encoding="utf-8")
        fake_run = mock.patch.object(
            dsh.subprocess, "run",
            return_value=mock.Mock(returncode=0, stderr="", stdout=""))
        with fake_run:
            dsh._install_worker()
        state = dsh.install_progress()
        self.assertEqual(state["stage"], "done")
        self.assertTrue((self.target / "node" / "node_modules" / "npm" / "bin"
                         / "npm-cli.js").is_file())


class DshHomeTest(unittest.TestCase):
    """DSH 数据目录：跟着 Facet 数据目录走（1.1.5），不再固定 ~/.dsh。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = {k: v for k, v in os.environ.items()
               if k not in ("DSH_HOME", "FACET_DATA_DIR")}
        patched = mock.patch.dict(os.environ, env, clear=True)
        patched.start()
        self.addCleanup(patched.stop)
        runs = mock.patch.object(dsh, "_runs", {})
        runs.start()
        self.addCleanup(runs.stop)

    def test_home_follows_facet_data_dir(self):
        data = self.root / "data"
        data.mkdir()
        with mock.patch.dict(os.environ, {"FACET_DATA_DIR": str(data)}):
            self.assertEqual(dsh.home(), data / "dsh")

    def test_explicit_dsh_home_wins(self):
        data = self.root / "data"
        data.mkdir()
        custom = self.root / "custom-dsh"
        with mock.patch.dict(os.environ, {"FACET_DATA_DIR": str(data),
                                          "DSH_HOME": str(custom)}):
            self.assertEqual(dsh.home(), custom)

    def test_container_keeps_user_home(self):
        data = self.root / "data"
        data.mkdir()
        with mock.patch.dict(os.environ, {"FACET_DATA_DIR": str(data)}), \
                mock.patch.object(dsh, "_container_mode", return_value=True):
            self.assertEqual(dsh.home(), Path.home() / ".dsh")

    def test_status_reports_a_legacy_home_with_sessions(self):
        data = self.root / "data"
        data.mkdir()
        legacy = self.root / ".dsh"
        (legacy / "sessions").mkdir(parents=True)
        (legacy / "sessions" / "s1.jsonl").write_text("{}", encoding="utf-8")
        with mock.patch.dict(os.environ, {"FACET_DATA_DIR": str(data)}), \
                mock.patch.object(dsh.Path, "home", return_value=self.root), \
                mock.patch.object(dsh, "find_cli", return_value={
                    "path": "", "bin": "", "version": ""}):
            state = dsh.status()
        self.assertEqual(state["legacy_home"], str(legacy))

    def test_status_omits_legacy_home_when_absent(self):
        data = self.root / "data"
        data.mkdir()
        with mock.patch.dict(os.environ, {"FACET_DATA_DIR": str(data)}), \
                mock.patch.object(dsh.Path, "home", return_value=self.root), \
                mock.patch.object(dsh, "find_cli", return_value={
                    "path": "", "bin": "", "version": ""}):
            state = dsh.status()
        self.assertNotIn("legacy_home", state)




if __name__ == "__main__":
    unittest.main()
