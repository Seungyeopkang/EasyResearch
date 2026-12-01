"""Follow-through contracts for reproduction plans, run receipts, and manuscripts."""

import json
import hashlib
import math
import random
import unittest
from unittest.mock import patch

import test_reproduction_track as reproduction


class ReproductionFollowthroughTests(unittest.TestCase):
    def setUp(self):
        self.harness = reproduction.ReproductionTrackApiTests(
            "test_two_actual_cpu_runs_are_distinct_and_report_uses_both_receipts")
        self.addCleanup(self.harness.doCleanups)
        self.harness.setUp()

    def test_static_plan_contract_does_not_disclose_cycle_execution_or_claim(self):
        fixture = self.harness
        private_values = [1234567.125, 2345678.25, 3456789.5, 4567890.75, 5678901.125, 6789012.25]
        private_seeds = [98765, 87654]
        private_threshold = 7654.321
        private_claim = "PRIVATE_CLAIM_FOLLOWTHROUGH_023_X91"

        with patch.dict(reproduction.EXECUTION, {
                "values": private_values, "seeds": private_seeds,
                "max_test_rmse": private_threshold}), \
                patch.object(reproduction, "CLAIM", private_claim):
            cycle_id, _, _ = fixture.prepare_reproduction_verification("static-contract")
            response = fixture.client.get(
                f"/api/research-cycles/{cycle_id}/workflow/experiment-plan-contract")

        self.assertEqual(response.status_code, 200, response.text)
        contract = response.json()
        self.assertIn("reproduction", contract["plan_fields_by_track"])
        self.assertIn("reproduction_method", contract)
        self.assertIs(contract["reproduction_method"]["input_values_included"], False)
        method_metadata = json.dumps(contract["reproduction_method"], sort_keys=True)
        self.assertIn("random.Random(seed).shuffle", method_metadata)
        self.assertIn("arithmetic_mean_test_rmse", method_metadata)
        encoded = json.dumps(contract, sort_keys=True)
        for private_value in [*private_values, *private_seeds, private_threshold]:
            self.assertNotIn(str(private_value), encoded)
        self.assertNotIn(private_claim, encoded)

    def test_locked_protocol_report_and_manuscript_use_actual_seeded_split_and_ledger(self):
        fixture = self.harness
        misleading_data = (
            "The rows stay in original input order: train on the first 4 values and "
            "test on the last 2 values."
        )
        with patch.dict(reproduction.PLAN, {"data": misleading_data}):
            cycle_id, hypothesis_id, citation_id = fixture.prepare_reproduction_verification("split-proof")
            locked = fixture.verify_twice_and_lock_plan(cycle_id, hypothesis_id, citation_id)

        # The locked plan preserves the supplied description, while its typed execution
        # remains the source of truth for the actual randomized split.
        self.assertEqual(locked["plan"]["data"], misleading_data)
        self.assertEqual(locked["plan"]["execution"], reproduction.EXECUTION)
        runs_url = f"/api/research-cycles/{cycle_id}/experiment-runs"
        preview_response = fixture.client.get(runs_url)
        self.assertEqual(preview_response.status_code, 200, preview_response.text)
        preview = preview_response.json()["preview"]

        runs = []
        for attempt in ("first", "repeat"):
            response = fixture.client.post(runs_url, headers=reproduction.HEADERS, json={
                "operation_id": f"followthrough-{attempt}",
                "plan_hash": preview["plan_hash"], "preview_hash": preview["preview_hash"],
            })
            self.assertEqual(response.status_code, 200, response.text)
            runs.append(response.json()["run"])

        self.assertNotEqual(runs[0]["id"], runs[1]["id"])
        ledger_response = fixture.client.get(runs_url)
        self.assertEqual(ledger_response.status_code, 200, ledger_response.text)
        ledger_by_id = {item["id"]: item for item in ledger_response.json()["runs"]}
        expected_splits = {}
        values = reproduction.EXECUTION["values"]
        for seed in reproduction.EXECUTION["seeds"]:
            shuffled = list(range(len(values)))
            random.Random(seed).shuffle(shuffled)
            cutoff = max(1, min(len(shuffled) - 1, int(0.8 * len(shuffled))))
            expected_splits[seed] = (shuffled[:cutoff], shuffled[cutoff:])

        for run in runs:
            ledger_run = ledger_by_id[run["id"]]
            self.assertEqual(ledger_run["mean_test_rmse"], run["mean_test_rmse"])
            self.assertEqual(len(ledger_run["seed_results"]), len(reproduction.EXECUTION["seeds"]))
            for seed in ledger_run["seed_results"]:
                self.assertIn(seed["seed"], reproduction.EXECUTION["seeds"])
                train_indices, test_indices = expected_splits[seed["seed"]]
                expected_hash = hashlib.sha256(json.dumps(
                    {"seed": seed["seed"], "values": [float(value) for value in values]},
                    sort_keys=True, separators=(",", ":"), allow_nan=False,
                ).encode("utf-8")).hexdigest()
                train_mean = sum(values[index] for index in train_indices) / len(train_indices)
                expected_rmse = math.sqrt(sum((train_mean - values[index]) ** 2
                                              for index in test_indices) / len(test_indices))
                self.assertAlmostEqual(seed["test_rmse"], expected_rmse, places=12)
                self.assertEqual(seed["data_sha256"], expected_hash)

        first_seed_rows = runs[0]["seed_results"]
        true_hash = first_seed_rows[0]["data_sha256"]
        self.assertRegex(true_hash, r"^[0-9a-f]{64}$")
        incorrect_hash = "0" * 64
        self.assertNotEqual(incorrect_hash, true_hash)
        second_hash = first_seed_rows[1]["data_sha256"]
        wrong_suffix = ("0" if second_hash[-7] != "0" else "1") + second_hash[-6:]
        report_state = fixture.workflow(cycle_id)
        rejected = fixture.client.post(f"/api/research-cycles/{cycle_id}/workflow", headers=reproduction.HEADERS,
                                       json={
            "action": "submit", "operation_id": "followthrough-reject-wrong-hash",
            "expected_revision": report_state["revision"],
            "artifact": {
                "summary": f"Seed {first_seed_rows[0]['seed']} data SHA-256: {incorrect_hash}",
                "run_id": runs[0]["id"], "repeat_run_id": runs[1]["id"],
            },
        })
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(fixture.workflow(cycle_id), report_state)

        abbreviated = fixture.client.post(
            f"/api/research-cycles/{cycle_id}/workflow", headers=reproduction.HEADERS, json={
                "action": "submit", "operation_id": "followthrough-reject-abbreviated-hash",
                "expected_revision": report_state["revision"],
                "artifact": {
                    "summary": f"Data SHA-256 matched (seed 7: {true_hash[:8]}...{true_hash[-7:]}; "
                               f"seed 11: {second_hash[:8]}...{wrong_suffix}... as reported).",
                    "run_id": runs[0]["id"], "repeat_run_id": runs[1]["id"],
                },
            })
        self.assertEqual(abbreviated.status_code, 422, abbreviated.text)

        accepted = fixture.client.post(f"/api/research-cycles/{cycle_id}/workflow", headers=reproduction.HEADERS,
                                       json={
            "action": "submit", "operation_id": "followthrough-accept-structured-report",
            "expected_revision": report_state["revision"],
            "artifact": {
                "summary": f"Seed 7 data SHA-256 {true_hash}. "
                           f"Seed 11 data SHA-256 {second_hash[:8]}...{second_hash[-7:]}.",
                "run_id": runs[0]["id"], "repeat_run_id": runs[1]["id"],
                # These untrusted narrative-side fields must not replace ledger receipts.
                "metrics": {"test_rmse": 999999},
                "data_sha256": incorrect_hash,
                "seed_results": [{"seed": first_seed_rows[0]["seed"],
                                   "test_rmse": 999999, "data_sha256": incorrect_hash}],
            },
        })
        self.assertEqual(accepted.status_code, 200, accepted.text)
        report = accepted.json()["state"]["artifacts"]["report"]
        self.assertEqual(report["run"]["run_id"], runs[0]["id"])
        self.assertEqual(report["repeat_run"]["run_id"], runs[1]["id"])
        self.assertEqual(report["run"]["metrics"]["test_rmse"], runs[0]["mean_test_rmse"])
        for reported_seed, ledger_seed in zip(report["run"]["seed_results"], runs[0]["seed_results"]):
            for field in ("seed", "test_rmse", "data_sha256"):
                self.assertEqual(reported_seed[field], ledger_seed[field])
        self.assertIn("method_protocol", report["run"])

        method_protocol = report["run"]["method_protocol"]
        protocol_rows = method_protocol["split"]["per_seed"]
        cutoff = max(1, min(len(reproduction.EXECUTION["values"]) - 1,
                            int(0.8 * len(reproduction.EXECUTION["values"]))))
        for row, seed in zip(protocol_rows, runs[0]["seed_results"]):
            shuffled = list(range(len(reproduction.EXECUTION["values"])))
            random.Random(seed["seed"]).shuffle(shuffled)
            self.assertEqual(row["seed"], seed["seed"])
            self.assertEqual(row["train_indices"], shuffled[:cutoff])
            self.assertEqual(row["test_indices"], shuffled[cutoff:])
            self.assertEqual(row["train_count"], cutoff)
            self.assertEqual(row["test_count"], len(shuffled) - cutoff)

        manuscript_response = fixture.client.get(f"/api/research-cycles/{cycle_id}/manuscript")
        self.assertEqual(manuscript_response.status_code, 200, manuscript_response.text)
        markdown = manuscript_response.json()["markdown"]
        method = markdown.split("## Method\n\n", 1)[1].split("\n\n## Results", 1)[0]
        results = markdown.split("## Results\n\n", 1)[1].split("\n\n## Limitations", 1)[0]
        self.assertIn("Python shuffled zero-based row indices", method)
        self.assertIn("Training row indices", method)
        self.assertIn("Seed input SHA-256", method)
        self.assertNotIn("original input order", method)
        self.assertNotIn("first 4 values", method)
        for seed in runs[0]["seed_results"]:
            self.assertIn(f"| {seed['seed']} | {seed['test_rmse']} |", results)
        self.assertNotIn(incorrect_hash, results)
        self.assertNotIn("999999", results)
        self.assertNotIn("999999", markdown.split("## Research Notes", 1)[0])


if __name__ == "__main__":
    unittest.main()
