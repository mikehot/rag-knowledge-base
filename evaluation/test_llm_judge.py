import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from llm_judge import (
    JudgeConfig,
    build_judge_messages,
    evaluate_with_judge,
    parse_judge_verdict,
)
from run_eval import evaluate_responses, load_jsonl


class LlmJudgeParsingTests(unittest.TestCase):
    def test_parses_strict_json_and_computes_semantic_coverage(self):
        raw = json.dumps(
            {
                "faithfulness": 0.95,
                "grounded_claims": True,
                "unsupported_claims": [],
                "semantic_point_matches": [
                    {"id": "P2", "matched": False, "reason": "missing duration"},
                    {"id": "P1", "matched": True, "reason": "battery count matches"},
                ],
                "rationale": "Mostly supported.",
            },
            ensure_ascii=False,
        )
        verdict = parse_judge_verdict(raw, ["P1", "P2"])
        self.assertEqual(0.95, verdict["faithfulness"])
        self.assertTrue(verdict["grounded_claims"])
        self.assertEqual(0.5, verdict["semantic_point_coverage"])
        self.assertEqual(["P1", "P2"], [m["id"] for m in verdict["semantic_point_matches"]])

    def test_strips_markdown_json_fence(self):
        raw = """```json
        {
          "faithfulness": 1.0,
          "grounded_claims": true,
          "unsupported_claims": [],
          "semantic_point_matches": [{"id": "P1", "matched": true, "reason": "ok"}],
          "rationale": "ok"
        }
        ```"""
        verdict = parse_judge_verdict(raw, ["P1"])
        self.assertEqual(1.0, verdict["faithfulness"])

    def test_rejects_boolean_faithfulness_or_missing_point_ids(self):
        bad_bool = json.dumps(
            {
                "faithfulness": True,
                "grounded_claims": True,
                "unsupported_claims": [],
                "semantic_point_matches": [{"id": "P1", "matched": True, "reason": "ok"}],
                "rationale": "ok",
            }
        )
        with self.assertRaises(ValueError):
            parse_judge_verdict(bad_bool, ["P1"])

        missing_point = json.dumps(
            {
                "faithfulness": 1.0,
                "grounded_claims": True,
                "unsupported_claims": [],
                "semantic_point_matches": [],
                "rationale": "ok",
            }
        )
        with self.assertRaises(ValueError):
            parse_judge_verdict(missing_point, ["P1"])


