"""M2 durable research-cycle, append-only ledger, policy, and plan contracts."""
import hashlib
import json
import os
import sqlite3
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


class ResearchM2StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="easyresearch-m2-storage-")
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"EASYRESEARCH_DATA_DIR": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def create_cycle(self, operation_id="create-cycle-1", topic="Synthetic research cycle"):
        response = self.client.post("/api/research-cycles", json={
            "topic": topic, "operation_id": operation_id,
        }, headers=HEADERS)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["cycle"]["id"]

    def event(self, cycle_id, operation_id, revision, *, stage="literature_search", kind="search_query", artifact=None,
              status="recorded"):
        return self.client.post(f"/api/research-cycles/{cycle_id}/events", json={
            "operation_id": operation_id,
            "expected_revision": revision,
            "stage": stage,
            "kind": kind,
            "artifact": artifact or {},
            "status": status,
        }, headers=HEADERS)

    def test_cycle_creation_events_paging_idempotency_and_revision_conflicts(self):
        create = self.client.post("/api/research-cycles", json={
            "topic": "  Synthetic research cycle  ", "operation_id": "cycle-create-op",
        }, headers=HEADERS)
        self.assertEqual(create.status_code, 201, create.text)
        cycle = create.json()["cycle"]
        self.assertEqual(cycle["topic"], "Synthetic research cycle")
        self.assertEqual(cycle["status"], "active")
        self.assertEqual(cycle["current_stage"], "planning")
        self.assertEqual(cycle["revision"], 0)
        cycle_id = cycle["id"]

        replay_create = self.client.post("/api/research-cycles", json={
            "topic": "Synthetic research cycle", "operation_id": "cycle-create-op",
        }, headers=HEADERS)
        self.assertEqual(replay_create.status_code, 201, replay_create.text)
        self.assertTrue(replay_create.json()["replayed"])
        self.assertEqual(replay_create.json()["cycle"]["id"], cycle_id)
        conflict_create = self.client.post("/api/research-cycles", json={
            "topic": "Different topic", "operation_id": "cycle-create-op",
        }, headers=HEADERS)
        self.assertEqual(conflict_create.status_code, 409, conflict_create.text)

        first_body = {
            "operation_id": "event-op-1", "expected_revision": 0,
            "stage": "literature_search", "kind": "search_query",
            "artifact": {"query": "synthetic method", "source": "openalex"}, "status": "recorded",
        }
        first = self.client.post(f"/api/research-cycles/{cycle_id}/events", json=first_body, headers=HEADERS)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertFalse(first.json()["replayed"])
        first_event = first.json()["event"]
        self.assertEqual(first_event["revision"], 1)
        self.assertEqual(first.json()["cycle"]["revision"], 1)

        replay = self.client.post(f"/api/research-cycles/{cycle_id}/events", json=first_body, headers=HEADERS)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertTrue(replay.json()["replayed"])
        self.assertEqual(replay.json()["event"]["id"], first_event["id"])
        changed_replay = self.client.post(f"/api/research-cycles/{cycle_id}/events", json={
            **first_body, "artifact": {"query": "different"},
        }, headers=HEADERS)
        self.assertEqual(changed_replay.status_code, 409, changed_replay.text)
        stale = self.event(cycle_id, "event-op-stale", 0, artifact={"claim": "must not append"})
        self.assertEqual(stale.status_code, 409, stale.text)

        second = self.event(cycle_id, "event-op-2", 1, stage="close_reading", kind="quote_check",
                            artifact={"evidence_id": "synthetic-evidence-1"})
        third = self.event(cycle_id, "event-op-3", 2, stage="hypothesis", kind="draft_hypothesis",
                           artifact={"hypothesis": "Synthetic testable claim"})
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(third.status_code, 200, third.text)

        page = self.client.get(f"/api/research-cycles/{cycle_id}?limit=1&offset=1")
        self.assertEqual(page.status_code, 200, page.text)
        self.assertEqual(page.json()["total"], 3)
        self.assertEqual(page.json()["offset"], 1)
        self.assertEqual(len(page.json()["events"]), 1)
        self.assertEqual(page.json()["events"][0]["revision"], 2)
        listed = self.client.get("/api/research-cycles?limit=1&offset=0")
        self.assertEqual(listed.json()["total"], 1)
        self.assertEqual(listed.json()["items"][0]["id"], cycle_id)

    def test_cycle_event_and_state_update_roll_back_together_on_sql_failure(self):
        cycle_id = self.create_cycle()
        with storage.transaction() as con:
            con.execute("CREATE TRIGGER fail_cycle_update BEFORE UPDATE ON research_cycles "
                        "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END")
        body = {
            "operation_id": "atomic-event", "expected_revision": 0,
            "stage": "literature_search", "kind": "search_query",
            "artifact": {"query": "synthetic"}, "status": "recorded",
        }
        with self.assertRaises(sqlite3.IntegrityError):
            self.client.post(f"/api/research-cycles/{cycle_id}/events", json=body, headers=HEADERS)
        with storage.transaction() as con:
            con.execute("DROP TRIGGER fail_cycle_update")
        detail = self.client.get(f"/api/research-cycles/{cycle_id}").json()
        self.assertEqual(detail["cycle"]["revision"], 0)
        self.assertEqual(detail["events"], [])

    def test_failure_and_lesson_records_are_append_only_and_idempotent(self):
        cycle_id = self.create_cycle()
        record_body = {
            "operation_id": "failure-record-op", "action": "record",
            "reason_code": "unsupported_claim", "evidence": {"evidence_ids": ["E-1"]},
            "expires_at": "2099-12-31",
        }
        recorded = self.client.post(f"/api/research-cycles/{cycle_id}/failures", json=record_body, headers=HEADERS)
        self.assertEqual(recorded.status_code, 200, recorded.text)
        failure = recorded.json()["entry"]
        self.assertTrue(failure["active"])
        replay = self.client.post(f"/api/research-cycles/{cycle_id}/failures", json=record_body, headers=HEADERS)
        self.assertTrue(replay.json()["replayed"])
        self.assertEqual(replay.json()["entry"]["id"], failure["id"])
        changed_replay = self.client.post(f"/api/research-cycles/{cycle_id}/failures", json={
            **record_body, "reason_code": "changed",
        }, headers=HEADERS)
        self.assertEqual(changed_replay.status_code, 409)

        release_body = {"operation_id": "failure-release-op", "action": "release", "failure_id": failure["id"]}
        released = self.client.post(f"/api/research-cycles/{cycle_id}/failures", json=release_body, headers=HEADERS)
        self.assertEqual(released.status_code, 200, released.text)
        self.assertEqual(released.json()["entry"]["action"], "release")
        duplicate_release = self.client.post(f"/api/research-cycles/{cycle_id}/failures", json={
            "operation_id": "failure-release-again", "action": "release", "failure_id": failure["id"],
        }, headers=HEADERS)
        self.assertEqual(duplicate_release.status_code, 409)

        failures = self.client.get(f"/api/research-cycles/{cycle_id}/failures?limit=1&offset=0").json()
        self.assertEqual(failures["total"], 2)
        self.assertEqual(failures["items"][0]["id"], failure["id"])
        self.assertFalse(failures["items"][0]["active"], "release appends a tombstone without rewriting the record")
        all_failures = self.client.get(f"/api/research-cycles/{cycle_id}/failures?limit=10").json()
        self.assertEqual([entry["action"] for entry in all_failures["items"]], ["record", "release"])

        lesson_body = {
            "operation_id": "lesson-op-1", "pattern": "citation_scope",
            "lesson": "Keep the claim tied to the matched passage.", "evidence": {"paper_id": "synthetic"},
        }
        lesson = self.client.post(f"/api/research-cycles/{cycle_id}/lessons", json=lesson_body, headers=HEADERS)
        self.assertEqual(lesson.status_code, 200, lesson.text)
        lesson_replay = self.client.post(f"/api/research-cycles/{cycle_id}/lessons", json=lesson_body, headers=HEADERS)
        self.assertTrue(lesson_replay.json()["replayed"])
        self.assertEqual(lesson_replay.json()["lesson"]["id"], lesson.json()["lesson"]["id"])
        lesson_conflict = self.client.post(f"/api/research-cycles/{cycle_id}/lessons", json={
            **lesson_body, "lesson": "Changed lesson",
        }, headers=HEADERS)
        self.assertEqual(lesson_conflict.status_code, 409)
        lesson_page = self.client.get(f"/api/research-cycles/{cycle_id}/lessons?limit=1&offset=0").json()
        self.assertEqual(lesson_page["total"], 1)
        self.assertEqual(lesson_page["items"][0]["lesson"], lesson_body["lesson"])

    def test_gate_policy_revision_and_mandatory_controls(self):
        initial = self.client.get("/api/research-gate-policy")
        self.assertEqual(initial.status_code, 200, initial.text)
        policy = initial.json()
        self.assertTrue(policy["mandatory"]["library_export_consent"])
        self.assertTrue(policy["effective"]["experiment_plan_lock"])
        self.assertTrue(policy["effective"]["skill_prompt_change"])

        updated = self.client.put("/api/research-gate-policy", json={
            "mode": "mostly_automatic", "overrides": {"lesson_append": True},
            "expected_revision": policy["revision"],
        }, headers=HEADERS)
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["mode"], "mostly_automatic")
        self.assertTrue(updated.json()["effective"]["lesson_append"])
        self.assertTrue(updated.json()["effective"]["experiment_plan_lock"])
        self.assertEqual(updated.json()["revision"], policy["revision"] + 1)

        stale = self.client.put("/api/research-gate-policy", json={
            "mode": "normal", "overrides": {}, "expected_revision": policy["revision"],
        }, headers=HEADERS)
        self.assertEqual(stale.status_code, 409, stale.text)
        for overrides in ({"experiment_plan_lock": False}, {"skill_prompt_change": False}, {"unknown_gate": True}):
            with self.subTest(overrides=overrides):
                invalid = self.client.put("/api/research-gate-policy", json={
                    "mode": "normal", "overrides": overrides,
                    "expected_revision": updated.json()["revision"],
                }, headers=HEADERS)
                self.assertEqual(invalid.status_code, 422, invalid.text)

    def test_experiment_plan_can_be_edited_then_locked_with_stable_hash(self):
        cycle_id = self.create_cycle()
        empty = self.client.get(f"/api/research-cycles/{cycle_id}/experiment-plan")
        self.assertEqual(empty.status_code, 200, empty.text)
        self.assertIsNone(empty.json()["plan"])

        plan = {
            "hypothesis": "Synthetic intervention improves the measured outcome.",
            "baseline": "Compare against the unchanged baseline method.",
            "metrics": ["accuracy", "latency"],
            "data": "Use a synthetic fixture with fixed seed 17.",
            "expected_results": "Accuracy increases by at least two percentage points.",
            "failure_criteria": "Reject if latency increases above ten percent.",
        }
        saved = self.client.post(f"/api/research-cycles/{cycle_id}/experiment-plan", json={
            "operation_id": "plan-save-1", "expected_revision": 0, "plan": plan, "lock": False,
        }, headers=HEADERS)
        self.assertEqual(saved.status_code, 200, saved.text)
        saved_plan = saved.json()["plan"]
        self.assertEqual(saved_plan["revision"], 1)
        self.assertFalse(saved_plan["locked"])
        self.assertIsNone(saved_plan["plan_hash"])

        locked = self.client.post(f"/api/research-cycles/{cycle_id}/experiment-plan", json={
            "operation_id": "plan-lock-1", "expected_revision": 1, "plan": plan, "lock": True,
        }, headers=HEADERS)
        self.assertEqual(locked.status_code, 200, locked.text)
        locked_plan = locked.json()["plan"]
        expected_hash = hashlib.sha256(json.dumps(
            plan, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        self.assertTrue(locked_plan["locked"])
        self.assertEqual(locked_plan["revision"], 2)
        self.assertEqual(locked_plan["plan_hash"], expected_hash)

        replay = self.client.post(f"/api/research-cycles/{cycle_id}/experiment-plan", json={
            "operation_id": "plan-lock-1", "expected_revision": 1, "plan": plan, "lock": True,
        }, headers=HEADERS)
        self.assertTrue(replay.json()["replayed"])
        self.assertEqual(replay.json()["plan"]["plan_hash"], expected_hash)
        changed_locked_plan = {**plan, "hypothesis": "A changed hypothesis after locking."}
        conflict = self.client.post(f"/api/research-cycles/{cycle_id}/experiment-plan", json={
            "operation_id": "plan-change-after-lock", "expected_revision": 2,
            "plan": changed_locked_plan, "lock": False,
        }, headers=HEADERS)
        self.assertEqual(conflict.status_code, 409, conflict.text)
        final = self.client.get(f"/api/research-cycles/{cycle_id}/experiment-plan").json()["plan"]
        self.assertEqual(final["plan"], plan)
        with storage.transaction() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM experiments").fetchone()[0], 0,
                             "storing a plan must not execute an experiment")


if __name__ == "__main__":
    unittest.main()
