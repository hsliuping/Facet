"""Daily self-maintenance: analyze pass, LLM output parsing, apply flows."""
from __future__ import annotations

import dataclasses
import gzip
import io
import json
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from facet.gateway import maintenance as maint
from facet.gateway import providers as providers_mod
from facet.gateway import subscriptions as subs
from facet.gateway.core import load_config, parse_config
from facet.gateway.server import App
from facet.gateway.usage import UsageRecorder


def providers_registry_fixture() -> dict:
    """One fake vendor entry with a coding mode exposing a docs_url."""
    return {
        "id": "volcengine", "name": "火山引擎方舟",
        "modes": {
            "coding": {
                "label": "Coding 套餐", "protocol": "openai",
                "base_url": "https://ark.example.com/api/coding/v3",
                "docs_url": "https://docs.example.com/coding-plan",
                "tier": "paid", "models": ["old-model"],
            },
            "payg": {
                "label": "按量付费", "protocol": "openai",
                "base_url": "https://ark.example.com/api/v3",
                "docs_url": "", "tier": "paid", "models": [],
            },
        },
    }


def maintenance_config() -> dict:
    key = "sk-" + "fixture"
    return {
        "listen": {"host": "127.0.0.1", "port": 0},
        "channels": [
            {"name": "a", "protocol": "openai", "base_url": "http://127.0.0.1:9201",
             "api_key": key,
             "models": {"gpt-old": "gpt-old", "auto": "gpt-old",
                        "gpt-keep": "gpt-keep"}},
            {"name": "b", "protocol": "openai", "base_url": "http://127.0.0.1:9202",
             "api_key": key, "models": {"gpt-x": "gpt-x"}},
            {"name": "claude", "protocol": "anthropic",
             "base_url": "http://127.0.0.1:9204", "models": {"auto": "claude-x"}},
        ],
        "routes": [
            {"name": "default", "protocol": "openai", "channels": ["a", "b"]},
            {"name": "default", "protocol": "anthropic", "channels": ["claude"]},
        ],
    }


def catalog(models: list[str], removed: list[str] | None = None,
            added: list[str] | None = None) -> dict:
    return {"fetched_at": 1000.0, "endpoint": "http://upstream/v1",
            "models": models,
            "changes": {"removed": removed or [], "added": added or []}}


def adopt_suggestions(app, report: dict, kind: str) -> list[dict]:
    items = [s for s in report.get("suggestions") or [] if s.get("kind") == kind]
    for suggestion in items:
        app.apply_maintenance_suggestion(suggestion)
    return items


class AnalyzeTests(unittest.TestCase):
    def setUp(self):
        self.config = parse_config(maintenance_config())

    def run_analyze(self, catalogs, states=None, refresh=None):
        return maint.analyze(self.config, catalogs, states or {}, refresh)

    def test_removed_mapping_is_cleaned_and_auto_repointed(self):
        report = self.run_analyze({"a": catalog(["gpt-keep"], removed=["gpt-old"])})
        self.assertEqual(report["patch"],
                         {"a": {"gpt-keep": "gpt-keep", "auto": "gpt-keep"}})
        actions = [(e["channel"], e["action"]) for e in report["applied"]]
        self.assertIn(("a", "remove_mappings"), actions)
        self.assertIn(("a", "repoint_auto"), actions)
        repoint = next(e for e in report["applied"] if e["action"] == "repoint_auto")
        self.assertEqual((repoint["from"], repoint["to"]), ("gpt-old", "gpt-keep"))

    def test_repoint_prefers_the_closest_mapped_chat_survivor(self):
        models = self.config.channels[0].models
        models["gpt-old-2"] = "gpt-old-2"
        report = self.run_analyze(
            {"a": catalog(["gpt-old-2", "gpt-keep"], removed=["gpt-old"])})
        repoint = next(e for e in report["applied"] if e["action"] == "repoint_auto")
        self.assertEqual(repoint["to"], "gpt-old-2")  # closest to gpt-old

    def test_repoint_falls_back_to_the_closest_catalog_chat_model(self):
        models = self.config.channels[0].models
        models.clear()
        models["auto"] = "gpt-old"
        report = self.run_analyze(
            {"a": catalog(["asr-stream", "gpt-old-v2"], removed=["gpt-old"])})
        repoint = next(e for e in report["applied"] if e["action"] == "repoint_auto")
        self.assertEqual(repoint["to"], "gpt-old-v2")  # asr ids never auto

    def test_repoint_never_picks_a_non_chat_catalog_id(self):
        report = self.run_analyze(
            {"a": catalog(["text-embedding-3-small"], removed=["gpt-old"])})
        # the dead mapping is still cleaned up, but auto stays untouched —
        # an embedding id must never become an auto target
        self.assertEqual(report["patch"]["a"]["auto"], "gpt-old")
        self.assertNotIn("gpt-old", report["patch"]["a"])
        kinds = [a["kind"] for a in report["alerts"]]
        self.assertIn("auto_target_gone", kinds)

    def test_all_models_removed_becomes_alert(self):
        models = self.config.channels[0].models
        models.clear()
        models["gpt-old"] = "gpt-old"
        report = self.run_analyze({"a": catalog(["gpt-new"], removed=["gpt-old"])})
        self.assertEqual(report["patch"], {})
        kinds = [a["kind"] for a in report["alerts"]]
        self.assertIn("all_models_removed", kinds)

    def test_added_models_become_add_model_suggestions(self):
        report = self.run_analyze(
            {"a": catalog(["gpt-old", "gpt-keep", "gpt-new"],
                          added=["gpt-new", "gpt-old"])})
        kinds = [(s["kind"], s["channel"]) for s in report["suggestions"]]
        self.assertIn(("add_model", "a"), kinds)
        suggestion = next(s for s in report["suggestions"] if s["kind"] == "add_model")
        self.assertEqual(suggestion["models"], ["gpt-new"])  # gpt-old already mapped

    def test_empty_catalog_becomes_alert(self):
        report = self.run_analyze({"a": catalog([])})
        kinds = [a["kind"] for a in report["alerts"]]
        self.assertIn("empty_catalog", kinds)

    def test_auth_failure_on_refresh_becomes_alert(self):
        report = self.run_analyze(
            {"a": catalog(["gpt-old", "gpt-keep"])},
            refresh=[{"ok": False, "name": "b", "http_status": 401}])
        auth = [a for a in report["alerts"] if a["kind"] == "auth"]
        self.assertEqual(len(auth), 1)
        self.assertEqual(auth[0]["channel"], "b")

    def test_quota_cooldown_without_rate_suggests_rate_limit(self):
        states = {"a": {"cooling": True, "reason": "insufficient_quota"}}
        report = self.run_analyze({"a": catalog(["gpt-old", "gpt-keep"])}, states)
        kinds = [s["kind"] for s in report["suggestions"]]
        self.assertIn("set_rate", kinds)

    def test_missing_catalog_is_skipped(self):
        report = self.run_analyze({"a": {"models": ["gpt-old"]}})
        self.assertEqual(report, {"applied": [], "suggestions": [],
                                  "alerts": [], "patch": {}})


class ParseLlmOutputTests(unittest.TestCase):
    def test_extracts_json_from_prose(self):
        text = ('好的，以下是我的分析：\n'
                '{"notes": ["渠道 a 需要关注"], "suggestions": '
                '[{"channel": "a", "message": "建议加映射", "action": "add_model"}]}')
        parsed = maint.parse_llm_output(text)
        self.assertEqual(parsed["notes"], ["渠道 a 需要关注"])
        self.assertEqual(parsed["suggestions"], [{
            "kind": "add_model", "channel": "a",
            "message": "建议加映射", "source": "llm"}])

    def test_plain_text_becomes_a_note(self):
        parsed = maint.parse_llm_output("看起来一切正常")
        self.assertEqual(parsed["notes"], ["看起来一切正常"])
        self.assertEqual(parsed["suggestions"], [])

    def test_broken_json_falls_back_to_note(self):
        parsed = maint.parse_llm_output('结论：{"notes": [oops]')
        self.assertEqual(parsed["notes"], ['结论：{"notes": [oops]'])

    def test_long_values_are_truncated(self):
        parsed = maint.parse_llm_output(json.dumps({"notes": ["x" * 500]}))
        self.assertEqual(len(parsed["notes"][0]), 300)

    def test_empty_input(self):
        self.assertEqual(maint.parse_llm_output(""), {"notes": [], "suggestions": []})
        self.assertEqual(maint.parse_llm_output(None), {"notes": [], "suggestions": []})


class BuildPromptTests(unittest.TestCase):
    """usage= feeds today's counters into the prompt; None keeps the old shape."""

    @staticmethod
    def prompt(usage=None) -> dict:
        text = maint.build_prompt(
            parse_config(maintenance_config()), {}, {},
            {"applied": [], "suggestions": []}, usage)
        return json.loads(text.split("数据：\n", 1)[1])

    def test_usage_none_keeps_old_shape(self):
        data = self.prompt()
        self.assertNotIn("usage_today", data)
        self.assertNotIn("today", data["channels"][0])

    def test_usage_counters_reach_channels_and_top_level(self):
        usage = {"a": {"requests": 10, "success": 9, "failed": 1, "tokens": 123},
                 "b": {"requests": 4, "success": 4, "failed": 0, "tokens": 45}}
        data = self.prompt(usage)
        self.assertEqual(data["usage_today"], usage)
        a = next(c for c in data["channels"] if c["name"] == "a")
        self.assertEqual(a["today"],
                         {"requests": 10, "success": 9, "failed": 1, "tokens": 123})
        # a channel without usage data still renders, with zeroed counters
        claude = next(c for c in data["channels"] if c["name"] == "claude")
        self.assertEqual(claude["today"]["requests"], 0)


class ApplySuggestionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          encoding="utf-8")
        tmp.close()
        self.path = Path(tmp.name)
        self.path.write_text(json.dumps(maintenance_config()), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)

    def tearDown(self):
        self.path.unlink(missing_ok=True)
        Path(str(self.path) + ".maintenance.bak").unlink(missing_ok=True)
        Path(str(self.path) + ".suggestion.bak").unlink(missing_ok=True)
        (self.path.parent / "maintenance-ignored.json").unlink(missing_ok=True)
        (self.path.parent / "maintenance_models.json").unlink(missing_ok=True)

    def test_add_model_updates_config_file(self):
        result = self.app.apply_maintenance_suggestion(
            {"channel": "b", "models": ["gpt-new"]})
        self.assertEqual(result, {"ok": True, "channel": "b", "models": ["gpt-new"]})
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        models = next(c["models"] for c in raw["channels"] if c["name"] == "b")
        self.assertEqual(models, {"gpt-x": "gpt-x", "gpt-new": "gpt-new"})

    def test_add_model_snapshots_the_config_first(self):
        # A real adopt lands through the config pipeline with a backup, so a
        # bad adopt is undoable from the console's backup list.
        self.app.apply_maintenance_suggestion({"channel": "b", "models": ["gpt-new"]})
        bak = Path(str(self.path) + ".suggestion.bak")
        self.assertTrue(bak.is_file())
        snap = json.loads(bak.read_text(encoding="utf-8"))
        models = next(c["models"] for c in snap["channels"] if c["name"] == "b")
        self.assertNotIn("gpt-new", models)  # pre-change state

    def test_noop_adopt_writes_nothing(self):
        # An adopt that adds nothing is not a change: no config rewrite and
        # no backup churn over the previous snapshot.
        before = self.path.read_text(encoding="utf-8")
        result = self.app.apply_maintenance_suggestion(
            {"channel": "b", "models": ["gpt-x"]})
        self.assertEqual(result, {"ok": True, "channel": "b", "models": ["gpt-x"]})
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.assertFalse(Path(str(self.path) + ".suggestion.bak").is_file())

    def test_accepts_single_model_string(self):
        self.app.apply_maintenance_suggestion({"channel": "b", "models": "gpt-new"})
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        models = next(c["models"] for c in raw["channels"] if c["name"] == "b")
        self.assertIn("gpt-new", models)

    def test_unknown_channel_raises(self):
        with self.assertRaises(ValueError):
            self.app.apply_maintenance_suggestion(
                {"channel": "ghost", "models": ["m"]})

    def test_invalid_body_raises(self):
        with self.assertRaises(ValueError):
            self.app.apply_maintenance_suggestion({"channel": "b"})
        with self.assertRaises(ValueError):
            self.app.apply_maintenance_suggestion({"channel": "b", "models": []})
        with self.assertRaises(ValueError):
            self.app.apply_maintenance_suggestion("nope")


