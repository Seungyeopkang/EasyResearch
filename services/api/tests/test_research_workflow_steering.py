"""Durable operator steering for managed research workflows."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import storage
from app.main import app


HEADERS = {"X-EasyResearch": "1"}


class ResearchWorkflowSteeringTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="easyresearch-steering-")
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"EASYRESEARCH_DATA_DIR": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.close_client)
        self.set_policy("careful")

    def close_client(self):
        self.client.__exit__(None, None, None)

    def restart_server(self):
        self.client.__exit__(None, None, None)
        self.client = TestClient(app)
        self.client.__enter__()

    def set_policy(self, mode):
        current = self.client.get("/api/research-gate-policy")
        self.assertEqual(current.status_code, 200, current.text)
        updated = self.client.put("/api/research-gate-policy", json={
            "mode": mode, "overrides": {}, "expected_revision": current.json()["revision"],
        }, headers=HEADERS)
        self.assertEqual(updated.status_code, 200, updated.text)

    def create_started_cycle(self):
        created = self.client.post("/api/research-cycles", json={
            "topic": "Synthetic operator steering fixture", "operation_id": "steering-cycle-create",
        }, headers=HEADERS)
        self.assertEqual(created.status_code, 201, created.text)
        cycle_id = created.json()["cycle"]["id"]
        started = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "start", "operation_id": "steering-workflow-start", "expected_revision": 0,
        }, headers=HEADERS)
        self.assertEqual(started.status_code, 200, started.text)
        return cycle_id, started.json()["state"]

    def steer(self, cycle_id, state, operation_id, instruction, mode="future"):
        return self.client.post(f"/api/research-cycles/{cycle_id}/workflow/steering", json={
            "operation_id": operation_id,
            "expected_revision": state["revision"],
            "instruction": instruction,
            "mode": mode,
        }, headers=HEADERS)

    def test_future_steering_invalidates_pending_approval_and_survives_restart(self):
        cycle_id, started = self.create_started_cycle()
        proposed = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "submit", "operation_id": "steering-plan-proposal",
            "expected_revision": started["revision"],
            "artifact": {"queries": [
                "synthetic steering search alpha", "synthetic steering search beta",
                "synthetic steering search gamma",
            ]},
        }, headers=HEADERS)
        self.assertEqual(proposed.status_code, 200, proposed.text)
        pending = proposed.json()["state"]
        self.assertEqual(pending["phase"], "awaiting_approval")
        old_pending = pending["pending"]

        instruction = "For the next stage, compare sources by study design before reading details."
        saved = self.steer(cycle_id, pending, "steering-save-future", instruction)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertFalse(saved.json()["replayed"])
        state = saved.json()["state"]
        self.assertEqual(state["revision"], pending["revision"] + 1)
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(state["stage"], "planning")
        self.assertIsNone(state["pending"], "the old proposal must not remain approvable")
        self.assertEqual(state["operator_instructions"][-1], {
            "instruction_id": "steering-save-future",
            "instruction": instruction,
            "mode": "future",
            "recorded_revision": state["revision"],
            "applies_from_stage": "literature_search",
        })

        stale_approval = self.client.post(f"/api/research-cycles/{cycle_id}/workflow/decision", json={
            "operation_id": "steering-stale-approval",
            "expected_revision": pending["revision"],
            "hash": old_pending["hash"],
            "decision": "approve",
        }, headers=HEADERS)
        self.assertEqual(stale_approval.status_code, 409, stale_approval.text)
        stale_steering = self.steer(cycle_id, pending, "steering-stale-write", "stale instruction")
        self.assertEqual(stale_steering.status_code, 409, stale_steering.text)

        history = self.client.get(f"/api/research-cycles/{cycle_id}?limit=200")
        self.assertEqual(history.status_code, 200, history.text)
        old_snapshot = next(event["artifact"] for event in history.json()["events"]
                            if event["kind"] == "workflow_v1"
                            and event["artifact"].get("revision") == pending["revision"])
        self.assertEqual(old_snapshot["pending"]["hash"], old_pending["hash"])

        replay = self.steer(cycle_id, pending, "steering-save-future", instruction)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["replayed"])
        self.restart_server()
        restored = self.client.get(f"/api/research-cycles/{cycle_id}/workflow")
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(restored.json()["state"]["operator_instructions"][-1]["instruction"], instruction)
        self.assertIsNone(restored.json()["state"]["pending"])

    def test_explicit_restart_returns_to_planning_and_preserves_checkpoints(self):
        cycle_id, started = self.create_started_cycle()
        planned = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "submit", "operation_id": "steering-restart-plan",
            "expected_revision": started["revision"],
            "artifact": {"queries": [
                "synthetic restart search alpha", "synthetic restart search beta",
                "synthetic restart search gamma",
            ]},
        }, headers=HEADERS)
        self.assertEqual(planned.status_code, 200, planned.text)
        pending = planned.json()["state"]
        approved = self.client.post(f"/api/research-cycles/{cycle_id}/workflow/decision", json={
            "operation_id": "steering-restart-plan-approval",
            "expected_revision": pending["revision"],
            "hash": pending["pending"]["hash"], "decision": "approve",
        }, headers=HEADERS)
        self.assertEqual(approved.status_code, 200, approved.text)
        searching = approved.json()["state"]
        self.assertEqual(searching["stage"], "literature_search")

        restarted = self.steer(cycle_id, searching, "steering-explicit-restart",
                               "Reconsider the research question from first principles.", mode="restart")
        self.assertEqual(restarted.status_code, 200, restarted.text)
        state = restarted.json()["state"]
        self.assertEqual(state["stage"], "planning")
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(state["artifacts"]["queries"], [])
        self.assertEqual(state["operator_instructions"][-1]["mode"], "restart")
        self.assertEqual(state["operator_instructions"][-1]["applies_from_stage"], "planning")

        history = self.client.get(f"/api/research-cycles/{cycle_id}?limit=200")
        self.assertEqual(history.status_code, 200, history.text)
        old_snapshot = next(event["artifact"] for event in history.json()["events"]
                            if event["kind"] == "workflow_v1"
                            and event["artifact"].get("revision") == searching["revision"])
        self.assertEqual(old_snapshot["stage"], "literature_search")
        self.assertEqual(old_snapshot["artifacts"]["queries"], pending["pending"]["artifact"]["queries"])

    def test_steering_while_paused_keeps_pause_and_locked_plan_cannot_restart(self):
        cycle_id, started = self.create_started_cycle()
        paused_response = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "pause", "operation_id": "steering-pause", "expected_revision": started["revision"],
        }, headers=HEADERS)
        self.assertEqual(paused_response.status_code, 200, paused_response.text)
        paused = paused_response.json()["state"]
        self.assertEqual(paused["phase"], "paused")
        saved = self.steer(cycle_id, paused, "steering-while-paused", "Use a narrower comparison set.")
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["state"]["phase"], "paused")
        self.assertEqual(saved.json()["state"]["operator_instructions"][-1]["instruction"],
                         "Use a narrower comparison set.")

        # A locked plan is represented by the real immutable M2 table even if this
        # fixture does not execute it. Restart must refuse without touching it.
        with storage.transaction() as con:
            con.execute("INSERT INTO experiment_plans(id,cycle_id,plan_json,revision,locked,plan_hash) "
                        "VALUES(?,?,?,?,1,?)",
                        ("steering-locked-plan", cycle_id, "{}", 1, "a" * 64))
        before = saved.json()["state"]
        rejected = self.steer(cycle_id, before, "steering-locked-restart",
                              "Return to planning.", mode="restart")
        self.assertEqual(rejected.status_code, 409, rejected.text)
        after = self.client.get(f"/api/research-cycles/{cycle_id}/workflow").json()["state"]
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(after["phase"], "paused")
        self.assertEqual(after["stage"], before["stage"])
        self.assertEqual(after["operator_instructions"], before["operator_instructions"])
        with storage.transaction() as con:
            row = con.execute("SELECT locked,plan_hash FROM experiment_plans WHERE cycle_id=?", (cycle_id,)).fetchone()
        self.assertEqual((row["locked"], row["plan_hash"]), (1, "a" * 64))


if __name__ == "__main__":
    unittest.main()