class LlmJudgeAuditTests(unittest.TestCase):
    def setUp(self):
        self.cases = load_jsonl(Path("evaluation/datasets/answer_quality_v1.jsonl"))[:2]
        # Force deterministic two-case subset: QUALITY-001 and QUALITY-002 (both ANSWER).
        self.assertEqual(["QUALITY-001", "QUALITY-002"], [c["id"] for c in self.cases])

    def test_flags_substring_false_negative_and_potential_hallucination_without_mutating_gate(self):
        responses = [
            {
                "id": "QUALITY-001",
                # Paraphrase that misses the literal substring for app notification,
                # while keeping the right source document.
                "answer": "使用 4 节 5 号干电池，续航约 8-10 个月，电量不足时手机端会发出提醒。",
                "found": True,
                "grounded": True,
                "sources": [
                    {
                        "filename": "sample_faq.md",
                        "locator": "电池供电",
                        "snippet": "使用 4 节 5 号干电池，续航 8-10 个月，低电量时通过 App 推送提醒。",
                    }
                ],
            },
            {
                "id": "QUALITY-002",
                # Passes substring matching, but adds an unsupported claim.
                "answer": (
                    "门锁保修期为 2 年（24 个月），安装支持上门服务，且赠送 5 年免费更换主板。"
                ),
                "found": True,
                "grounded": True,
                "sources": [{"filename": "sample_faq.md", "snippet": "设备保修期为 2 年。"}],
            },
        ]
        det = evaluate_responses(self.cases, responses)
        det_by_id = {row["id"]: row for row in det["case_results"]}
        self.assertFalse(det_by_id["QUALITY-001"]["passed"])
        # Ensure our test fixture triggers only missing-point failure on QUALITY-001.
        self.assertTrue(
            all(e.startswith("missing answer points:") for e in det_by_id["QUALITY-001"]["errors"]),
            det_by_id["QUALITY-001"]["errors"],
        )

        # Make QUALITY-002 explicitly deterministic-passing for the hallucination test.
        q2_points = [p["match_any"][0] for p in self.cases[1]["expected_answer_points"]]
        responses[1]["answer"] = " ".join(q2_points) + "，此外官方承诺终身免费换新。"
        det = evaluate_responses(self.cases, responses)
        det_by_id = {row["id"]: row for row in det["case_results"]}
        self.assertTrue(det_by_id["QUALITY-002"]["passed"], det_by_id["QUALITY-002"]["errors"])

        def fake_caller(messages, _config):
            payload = json.loads(messages[1]["content"])
            cid = payload["case_id"]
            pids = [p["id"] for p in payload["expected_answer_points"]]
            if cid == "QUALITY-001":
                return json.dumps(
                    {
                        "faithfulness": 0.95,
                        "grounded_claims": True,
                        "unsupported_claims": [],
                        "semantic_point_matches": [
                            {"id": pid, "matched": True, "reason": "paraphrase matches"}
                            for pid in pids
                        ],
                        "rationale": "Accurate paraphrase of App push alert.",
                    }
                )
            return json.dumps(
                {
                    "faithfulness": 0.5,
                    "grounded_claims": False,
                    "unsupported_claims": ["官方承诺终身免费换新"],
                    "semantic_point_matches": [
                        {"id": pid, "matched": True, "reason": "covered"} for pid in pids
                    ],
                    "rationale": "Added unsupported lifetime replacement claim.",
                }
            )

        config = JudgeConfig(model="fake-judge", scope="answerable")
        audit = evaluate_with_judge(self.cases, responses, det, config, caller=fake_caller)

        self.assertTrue(audit["advisory_only"])
        self.assertEqual(2, audit["cases_judged"])
        self.assertEqual(0, audit["judge_error_count"])
        self.assertEqual(["QUALITY-001"], audit["likely_substring_false_negatives"])
        self.assertEqual(["QUALITY-002"], audit["potential_hallucinations"])
        self.assertEqual(0.725, audit["mean_faithfulness"])
        self.assertEqual(0.5, audit["grounded_claims_rate"])
        self.assertEqual(1.0, audit["mean_semantic_point_coverage"])
        self.assertEqual(0.5, audit["semantic_answerable_pass_rate"])

    def test_judge_transport_error_is_recorded_fail_closed(self):
        responses = [
            {
                "id": "QUALITY-001",
                "answer": "4 节 5 号干电池",
                "found": True,
                "grounded": True,
                "sources": [{"filename": "sample_faq.md"}],
            }
        ]
        det = evaluate_responses(self.cases[:1], responses)

        def failing_caller(_messages, _config):
            raise RuntimeError("judge endpoint unreachable: URLError")

        audit = evaluate_with_judge(
            self.cases[:1],
            responses,
            det,
            JudgeConfig(model="fake-judge"),
            caller=failing_caller,
        )
        self.assertEqual(1, audit["cases_judged"])
        self.assertEqual(1, audit["judge_error_count"])
        self.assertIsNone(audit["mean_faithfulness"])
        self.assertFalse(audit["case_judgments"][0]["judge_ok"])

    def test_build_judge_messages_includes_evidence_snippets(self):
        messages = build_judge_messages(
            self.cases[0],
            {
                "id": "QUALITY-001",
                "answer": "回答正文",
                "found": True,
                "grounded": True,
                "sources": [{"filename": "sample_faq.md", "locator": "L1", "snippet": "原文片段"}],
            },
        )
        self.assertEqual("system", messages[0]["role"])
        parsed_user = json.loads(messages[1]["content"])
        self.assertEqual("原文片段", parsed_user["retrieved_evidence"][0]["snippet"])

    def test_cli_requires_responses_and_model_when_judge_flag_is_set(self):
        proc = subprocess.run(
            [sys.executable, "evaluation/run_eval.py", "--judge"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(1, proc.returncode)
        self.assertIn("--judge requires --responses", proc.stderr)

        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as tmp:
            tmp.write("{}\n")
            tmp_path = tmp.name
        try:
            proc2 = subprocess.run(
                [sys.executable, "evaluation/run_eval.py", "--responses", tmp_path, "--judge"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(1, proc2.returncode)
            self.assertIn("--judge requires --judge-model", proc2.stderr)
        finally:
            Path(tmp_path).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