class IgnoreSuggestionTests(unittest.TestCase):
    """忽略按钮：被拒的建议在后续运行中不再出现。"""

    SUGGESTION = {"kind": "add_model", "channel": "b", "models": ["gpt-new"],
                  "message": "上游新增 gpt-new"}

    def setUp(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          encoding="utf-8")
        tmp.close()
        self.path = Path(tmp.name)
        self.path.write_text(json.dumps(maintenance_config()), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)

    def tearDown(self):
        self.path.unlink(missing_ok=True)
        (self.path.parent / "maintenance-ignored.json").unlink(missing_ok=True)
        (self.path.parent / "maintenance.jsonl").unlink(missing_ok=True)
        (self.path.parent / "maintenance_models.json").unlink(missing_ok=True)

    def test_ignore_hides_the_suggestion_everywhere(self):
        app = self.app
        other = {"kind": "add_model", "channel": "a", "models": ["gpt-z"],
                 "message": "上游新增 gpt-z"}
        app.maintenance_reports.append(
            {"finished_at": 1.0, "trigger": "manual", "applied": [],
             "suggestions": [dict(self.SUGGESTION), other], "alerts": []})
        result = app.ignore_maintenance_suggestion(dict(self.SUGGESTION))
        self.assertTrue(result["ok"])
        payload = app.maintenance_payload()
        self.assertEqual(payload["reports"][0]["suggestions"], [other])
        # Dashboard counts see the filtered view too.
        self.assertEqual(app._maintenance_summary()["suggestions"], 1)

    def test_ignore_matches_the_same_item_regenerated_with_new_text(self):
        # A later run re-suggests the same model with different wording: the
        # model list is the identity, so it stays hidden.
        self.app.ignore_maintenance_suggestion(dict(self.SUGGESTION))
        again = dict(self.SUGGESTION, message="这次换个说法")
        self.app.maintenance_reports.append(
            {"finished_at": 1.0, "trigger": "manual", "applied": [],
             "suggestions": [again], "alerts": []})
        payload = self.app.maintenance_payload()
        self.assertEqual(payload["reports"][0]["suggestions"], [])

    def test_history_logs_are_filtered_too(self):
        log = self.path.parent / "maintenance.jsonl"
        line = {"finished_at": 1.0, "trigger": "manual", "applied": [],
                "suggestions": [dict(self.SUGGESTION)], "alerts": []}
        log.write_text(json.dumps(line) + "\n", encoding="utf-8")
        self.app.ignore_maintenance_suggestion(dict(self.SUGGESTION))
        payload = self.app.maintenance_log_payload(limit=10)
        self.assertEqual(payload["source"], "file")
        self.assertEqual(payload["logs"][0]["suggestions"], [])

    def test_signature_stability(self):
        # set_rate messages carry the cooldown reason text, which drifts
        # between runs; the (kind, channel) pair is what gets rejected.
        one = {"kind": "set_rate", "channel": "b", "message": "额度冷却（429）"}
        two = {"kind": "set_rate", "channel": "b", "message": "额度冷却（quota）"}
        self.assertEqual(maint.suggestion_signature(one),
                         maint.suggestion_signature(two))
        # add_model identities are the models themselves, order-independent.
        a = {"kind": "add_model", "channel": "b", "models": ["x", "y"]}
        b = {"kind": "add_model", "channel": "b", "models": ["y", "x"]}
        self.assertEqual(maint.suggestion_signature(a),
                         maint.suggestion_signature(b))
        c = {"kind": "add_model", "channel": "b", "models": ["x"]}
        self.assertNotEqual(maint.suggestion_signature(a),
                            maint.suggestion_signature(c))
        # Registry source (LLM/regex/API) and wording do not change identity;
        # the vendor billing scope does.
        coding = {"kind": "add_provider_models", "channel": "v",
                  "provider_id": "v", "mode": "coding", "models": ["x"],
                  "source": "regex"}
        api = dict(coding, source="api", message="different evidence")
        agent = dict(coding, mode="agent")
        self.assertEqual(maint.suggestion_signature(coding),
                         maint.suggestion_signature(api))
        self.assertNotEqual(maint.suggestion_signature(coding),
                            maint.suggestion_signature(agent))

    def test_ignored_registry_candidate_stays_hidden_after_refresh(self):
        suggestion = {"kind": "add_provider_models", "channel": "v",
                      "provider_id": "v", "mode": "coding",
                      "models": ["new-model"], "source": "regex"}
        self.app.ignore_maintenance_suggestion(suggestion)
        self.app.maintenance_reports.append({
            "finished_at": 1.0, "trigger": "scheduled", "applied": [],
            "suggestions": [dict(suggestion, source="llm")], "alerts": []})
        self.assertEqual(self.app.maintenance_payload()["reports"][0]["suggestions"],
                         [])

    def test_registry_adoption_rejects_plan_instance_id(self):
        provider = providers_registry_fixture()
        self.app.providers = [provider]
        with self.assertRaises(ValueError):
            self.app.apply_maintenance_suggestion({
                "kind": "add_provider_models", "provider_id": "volcengine",
                "mode": "coding", "models": ["coding-plan_cn-beijing_personal"]})
        self.assertEqual(provider["modes"]["coding"]["models"], ["old-model"])

    def test_ignore_requires_a_kind(self):
        with self.assertRaises(ValueError):
            self.app.ignore_maintenance_suggestion({})
        with self.assertRaises(ValueError):
            self.app.ignore_maintenance_suggestion("nope")

    def test_ignore_list_is_capped(self):
        for i in range(205):
            self.app.ignore_maintenance_suggestion(
                {"kind": "add_model", "channel": "b", "models": [f"m{i}"]})
        data = json.loads((self.path.parent / "maintenance-ignored.json")
                          .read_text(encoding="utf-8"))
        self.assertEqual(len(data["signatures"]), 200)
        oldest = maint.suggestion_signature(
            {"kind": "add_model", "channel": "b", "models": ["m0"]})
        self.assertNotIn(oldest, data["signatures"])


class RestoreBackupTests(unittest.TestCase):
    """恢复按钮：备份换回配置，且恢复前先留快照。"""

    def setUp(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          encoding="utf-8")
        tmp.close()
        self.path = Path(tmp.name)
        self.path.write_text(json.dumps(maintenance_config()), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)

    def tearDown(self):
        self.path.unlink(missing_ok=True)
        for tag in ("suggestion", "restore"):
            Path(str(self.path) + f".{tag}.bak").unlink(missing_ok=True)
        (self.path.parent / "maintenance_models.json").unlink(missing_ok=True)

    def _models_b(self) -> dict:
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        return next(c["models"] for c in raw["channels"] if c["name"] == "b")

    def test_restore_swaps_the_config_back(self):
        self.app.apply_maintenance_suggestion({"channel": "b", "models": ["gpt-new"]})
        self.assertIn("gpt-new", self._models_b())
        result = self.app.restore_backup("suggestion")
        self.assertEqual(result["tag"], "suggestion")
        self.assertNotIn("gpt-new", self._models_b())
        # the pre-restore snapshot is itself a listed backup
        self.assertTrue(Path(str(self.path) + ".restore.bak").is_file())

    def test_restore_rejects_bad_tags(self):
        for tag in ("../evil", "a/b", "ghost", "", None):
            with self.assertRaises(ValueError):
                self.app.restore_backup(tag)


class LlmErrorTests(unittest.TestCase):
    """AI 分析层的失败必须落到报告里，而不是静默消失。"""

    def setUp(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          encoding="utf-8")
        tmp.close()
        self.path = Path(tmp.name)
        self.path.write_text(json.dumps(maintenance_config()), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)
        self.app.providers = []

    def tearDown(self):
        self.path.unlink(missing_ok=True)
        Path(str(self.path) + ".maintenance.bak").unlink(missing_ok=True)
        (self.path.parent / "maintenance.jsonl").unlink(missing_ok=True)
        (self.path.parent / "maintenance_models.json").unlink(missing_ok=True)

    def _wire_catalog(self, app):
        app.store.record_catalog("a", ["gpt-old"], "http://upstream/v1")
        app._fetch_catalog = lambda payload: (
            {"ok": True, "name": payload.get("name"), "models": ["gpt-old"],
             "endpoint": "http://upstream/v1"})

    def test_report_says_when_no_ai_analysis_ran(self):
        # No maintenance model anywhere: the report must say the AI layer did
        # not run instead of reading like "the analysis found nothing wrong".
        self._wire_catalog(self.app)
        report = self.app.run_maintenance("manual")
        self.assertIn("没有 AI 分析", report["llm_error"])
        self.assertEqual(report.get("llm_model", ""), "")

    def test_report_surfaces_candidate_failures(self):
        cfg = maintenance_config()
        cfg["defaults"] = {"maintenance_model": "m1, m2"}
        self.path.write_text(json.dumps(cfg), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)
        self.app.providers = []
        self._wire_catalog(self.app)

        def boom(model, prompt):
            raise RuntimeError(f"{model} is down")

        self.app._maintenance_llm_call = boom
        report = self.app.run_maintenance("manual")
        self.assertIn("全部候选模型分析失败", report["llm_error"])
        self.assertIn("m1", report["llm_error"])
        self.assertIn("m2", report["llm_error"])

    def test_success_keeps_the_error_field_empty(self):
        cfg = maintenance_config()
        cfg["defaults"] = {"maintenance_model": "m1"}
        self.path.write_text(json.dumps(cfg), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)
        self.app.providers = []
        self._wire_catalog(self.app)
        self.app._maintenance_llm_call = lambda model, prompt: "这不是 JSON，走兜底备注"
        report = self.app.run_maintenance("manual")
        self.assertFalse(report.get("llm_error"))
        self.assertEqual(report.get("llm_model"), "m1")


class RunMaintenanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          encoding="utf-8")
        tmp.close()
        self.path = Path(tmp.name)
        self.path.write_text(json.dumps(maintenance_config()), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)
        self.app.providers = []  # provider doc refresh is covered elsewhere

    def tearDown(self):
        self.path.unlink(missing_ok=True)
        Path(str(self.path) + ".maintenance.bak").unlink(missing_ok=True)
        (self.path.parent / "maintenance.jsonl").unlink(missing_ok=True)
        (self.path.parent / "maintenance_models.json").unlink(missing_ok=True)

    def test_run_applies_catalog_confirmed_changes(self):
        app = self.app
        app.store.record_catalog("a", ["gpt-old", "gpt-keep"], "http://upstream/v1")
        app.store.record_catalog("b", ["gpt-x"], "http://upstream/v1")
        # the catalog refresher swept first and its second record diffed the
        # upstream change into the stored catalog; the maintenance pass
        # minutes later reuses that fresh sweep (catalogs_reused) and must
        # still apply the catalog-confirmed mapping changes
        app.store.record_catalog("a", ["gpt-keep"], "http://upstream/v1")

        def no_refetch(payload):
            raise AssertionError("catalogs fresh enough: no refetch expected")

        app._fetch_catalog = no_refetch
        app._maintenance_direct_call = (
            lambda channel, model, prompt, max_tokens=6000: "OK")
        report = app.run_maintenance("manual")
        self.assertTrue(report["catalogs_reused"])

        self.assertEqual(report["trigger"], "manual")
        actions = [(e["channel"], e["action"]) for e in report["applied"]]
        self.assertIn(("a", "remove_mappings"), actions)
        self.assertIn(("a", "repoint_auto"), actions)
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        models = next(c["models"] for c in raw["channels"] if c["name"] == "a")
        self.assertNotIn("gpt-old", models)
        self.assertEqual(models.get("auto"), "gpt-keep")
        self.assertTrue(Path(str(self.path) + ".maintenance.bak").is_file())

        payload = app.maintenance_payload()
        self.assertEqual(len(payload["reports"]), 1)
        self.assertNotIn("patch", payload["reports"][0])
        self.assertEqual(payload["reports"][0]["applied"], report["applied"])
        self.assertFalse(payload["llm_available"])  # maintenance_model not set

    def test_repoint_is_ping_verified_after_apply(self):
        app = self.app
        app.store.record_catalog("a", ["gpt-old", "gpt-keep"], "http://upstream/v1")
        app._fetch_catalog = lambda payload: (
            {"ok": True, "name": payload.get("name"), "models": ["gpt-keep"],
             "endpoint": "http://upstream/v1"})
        pings = []

        def direct_call(channel, model, prompt, max_tokens=6000):
            pings.append((channel.name, model))
            return "OK"

        app._maintenance_direct_call = direct_call
        report = app.run_maintenance("manual")
        repoint = next(e for e in report["applied"] if e["action"] == "repoint_auto")
        self.assertTrue(repoint["verified"])
        self.assertEqual(pings, [("a", "gpt-keep")])
        self.assertNotIn("repoint_unverified",
                         [a["kind"] for a in report["alerts"]])

    def test_repoint_all_candidates_dead_removes_auto_and_alerts(self):
        app = self.app
        app.store.record_catalog("a", ["gpt-old", "gpt-keep"], "http://upstream/v1")
        app._fetch_catalog = lambda payload: (
            {"ok": True, "name": payload.get("name"), "models": ["gpt-keep"],
             "endpoint": "http://upstream/v1"})

        def boom(channel, model, prompt, max_tokens=6000):
            raise RuntimeError("HTTP Error 404: model not found")

        app._maintenance_direct_call = boom
        report = app.run_maintenance("manual")
        repoint = next(e for e in report["applied"] if e["action"] == "repoint_auto")
        self.assertFalse(repoint["verified"])
        kinds = [a["kind"] for a in report["alerts"]]
        self.assertIn("auto_target_gone", kinds)
        self.assertNotIn("repoint_unverified", kinds)
        # a paid channel must not keep billing through a broken auto mapping
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        models = next(c["models"] for c in raw["channels"] if c["name"] == "a")
        self.assertEqual(models, {"gpt-keep": "gpt-keep"})  # auto dropped
        self.assertIn(("a", "gpt-keep"), maint.dead_model_set(app))

    def test_repoint_falls_back_to_next_candidate_when_pick_is_dead(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          encoding="utf-8")
        tmp.close()
        path = Path(tmp.name)
        cfg = maintenance_config()
        cfg["channels"][0]["models"] = {"gpt-old": "gpt-old", "auto": "gpt-old"}
        path.write_text(json.dumps(cfg), encoding="utf-8")
        app = App(load_config(path), config_path=path)
        app.providers = []
        try:
            app.store.record_catalog(
                "a", ["gpt-old", "gpt-a1", "gpt-a2"], "http://upstream/v1")
            app._fetch_catalog = lambda payload: (
                {"ok": True, "name": payload.get("name"),
                 "models": ["gpt-a1", "gpt-a2"], "endpoint": "http://upstream/v1"})

            def flaky(channel, model, prompt, max_tokens=6000):
                if model == "gpt-a2":  # the closest-prefix pick died upstream
                    raise RuntimeError("HTTP Error 404: model gone")
                return "OK"

            app._maintenance_direct_call = flaky
            report = app.run_maintenance("manual")
            repoint = next(e for e in report["applied"]
                           if e["action"] == "repoint_auto")
            self.assertTrue(repoint["verified"])
            self.assertEqual(repoint["to"], "gpt-a1")  # fell back to next
            raw = json.loads(path.read_text(encoding="utf-8"))
            models = next(c["models"] for c in raw["channels"]
                          if c["name"] == "a")
            self.assertEqual(models.get("auto"), "gpt-a1")
            self.assertIn(("a", "gpt-a2"), maint.dead_model_set(app))
        finally:
            path.unlink(missing_ok=True)
            Path(str(path) + ".maintenance.bak").unlink(missing_ok=True)
            (path.parent / "maintenance.jsonl").unlink(missing_ok=True)
            (path.parent / "maintenance_models.json").unlink(missing_ok=True)

    def test_run_records_jsonl_log(self):
        app = self.app
        app.store.record_catalog("a", ["gpt-old", "gpt-keep"], "http://upstream/v1")
        app._fetch_catalog = lambda payload: (
            {"ok": True, "name": payload.get("name"), "models": ["gpt-old", "gpt-keep"],
             "endpoint": "http://upstream/v1"})
        app.run_maintenance("manual")
        log = self.path.parent / "maintenance.jsonl"
        self.assertTrue(log.is_file())
        entry = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(entry["trigger"], "manual")

    def test_read_jsonl_tail(self):
        path = self.path.parent / "maintenance.jsonl"
        filler = "x" * 200
        lines = [json.dumps({"i": i, "filler": filler}) for i in range(500)]
        tail, has_more = maint.read_jsonl_tail(path, 10)  # missing file
        self.assertEqual((tail, has_more), ([], False))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tail, has_more = maint.read_jsonl_tail(path, 10)
        self.assertTrue(has_more)
        self.assertEqual([json.loads(s)["i"] for s in tail], list(range(490, 500)))
        tail, has_more = maint.read_jsonl_tail(path, 1000)
        self.assertFalse(has_more)
        self.assertEqual(len(tail), 500)
        path.write_text("\n".join(lines), encoding="utf-8")  # no trailing newline
        tail, _ = maint.read_jsonl_tail(path, 3)
        self.assertEqual([json.loads(s)["i"] for s in tail], [497, 498, 499])

    def test_maintenance_log_payload_reads_file_tail(self):
        log = self.path.parent / "maintenance.jsonl"
        lines = [json.dumps({
            "ts": f"2026-01-0{i + 1}T10:00:00", "trigger": "scheduled",
            "finished_at": 1000.0 + i, "channels_total": 2,
            "applied": [], "suggestions": [], "alerts": [],
            "note": f"run-{i}",
        }, ensure_ascii=False) for i in range(7)]
        log.write_text("not-json\n" + "\n".join(lines) + "\n", encoding="utf-8")

        payload = self.app.maintenance_log_payload(3)
        self.assertEqual(payload["source"], "file")
        self.assertTrue(payload["has_more"])
        self.assertEqual([e["note"] for e in payload["logs"]],
                         ["run-6", "run-5", "run-4"])

        full = self.app.maintenance_log_payload(50)
        self.assertFalse(full["has_more"])
        self.assertEqual(len(full["logs"]), 7)  # broken line skipped, newest first
        self.assertEqual(full["logs"][0]["note"], "run-6")
        self.assertEqual(full["logs"][-1]["note"], "run-0")

    def test_maintenance_log_payload_memory_fallback(self):
        app = self.app
        app.store.record_catalog("a", ["gpt-x"], "http://upstream/v1")
        app._fetch_catalog = lambda payload: (
            {"ok": True, "name": payload.get("name"), "models": ["gpt-x"],
             "endpoint": "http://upstream/v1"})
        app.run_maintenance("manual")
        (self.path.parent / "maintenance.jsonl").unlink()
        payload = app.maintenance_log_payload(50)
        self.assertEqual(payload["source"], "memory")
        self.assertEqual(len(payload["logs"]), 1)
        self.assertEqual(payload["logs"][0]["trigger"], "manual")
        self.assertNotIn("patch", payload["logs"][0])


