"""Exercise manuscript generation through the local workflow and experiment ledger."""

import unittest
from unittest.mock import patch

import test_research_m5_experiments as m5


class ResearchManuscriptTests(unittest.TestCase):
    def setUp(self):
        self.harness = m5.ResearchM5ExperimentTests(
            "test_managed_report_requires_and_derives_receipt_from_actual_run")
        self.addCleanup(self.harness.doCleanups)
        self.harness.setUp()

    def save_report(self, cycle, run_id=None):
        body = {"summary": "Review evidence before using this summary. <img src=synthetic>"}
        if run_id:
            body.update({"run_id": run_id, "metrics": {"test_rmse": -999}})
        response = self.harness.client.post(f"/api/research-cycles/{cycle}/workflow", json={
            "action": "submit", "operation_id": "manuscript-report", "artifact": body,
            "expected_revision": self.harness.workflow(cycle)["revision"],
        }, headers=m5.HEADERS)
        self.assertEqual(response.status_code, 200, response.text)

    def preview(self, cycle):
        return self.harness.client.get(f"/api/research-cycles/{cycle}/manuscript")

    def test_preview_uses_verified_page_and_ledger_result(self):
        fixture = self.harness
        cycle = fixture.create_cycle()
        fixture.reach_managed_experiment_report(cycle)
        self.assertEqual(self.preview(cycle).status_code, 409)
        preview = fixture.get_runs(cycle)["preview"]
        response = fixture.start_run(cycle, preview)
        self.assertEqual(response.status_code, 200, response.text)
        run = response.json()["run"]
        self.assertEqual(run["status"], "completed")
        self.save_report(cycle, run["id"])

        response = self.preview(cycle)
        self.assertEqual(response.status_code, 200, response.text)
        draft = response.json()["markdown"]
        self.assertIn(f"The recorded mean test RMSE was {run['mean_test_rmse']} across 2 seeds.", draft)
        self.assertIn(run["id"], draft)
        self.assertIn("Physical PDF page 1", draft)
        self.assertIn("synthetic-citation-m5", draft)
        self.assertIn("&lt;img src=synthetic&gt;", draft)
        self.assertNotIn("<img", draft)
        self.assertNotIn("-999", draft)
        self.assertIn("[Summarize", draft)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        fixture.restart_server()
        self.assertEqual(self.preview(cycle).json()["markdown"], draft)

        paper_id = fixture.workflow(cycle)["artifacts"]["citations"][0]["paper_id"]
        with m5.storage.transaction() as con:
            con.execute("UPDATE papers SET year=? WHERE id=?", ("2024\n![injected](https://example.invalid)", paper_id))
        self.assertNotIn("injected", self.preview(cycle).json()["markdown"])

    def test_failed_run_keeps_receipt_without_a_numeric_result(self):
        fixture = self.harness
        cycle = fixture.create_cycle()
        fixture.reach_managed_experiment_report(cycle)
        preview = fixture.get_runs(cycle)["preview"]
        failed = {"status": "failed", "exit_code": 1, "stdout": "Synthetic output",
                  "stderr": "Synthetic failure", "output_truncated": {"stdout": False, "stderr": False}}
        with patch.object(m5.experiment_runner, "_run", return_value=failed):
            response = fixture.start_run(cycle, preview)
        self.assertEqual(response.status_code, 200, response.text)
        run = response.json()["run"]
        self.assertEqual(run["status"], "failed")
        self.save_report(cycle, run["id"])
        response = self.preview(cycle)
        self.assertEqual(response.status_code, 200, response.text)
        draft = response.json()["markdown"]
        self.assertIn("The recorded run was failed. A test RMSE is unavailable.", draft)
        self.assertIn(run["id"], draft)
        self.assertNotIn("The recorded mean test RMSE was", draft)

    def test_plan_without_execution_marks_results_as_missing(self):
        fixture = self.harness
        cycle = fixture.create_cycle()
        original_plan = fixture.plan
        with patch.object(fixture, "plan", side_effect=lambda execution=None, **kwargs: original_plan(None, **kwargs)):
            fixture.reach_managed_experiment_report(cycle)
        self.save_report(cycle)
        response = self.preview(cycle)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("No experimental run was recorded.", response.json()["markdown"])
        self.assertIn("[Complete after recording experimental results.]", response.json()["markdown"])
        self.assertNotIn("The recorded mean test RMSE was", response.json()["markdown"])
