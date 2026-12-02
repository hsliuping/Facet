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
        self.assertIn("重新安装 Facet", state["note"])

    def test_status_explains_a_missing_profile(self):
        with mock.patch.object(dsh, "find_cli", return_value={
                "path": "C:/npm/dsh.cmd", "bin": "", "version": ""}):
            state = dsh.status()
        self.assertTrue(state["installed"])
        self.assertFalse(state["profile_exists"])
        self.assertIn("facet-web", state["note"])
        self.assertIn("自动创建", state["note"])

    def test_start_web_refuses_without_the_client(self):
        with mock.patch.object(dsh, "find_cli", return_value={
                "path": "", "bin": "", "version": ""}):
            with self.assertRaises(dsh.DshError):
                dsh.start_web()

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
        # 引用 nt 模块的分支，非 Windows 宿主上没有 nt 直接 AttributeError；
        # 一并 mock 掉 which，用例与宿主平台彻底解耦（被测逻辑里 which 只是
        # bundle 之后的兜底，mock 为空不影响断言）。
        with mock.patch.object(dsh, "__file__", str(module)), \
                mock.patch.object(sys, "platform", platform), \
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
        # 本机若有全局 dsh/node（PATH、APPDATA、/usr/local），find_cli 会命中
        # 它们——只要不是来自假 venv 布局，就证明 win32 忽略了无 .exe 的 node。
        self.assertNotEqual(Path(cli["path"]), venv / "dsh")
        self.assertNotEqual(node, str(venv / "node" / "node"))


if __name__ == "__main__":
    unittest.main()