PLAN_DOC_MARKDOWN = """## 支持的模型

Coding Plan 个人版当前支持以下模型：

- `doubao-seed-evolving`（默认模型）
- `doubao-seed-2.1-pro`
- `doubao-seed-2.1-lite`
- `doubao-seed-2.0-mini`
- `glm-5.3`（别名 `glm-latest`）
- `glm-5.3-flash`
- `deepseek-v4.1-flash`
- `deepseek-v4.1-flash-economy`
- `deepseek-v4-flash`
- `deepseek-v4-pro`
- `kimi-k2.8-preview`
- `kimi-k3`
- `kimi-k3.1-pro`

* 完整说明见 https://www.volcengine.com/docs/85508/1434618

以上内容摘自官方文档，仅供参考。
"""

PLAN_DOC_MODELS = [
    "doubao-seed-evolving", "doubao-seed-2.1-pro", "doubao-seed-2.1-lite",
    "doubao-seed-2.0-mini", "glm-5.3", "glm-latest", "glm-5.3-flash",
    "deepseek-v4.1-flash", "deepseek-v4.1-flash-economy", "deepseek-v4-flash",
    "deepseek-v4-pro", "kimi-k2.8-preview", "kimi-k3", "kimi-k3.1-pro",
]


class ExtractPlanModelsTests(unittest.TestCase):
    def test_extracts_models_from_volcengine_style_markdown(self):
        self.assertEqual(maint.extract_plan_models(PLAN_DOC_MARKDOWN), PLAN_DOC_MODELS)

    def test_ignores_plain_lines_and_urls(self):
        text = ("普通文字行没有清单。\n"
                "访问 https://www.volcengine.com/docs 获取帮助\n"
                "- https://only-an-url.example.com/a/b\n"
                "* 无分隔符的 plainword 不算\n")
        self.assertEqual(maint.extract_plan_models(text), [])

    def test_filters_dates_filenames_and_plan_names(self):
        text = ("- 更新日期 2026-11-04\n"
                "- 00-8\n"
                "- settings.json\n- node.js\n- coding-plan\n- glm-5.3\n")
        self.assertEqual(maint.extract_plan_models(text), ["glm-5.3"])

    def test_rejects_prose_domains_versions_and_phrases(self):
        # Tokens that polluted a real refresh round: doc-prose phrases,
        # trailing punctuation, bare version strings and vendor domains.
        text = ("- lock-in\n- content-type\n- balance.\n- first.\n- well-being\n"
                "- rate-limit\n- v0.21.6\n- example.com\n- k-12\n- glm-latest\n")
        self.assertEqual(maint.extract_plan_models(text), ["glm-latest"])

    def test_clean_plan_models_drops_letterless_ids(self):
        self.assertEqual(maint.clean_plan_models(["kimi-k3", "00-8", "", "kimi-k3"]),
                         ["kimi-k3"])

    def test_clean_plan_models_drops_harness_names(self):
        self.assertEqual(
            maint.clean_plan_models(["kimi-k3", "豆包搜索", "Agent 记忆",
                                     "Computer Use Agent", "doubao-seed-2.0-mini"]),
            ["kimi-k3", "doubao-seed-2.0-mini"])

    def test_clean_plan_models_drops_plan_instance_ids(self):
        self.assertEqual(
            maint.clean_plan_models([
                "ark-code-latest", "coding-plan_cn-beijing_personal",
                "agent-plan_cn-beijing_enterprise", "glm-5.4",
            ]),
            ["ark-code-latest", "glm-5.4"])

    def test_extract_does_not_reintroduce_plan_instance_id(self):
        text = ("- coding-plan_cn-beijing_personal\n"
                "- ark-code-latest\n- glm-5.4\n")
        self.assertEqual(maint.extract_plan_models(text),
                         ["ark-code-latest", "glm-5.4"])

    def test_clean_plan_models_drops_llm_fabrications(self):
        # Fabrication shapes seen in a real maintenance round: merged table
        # headers, marketing codenames, version strings, vendor domains and
        # prose words. Vendor-scoped real ids still pass — including
        # CamelCase org prefixes (ModelScope), bare-word tails (real
        # OpenRouter ids like openrouter/auto) and "~vendor/..." aliases
        # confirmed against the OpenRouter catalog.
        self.assertEqual(
            maint.clean_plan_models(
                ["GLM-5.3-Flash/FlashX", "Anthropic/claude-fable-5", "Mythos",
                 "Fable", "v0.21.6", "example.com", "content-type", "balance.",
                 "well.", "anthropic/claude-fable-5", "Qwen/Qwen3.8-Max",
                 "openrouter/auto", "~openai/gpt-luna-latest", "kimi-k3"]),
            ["Anthropic/claude-fable-5", "anthropic/claude-fable-5",
             "Qwen/Qwen3.8-Max", "openrouter/auto",
             "~openai/gpt-luna-latest", "kimi-k3"])

    def test_html_to_text_strips_script_style_and_tags(self):
        raw = ("<html><head><style>.x{color:red}</style></head><body>"
               "<h1>Coding Plan</h1><ul><li>glm-5.3</li><li>kimi-k3</li></ul>"
               "<script>var token=1;</script><p>A &amp; B</p></body></html>")
        text = maint.html_to_text(raw)
        self.assertNotIn("var token", text)
        self.assertNotIn("color:red", text)
        self.assertNotIn("<li>", text)
        self.assertIn("A & B", text)
        self.assertEqual(maint.extract_plan_models(text), ["glm-5.3", "kimi-k3"])

    def test_html_to_text_keeps_table_models_extractable(self):
        """Volcengine's agent-plan page lists its models only inside a table."""
        raw = ("<html><body><table><tr><th>分类</th><th>领域</th><th>模型名称</th>"
               "<th>长度限制(token)</th></tr>"
               "<tr><td>文本</td><td>通用</td><td>\n      doubao-seed-2.1-pro\n    "
               "</td><td>32k</td></tr>"
               "<tr><td>文本</td><td>通用</td><td>deepseek-v4-pro</td>"
               "<td>128k</td></tr>"
               "</table></body></html>")
        text = maint.html_to_text(raw)
        self.assertEqual(maint.extract_plan_models(text),
                         ["doubao-seed-2.1-pro", "deepseek-v4-pro"])

    def test_parse_plan_models_reply(self):
        self.assertEqual(maint.parse_plan_models_reply('["a-b", "c.d"]'), ["a-b", "c.d"])
        self.assertEqual(maint.parse_plan_models_reply('答案：["a-b"] 以上'), ["a-b"])
        self.assertEqual(maint.parse_plan_models_reply("抱歉，无法解析"), [])
        self.assertEqual(maint.parse_plan_models_reply(""), [])
        self.assertEqual(maint.parse_plan_models_reply(None), [])


class _FakeResp:
    """Minimal urlopen response: headers + payload via context manager."""

    def __init__(self, headers, payload):
        self.headers = headers
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FetchPlanDocTests(unittest.TestCase):
    """fetch_plan_doc must decode gzipped replies.

    Tencent Cloud's CDN compresses even when no Accept-Encoding is sent, and
    a compressed stream decoded as UTF-8 is garbage that every extractor
    reads as "no models" — the failure that mis-marked two healthy models.
    """

    @staticmethod
    def _fetch(headers, payload):
        resp = _FakeResp(headers, payload)
        with mock.patch.object(maint, "open_with_proxy", return_value=resp):
            return maint.fetch_plan_doc("https://docs.example.com/plan")

    def test_gzip_reply_is_decompressed(self):
        page = "<html><body><li>hunyuan-turbo</li></body></html>"
        self.assertIn("hunyuan-turbo", self._fetch(
            {"Content-Encoding": "gzip"}, gzip.compress(page.encode("utf-8"))))

    def test_identity_reply_passes_through(self):
        page = "<html><body><li>hunyuan-turbo</li></body></html>"
        self.assertIn("hunyuan-turbo", self._fetch(
            {"Content-Type": "text/html"}, page.encode("utf-8")))

    def test_request_advertises_gzip(self):
        seen = {}
        resp = _FakeResp({}, b"ok")

        def capture(req, timeout, proxy):
            seen.update(req.headers)
            return resp

        with mock.patch.object(maint, "open_with_proxy", side_effect=capture):
            maint.fetch_plan_doc("https://docs.example.com/plan")
        self.assertEqual(seen.get("Accept-encoding"), "gzip")


class RefreshPlanModelsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          encoding="utf-8")
        tmp.close()
        self.path = Path(tmp.name)
        data = maintenance_config()
        # A subscription has no vendor of its own: the label comes from the
        # channel's provider, so bind channel "a" to the Ark vendor.
        data["channels"][0].update({"provider": "volcengine", "mode": "coding"})
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)
        self.app.probe_channel_models = lambda payload: {"ok": False, "name": payload.get("name")}
        self.app.providers = [{"id": "volcengine", "name": "火山引擎方舟"}]
        self.app.subscriptions = [subs.normalize({
            "vendor": "火山引擎", "plan": "coding plan", "channels": ["a"],
            "models_url": "https://docs.example.com/coding-plan",
            "models": ["old-model"],
        })]
        patcher = mock.patch.object(
            maint, "probe_channel", return_value={"ok": True})
        self.probe = patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.path.unlink(missing_ok=True)
        Path(str(self.path) + ".maintenance.bak").unlink(missing_ok=True)
        (self.path.parent / "maintenance.jsonl").unlink(missing_ok=True)
        (self.path.parent / "maintenance_models.json").unlink(missing_ok=True)

    def patch_fetch(self, result):
        original = maint.fetch_plan_doc

        def fake(url, proxy=""):
            if isinstance(result, Exception):
                raise result
            return result
        maint.fetch_plan_doc = fake
        self.addCleanup(setattr, maint, "fetch_plan_doc", original)

    def test_run_maintenance_queues_plan_models_for_review(self):
        self.patch_fetch("<html><body><ul>"
                         "<li>doubao-seed-2.1-pro</li>"
                         "<li>doubao-seed-2.0-mini</li>"
                         "</ul></body></html>")
        report = self.app.run_maintenance("manual")
        record = self.app.subscriptions[0]
        # Regex additions are review candidates, never automatic writes.
        self.assertEqual(record["models"], ["old-model"])
        items = [s for s in report["suggestions"]
                 if s["kind"] == "add_plan_models"]
        self.assertEqual({s["models"][0] for s in items},
                         {"doubao-seed-2.1-pro", "doubao-seed-2.0-mini"})
        self.assertTrue(all(s["subscription_id"] for s in items))
        self.assertFalse(any(e["action"] == "update_plan_models"
                             for e in report["applied"]))
        adopt_suggestions(self.app, report, "add_plan_models")
        self.assertEqual(record["models"],
                         ["old-model", "doubao-seed-2.1-pro", "doubao-seed-2.0-mini"])

    def test_plan_instance_pollution_is_removed_and_stays_out(self):
        self.app.subscriptions[0]["models"] = [
            "old-model", "coding-plan_cn-beijing_personal"]
        self.patch_fetch("<html><body><ul><li>old-model</li></ul></body></html>")
        report = self.app.run_maintenance("manual")
        self.assertEqual(self.app.subscriptions[0]["models"], ["old-model"])
        entry = next(e for e in report["applied"]
                     if e["action"] == "update_plan_models")
        self.assertEqual((entry["added"], entry["removed"]), (0, 1))

        # A later extraction that emits the same sidebar id cannot re-add it.
        self.patch_fetch("<html><body><ul>"
                         "<li>old-model</li>"
                         "<li>coding-plan_cn-beijing_personal</li>"
                         "</ul></body></html>")
        report = self.app.run_maintenance("manual")
        self.assertEqual(self.app.subscriptions[0]["models"], ["old-model"])
        self.assertFalse(any(e.get("action") == "update_plan_models"
                             for e in report["applied"]))

    def test_plan_model_changes_are_persisted_after_adoption(self):
        self.app.subscriptions_path = self.path.parent / "subscriptions.json"
        self.addCleanup(self.app.subscriptions_path.unlink, missing_ok=True)
        self.patch_fetch("<html><body><ul><li>kimi-k3</li></ul></body></html>")
        report = self.app.run_maintenance("manual")
        self.assertFalse(self.app.subscriptions_path.exists())
        adopt_suggestions(self.app, report, "add_plan_models")
        saved = subs.load_file(self.app.subscriptions_path)
        self.assertEqual(saved[0]["models"], ["old-model", "kimi-k3"])

    def test_new_doc_model_failed_probe_is_review_evidence(self):
        self.probe.return_value = {
            "ok": False, "error": "404 UnsupportedModel"}
        self.patch_fetch("<html><body><ul><li>bad-plan-model</li></ul></body></html>")
        report = self.app.run_maintenance("manual")
        self.assertEqual(self.app.subscriptions[0]["models"], ["old-model"])
        self.assertFalse(any(e.get("action") == "update_plan_models"
                             for e in report["applied"]))
        suggestion = next(s for s in report["suggestions"]
                          if s["kind"] == "add_plan_models")
        self.assertEqual(suggestion["models"], ["bad-plan-model"])
        self.assertIn("UnsupportedModel", suggestion["message"])
        self.assertIn("需审核", suggestion["message"])

    def test_new_doc_model_without_matching_channel_needs_review(self):
        self.app.subscriptions[0]["channels"] = ["missing-channel"]
        self.patch_fetch("<html><body><ul><li>kimi-k3</li></ul></body></html>")
        report = self.app.run_maintenance("manual")
        self.assertEqual(self.app.subscriptions[0]["models"], ["old-model"])
        self.assertFalse(self.probe.called)
        suggestion = next(s for s in report["suggestions"]
                          if s["kind"] == "add_plan_models")
        self.assertIn("没有同套餐", suggestion["message"])

    def test_fetch_failure_alerts_and_keeps_old_models(self):
        self.patch_fetch(OSError("network down"))
        report = self.app.run_maintenance("manual")
        self.assertEqual(self.app.subscriptions[0]["models"], ["old-model"])
        alert = next(a for a in report["alerts"] if a["kind"] == "plan_models_fetch")
        self.assertIn("火山引擎", alert["message"])
        self.assertIn("coding plan", alert["message"])

    def test_llm_primary_updates_plan_models(self):
        # Even when the regex extractor would find list items, the LLM wins.
        self.patch_fetch("<html><body><ul>"
                         "<li>doubao-seed-2.1-pro</li></ul></body></html>")
        self.app.config = dataclasses.replace(
            self.app.config,
            defaults=dataclasses.replace(self.app.config.defaults,
                                         maintenance_model="gpt-x"))
        self.app._maintenance_llm_call = lambda model, prompt: '["kimi-k3.1-pro", "kimi-k3"]'
        report = self.app.run_maintenance("manual")
        self.assertEqual(self.app.subscriptions[0]["models"], ["old-model"])
        items = adopt_suggestions(self.app, report, "add_plan_models")
        self.assertEqual({s["models"][0] for s in items},
                         {"kimi-k3.1-pro", "kimi-k3"})
        self.assertEqual(self.app.subscriptions[0]["models"],
                         ["old-model", "kimi-k3.1-pro", "kimi-k3"])

    def test_plan_llm_never_removes_curated_models(self):
        # Plan docs are partial: even a confident LLM omission must not
        # delete existing subscription entitlements. New ids are suggestions.
        self.app.subscriptions[0]["models"] = ["old-model", "deepseek-v4-flash"]
        self.patch_fetch("<html><body><ul>"
                         "<li>doubao-seed-2.1-pro</li>"
                         "<li>deepseek-v4-flash</li></ul></body></html>")
        self.app.config = dataclasses.replace(
            self.app.config,
            defaults=dataclasses.replace(self.app.config.defaults,
                                         maintenance_model="gpt-x"))
        self.app._maintenance_llm_call = lambda model, prompt: '["doubao-seed-2.1-pro"]'
        report = self.app.run_maintenance("manual")
        self.assertEqual(self.app.subscriptions[0]["models"],
                         ["old-model", "deepseek-v4-flash"])
        self.assertFalse(any(e["action"] == "update_plan_models"
                             for e in report["applied"]))
        adopt_suggestions(self.app, report, "add_plan_models")
        self.assertEqual(self.app.subscriptions[0]["models"],
                         ["old-model", "deepseek-v4-flash", "doubao-seed-2.1-pro"])

    def test_llm_output_is_cleaned(self):
        self.patch_fetch("<html><body><ul>"
                         "<li>doubao-seed-2.1-pro</li></ul></body></html>")
        self.app.config = dataclasses.replace(
            self.app.config,
            defaults=dataclasses.replace(self.app.config.defaults,
                                         maintenance_model="gpt-x"))
        self.app._maintenance_llm_call = lambda model, prompt: '["kimi-k3", "00-8", "kimi-k3"]'
        report = self.app.run_maintenance("manual")
        self.assertEqual(self.app.subscriptions[0]["models"], ["old-model"])
        items = adopt_suggestions(self.app, report, "add_plan_models")
        self.assertEqual([s["models"][0] for s in items], ["kimi-k3"])
        self.assertEqual(self.app.subscriptions[0]["models"],
                         ["old-model", "kimi-k3"])

    def test_llm_failure_falls_back_to_regex(self):
        self.patch_fetch("<html><body><ul>"
                         "<li>doubao-seed-2.1-pro</li></ul></body></html>")
        self.app.config = dataclasses.replace(
            self.app.config,
            defaults=dataclasses.replace(self.app.config.defaults,
                                         maintenance_model="gpt-x"))

        def boom(model, prompt):
            raise RuntimeError("llm down")

        self.app._maintenance_llm_call = boom
        report = self.app.run_maintenance("manual")
        # The regex fallback keeps "old-model": losing the LLM must never
        # shrink the list. New ids are queued for review.
        self.assertEqual(self.app.subscriptions[0]["models"], ["old-model"])
        suggestion = next(s for s in report["suggestions"]
                          if s["kind"] == "add_plan_models")
        self.assertEqual(suggestion["source"], "regex")
        self.assertEqual(suggestion["models"], ["doubao-seed-2.1-pro"])
        self.assertIn("plan_models_llm", [a["kind"] for a in report["alerts"]])

    def test_llm_unparsable_reply_alerts_and_keeps_old_models(self):
        self.patch_fetch("<html><body><p>没有可提取的清单</p></body></html>")
        self.app.config = dataclasses.replace(
            self.app.config,
            defaults=dataclasses.replace(self.app.config.defaults,
                                         maintenance_model="gpt-x"))
        self.app._maintenance_llm_call = lambda model, prompt: "抱歉，我无法完成该任务"
        report = self.app.run_maintenance("manual")
        self.assertEqual(self.app.subscriptions[0]["models"], ["old-model"])
        self.assertIn("plan_models_llm", [a["kind"] for a in report["alerts"]])

    def test_no_change_is_silent(self):
        self.patch_fetch("<html><body><ul><li>old-model</li></ul></body></html>")
        report = self.app.run_maintenance("manual")
        self.assertEqual(self.app.subscriptions[0]["models"], ["old-model"])
        self.assertEqual([e for e in report["applied"]
                          if e["action"] == "update_plan_models"], [])

    def test_regex_subset_never_removes_existing_models(self):
        # A regex extraction that sees only part of the list must not shrink
        # it: no change is applied at all.
        self.app.subscriptions[0]["models"] = ["m-keep", "m-also-keep"]
        self.patch_fetch("<html><body><ul><li>m-keep</li></ul></body></html>")
        report = self.app.run_maintenance("manual")
        self.assertEqual(self.app.subscriptions[0]["models"],
                         ["m-keep", "m-also-keep"])
        self.assertEqual([e for e in report["applied"]
                          if e["action"] == "update_plan_models"], [])


class RefreshProvidersTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          encoding="utf-8")
        tmp.close()
        self.path = Path(tmp.name)
        config = maintenance_config()
        config["channels"][0].update({
            "provider": "volcengine", "mode": "coding",
            "base_url": "https://ark.example.com/api/coding/v3",
        })
        self.path.write_text(json.dumps(config), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)
        self.app.providers = [providers_registry_fixture()]
        self.app.subscriptions = []
        patcher = mock.patch.object(
            maint, "probe_channel", return_value={"ok": True})
        self.probe = patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.path.unlink(missing_ok=True)
        Path(str(self.path) + ".maintenance.bak").unlink(missing_ok=True)
        (self.path.parent / "maintenance.jsonl").unlink(missing_ok=True)
        (self.path.parent / "maintenance_models.json").unlink(missing_ok=True)
        overlay = self.path.parent / "providers.json"
        overlay.unlink(missing_ok=True)
        Path(str(overlay) + ".bak").unlink(missing_ok=True)

    def patch_fetch(self, result):
        original = maint.fetch_plan_doc

        def fake(url, proxy=""):
            if isinstance(result, Exception):
                raise result
            return result
        maint.fetch_plan_doc = fake
        self.addCleanup(setattr, maint, "fetch_plan_doc", original)

    def test_queues_models_for_review_and_writes_overlay_after_adoption(self):
        self.patch_fetch("<html><body><ul>"
                         "<li>doubao-seed-2.1-pro</li>"
                         "<li>kimi-k3</li>"
                         "</ul></body></html>")
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        coding = self.app.providers[0]["modes"]["coding"]
        # Regex additions wait for review and "old-model" is never removed.
        merged = ["old-model", "doubao-seed-2.1-pro", "kimi-k3"]
        self.assertEqual(coding["models"], ["old-model"])
        self.assertEqual(report["applied"], [])
        self.assertFalse((self.path.parent / "providers.json").exists())
        items = adopt_suggestions(self.app, report, "add_provider_models")
        self.assertEqual({s["models"][0] for s in items},
                         {"doubao-seed-2.1-pro", "kimi-k3"})
        self.assertTrue(all(s["provider_id"] == "volcengine"
                            and s["mode"] == "coding" for s in items))
        coding = self.app.providers[0]["modes"]["coding"]
        self.assertEqual(coding["models"], merged)
        overlay = self.path.parent / "providers.json"
        self.assertTrue(overlay.is_file())
        data = json.loads(overlay.read_text(encoding="utf-8"))
        saved = next(p for p in data["providers"] if p["id"] == "volcengine")
        self.assertEqual(saved["modes"]["coding"]["models"], merged)
        # Reloaded registry (builtin + overlay) sees the adopted list too.
        reloaded = providers_mod.load_providers(self.path.parent)
        saved2 = next(p for p in reloaded if p["id"] == "volcengine")
        self.assertEqual(saved2["modes"]["coding"]["models"], merged)

    def test_plan_instance_pollution_is_removed_from_overlay(self):
        coding = self.app.providers[0]["modes"]["coding"]
        coding["models"] = ["ark-code-latest", "coding-plan_cn-beijing_personal"]
        self.patch_fetch("<html><body><ul><li>ark-code-latest</li></ul></body></html>")
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(coding["models"], ["ark-code-latest"])
        entry = next(e for e in report["applied"]
                     if e["action"] == "update_provider_models")
        self.assertEqual((entry["added"], entry["removed"]), (0, 1))

        self.patch_fetch("<html><body><ul>"
                         "<li>ark-code-latest</li>"
                         "<li>coding-plan_cn-beijing_personal</li>"
                         "</ul></body></html>")
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(coding["models"], ["ark-code-latest"])
        self.assertFalse(report["applied"])

    def test_new_provider_doc_model_failed_probe_is_review_evidence(self):
        self.probe.return_value = {
            "ok": False, "error": "404 UnsupportedModel"}
        self.patch_fetch("<html><body><ul><li>coding-plan_cn-beijing_personal</li>"
                         "<li>not-a-real-model</li></ul></body></html>")
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(self.app.providers[0]["modes"]["coding"]["models"],
                         ["old-model"])
        self.assertFalse(report["applied"])
        suggestion = next(s for s in report["suggestions"]
                          if s["kind"] == "add_provider_models")
        self.assertEqual(suggestion["models"], ["not-a-real-model"])
        self.assertIn("UnsupportedModel", suggestion["message"])
        self.assertNotIn("coding-plan_cn-beijing_personal",
                         str(report["suggestions"]))

    def test_non_chat_candidate_is_not_probed_and_needs_review(self):
        self.patch_fetch("<html><body><ul><li>doubao-seedream-5-0-pro</li>"
                         "</ul></body></html>")
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertFalse(self.probe.called)
        self.assertEqual(self.app.providers[0]["modes"]["coding"]["models"],
                         ["old-model"])
        suggestion = report["suggestions"][0]
        self.assertIn("非对话模型", suggestion["message"])

    def test_empty_extraction_still_purges_plan_instance_pollution(self):
        coding = self.app.providers[0]["modes"]["coding"]
        coding["models"] = ["coding-plan_cn-beijing_personal"]
        self.patch_fetch("<html><body><p>no list</p></body></html>")
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(coding["models"], [])
        self.assertEqual(len(report["applied"]), 1)

    def test_empty_extraction_alerts_and_keeps_data(self):
        self.patch_fetch("<html><body><p>页面里没有模型清单</p></body></html>")
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(report["applied"], [])
        self.assertIn("provider_models_empty",
                      [a["kind"] for a in report["alerts"]])
        self.assertIn("火山引擎方舟", report["alerts"][0]["message"])
        self.assertEqual(self.app.providers[0]["modes"]["coding"]["models"],
                         ["old-model"])
        self.assertFalse((self.path.parent / "providers.json").exists())

    def test_llm_primary_for_provider_docs(self):
        # Even when the regex extractor would find list items, the LLM wins.
        self.patch_fetch("<html><body><ul><li>from-regex</li></ul></body></html>")
        self.app.config = dataclasses.replace(
            self.app.config,
            defaults=dataclasses.replace(self.app.config.defaults,
                                         maintenance_model="gpt-x"))
        self.app._maintenance_llm_call = lambda model, prompt: '["kimi-k3", "00-8"]'
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        coding = self.app.providers[0]["modes"]["coding"]
        self.assertEqual(coding["models"], ["old-model"])  # 00-8 dropped
        self.assertFalse((self.path.parent / "providers.json").exists())
        suggestion = next(s for s in report["suggestions"]
                          if s["kind"] == "add_provider_models")
        self.assertEqual(suggestion["models"], ["kimi-k3"])
        self.assertEqual(suggestion["source"], "llm")
        adopt_suggestions(self.app, report, "add_provider_models")
        self.assertEqual(coding["models"], ["old-model", "kimi-k3"])

    def test_llm_removal_vetoed_for_provider_docs(self):
        # Same over-deletion guard for vendor docs: the LLM dropped a model
        # its source doc still lists, so nothing is removed and no overlay
        # gets written.
        coding = self.app.providers[0]["modes"]["coding"]
        coding["models"] = ["doubao-seed-2.1-pro", "deepseek-v4-flash"]
        self.patch_fetch("<html><body><ul>"
                         "<li>doubao-seed-2.1-pro</li>"
                         "<li>deepseek-v4-flash</li></ul></body></html>")
        self.app.config = dataclasses.replace(
            self.app.config,
            defaults=dataclasses.replace(self.app.config.defaults,
                                         maintenance_model="gpt-x"))
        self.app._maintenance_llm_call = lambda model, prompt: '["doubao-seed-2.1-pro"]'
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(coding["models"],
                         ["doubao-seed-2.1-pro", "deepseek-v4-flash"])
        self.assertEqual(report["applied"], [])

    def test_plan_llm_single_alias_cannot_delete_working_models(self):
        # Real incident: the Coding docs/LLM saw only ark-code-latest and the
        # previous wholesale replacement deleted the other curated models.
        coding = self.app.providers[0]["modes"]["coding"]
        coding["models"] = [
            "ark-code-latest", "glm-5.3", "glm-5.3-flash",
            "deepseek-v4-pro", "kimi-k3"]
        self.patch_fetch("<html><body><ul><li>ark-code-latest</li></ul></body></html>")
        self.app.config = dataclasses.replace(
            self.app.config,
            defaults=dataclasses.replace(self.app.config.defaults,
                                         maintenance_model="gpt-x"))
        self.app._maintenance_llm_call = lambda model, prompt: '["ark-code-latest"]'
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(coding["models"], [
            "ark-code-latest", "glm-5.3", "glm-5.3-flash",
            "deepseek-v4-pro", "kimi-k3"])
        self.assertEqual(report["applied"], [])

    def test_payg_llm_can_still_confirm_removal(self):
        payg = self.app.providers[0]["modes"]["payg"]
        payg["docs_url"] = "https://docs.example.com/payg"
        payg["models"] = ["old-model", "retired-model"]
        self.patch_fetch("<html><body><ul><li>old-model</li></ul></body></html>")
        self.app.config = dataclasses.replace(
            self.app.config,
            defaults=dataclasses.replace(self.app.config.defaults,
                                         maintenance_model="gpt-x"))
        self.app._maintenance_llm_call = lambda model, prompt: '["old-model"]'
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(payg["models"], ["old-model"])

    def test_llm_failure_falls_back_to_regex_for_provider_docs(self):
        self.patch_fetch("<html><body><ul><li>from-regex</li></ul></body></html>")
        self.app.config = dataclasses.replace(
            self.app.config,
            defaults=dataclasses.replace(self.app.config.defaults,
                                         maintenance_model="gpt-x"))

        def boom(model, prompt):
            raise RuntimeError("llm down")

        self.app._maintenance_llm_call = boom
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        # Regex fallback never removes: "old-model" survives the LLM outage.
        # The newly seen id waits for explicit review.
        self.assertEqual(self.app.providers[0]["modes"]["coding"]["models"],
                         ["old-model"])
        suggestion = next(s for s in report["suggestions"]
                          if s["kind"] == "add_provider_models")
        self.assertEqual(suggestion["source"], "regex")
        self.assertEqual(suggestion["models"], ["from-regex"])
        self.assertIn("provider_models_llm",
                      [a["kind"] for a in report["alerts"]])

    def test_fetch_failure_alerts_and_keeps_data(self):
        self.patch_fetch(OSError("network down"))
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(report["applied"], [])
        self.assertIn("provider_models_fetch",
                      [a["kind"] for a in report["alerts"]])
        self.assertEqual(self.app.providers[0]["modes"]["coding"]["models"],
                         ["old-model"])
        self.assertFalse((self.path.parent / "providers.json").exists())

    def test_no_change_is_silent(self):
        self.patch_fetch("<html><body><ul><li>old-model</li></ul></body></html>")
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(report["applied"], [])
        self.assertEqual(report["alerts"], [])
        self.assertFalse((self.path.parent / "providers.json").exists())

    def test_regex_subset_never_removes_provider_models(self):
        coding = self.app.providers[0]["modes"]["coding"]
        coding["models"] = ["m-keep", "m-also-keep"]
        self.patch_fetch("<html><body><ul><li>m-keep</li></ul></body></html>")
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(coding["models"], ["m-keep", "m-also-keep"])
        self.assertEqual(report["applied"], [])
        self.assertFalse((self.path.parent / "providers.json").exists())

    def test_llm_spelling_variants_of_existing_models_are_dropped(self):
        # doubao-seed-2-0-mini is a separator variant of the existing
        # doubao-seed-2.0-mini; only the new kimi-k3 should be added.
        coding = self.app.providers[0]["modes"]["coding"]
        coding["models"] = ["doubao-seed-2.0-mini"]
        self.patch_fetch("<html><body><ul><li>x</li></ul></body></html>")
        self.app.config = dataclasses.replace(
            self.app.config,
            defaults=dataclasses.replace(self.app.config.defaults,
                                         maintenance_model="gpt-x"))
        self.app._maintenance_llm_call = lambda model, prompt: (
            '["doubao-seed-2-0-mini", "kimi-k3"]')
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(coding["models"], ["doubao-seed-2.0-mini"])
        suggestion = next(s for s in report["suggestions"]
                          if s["kind"] == "add_provider_models")
        self.assertEqual(suggestion["models"], ["kimi-k3"])


