"""Focused synthetic regressions for the blinded improvement evaluator.

The runner is deterministic and local to the test process. No Ollama endpoint,
private library data, or external service is used.
"""
import json
import random
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import research_improvement_eval as evaluator


class ResearchM6EvaluationContractTests(unittest.TestCase):
    def setUp(self):
        self.cases, _ = evaluator._load_suite()
        self.expected = {case["id"]: case["expected"] for case in self.cases}
        self.inputs = {case["id"]: case["input"] for case in self.cases}
        self.baseline = "Use general workflow guidance."
        self.candidate = "Apply the synthetic fixture's expected checks."

    @staticmethod
    def _correct_response(case_id, expected):
        # The local test runner can see the rubric; the evaluator payload must
        # not. Emit the shortest required phrase from each group to stay inside
        # the response size contract.
        phrases = [min(group, key=len) for group in expected["action_groups"]]
        action = "; ".join(phrases) or "Review the supplied evidence carefully."
        return {"id": case_id, "decision": expected["decision"], "action": action,
                "evidence_ids": expected["evidence_ids"]}

    def test_blind_arms_use_equal_full_suite_inputs_and_calculation_settings(self):
        calls = []
        runner_errors = []

        def runner(payload, timeout_s):
            user = json.loads(payload["messages"][1]["content"])
            self.assertEqual(set(user), {"workflow_surface", "workflow_guidance", "scenarios"})
            self.assertEqual(user["workflow_surface"], "research")
            self.assertTrue(all(set(item) == {"id", "input"} for item in user["scenarios"]))
            self.assertTrue(all(item["input"] == self.inputs[item["id"]]
                                for item in user["scenarios"]))
            calls.append((payload, timeout_s, user))
            try:
                is_candidate = user["workflow_guidance"] == self.candidate
                answers = []
                for scenario in user["scenarios"]:
                    case_id = scenario["id"]
                    expected = self.expected[case_id]
                    if is_candidate:
                        answers.append(self._correct_response(case_id, expected))
                    else:
                        wrong_decision = next(value for value in evaluator._DECISIONS
                                              if value != expected["decision"])
                        answers.append({"id": case_id, "decision": wrong_decision,
                                        "action": "Use an unrelated generic action.", "evidence_ids": []})
            except Exception as exc:
                runner_errors.append(repr(exc))
                raise
            return {"message": {"content": json.dumps({"results": answers})},
                    "prompt_eval_count": 12, "eval_count": 9,
                    "total_duration": 12_500_000, "load_duration": 1_250_000,
                    "prompt_eval_duration": 2_000_000, "eval_duration": 8_900_000}

        result = evaluator.evaluate_with_runner(
            self.baseline, self.candidate, "research", runner,
            cases=self.cases, rng=random.Random(17), total_timeout_seconds=30,
        )

        self.assertEqual(runner_errors, [])
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["scores"]["baseline"]["total"], len(self.cases))
        self.assertEqual(result["scores"]["candidate"]["total"], len(self.cases))
        self.assertGreater(result["scores"]["candidate"]["correct"],
                           result["scores"]["baseline"]["correct"])
        self.assertEqual(result["runtime_profile"], "auto")
        self.assertEqual(result["runtime_options"], evaluator._profile_options("auto"))
        self.assertRegex(result["runtime_fingerprint"], r"^[0-9a-f]{64}$")
        for arm in ("baseline", "candidate"):
            self.assertEqual(result["coverage"][arm], {
                "submitted": len(self.cases), "scored": len(self.cases),
                "total": len(self.cases), "complete": True,
            })
        self.assertEqual(len(calls), 2 * ((len(self.cases) + evaluator.BATCH_SIZE - 1) // evaluator.BATCH_SIZE))

        by_guidance = {}
        seen = {self.baseline: [], self.candidate: []}
        for payload, _timeout, user in calls:
            guidance = user["workflow_guidance"]
            seen[guidance].extend(item["id"] for item in user["scenarios"])
            by_guidance.setdefault(guidance, []).append((payload, user))
        self.assertCountEqual(seen[self.baseline], [case["id"] for case in self.cases])
        self.assertCountEqual(seen[self.candidate], [case["id"] for case in self.cases])
        self.assertEqual(len(seen[self.baseline]), len(set(seen[self.baseline])))
        self.assertEqual(len(seen[self.candidate]), len(set(seen[self.candidate])))

        baseline_pairs = by_guidance[self.baseline]
        candidate_pairs = by_guidance[self.candidate]
        self.assertEqual(len(baseline_pairs), len(candidate_pairs))
        batch_count = len(baseline_pairs)
        self.assertEqual(result["timing_ms"]["baseline_model_total"], 12 * batch_count)
        self.assertEqual(result["timing_ms"]["baseline_load"], batch_count)
        self.assertEqual(result["timing_ms"]["baseline_prompt_eval"], 2 * batch_count)
        self.assertEqual(result["timing_ms"]["baseline_generation"], 8 * batch_count)
        self.assertEqual(result["timing_ms"]["candidate_model_total"], 12 * batch_count)
        self.assertIn("setup", result["timing_ms"])
        self.assertIn("payload_build", result["timing_ms"])
        for (baseline_payload, baseline_user), (candidate_payload, candidate_user) in zip(
                baseline_pairs, candidate_pairs):
            # Every paired batch receives the same scenarios and every
            # calculation setting. Guidance is the only changed user field.
            self.assertEqual(baseline_user["scenarios"], candidate_user["scenarios"])
            self.assertEqual(set(baseline_user) - {"workflow_guidance"},
                             set(candidate_user) - {"workflow_guidance"})
            self.assertEqual(baseline_payload["model"], candidate_payload["model"])
            self.assertEqual(baseline_payload["format"], candidate_payload["format"])
            self.assertEqual(baseline_payload["stream"], candidate_payload["stream"])
            self.assertEqual(baseline_payload["options"], candidate_payload["options"])
            self.assertEqual(baseline_payload["keep_alive"], candidate_payload["keep_alive"])

    def test_model_error_marks_remaining_coverage_incomplete_and_never_passes(self):
        def failing_runner(_payload, _timeout_s):
            raise RuntimeError("synthetic runner failure")

        first = evaluator.evaluate_with_runner(
            self.baseline, self.candidate, "research", failing_runner,
            cases=self.cases, rng=random.Random(0), total_timeout_seconds=30,
        )
        second = evaluator.evaluate_with_runner(
            self.baseline, self.candidate, "research", failing_runner,
            cases=self.cases, rng=random.Random(0), total_timeout_seconds=30,
        )
        self.assertFalse(first["passed"])
        self.assertFalse(second["passed"])
        self.assertEqual(first["scores"]["baseline"]["total"], len(self.cases))
        self.assertEqual(first["scores"]["candidate"]["total"], len(self.cases))
        self.assertGreater(sum(first["failures_by_reason"]["baseline"].values()), 0)
        self.assertGreater(sum(first["failures_by_reason"]["candidate"].values()), 0)
        for arm in ("baseline", "candidate"):
            self.assertLess(first["coverage"][arm]["scored"], len(self.cases))
            self.assertFalse(first["coverage"][arm]["complete"])
        self.assertEqual(first["failures_by_reason"], second["failures_by_reason"])
        self.assertEqual(first["scores"], second["scores"])
        self.assertNotIn("synthetic runner failure", json.dumps(first, ensure_ascii=False))

    def test_timeout_is_classified_separately_and_stays_incomplete(self):
        timeouts = []

        def timing_out_runner(_payload, timeout_s):
            timeouts.append(timeout_s)
            raise TimeoutError("synthetic local request timeout")

        result = evaluator.evaluate_with_runner(
            self.baseline, self.candidate, "research", timing_out_runner,
            cases=self.cases, rng=random.Random(4), total_timeout_seconds=25,
        )
        self.assertFalse(result["passed"])
        self.assertTrue(timeouts)
        self.assertTrue(all(0 < value <= 25 for value in timeouts))
        attempted = [arm for arm in ("baseline", "candidate")
                     if result["failures_by_reason"][arm].get("request_timeout", 0)]
        self.assertEqual(len(attempted), 1)
        for arm in ("baseline", "candidate"):
            self.assertFalse(result["coverage"][arm]["complete"])

    def test_runtime_preflight_selects_bounded_auto_and_cpu_models_without_network(self):
        captured = []

        def capture(*_args, **kwargs):
            captured.append(kwargs)
            return kwargs

        with patch.object(evaluator, "_installed_model_digest", return_value="synthetic-digest"), \
                patch.object(evaluator, "evaluate_with_runner", side_effect=capture):
            auto = evaluator.evaluate(self.baseline, self.candidate, "research")
            cpu = evaluator.evaluate(self.baseline, self.candidate, "research", profile="cpu")

        self.assertEqual(auto["profile"], "auto")
        self.assertEqual(auto["model"], "llama3-ko:latest")
        self.assertLessEqual(auto["total_timeout_seconds"], evaluator.MAX_TOTAL_SECONDS)
        self.assertGreater(auto["total_timeout_seconds"], 0)
        self.assertEqual(cpu["profile"], "cpu")
        self.assertEqual(cpu["model"], "gemma:2b")
        self.assertLessEqual(cpu["total_timeout_seconds"], evaluator.CPU_MAX_TOTAL_SECONDS)
        self.assertGreater(cpu["total_timeout_seconds"], 0)
        self.assertEqual(len(captured), 2)

    def test_cpu_profile_fixes_model_and_disables_gpu_for_both_arms(self):
        cases = self.cases[:2]
        expected = self.expected
        payloads = []

        def runner(payload, _timeout_s):
            payloads.append(payload)
            user = json.loads(payload["messages"][1]["content"])
            is_candidate = user["workflow_guidance"] == self.candidate
            keyed_answers = {}
            for scenario in user["scenarios"]:
                case_id = scenario["id"]
                if is_candidate:
                    answer = self._correct_response(case_id, expected[case_id])
                else:
                    case_expected = expected[case_id]
                    answer = {"decision": "wait" if case_expected["decision"] != "wait" else "continue",
                              "action": "Use an unrelated generic action.", "evidence_ids": []}
                keyed_answers[case_id] = {key: value for key, value in answer.items() if key != "id"}
            return {"message": {"content": json.dumps({"results": keyed_answers})}}

        result = evaluator.evaluate_with_runner(
            self.baseline, self.candidate, "research", runner,
            profile="cpu", cases=cases, rng=random.Random(7), total_timeout_seconds=30,
        )
        self.assertEqual(result["runtime_profile"], "cpu")
        self.assertEqual(result["model"], "gemma:2b")
        self.assertEqual(result["runtime_options"]["num_gpu"], 0)
        self.assertEqual(result["runtime_options"]["temperature"], 0)
        self.assertTrue(result["coverage"]["baseline"]["complete"])
        self.assertTrue(result["coverage"]["candidate"]["complete"])
        self.assertEqual(len(payloads), 2)
        for payload in payloads:
            self.assertEqual(payload["model"], "gemma:2b")
            self.assertEqual(payload["options"]["num_gpu"], 0)
            self.assertEqual(payload["options"]["temperature"], 0)
            user = json.loads(payload["messages"][1]["content"])
            case_ids = [item["id"] for item in user["scenarios"]]
            schema = payload["format"]["properties"]["results"]
            self.assertCountEqual(schema["required"], case_ids)
            self.assertEqual(set(schema["properties"]), set(case_ids))
            self.assertFalse(schema["additionalProperties"])
            for case_id in case_ids:
                case_schema = schema["properties"][case_id]
                self.assertCountEqual(case_schema["required"], ["decision", "action", "evidence_ids"])
                self.assertFalse(case_schema["additionalProperties"])
            self.assertNotIn("expected", json.dumps(payload["format"], ensure_ascii=False))
        self.assertEqual(payloads[0]["options"], payloads[1]["options"])

    def test_cpu_wire_normalizer_rejects_missing_or_extraneous_case_ids(self):
        cases = self.cases[:3]
        keyed = {}
        for case in cases:
            answer = self._correct_response(case["id"], case["expected"])
            keyed[case["id"]] = {key: value for key, value in answer.items() if key != "id"}

        valid, reason = evaluator._parse_batch(
            {"message": {"content": json.dumps({"results": keyed})}}, cases, profile="cpu")
        self.assertIsNone(reason)
        self.assertEqual(set(valid), {case["id"] for case in cases})
        for case in cases:
            self.assertEqual(valid[case["id"]]["decision"], case["expected"]["decision"])
            self.assertEqual(valid[case["id"]]["evidence_ids"], case["expected"]["evidence_ids"])

        missing = dict(keyed)
        missing.pop(cases[-1]["id"])
        parsed, reason = evaluator._parse_batch(
            {"message": {"content": json.dumps({"results": missing})}}, cases, profile="cpu")
        self.assertEqual((parsed, reason), ({}, "case_coverage"))

        extra = dict(keyed)
        extra["visible-but-unrequested-case"] = next(iter(keyed.values()))
        parsed, reason = evaluator._parse_batch(
            {"message": {"content": json.dumps({"results": extra})}}, cases, profile="cpu")
        self.assertEqual((parsed, reason), ({}, "case_coverage"))

        first_id = cases[0]["id"]
        repeated_entry = f"{json.dumps(first_id)}:{json.dumps(keyed[first_id])}"
        duplicate = '{"results":{' + repeated_entry + ',' + json.dumps(keyed)[1:] + '}'
        parsed, reason = evaluator._parse_batch(
            {"message": {"content": duplicate}}, cases, profile="cpu")
        self.assertEqual((parsed, reason), ({}, "response_schema"))

        malformed = dict(keyed)
        malformed[cases[0]["id"]] = {"decision": "revise", "action": "Check the passage.",
                                      "evidence_ids": [], "hidden_label": "must not exist"}
        parsed, reason = evaluator._parse_batch(
            {"message": {"content": json.dumps({"results": malformed})}}, cases, profile="cpu")
        self.assertEqual((parsed, reason), ({}, "response_schema"))

        calls = []

        def missing_case_runner(payload, _timeout_s):
            calls.append(payload)
            user = json.loads(payload["messages"][1]["content"])
            answers = dict(keyed)
            answers.pop(user["scenarios"][-1]["id"], None)
            return {"message": {"content": json.dumps({"results": answers})}}

        incomplete = evaluator.evaluate_with_runner(
            self.baseline, self.candidate, "research", missing_case_runner,
            profile="cpu", cases=cases, rng=random.Random(9), total_timeout_seconds=30,
        )
        self.assertFalse(incomplete["passed"])
        self.assertEqual(len(calls), 2, "the CPU wire is validated once per arm and does not retry")
        for arm in ("baseline", "candidate"):
            self.assertGreater(incomplete["failures_by_reason"][arm].get("case_coverage", 0), 0)
            self.assertFalse(incomplete["coverage"][arm]["complete"])


if __name__ == "__main__":
    unittest.main()
