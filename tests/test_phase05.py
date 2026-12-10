import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import httpx
from openai import OpenAI

from ecommerce_behavior.ops_analysis.__main__ import run
from ecommerce_behavior.ops_analysis.contract import InvalidDiagnosis, messages, mock, validate
from ecommerce_behavior.ops_analysis.service import CallBudget, ProviderFailure, Reply, analyze, complete
from ecommerce_behavior.ops_analysis.sources import BASELINE, DENOMINATOR, THRESHOLDS, load_export, runner, synthetic


class Phase05Tests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.evidence = synthetic()
        self.context = self.evidence.model_context(self.evidence.selected(2)[0], "C01")

    def invoke(self, _request):
        return Reply(mock(self.context), "stop", {"prompt_tokens": 555, "completion_tokens": 130, "total_tokens": 685})

    def analyze(self, invoke, budget=None, *, model="mocked-provider", mode="deepseek"):
        return analyze(self.context, mode=mode, model=model, cache_dir=self.root, invoke=invoke,
                       budget=budget or CallBudget(), sleeper=lambda _: None)

    def sdk_client(self, handler):
        transport = httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)
        self.addCleanup(transport.close)
        client = OpenAI(api_key="synthetic-test-key", base_url="https://api.deepseek.com",
                        http_client=transport, max_retries=0)
        self.addCleanup(client.close)
        return client

    def test_normal_sdk_response_and_outbound_allowlist(self):
        def handler(request):
            payload = json.loads(request.content)
            body = json.loads(payload["messages"][1]["content"])
            self.assertEqual(body["input"], self.context)
            self.assertNotIn("category_id", request.content.decode())
            self.assertNotIn("snapshot_id", request.content.decode())
            self.assertEqual(payload["max_tokens"], 1500)
            self.assertEqual(payload["thinking"], {"type": "disabled"})
            return httpx.Response(200, json={
                "id": "synthetic-test", "object": "chat.completion", "created": 1, "model": "configured-test",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": mock(self.context)}}],
                "usage": {"prompt_tokens": 60, "completion_tokens": 90, "total_tokens": 150},
            })
        client = self.sdk_client(handler)
        outcome = self.analyze(lambda request: complete(client, "configured-test", request))
        self.assertEqual(outcome.status, "validated")
        self.assertEqual(outcome.attempts[0]["usage"]["total_tokens"], 150)
        self.assertEqual(outcome.attempts[0]["returned_model"], "configured-test")
        self.assertEqual(outcome.result.candidate_ref, "C01")

    def test_empty_candidate_export_skips_mock(self):
        path = self.root/"empty.json"
        path.write_text(json.dumps({
            "snapshot_id": runner.SNAPSHOT_ID, "scope": runner.SAMPLE_SCOPE,
            "start_date_bj": runner.PARAMS["start_date"], "end_date_bj_exclusive": runner.PARAMS["end_date"],
            "denominator": DENOMINATOR, "baseline": BASELINE, "thresholds": THRESHOLDS,
            "baseline_categories": 0, "baseline_median": None, "candidates": [],
        }), encoding="utf-8")
        evidence = load_export(path)
        dest, report = run(evidence, mode="mock", model="test", limit=2, max_calls=0, root=self.root)
        self.assertEqual((report["status"], report["api_calls"], report["results"]), ("no_candidates", 0, []))
        self.assertIn("没有符合条件", (dest/"report.md").read_text(encoding="utf-8"))

    def test_mock_builds_reports_with_labeled_provenance(self):
        dest, report = run(self.evidence, mode="mock", model="test", limit=2, max_calls=0, root=self.root)
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["api_calls"], 0)
        self.assertEqual(report["results"][0]["comparison"]["baseline_categories"], 5)
        self.assertEqual(len(json.loads((dest/"evidence_pool.json").read_text(encoding="utf-8"))["rows"]), 5)
        self.assertIn("离线 Mock", (dest/"report.md").read_text(encoding="utf-8"))

    def test_missing_field_and_injected_free_text_are_rejected(self):
        response = json.loads(mock(self.context))
        del response["actions"]
        with self.assertRaisesRegex(InvalidDiagnosis, "invalid_fields"):
            validate(json.dumps(response), self.context)
        response["actions"] = ["已确认库存为 0"]
        with self.assertRaisesRegex(InvalidDiagnosis, "invalid_fields"):
            validate(json.dumps(response), self.context)

    def test_invalid_json_and_duplicate_keys(self):
        for value in ('not-json', '{"actions":1,"actions":2}'):
            with self.assertRaisesRegex(InvalidDiagnosis, "invalid_json"):
                validate(value, self.context)

    def test_fabricated_values_and_wrong_category_never_cached(self):
        for field, expected in (("verified_facts", "fact_mismatch"), ("candidate_ref", "candidate_mismatch")):
            response = json.loads(mock(self.context))
            if field == "candidate_ref":
                response[field] = "C03"
            else:
                response[field][0]["value"] = "99999"
            outcome = self.analyze(lambda _: Reply(json.dumps(response), "stop", None))
            self.assertEqual(outcome.status, expected)
            self.assertIsNone(outcome.result)
        self.assertEqual(list(self.root.glob("*.json")), [])

    def test_linked_hypotheses_and_actions(self):
        response = json.loads(mock(self.context))
        response["actions"].reverse()
        with self.assertRaisesRegex(InvalidDiagnosis, "invalid_evidence_links"):
            validate(json.dumps(response), self.context)

    def test_timeout_has_one_retry(self):
        calls = []

        def handler(request):
            calls.append(request.url.host)
            raise httpx.ReadTimeout("do not log raw provider error", request=request)
        client = self.sdk_client(handler)
        budget = CallBudget()
        outcome = self.analyze(lambda request: complete(client, "test", request), budget)
        self.assertEqual(outcome.status, "timeout")
        self.assertEqual(len(calls), 2)
        self.assertEqual([x["status"] for x in outcome.attempts], ["timeout","timeout"])
        self.assertEqual(budget.used, 2)
        self.assertNotIn("raw provider error", json.dumps(outcome.attempts))

    def test_auth_failure_blocks_following_candidate_without_retry(self):
        calls = []

        def handler(request):
            calls.append(request.url.host)
            return httpx.Response(401, json={"error": {"message": "secret-like body"}})
        client = self.sdk_client(handler)
        budget = CallBudget()
        invoke = lambda request: complete(client, "test", request)
        for _ in range(2):
            self.assertEqual(self.analyze(invoke, budget).status, "authentication_failed")
        self.assertEqual((len(calls), budget.used), (1,1))

    def test_global_cap_and_truncation(self):
        def transient(_request):
            raise ProviderFailure("http_503", retryable=True)
        budget = CallBudget(limit=1)
        self.assertEqual(self.analyze(transient, budget).status, "http_503")
        self.assertEqual(self.analyze(self.invoke, budget).status, "call_limit")
        partial = self.analyze(lambda _: Reply(mock(self.context), "length", None))
        self.assertEqual(partial.status, "incomplete_length")

    def test_cache_hit_and_tampered_cache(self):
        def no_request(_):
            self.fail("a cache hit must not call the provider")
        self.assertEqual(self.analyze(self.invoke).status, "validated")
        replay = self.analyze(no_request, CallBudget(limit=0))
        self.assertEqual((replay.status,replay.attempts), ("cache_hit",[]))
        path, = self.root.glob("*.json")
        proof = json.loads(path.read_text(encoding="utf-8"))
        proof["result"]["verified_facts"][0]["value"] = "999999"
        path.write_text(json.dumps(proof),encoding="utf-8")
        self.assertEqual(self.analyze(self.invoke).status,"validated")
        self.assertEqual(self.analyze(self.invoke,model="another-model").status,"validated")

    def test_connection_boundary_rejects_nonfixture(self):
        evidence=replace(self.evidence, origin="export")
        with self.assertRaisesRegex(ValueError,"内置"):
            run(evidence, mode="deepseek", model="test", limit=2, max_calls=4, root=self.root)
        context = json.loads(messages(self.context)[1]["content"])
        self.assertEqual(set(context["input"]), {"candidate_ref","scope","start_date_bj","end_date_bj_exclusive","metrics","comparison"})

    def test_import_has_no_model_request(self):
        script = '''import openai
from unittest.mock import patch
with patch.object(openai, 'OpenAI', side_effect=AssertionError('constructor called')):
    import ecommerce_behavior.ops_analysis.__main__
    '''
        completed = subprocess.run([sys.executable,"-B","-c",script],capture_output=True)
        self.assertEqual(completed.returncode,0,completed.stderr.decode(errors="replace"))


if __name__ == "__main__":
    unittest.main()