class ProviderModelsEndpointTests(unittest.TestCase):
    """refresh_providers can also pull model lists from models_url JSON."""

    def setUp(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          encoding="utf-8")
        tmp.close()
        self.path = Path(tmp.name)
        self.path.write_text(json.dumps(maintenance_config()), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)
        vendor = providers_registry_fixture()
        vendor["modes"]["payg"]["models_url"] = "https://ark.example.com/api/v3/models"
        vendor["modes"]["payg"]["models"] = ["old-model"]
        self.app.providers = [vendor]
        self.app.subscriptions = []
        patcher = mock.patch.object(
            maint, "probe_channel", return_value={"ok": True})
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.path.unlink(missing_ok=True)
        Path(str(self.path) + ".maintenance.bak").unlink(missing_ok=True)
        (self.path.parent / "maintenance.jsonl").unlink(missing_ok=True)
        (self.path.parent / "maintenance_models.json").unlink(missing_ok=True)
        overlay = self.path.parent / "providers.json"
        overlay.unlink(missing_ok=True)
        Path(str(overlay) + ".bak").unlink(missing_ok=True)

    def patch_models_fetch(self, result):
        original = maint.fetch_models_json

        def fake(url, proxy="", api_key=""):
            if isinstance(result, Exception):
                raise result
            return result
        maint.fetch_models_json = fake
        self.addCleanup(setattr, maint, "fetch_models_json", original)

    def refresh(self):
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        return report

    def test_parse_models_payload_supports_three_shapes(self):
        self.assertEqual(
            maint.parse_models_payload('{"data":[{"id":" b "},{"id":"a"}]}'),
            ["a", "b"])
        self.assertEqual(
            maint.parse_models_payload('{"models":["x", {"id":"y"}]}'),
            ["x", "y"])
        self.assertEqual(maint.parse_models_payload('["z", "a"]'), ["a", "z"])
        # empties dropped, non-string ids stringified, output sorted
        self.assertEqual(
            maint.parse_models_payload('{"data":[{"id":""}, 3, {"id":"a"}]}'),
            ["3", "a"])

    def test_parse_models_payload_rejects_bad_json_and_shapes(self):
        with self.assertRaises(ValueError):
            maint.parse_models_payload("{ not json")
        with self.assertRaises(ValueError):
            maint.parse_models_payload('{"object": 1}')
        with self.assertRaises(ValueError):
            maint.parse_models_payload('{"data": {"a": 1}}')

    def test_parse_models_payload_supports_bailian_output_shape(self):
        # Bailian GET /api/v1/models: {"output": {"total": N, "models": [...]}}
        # with per-item "model" ids.
        self.assertEqual(
            maint.parse_models_payload(
                '{"output":{"total":2,"models":[{"model":"qwen-plus"},'
                '{"model":"qwen-max"}]}}'),
            ["qwen-max", "qwen-plus"])
        self.assertEqual(
            maint.parse_models_payload(
                '{"output":{"models":[{"model":"a"},{"model":"a"}]}}'),
            ["a"])

    def test_fetch_models_json_sends_bearer_when_key_given(self):
        captured = {}

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b"{}"

        def fake_open(req, timeout, proxy=""):
            captured["timeout"] = timeout
            captured["headers"] = dict(req.headers)
            return FakeResp()

        original = maint.open_with_proxy
        maint.open_with_proxy = fake_open
        self.addCleanup(setattr, maint, "open_with_proxy", original)
        maint.fetch_models_json("https://api.example.com/models")
        self.assertNotIn("Authorization", captured["headers"])
        maint.fetch_models_json("https://api.example.com/models", api_key="sk-k")
        self.assertEqual(captured["headers"].get("Authorization"), "Bearer sk-k")
        self.assertEqual(captured["timeout"], 10)

    def test_models_url_borrows_channel_key_and_proxy(self):
        data = maintenance_config()
        data["channels"][0]["provider"] = "volcengine"
        data["channels"][0]["proxy"] = "http://127.0.0.1:7890"
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)
        vendor = providers_registry_fixture()
        vendor["modes"]["coding"]["docs_url"] = ""  # keep the test offline
        vendor["modes"]["payg"]["models_url"] = "https://ark.example.com/api/v3/models"
        self.app.providers = [vendor]
        self.app.subscriptions = []
        captured = []
        original = maint.fetch_models_json

        def fake(url, proxy="", api_key=""):
            captured.append((url, proxy, api_key))
            return '{"data":[{"id":"m1"}]}'

        maint.fetch_models_json = fake
        self.addCleanup(setattr, maint, "fetch_models_json", original)
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(
            captured[0],
            ("https://ark.example.com/api/v3/models",
             "http://127.0.0.1:7890", "sk-fixture"))

    def test_models_url_prefers_channel_with_same_base_url(self):
        # Bailian payg (sk-...) and Token Plan (sk-sp-...) live on different
        # endpoints; the mode's own base_url must pick the matching channel.
        data = maintenance_config()
        data["channels"][0]["provider"] = "bailian"
        data["channels"][0]["base_url"] = (
            "https://dashscope.example.com/compatible-mode/v1")
        data["channels"][1]["provider"] = "bailian"
        data["channels"][1]["base_url"] = (
            "https://token-plan.example.com/compatible-mode/v1")
        data["channels"][1]["api_key"] = "sk-sp-plan"
        data["channels"][1]["proxy"] = "http://127.0.0.1:7890"
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)
        vendor = providers_registry_fixture()
        vendor["id"] = "bailian"
        vendor["modes"]["coding"]["docs_url"] = ""  # keep the test offline
        vendor["modes"]["payg"]["models_url"] = ""  # only agent pulls here
        vendor["modes"]["agent"] = {
            "label": "Token Plan 套餐", "protocol": "openai",
            "base_url": "https://token-plan.example.com/compatible-mode/v1",
            "docs_url": "",
            "models_url":
                "https://token-plan.example.com/compatible-mode/v1/models",
            "tier": "paid", "models": [],
        }
        self.app.providers = [vendor]
        self.app.subscriptions = []
        captured = []
        original = maint.fetch_models_json

        def fake(url, proxy="", api_key=""):
            captured.append((url, proxy, api_key))
            return '{"data":[{"id":"m1"}]}'

        maint.fetch_models_json = fake
        self.addCleanup(setattr, maint, "fetch_models_json", original)
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report)
        self.assertEqual(
            captured,
            [("https://token-plan.example.com/compatible-mode/v1/models",
              "http://127.0.0.1:7890", "sk-sp-plan")])

    def test_models_url_follows_bailian_pagination(self):
        calls = []
        pages = {
            1: '{"output":{"total":3,"models":[{"model":"m-a"}]}}',
            2: '{"output":{"total":3,"models":[{"model":"m-b"}]}}',
            3: '{"output":{"total":3,"models":[{"model":"m-c"}]}}',
        }
        original = maint.fetch_models_json

        def fake(url, proxy="", api_key=""):
            calls.append(url)
            for page_no, body in pages.items():
                if f"page_no={page_no}" in url or (
                        page_no == 1 and "page_no=" not in url):
                    return body
            return '{"output":{"total":3,"models":[]}}'

        maint.fetch_models_json = fake
        self.addCleanup(setattr, maint, "fetch_models_json", original)
        report = {"applied": [], "suggestions": [], "alerts": []}
        vendor = self.app.providers[0]
        vendor["modes"]["coding"]["docs_url"] = ""  # keep the test offline
        vendor["modes"]["payg"]["models"] = ["m-a"]
        changed = maint._refresh_provider_mode(
            self.app, vendor, "payg", vendor["modes"]["payg"], report)
        self.assertFalse(changed)  # additions only, awaiting review
        self.assertEqual(vendor["modes"]["payg"]["models"], ["m-a"])
        self.assertEqual({s["models"][0] for s in report["suggestions"]},
                         {"m-b", "m-c"})
        self.assertEqual(len(calls), 3)
        self.assertIn("page_no=2", calls[1])
        self.assertIn("page_size=100", calls[1])
        self.assertEqual(report["alerts"], [])

    def test_models_url_pagination_failure_keeps_old_list(self):
        original = maint.fetch_models_json

        def fake(url, proxy="", api_key=""):
            if "page_no=" in url:
                raise OSError("network down mid-paging")
            return '{"output":{"total":2,"models":[{"model":"m-a"}]}}'

        maint.fetch_models_json = fake
        self.addCleanup(setattr, maint, "fetch_models_json", original)
        report = {"applied": [], "suggestions": [], "alerts": []}
        vendor = self.app.providers[0]
        changed = maint._refresh_provider_mode(
            self.app, vendor, "payg", vendor["modes"]["payg"], report)
        self.assertFalse(changed)
        self.assertEqual(vendor["modes"]["payg"]["models"], ["old-model"])
        self.assertIn("provider_models_fetch",
                      [a["kind"] for a in report["alerts"]])
        self.assertIn("分页", report["alerts"][0]["message"])

    def test_models_url_refresh_queues_then_persists_after_adoption(self):
        self.patch_models_fetch(
            '{"data":[{"id":"kimi-k3"},{"id":"doubao-seed-2.1-pro"}]}')
        mode = self.app.providers[0]["modes"]["payg"]
        mode["models"] = ["doubao-seed-2.1-pro"]
        report = self.refresh()
        self.assertEqual(mode["models"], ["doubao-seed-2.1-pro"])
        self.assertFalse(report["applied"])
        items = adopt_suggestions(self.app, report, "add_provider_models")
        self.assertTrue(all(s["source"] == "api" for s in items))
        self.assertEqual(mode["models"],
                         ["doubao-seed-2.1-pro", "kimi-k3"])
        overlay = self.path.parent / "providers.json"
        data = json.loads(overlay.read_text(encoding="utf-8"))
        saved = next(p for p in data["providers"] if p["id"] == "volcengine")
        self.assertEqual(saved["modes"]["payg"]["models"],
                         ["doubao-seed-2.1-pro", "kimi-k3"])

    def test_free_models_reconciled_after_trusted_refresh(self):
        # free_models drifts: a retired id is gone from upstream while a
        # new chat-capable id joined. Both directions alert; the curated
        # subset itself is never rewritten by a fetch (policy, not data).
        mode = self.app.providers[0]["modes"]["payg"]
        mode["models"] = ["doubao-seed-2.1-pro"]
        mode["free_models"] = ["doubao-seed-2.1-pro", "retired-free"]
        self.patch_models_fetch(
            '{"data":[{"id":"doubao-seed-2.1-pro"},{"id":"hy4-flash"}]}')
        report = self.refresh()
        # retired-free is confirmed gone; hy4-flash is only a candidate.
        self.assertEqual(mode["models"], ["doubao-seed-2.1-pro"])
        self.assertIn("hy4-flash",
                      [s["models"][0] for s in report["suggestions"]
                       if s["kind"] == "add_provider_models"])
        free_alerts = [a for a in report["alerts"]
                       if a["kind"] == "provider_free_models"]
        self.assertEqual(len(free_alerts), 2)
        self.assertIn("retired-free", free_alerts[0]["message"])
        self.assertIn("已不在上游清单", free_alerts[0]["message"])
        self.assertIn("hy4-flash", free_alerts[1]["message"])
        self.assertIn("疑似免费模型", free_alerts[1]["message"])
        self.assertEqual(mode["free_models"],
                         ["doubao-seed-2.1-pro", "retired-free"])

    def test_free_models_reconcile_ignores_non_chat_additions(self):
        # An image/embedding id joining upstream is not a free-model
        # candidate; only chat-capable additions prompt a human.
        mode = self.app.providers[0]["modes"]["payg"]
        mode["free_models"] = ["doubao-seed-2.1-pro"]
        self.patch_models_fetch(
            '{"data":[{"id":"doubao-seed-2.1-pro"},{"id":"doubao-embed-2"}]}')
        report = self.refresh()
        # Other modes may raise doc-fetch noise; this mode must not alert.
        self.assertNotIn("provider_free_models",
                         [a["kind"] for a in report["alerts"]])
        self.assertEqual(mode["free_models"], ["doubao-seed-2.1-pro"])

    def test_models_url_json_failure_alerts_and_keeps_data(self):
        self.patch_models_fetch("not json at all")
        report = self.refresh()
        self.assertEqual(report["applied"], [])
        self.assertIn("provider_models_parse",
                      [a["kind"] for a in report["alerts"]])
        self.assertEqual(self.app.providers[0]["modes"]["payg"]["models"],
                         ["old-model"])
        self.assertFalse((self.path.parent / "providers.json").exists())

    def test_models_url_http_failure_alerts_and_keeps_data(self):
        self.patch_models_fetch(OSError("network down"))
        report = self.refresh()
        self.assertEqual(report["applied"], [])
        self.assertIn("provider_models_fetch",
                      [a["kind"] for a in report["alerts"]])
        self.assertIn("火山引擎方舟", report["alerts"][0]["message"])
        self.assertEqual(self.app.providers[0]["modes"]["payg"]["models"],
                         ["old-model"])

    def test_empty_models_payload_alerts(self):
        self.patch_models_fetch('{"data": []}')
        report = self.refresh()
        self.assertEqual(report["applied"], [])
        self.assertIn("provider_models_empty",
                      [a["kind"] for a in report["alerts"]])
        self.assertEqual(self.app.providers[0]["modes"]["payg"]["models"],
                         ["old-model"])

    def test_models_url_takes_precedence_over_docs_url(self):
        # API is authoritative for removals; its additions still require
        # review. Docs extraction never overrides a configured models_url.
        original_doc = maint.fetch_plan_doc
        original_api = maint.fetch_models_json
        vendor = self.app.providers[0]
        vendor["modes"]["coding"]["models_url"] = "https://ark.example.com/api/v3/models"

        def fake_doc(url, proxy=""):
            raise AssertionError("docs_url fetch must not run")

        def fake_api(url, proxy="", api_key=""):
            return '{"data": [{"id": "from-api"}, {"id": "old-model"}]}'

        maint.fetch_plan_doc = fake_doc
        maint.fetch_models_json = fake_api
        self.addCleanup(setattr, maint, "fetch_plan_doc", original_doc)
        self.addCleanup(setattr, maint, "fetch_models_json", original_api)
        report = self.refresh()
        self.assertEqual(vendor["modes"]["coding"]["models"], ["old-model"])
        self.assertEqual(vendor["modes"]["payg"]["models"], ["old-model"])
        self.assertEqual({s["mode"] for s in report["suggestions"]},
                         {"coding", "payg"})
        self.assertEqual(report["applied"], [])

    def test_vendor_id_limits_refresh(self):
        second = providers_registry_fixture()
        second["id"] = "second-vendor"
        second["name"] = "第二厂家"
        self.app.providers = [self.app.providers[0], second]
        original_doc = maint.fetch_plan_doc

        def fake_doc(url, proxy=""):
            return "<html><body><ul><li>from-doc</li></ul></body></html>"

        maint.fetch_plan_doc = fake_doc
        self.addCleanup(setattr, maint, "fetch_plan_doc", original_doc)
        report = {"applied": [], "suggestions": [], "alerts": []}
        maint.refresh_providers(self.app, report, vendor_id="second-vendor")
        self.assertEqual(report["applied"], [])
        self.assertEqual(self.app.providers[0]["modes"]["coding"]["models"],
                         ["old-model"])
        self.assertEqual(second["modes"]["coding"]["models"], ["old-model"])
        suggestion = next(s for s in report["suggestions"]
                          if s["kind"] == "add_provider_models")
        self.assertEqual(suggestion["provider_id"], "second-vendor")
        self.assertEqual(suggestion["models"], ["from-doc"])
        adopt_suggestions(self.app, report, "add_provider_models")
        overlay = self.path.parent / "providers.json"
        data = json.loads(overlay.read_text(encoding="utf-8"))
        self.assertEqual([p["id"] for p in data["providers"]],
                         ["second-vendor"])


