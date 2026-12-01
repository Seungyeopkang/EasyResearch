"""Research-cycle list filters and workflow next-action metadata."""

import unittest

import test_research_m5_experiments as m5


class ResearchNextActionTests(unittest.TestCase):
    def setUp(self):
        self.harness = m5.ResearchM5ExperimentTests(
            "test_managed_report_requires_and_derives_receipt_from_actual_run")
        self.addCleanup(self.harness.doCleanups)
        self.harness.setUp()

    def workflow_action(self, cycle_id, action, operation_id, revision, artifact=None):
        body = {"action": action, "operation_id": operation_id, "expected_revision": revision}
        if artifact is not None:
            body["artifact"] = artifact
        response = self.harness.client.post(
            f"/api/research-cycles/{cycle_id}/workflow", json=body, headers=m5.HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_list_filters_and_workflow_metadata_follow_saved_phase(self):
        self.harness.set_policy("careful")
        agent_cycle = self.harness.create_cycle(operation_id="next-action-agent-cycle")
        started = self.workflow_action(agent_cycle, "start", "next-action-agent-start", 0)
        self.assertEqual(started["next_action"], {
            "kind": "agent", "actor": "agent", "stage": "planning"})

        approval_cycle = self.harness.create_cycle(operation_id="next-action-approval-cycle")
        self.workflow_action(approval_cycle, "start", "next-action-approval-start", 0)
        pending = self.workflow_action(approval_cycle, "submit", "next-action-approval-plan", 1,
                                       {"queries": [
                                           "synthetic next-action literature query alpha",
                                           "synthetic next-action literature query beta",
                                           "synthetic next-action literature query gamma",
                                       ]})
        self.assertEqual(pending["state"]["phase"], "awaiting_approval")
        self.assertEqual(pending["next_action"]["kind"], "approval")
        self.assertEqual(pending["next_action"]["actor"], "user")

        paused_cycle = self.harness.create_cycle(operation_id="next-action-paused-cycle")
        self.workflow_action(paused_cycle, "start", "next-action-paused-start", 0)
        paused = self.workflow_action(paused_cycle, "pause", "next-action-paused-pause", 1)
        self.assertEqual(paused["next_action"]["kind"], "resume")
        self.assertEqual(paused["next_action"]["actor"], "user")

        legacy_list = self.harness.client.get("/api/research-cycles?limit=50")
        self.assertEqual(legacy_list.status_code, 200, legacy_list.text)
        self.assertTrue(all("next_action" not in item for item in legacy_list.json()["items"]))

        full_list = self.harness.client.get("/api/research-cycles?include_next_action=true")
        self.assertEqual(full_list.status_code, 200, full_list.text)
        items = {item["id"]: item for item in full_list.json()["items"]}
        for cycle_id in (agent_cycle, approval_cycle, paused_cycle):
            self.assertIn("next_action", items[cycle_id])

        mine = self.harness.client.get("/api/research-cycles?next_filter=mine&limit=10&offset=0")
        self.assertEqual(mine.status_code, 200, mine.text)
        self.assertEqual(mine.json()["total"], 2)
        self.assertEqual({item["next_action"]["kind"] for item in mine.json()["items"]},
                         {"approval", "resume"})
        mine_page = self.harness.client.get("/api/research-cycles?next_filter=mine&limit=1&offset=1")
        self.assertEqual(mine_page.status_code, 200, mine_page.text)
        self.assertEqual(mine_page.json()["total"], 2)
        self.assertEqual(len(mine_page.json()["items"]), 1)

        agents = self.harness.client.get("/api/research-cycles?next_filter=agent")
        self.assertEqual(agents.status_code, 200, agents.text)
        self.assertEqual(agents.json()["total"], 1)
        self.assertEqual(agents.json()["items"][0]["id"], agent_cycle)

    def test_locked_execution_waits_for_user_then_returns_to_agent_after_receipt(self):
        cycle_id = self.harness.create_cycle(operation_id="next-action-experiment-cycle")
        plan = self.harness.reach_managed_experiment_report(cycle_id)
        workflow = self.harness.client.get(f"/api/research-cycles/{cycle_id}/workflow")
        self.assertEqual(workflow.status_code, 200, workflow.text)
        self.assertEqual(workflow.json()["next_action"]["kind"], "experiment")
        self.assertEqual(workflow.json()["next_action"]["actor"], "user")
        self.assertEqual(workflow.json()["next_action"]["stage"], "report")

        filtered = self.harness.client.get("/api/research-cycles?next_filter=experiment")
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertEqual(filtered.json()["total"], 1)
        self.assertEqual(filtered.json()["items"][0]["id"], cycle_id)
        self.assertEqual(filtered.json()["items"][0]["next_action"]["kind"], "experiment")

        preview = self.harness.get_runs(cycle_id)["preview"]
        self.assertEqual(preview["plan_hash"], plan["plan_hash"])
        run = self.harness.start_run(cycle_id, preview, operation_id="next-action-experiment-run")
        self.assertEqual(run.status_code, 200, run.text)
        current = self.harness.client.get(f"/api/research-cycles/{cycle_id}/workflow")
        self.assertEqual(current.status_code, 200, current.text)
        self.assertEqual(current.json()["next_action"]["kind"], "agent")
        self.assertEqual(current.json()["next_action"]["actor"], "agent")


if __name__ == "__main__":
    unittest.main()