class MaintenanceModelPoolTests(unittest.TestCase):
    """Verified maintenance-model queue: quiz, probe, pick and runtime drop."""

    def setUp(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          encoding="utf-8")
        tmp.close()
        self.path = Path(tmp.name)
        self.path.write_text(json.dumps(maintenance_config()), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)

    def tearDown(self):
        self.path.unlink(missing_ok=True)
        (self.path.parent / "maintenance_models.json").unlink(missing_ok=True)

    @staticmethod
    def quiz_reply() -> str:
        return json.dumps(sorted(maint.MAINTENANCE_QUIZ_ANSWER))

    def test_quiz_requires_the_exact_answer_set(self):
        ok, parsed = maint.check_maintenance_quiz(self.quiz_reply())
        self.assertTrue(ok)
        self.assertEqual(len(parsed), len(maint.MAINTENANCE_QUIZ_ANSWER))
        short = sorted(maint.MAINTENANCE_QUIZ_ANSWER)[:-1]
        self.assertFalse(maint.check_maintenance_quiz(json.dumps(short))[0])
        leaky = sorted(maint.MAINTENANCE_QUIZ_ANSWER) + ["gpt-9-fake"]
        self.assertFalse(maint.check_maintenance_quiz(json.dumps(leaky))[0])
        self.assertFalse(maint.check_maintenance_quiz("抱歉，无法提取")[0])
        self.assertFalse(maint.check_maintenance_quiz(None)[0])

    def test_pool_roundtrip_and_broken_file_recovery(self):
        self.app.maintenance_pool["queue"] = ["m-a"]
        maint.save_maintenance_pool(self.app)
        self.assertEqual(maint.load_maintenance_pool(self.app)["queue"], ["m-a"])
        pool_path = self.path.parent / "maintenance_models.json"
        pool_path.write_text("{not json", encoding="utf-8")
        self.assertEqual(maint.load_maintenance_pool(self.app)["queue"], [])

    def test_probe_keeps_only_perfect_scorers_and_persists(self):
        self.app._maintenance_llm_call = lambda model, prompt: (
            self.quiz_reply() if model == "good-model" else "胡言乱语")
        report = maint.probe_maintenance_models(
            self.app, candidates=["good-model", "bad-model"])
        self.assertEqual(report["queue"], ["good-model"])
        self.assertEqual(len(report["results"]), 2)
        self.assertEqual(maint.load_maintenance_pool(self.app)["queue"],
                         ["good-model"])

    def test_probe_is_serial_within_a_channel(self):
        """Free tiers like OpenRouter allow one concurrent request (429)."""
        self.make_channel_free("a")
        self.make_channel_free("b")
        a_models = self.app.config.channels[0].models
        a_models.clear()
        a_models.update({"m1": "a-model-1", "m2": "a-model-2"})
        b_models = self.app.config.channels[1].models
        b_models.clear()
        b_models.update({"m1": "b-model-1", "m2": "b-model-2"})
        peak: dict[str, int] = {}
        in_flight: dict[str, int] = {}
        lock = threading.Lock()

        def fake_call(model, prompt):
            name = self.app._maintenance_channel_for(model).name
            with lock:
                in_flight[name] = in_flight.get(name, 0) + 1
                peak[name] = max(peak.get(name, 0), in_flight[name])
            time.sleep(0.05)
            with lock:
                in_flight[name] -= 1
            return self.quiz_reply()

        self.app._maintenance_llm_call = fake_call
        report = maint.probe_maintenance_models(
            self.app, candidates=["a-model-1", "a-model-2",
                                  "b-model-1", "b-model-2"])
        self.assertEqual(len(report["results"]), 4)
        self.assertEqual(report["queue"], sorted(report["queue"]))
        self.assertEqual(peak, {"a": 1, "b": 1})

    def test_probe_labels_each_row_with_its_own_channel(self):
        """Rows carry the model's owning channel, not the last candidate's.

        Groups run concurrently after the grouping loop, so a shared loop
        variable would stamp every row with the final group's name.
        """
        self.make_channel_free("a")
        self.make_channel_free("b")
        self.app.config.channels[0].models.clear()
        self.app.config.channels[0].models.update({"m1": "a-model"})
        self.app.config.channels[1].models.clear()
        self.app.config.channels[1].models.update({"m1": "b-model"})
        self.app._maintenance_llm_call = lambda model, prompt: self.quiz_reply()
        report = maint.probe_maintenance_models(
            self.app, candidates=["a-model", "b-model"])
        by_model = {row["model"]: row["channel"] for row in report["results"]}
        self.assertEqual(by_model, {"a-model": "a", "b-model": "b"})

    def test_direct_call_surfaces_upstream_429_body(self):
        """The report must show why, e.g. OpenRouter free-models-per-day."""
        err = urllib.error.HTTPError(
            "http://127.0.0.1:9201/v1/chat/completions", 429,
            "Too Many Requests", None, io.BytesIO(
                b'{"error":{"code":429,"metadata":{"raw":"x"},'
                b'"message":"Rate limit exceeded: free-models-per-day"}}'))
        with mock.patch("facet.gateway.server.open_with_proxy", side_effect=err):
            with self.assertRaises(RuntimeError) as ctx:
                self.app._maintenance_direct_call(
                    self.app.config.channels[0], "gpt-old", "prompt")
        self.assertIn("free-models-per-day", str(ctx.exception))

    def test_verify_free_models_labels_only_missing_model_errors(self):
        """Dead = the upstream says the id is gone. Quota/5xx/timeouts stay
        inconclusive: labelling them would shrink the pool on an outage."""
        self.make_channel_free("a")
        channel = self.app.config.channels[0]
        channel.models.clear()
        channel.models.update({m: m for m in
                               ["alive", "gone", "busy", "broken"]})

        def fake(ch, model, prompt, max_tokens=6000):
            if model == "alive":
                return "OK"
            if model == "gone":
                raise RuntimeError("HTTP Error 404: model not found")
            if model == "busy":
                raise RuntimeError("HTTP Error 429: free-models-per-day")
            raise RuntimeError("HTTP Error 500: upstream exploded")

        self.app._maintenance_direct_call = fake
        report = maint.verify_free_models(self.app)
        self.assertEqual((report["checked"], report["alive"], report["dead"],
                          report["inconclusive"]), (4, 1, 1, 2))
        self.assertEqual(maint.dead_model_set(self.app), {("a", "gone")})

    def test_dead_label_expires_and_a_passing_ping_clears_it(self):
        self.make_channel_free("a")
        channel = self.app.config.channels[0]
        wire = [w for w in channel.models.values()
                if w not in (maint.AUTO_MODEL, "*")][0]
        maint.label_dead_model(self.app, "a", wire, False,
                               "HTTP Error 404: model not found")
        self.assertIn(("a", wire), maint.dead_model_set(self.app))
        # A later verification that succeeds removes the label immediately.
        self.app._maintenance_direct_call = (
            lambda ch, model, prompt, max_tokens=6000: "OK")
        maint.verify_free_models(self.app)
        self.assertEqual(maint.dead_model_labels(self.app), {})
        # A label nobody rechecks disappears on its own after the TTL.
        maint.label_dead_model(self.app, "a", wire, False,
                               "HTTP Error 404: model not found")
        later = time.time() + maint.dead_label_ttl(self.app) + 1
        self.assertEqual(maint.dead_model_set(self.app, later), set())

    def test_dead_label_ttl_scales_with_the_verification_cadence(self):
        """A label must outlive two scheduled verification cycles.

        With a 24h cadence the fixed 6h TTL lapsed before any recheck could
        clear it, so the label expired unrechecked.
        """
        self.make_channel_free("a")
        wire = [w for w in self.app.config.channels[0].models.values()
                if w not in (maint.AUTO_MODEL, "*")][0]
        defaults = dataclasses.replace(self.app.config.defaults,
                                       free_verify_hours=24)
        self.app.config = dataclasses.replace(self.app.config, defaults=defaults)
        self.assertEqual(maint.dead_label_ttl(self.app), 48 * 3600)
        maint.label_dead_model(self.app, "a", wire, False,
                               "HTTP Error 404: model not found")
        self.assertIn(
            ("a", wire),
            maint.dead_model_set(self.app, time.time() + maint.DEAD_LABEL_TTL + 1))
        self.assertEqual(
            maint.dead_model_set(self.app, time.time() + 48 * 3600 + 1), set())
        # a disabled schedule falls back to the fixed floor
        defaults = dataclasses.replace(self.app.config.defaults,
                                       free_verify_hours=0)
        self.app.config = dataclasses.replace(self.app.config, defaults=defaults)
        self.assertEqual(maint.dead_label_ttl(self.app), maint.DEAD_LABEL_TTL)

    def test_routing_skips_a_labelled_dead_mapping(self):
        self.make_channel_free("a")
        channel = self.app.config.channels[0]
        maint.label_dead_model(self.app, "a", "gone-model", False,
                               "HTTP Error 404: model not found")
        kept, skipped = self.app._apply_dead_filter(
            [(channel, "gone-model"), (channel, "good-model")])
        self.assertEqual([wire for _ch, wire in kept], ["good-model"])
        self.assertEqual(skipped, [{"channel": "a", "wire_model": "gone-model",
                                    "reason": "model_marked_dead"}])

    def test_routing_keeps_the_list_when_every_mapping_is_labelled(self):
        """A stale label must not turn a recoverable outage into a hard 503."""
        self.make_channel_free("a")
        channel = self.app.config.channels[0]
        maint.label_dead_model(self.app, "a", "gone-model", False,
                               "HTTP Error 404: model not found")
        kept, skipped = self.app._apply_dead_filter([(channel, "gone-model")])
        self.assertEqual(kept, [(channel, "gone-model")])
        self.assertEqual(skipped, [])

    def make_channel_free(self, name: str) -> None:
        """Channel is frozen; rebuild the config with one tier="free" channel."""
        self.app.config = dataclasses.replace(
            self.app.config,
            channels=[dataclasses.replace(c, tier="free") if c.name == name
                      else c for c in self.app.config.channels])

    def test_free_candidates_come_from_free_tier_catalogs(self):
        """Own mapping ids probe first, then the catalog's usable subset."""
        self.make_channel_free("a")
        self.app.store.record_catalog("a", ["x", "y"],
                                      "http://upstream/v1")
        self.assertEqual(
            maint.free_model_candidates(self.app, limit=5),
            ["gpt-old", "gpt-keep", "x", "y"])

    def test_free_candidates_cover_wholly_free_catalogs(self):
        """A free channel whose catalog has no :free ids donates every model."""
        self.make_channel_free("a")
        self.app.store.record_catalog(
            "a", ["doubao-seed-lite", "doubao-seed-pro"], "http://upstream/v1")
        self.assertEqual(
            maint.free_model_candidates(self.app, limit=5),
            ["gpt-old", "gpt-keep", "doubao-seed-lite", "doubao-seed-pro"])

    def test_free_candidates_fall_back_to_channel_mapping(self):
        """No catalog yet: the channel's own model mapping donates ids."""
        self.make_channel_free("b")
        self.assertEqual(maint.free_model_candidates(self.app, limit=5),
                         ["gpt-x"])

    def test_free_candidates_round_robin_across_channels(self):
        """A channel stuffed with dead mappings cannot starve the others."""
        self.make_channel_free("a")
        self.make_channel_free("b")
        good = self.app.config.channels[0].models
        good.clear()
        good["good"] = "good-model"
        junk = self.app.config.channels[1].models
        junk.clear()
        junk.update({f"junk-{i}": f"junk-{i}" for i in range(8)})
        self.assertEqual(
            maint.free_model_candidates(self.app, limit=4),
            ["good-model", "junk-0", "junk-1", "junk-2"])

    def test_single_model_quiz_updates_pool_and_queue(self):
        """A manual pass records the outcome and joins the verified queue."""
        self.make_channel_free("a")
        self.app._maintenance_direct_call = (
            lambda channel, model, prompt: self.quiz_reply())
        row = maint.test_single_model(self.app, "a", "gpt-old")
        self.assertEqual((row["ok"], row["channel"], row["model"]),
                         (True, "a", "gpt-old"))
        pool = maint.load_maintenance_pool(self.app)
        self.assertEqual(pool["queue"], ["gpt-old"])
        self.assertTrue(pool["tests"]["gpt-old"]["ok"])

    def test_single_model_failure_is_recorded_not_raised(self):
        self.make_channel_free("a")

        def boom(channel, model, prompt):
            raise RuntimeError("HTTP Error 503: Service Unavailable")

        self.app._maintenance_direct_call = boom
        row = maint.test_single_model(self.app, "a", "gpt-old")
        self.assertFalse(row["ok"])
        self.assertIn("503", row["error"])
        pool = maint.load_maintenance_pool(self.app)
        self.assertEqual(pool["queue"], [])
        self.assertFalse(pool["tests"]["gpt-old"]["ok"])

    def test_single_model_rejects_unknown_channel_or_model(self):
        with self.assertRaises(ValueError):
            maint.test_single_model(self.app, "ghost", "gpt-old")
        with self.assertRaises(ValueError):
            maint.test_single_model(self.app, "a", "not-offered")

    def test_retest_failed_models_quizzes_only_failed_rows(self):
        """One click re-quizzes exactly the ledger's failed (channel, model)."""
        self.make_channel_free("a")
        self.make_channel_free("b")
        self.app.maintenance_pool["tests"] = {
            "gpt-old": {"model": "gpt-old", "channel": "a", "ok": False,
                        "hit": 0, "expected": 11, "error": "503",
                        "tested_at": 1.0},
            "gpt-keep": {"model": "gpt-keep", "channel": "b", "ok": True,
                         "hit": 11, "expected": 11, "error": "",
                         "tested_at": 1.0},
        }
        asked: list[tuple[str, str]] = []

        def direct_call(channel, model, prompt):
            asked.append((channel.name, model))
            return self.quiz_reply()

        self.app._maintenance_direct_call = direct_call
        out = maint.retest_failed_models(self.app)
        self.assertEqual(out["retested"], 1)
        self.assertEqual(out["passed"], 1)
        self.assertEqual(asked, [("a", "gpt-old")])
        pool = maint.load_maintenance_pool(self.app)
        self.assertTrue(pool["tests"]["gpt-old"]["ok"])
        self.assertIn("gpt-old", pool["queue"])

    def test_retest_failed_skips_unmapped_and_unknown_channels(self):
        """Models since remapped away, or from deleted channels, are dropped."""
        self.make_channel_free("a")
        self.app.maintenance_pool["tests"] = {
            "gone": {"model": "gone", "channel": "ghost", "ok": False,
                     "hit": 0, "expected": 11, "error": "404",
                     "tested_at": 1.0},
            "not-offered": {"model": "not-offered", "channel": "a",
                            "ok": False, "hit": 0, "expected": 11,
                            "error": "x", "tested_at": 1.0},
        }
        self.app._maintenance_direct_call = (
            lambda channel, model, prompt: self.quiz_reply())
        out = maint.retest_failed_models(self.app)
        self.assertEqual(out["retested"], 0)
        # The stale ledger rows stay untouched: nothing re-recorded them.
        pool = maint.load_maintenance_pool(self.app)
        self.assertFalse(pool["tests"]["gone"]["ok"])

    def test_free_models_payload_lists_channels_and_last_quiz(self):
        self.make_channel_free("a")
        self.app.store.record_catalog("a", ["gpt-old"],
                                      "http://upstream/v1")
        self.app.maintenance_pool["tests"] = {
            "gpt-old": {"model": "gpt-old", "channel": "a", "ok": False,
                        "hit": 0, "expected": 11, "error": "HTTP Error 503",
                        "tested_at": 1.0}}
        self.app.maintenance_pool["queue"] = ["gpt-keep"]
        payload = maint.free_models_payload(self.app)
        self.assertEqual([c["name"] for c in payload["channels"]], ["a"])
        channel = payload["channels"][0]
        self.assertEqual(channel["excluded"], 0)
        models = {m["model"]: m for m in channel["models"]}
        self.assertEqual(models["gpt-old"]["source"], "mapping")
        self.assertFalse(models["gpt-old"]["test"]["ok"])
        self.assertTrue(models["gpt-keep"]["in_queue"])
        self.assertIsNone(models["gpt-keep"]["test"])

    def test_free_payload_reports_routing_state_and_usage(self):
        """Each free model shows whether the router would call it and its spend."""
        self.make_channel_free("a")
        maint.label_dead_model(self.app, "a", "gpt-old", False, "HTTP Error 404")
        recorder = UsageRecorder(self.path.parent / "usage-test.json")
        recorder.record("a", True, 120, model="gpt-keep",
                        input_tokens=100, cached_tokens=40)
        self.app.usage = recorder
        payload = maint.free_models_payload(self.app)
        summary = payload["summary"]
        self.assertEqual((summary["routable"], summary["dead"]), (1, 1))
        self.assertEqual((summary["used"], summary["tokens"]), (1, 120))
        (channel,) = payload["channels"]
        rows = {m["model"]: m for m in channel["models"]}
        self.assertFalse(rows["gpt-old"]["routable"])
        self.assertIn("失效", rows["gpt-old"]["skip_reason"])
        self.assertTrue(rows["gpt-keep"]["routable"])
        self.assertEqual(rows["gpt-keep"]["usage"]["requests"], 1)
        self.assertEqual(channel["cache"]["cached_tokens"], 40)

    def test_mixed_catalog_hides_paid_mapping_values(self):
        """An OpenRouter-style mixed catalog demotes non-:free mappings."""
        self.make_channel_free("a")
        self.app.store.record_catalog(
            "a", ["vendor/paid", "vendor/mix:free"], "http://upstream/v1")
        models = self.app.config.channels[0].models
        models.clear()
        models["paid"] = "vendor/paid"
        models["free"] = "vendor/mix:free"
        self.assertEqual(maint.free_model_candidates(self.app, limit=4),
                         ["vendor/mix:free"])
        (channel,) = maint.free_models_payload(self.app)["channels"]
        self.assertEqual([e["model"] for e in channel["models"]],
                         ["vendor/mix:free"])
        self.assertEqual(channel["excluded"], 1)

    def test_non_chat_models_are_skipped(self):
        """Embedding/reward ids cannot answer the quiz and stay out."""
        self.make_channel_free("a")
        self.app.store.record_catalog("a", ["x", "y"], "http://upstream/v1")
        models = self.app.config.channels[0].models
        models.clear()
        models["good"] = "nvidia/chat-9b"
        models["reward"] = "nvidia/nemotron-4-340b-reward"
        models["embed"] = "snowflake/arctic-embed-l"
        self.assertEqual(maint.free_model_candidates(self.app, limit=4),
                         ["nvidia/chat-9b", "x", "y"])
        (channel,) = maint.free_models_payload(self.app)["channels"]
        self.assertEqual([e["model"] for e in channel["models"]],
                         ["nvidia/chat-9b"])
        self.assertEqual((channel["excluded"], channel["skipped"]), (0, 2))

    def test_forever_channel_lists_wholly_free_catalog_on_page(self):
        """free_models_payload aligns with the probe (design §6.1): a forever
        free channel whose catalog has no :free ids lists its whole chat
        catalog — not only mapped ids — closing the page/probe split."""
        base = self.app.config.channels
        self.app.config = dataclasses.replace(
            self.app.config,
            channels=[dataclasses.replace(base[0], tier="free",
                                          provider="nim", mode="payg")
                      ] + list(base[1:]))
        self.app.providers = [{
            "id": "nim", "name": "NIM",
            "modes": {"payg": {"free_kind": "forever", "models": []}},
        }]
        self.app.store.record_catalog(
            "a", ["nvidia/chat-9b", "google/gemma-2-2b"],
            "http://upstream/v1")
        self.app.config.channels[0].models.clear()
        self.app.config.channels[0].models.update(
            {"chat": "nvidia/chat-9b"})
        (row,) = maint.free_models_payload(self.app)["channels"]
        shown = [m["model"] for m in row["models"]]
        self.assertEqual(shown, ["nvidia/chat-9b", "google/gemma-2-2b"])
        # Page and probe donate the same set — no more divergence.
        self.assertEqual(set(shown),
                         set(maint.free_model_candidates(self.app, limit=10)))

    def test_pool_empty_triggers_probe_and_fills_queue(self):
        self.make_channel_free("a")
        self.app.store.record_catalog("a", ["probe:free"], "http://upstream/v1")
        self.app._maintenance_llm_call = lambda model, prompt: self.quiz_reply()
        models, mode = maint.pick_maintenance_models(self.app)
        # The catalog mixes :free ids, so only the :free mapping/catalog ids
        # are candidates; the plain mappings stay out.
        self.assertEqual((mode, models), ("pool", ["probe:free"]))

    def test_probe_cooldown_prevents_probing_storms(self):
        self.app.maintenance_pool["last_probe_at"] = time.time()
        calls: list[str] = []

        def llm(model, prompt):
            calls.append(model)
            raise AssertionError("probe should be suppressed by cooldown")
        self.app._maintenance_llm_call = llm
        models, mode = maint.pick_maintenance_models(self.app)
        self.assertEqual((models, mode), ([], "pool"))
        self.assertEqual(calls, [])

    def test_extraction_uses_queue_and_drops_failed_models(self):
        self.app.maintenance_pool["queue"] = ["dead-model", "good-model"]
        calls: list[str] = []

        def llm(model, prompt):
            calls.append(model)
            if model == "dead-model":
                raise RuntimeError("404 model not found")
            return json.dumps(["kimi-k3", "glm-5.3"])
        self.app._maintenance_llm_call = llm
        report = {"alerts": [], "applied": []}
        models, source = maint.extract_doc_models(
            self.app, "<ul><li>kimi-k3</li><li>glm-5.3</li></ul>",
            "doc", "plan_models_llm", report)
        self.assertEqual((source, models), ("llm", ["kimi-k3", "glm-5.3"]))
        self.assertEqual(calls, ["dead-model", "good-model"])
        self.assertEqual(self.app.maintenance_pool["queue"], ["good-model"])

    def test_queue_failure_falls_through_to_untried_pool_models(self):
        """A dead queue model falls to an untried pool candidate, not regex."""
        self.make_channel_free("a")
        self.app.maintenance_pool["queue"] = ["queued-model"]
        self.app.maintenance_pool["last_probe_at"] = time.time()  # probe cooling
        calls: list[str] = []

        def llm(model, prompt):
            calls.append(model)
            if model == "queued-model":
                raise RuntimeError("boom")
            return json.dumps(["kimi-k3"])
        self.app._maintenance_llm_call = llm
        report = {"alerts": [], "applied": []}
        models, source = maint.extract_doc_models(
            self.app, "doc text", "doc", "plan_models_llm", report)
        self.assertEqual((source, models), ("llm", ["kimi-k3"]))
        self.assertEqual(calls, ["queued-model", "gpt-old"])
        self.assertEqual(report["alerts"], [])
        # the failure is recorded as tried, so the next run starts past it
        self.assertEqual(maint.pick_maintenance_models(self.app)[0],
                         ["gpt-old", "gpt-keep"])

    def test_regex_fallback_waits_for_every_pool_candidate(self):
        self.make_channel_free("a")
        self.app.maintenance_pool["last_probe_at"] = time.time()  # probe cooling
        calls: list[str] = []

        def llm(model, prompt):
            calls.append(model)
            raise RuntimeError("boom")
        self.app._maintenance_llm_call = llm
        report = {"alerts": [], "applied": []}
        models, source = maint.extract_doc_models(
            self.app, "- kimi-k3", "doc", "plan_models_llm", report)
        self.assertEqual((source, models), ("regex", ["kimi-k3"]))
        self.assertEqual(calls, ["gpt-old", "gpt-keep"])
        self.assertEqual(len(report["alerts"]), 1)
        self.assertIn("全部候选失败", report["alerts"][0]["message"])

    def test_extraction_without_candidates_stays_silent_on_regex(self):
        """No candidate at all: rules are the designed fallback, no alert."""
        self.app.maintenance_pool["last_probe_at"] = time.time()  # probe cooling
        calls: list[str] = []
        self.app._maintenance_llm_call = lambda model, prompt: calls.append(model)
        report = {"alerts": [], "applied": []}
        models, source = maint.extract_doc_models(
            self.app, "- kimi-k3", "doc", "plan_models_llm", report)
        self.assertEqual((source, models), ("regex", ["kimi-k3"]))
        self.assertEqual(calls, [])
        self.assertEqual(report["alerts"], [])

    def test_explicit_model_list_is_used_verbatim(self):
        self.app.config = dataclasses.replace(
            self.app.config,
            defaults=dataclasses.replace(self.app.config.defaults,
                                         maintenance_model="m-1, m-2"))
        self.app._maintenance_llm_call = lambda model, prompt: (
            json.dumps(["a"]) if model == "m-1" else json.dumps(["b"]))
        reply, model, _errors = self.app._maintenance_llm_call_any("p")
        self.assertEqual((model, json.loads(reply)), ("m-1", ["a"]))
        # fixed mode never touches the queue even when a candidate fails
        def llm(model, prompt):
            if model == "m-1":
                raise RuntimeError("boom")
            return json.dumps(["kimi-k3"])
        self.app._maintenance_llm_call = llm
        reply, model, _errors = self.app._maintenance_llm_call_any("p")
        self.assertEqual(model, "m-2")
        self.assertEqual(self.app.maintenance_pool["queue"], [])

    def test_pool_mode_drops_models_that_fail_validation(self):
        self.app.maintenance_pool["queue"] = ["m-1", "m-2"]
        self.app._maintenance_llm_call = lambda model, prompt: (
            "抱歉，我无法输出 JSON" if model == "m-1"
            else json.dumps(["kimi-k3"]))
        reply, model, _errors = self.app._maintenance_llm_call_any(
            "p", validate=lambda r: bool(maint.parse_plan_models_reply(r)))
        self.assertEqual(model, "m-2")
        self.assertEqual(self.app.maintenance_pool["queue"], ["m-2"])
        dropped = self.app.maintenance_pool["results"][0]
        self.assertEqual((dropped["model"], dropped["ok"]), ("m-1", False))

    def test_plan_reply_is_array_accepts_empty_not_prose(self):
        self.assertTrue(maint._plan_reply_is_array("[]"))
        self.assertTrue(maint._plan_reply_is_array('好的：```json\n[]\n```'))
        self.assertTrue(maint._plan_reply_is_array(json.dumps(["kimi-k3"])))
        self.assertFalse(maint._plan_reply_is_array("抱歉，我无法输出 JSON"))
        self.assertFalse(maint._plan_reply_is_array("[oops"))

    def test_honest_empty_reply_is_valid_and_not_dropped(self):
        """A model answering "[]" (the doc lists no models) is healthy: it
        survives the queue, no alert is raised and rule extraction takes
        over. Regression for 2026-11-14: two healthy nemotron models were
        kicked from the queue for honestly answering "[]" on a model-less
        doc page, flipping their free-page status to 测验未通过."""
        self.app.maintenance_pool["queue"] = ["honest-model"]
        self.app._maintenance_llm_call = lambda model, prompt: "[]"
        report = {"alerts": [], "applied": []}
        models, source = maint.extract_doc_models(
            self.app, "- kimi-k3", "doc", "plan_models_llm", report)
        self.assertEqual((source, models), ("regex", ["kimi-k3"]))
        self.assertEqual(self.app.maintenance_pool["queue"], ["honest-model"])
        self.assertEqual(self.app.maintenance_pool["results"], [])
        self.assertEqual(report["alerts"], [])

    def test_prose_reply_without_array_is_still_dropped(self):
        """A prose refusal (no JSON array anywhere) remains a broken
        candidate — only parseable replies validate via _plan_reply_is_array."""
        self.app.maintenance_pool["queue"] = ["m-1", "m-2"]
        self.app._maintenance_llm_call = lambda model, prompt: (
            "抱歉，我无法输出 JSON" if model == "m-1"
            else json.dumps(["kimi-k3"]))
        reply, model, _errors = self.app._maintenance_llm_call_any(
            "p", validate=maint._plan_reply_is_array)
        self.assertEqual(model, "m-2")
        self.assertEqual(self.app.maintenance_pool["queue"], ["m-2"])

    def test_maintenance_dispatch_prefers_free_channel(self):
        """Route membership is irrelevant: the id's owning channel wins,
        a tier-free owner first; branded ids fall back to the loopback."""
        self.make_channel_free("a")
        self.app.config.channels[0].models["m-shared"] = "m-shared"
        self.app.config.channels[1].models["m-shared"] = "m-shared"
        self.assertEqual(self.app._maintenance_channel_for("m-shared").name, "a")
        self.assertEqual(self.app._maintenance_channel_for("gpt-x").name, "b")
        self.assertIsNone(self.app._maintenance_channel_for("facet-auto"))

    def test_maintenance_direct_call_targets_owning_channel(self):
        """A mapped upstream id is posted straight to its channel's endpoint."""
        channel = self.app.config.channels[1]  # "b", openai
        captured: dict = {}

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps(
                    {"choices": [{"message": {"content": "ok"}}]}).encode()

        def fake_open(req, timeout, proxy=""):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode())
            captured["auth"] = req.headers.get("Authorization")
            captured["timeout"] = timeout
            return FakeResp()

        with mock.patch("facet.gateway.server.open_with_proxy", fake_open):
            reply = self.app._maintenance_direct_call(channel, "gpt-x", "p")
        self.assertEqual(reply, "ok")
        self.assertEqual(captured["url"],
                         "http://127.0.0.1:9202/v1/chat/completions")
        self.assertEqual(captured["body"]["model"], "gpt-x")
        self.assertIn(channel.api_key, captured["auth"])
        self.assertEqual(captured["timeout"],
                         max(60, self.app.config.defaults.timeout))

    def test_maintenance_direct_call_max_tokens_budget(self):
        """分析调用默认 6000；探测 ping 传显式小预算，不烧思考 token。"""
        channel = self.app.config.channels[1]  # "b", openai
        captured: list[int] = []

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps(
                    {"choices": [{"message": {"content": "ok"}}]}).encode()

        def fake_open(req, timeout, proxy=""):
            captured.append(json.loads(req.data.decode())["max_tokens"])
            return FakeResp()

        with mock.patch("facet.gateway.server.open_with_proxy", fake_open):
            self.app._maintenance_direct_call(channel, "gpt-x", "prompt")
            self.app._maintenance_direct_call(channel, "gpt-x", "ping",
                                              max_tokens=16)
        self.assertEqual(captured, [6000, 16])


class SystemCallUsageTests(unittest.TestCase):
    """探测/分析调用的 token 必须进 usage 台账，免费额度账本才不高估剩余。"""

    def setUp(self):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                          encoding="utf-8")
        tmp.close()
        self.path = Path(tmp.name)
        self.path.write_text(json.dumps(maintenance_config()), encoding="utf-8")
        self.app = App(load_config(self.path), config_path=self.path)

    def tearDown(self):
        self.path.unlink(missing_ok=True)
        Path(str(self.path) + ".maintenance.bak").unlink(missing_ok=True)

    @staticmethod
    def _resp(payload: dict):
        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps(payload).encode()

        return FakeResp()

    def test_direct_call_books_the_reported_usage(self):
        resp = self._resp({
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 5,
                      "total_tokens": 17},
        })
        with mock.patch("facet.gateway.server.open_with_proxy",
                        return_value=resp):
            with mock.patch.object(self.app, "record_usage") as rec:
                reply = self.app._maintenance_direct_call(
                    self.app.config.channels[0], "gpt-keep", "ping")
        self.assertEqual(reply, "ok")
        args, kwargs = rec.call_args
        self.assertEqual(args, ("a", True, 17))
        self.assertEqual(kwargs["model"], "gpt-keep")
        self.assertEqual(kwargs["input_tokens"], 12)
        self.assertNotIn("h", kwargs)  # 系统开销不落到任何会员头上

    def test_direct_call_books_anthropic_usage_shape(self):
        resp = self._resp({
            "content": [{"type": "text", "text": "ok"}],
            "usage": {"input_tokens": 9, "cache_read_input_tokens": 4,
                      "output_tokens": 3},
        })
        with mock.patch("facet.gateway.server.open_with_proxy",
                        return_value=resp):
            with mock.patch.object(self.app, "record_usage") as rec:
                reply = self.app._maintenance_direct_call(
                    self.app.config.channels[2], "claude-x", "ping")
        self.assertEqual(reply, "ok")
        args, kwargs = rec.call_args
        self.assertEqual(args, ("claude", True, 16))
        self.assertEqual(kwargs["input_tokens"], 13)   # 9 + cache read 4
        self.assertEqual(kwargs["cached_tokens"], 4)

    def test_ledger_counts_system_spend_without_a_member_bucket(self):
        recorder = UsageRecorder(self.path.parent / "usage-sys.json")
        self.addCleanup(lambda: Path(str(self.path.parent / "usage-sys.json")).unlink(missing_ok=True))
        self.app.usage = recorder
        resp = self._resp({
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 5,
                      "total_tokens": 17},
        })
        with mock.patch("facet.gateway.server.open_with_proxy",
                        return_value=resp):
            self.app._maintenance_direct_call(
                self.app.config.channels[0], "gpt-keep", "ping")
        used = self.app.usage.model_usage("a", "gpt-keep", "total")
        self.assertEqual(used["tokens"], 17)
        self.assertNotIn("users", self.app.usage.data)

    def test_failed_call_books_nothing(self):
        err = urllib.error.HTTPError("http://x", 429, "Too Many Requests", {},
                                     io.BytesIO(b"{}"))
        with mock.patch("facet.gateway.server.open_with_proxy",
                        side_effect=err):
            with mock.patch.object(self.app, "record_usage") as rec:
                with self.assertRaises(RuntimeError):
                    self.app._maintenance_direct_call(
                        self.app.config.channels[0], "gpt-keep", "ping")
        rec.assert_not_called()


if __name__ == "__main__":
    unittest.main()
