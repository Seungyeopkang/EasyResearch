"""Black-box contracts for the immutable technical-reproduction workflow track.

All library state is held in a temporary directory. Literature responses are
mocked; experiment receipts come from the real small CPU mean runner.
"""
import io
import hashlib
import hmac
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import research_experiments, scholarly, storage
from app.main import app


HEADERS = {"X-EasyResearch": "1"}
OWNER = "e" * 64
SEARCHES = (
    ("synthetic reproduction query alpha", "W981"),
    ("synthetic reproduction query beta", "W982"),
    ("synthetic reproduction query gamma", "W983"),
)
CLAIM = "The locked CPU mean baseline stays within the declared test RMSE limit."
VALUES = [1.0, 2.0, 3.0, 4.0, 5.0, 8.0]
EXECUTION = {
    "kind": "cpu_train_mean_v1",
    "values": VALUES,
    "seeds": [7, 11],
    "max_test_rmse": 100.0,
}
PLAN = {
    "hypothesis": CLAIM,
    "baseline": "Compare against the unchanged training mean predictor.",
    "metrics": ["test_rmse"],
    "data": "Use the fixed values and seeds in the approved reproduction protocol.",
    "expected_results": "Mean test RMSE stays below the declared limit.",
    "failure_criteria": "Reject if mean test RMSE exceeds the declared limit.",
    "execution": EXECUTION,
}


class ReproductionTrackApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="easyresearch-reproduction-")
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"EASYRESEARCH_DATA_DIR": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.close_client)
        self.provider_responses = []
        self.provider_calls = []
        scholarly.clear_openalex_cache()
        scholarly._budget = None
        self.openalex_patch = patch.object(scholarly, "_get", side_effect=self.fake_get)
        self.openalex_patch.start()
        self.addCleanup(self.openalex_patch.stop)

    def close_client(self):
        if self.client is not None:
            self.client.__exit__(None, None, None)
            self.client = None

    def restart_server(self, data_dir=None):
        self.close_client()
        if data_dir is not None:
            os.environ["EASYRESEARCH_DATA_DIR"] = str(data_dir)
        self.client = TestClient(app)
        self.client.__enter__()

    def fake_get(self, source, url, headers=None, *, allow_redirects=True):
        self.provider_calls.append((source, url, allow_redirects))
        response = self.provider_responses.pop(0) if self.provider_responses else self.openalex_result("W990")
        if isinstance(response, BaseException):
            raise response
        return response

    @staticmethod
    def openalex_result(work_id):
        return json.dumps({"results": [{
            "id": f"https://openalex.org/{work_id}",
            "display_name": f"Synthetic reproduction result {work_id}",
            "publication_year": 2025,
            "doi": None,
            "authorships": [],
            "abstract_inverted_index": {"Synthetic": [0], "reproduction": [1], "result": [2]},
            "best_oa_location": None,
        }]}).encode("utf-8")

    def create_cycle(self, operation_id="reproduction-cycle-create"):
        response = self.client.post("/api/research-cycles", json={
            "topic": "Synthetic CPU reproduction cycle", "operation_id": operation_id,
        }, headers=HEADERS)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["cycle"]["id"]

    def set_policy(self):
        current = self.client.get("/api/research-gate-policy")
        self.assertEqual(current.status_code, 200, current.text)
        updated = self.client.put("/api/research-gate-policy", json={
            "mode": "mostly_automatic", "overrides": {},
            "expected_revision": current.json()["revision"],
        }, headers=HEADERS)
        self.assertEqual(updated.status_code, 200, updated.text)

    def workflow(self, cycle_id):
        response = self.client.get(f"/api/research-cycles/{cycle_id}/workflow")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["state"]

    def start_workflow(self, cycle_id, track=None):
        body = {"action": "start", "operation_id": "reproduction-start", "expected_revision": 0}
        if track is not None:
            body["artifact"] = {"track": track}
        response = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json=body,
                                    headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["state"]

    def submit(self, cycle_id, operation_id, artifact):
        state = self.workflow(cycle_id)
        if (artifact.get("verdict") == "pass" and artifact.get("verifier_run_id")
                and "verifier_receipt" not in artifact):
            artifact = self.with_verifier_receipt(cycle_id, state["revision"], artifact)
        response = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "submit", "operation_id": operation_id,
            "expected_revision": state["revision"], "artifact": artifact, "owner": OWNER,
        }, headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["state"]

    @staticmethod
    def with_verifier_receipt(cycle_id, revision, artifact):
        run_id = artifact["verifier_run_id"]
        content = json.dumps(["easyresearch-verifier-v1", cycle_id, revision, run_id],
                             ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        receipt = hmac.new(OWNER.encode("ascii"), content, hashlib.sha256).hexdigest()
        return {**artifact, "verifier_receipt": receipt}

    def decide(self, cycle_id, state, operation_id):
        response = self.client.post(f"/api/research-cycles/{cycle_id}/workflow/decision", json={
            "operation_id": operation_id, "expected_revision": state["revision"],
            "hash": state["pending"]["hash"], "decision": "approve",
        }, headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["state"]

    def commit_stage(self, cycle_id, operation_id, artifact):
        state = self.submit(cycle_id, operation_id, artifact)
        if state["phase"] == "awaiting_approval":
            state = self.decide(cycle_id, state, operation_id + "-approve")
        return state

    def approved_search(self, query, work_id):
        scholarly.clear_openalex_cache()
        self.provider_responses.append(self.openalex_result(work_id))
        requested = self.client.post("/api/research-approvals", json={
            "action": "search_literature", "payload": {"q": query, "limit": 1}, "owner": OWNER,
        }, headers=HEADERS)
        self.assertEqual(requested.status_code, 201, requested.text)
        request_id = requested.json()["request_id"]
        preview = self.client.get(f"/api/research-approvals/{request_id}")
        self.assertEqual(preview.status_code, 200, preview.text)
        approved = self.client.post(f"/api/research-approvals/{request_id}/decision", json={
            "hash": preview.json()["hash"], "decision": "approve",
        }, headers=HEADERS)
        self.assertEqual(approved.status_code, 200, approved.text)
        redeemed = self.client.post(f"/api/research-approvals/{request_id}/redeem", json={
            "owner": OWNER,
        }, headers=HEADERS)
        self.assertEqual(redeemed.status_code, 200, redeemed.text)
        self.assertEqual(redeemed.json()["data"]["status"], "ok")
        return request_id

    def make_full_text_citation(self, suffix):
        text = "The locked CPU mean baseline stays within the declared test RMSE limit."
        pdf_data = f"%PDF-1.4\nSynthetic full text fixture {suffix}\n%%EOF\n".encode("utf-8")
        digest, size, key = storage.store_stream(io.BytesIO(pdf_data))
        paper_id = "synthetic-reproduction-paper-" + suffix
        file_id = "synthetic-reproduction-file-" + suffix
        with storage.transaction() as con:
            con.execute("INSERT INTO files(id,sha256,size,storage_key) VALUES(?,?,?,?)",
                        (file_id, digest, size, key))
            con.execute("INSERT INTO papers(id,file_id,title,page_count) VALUES(?,?,?,?)",
                        (paper_id, file_id, "Synthetic reproduction citation", 1))
            con.execute("INSERT INTO pages(paper_id,page_index,label,text,status) VALUES(?,?,?,?,?)",
                        (paper_id, 0, "1", text, "done"))
        return paper_id, text

    def prepare_reproduction_verification(self, suffix="main"):
        self.set_policy()
        cycle_id = self.create_cycle(operation_id=f"reproduction-cycle-{suffix}")
        started = self.start_workflow(cycle_id, "reproduction")
        self.assertEqual(started["track"], "reproduction")

        self.commit_stage(cycle_id, f"reproduction-planning-{suffix}", {
            "queries": [query for query, _ in SEARCHES],
        })
        request_ids = [self.approved_search(query, work_id) for query, work_id in SEARCHES]
        search_state = self.commit_stage(cycle_id, f"reproduction-search-{suffix}", {
            "request_ids": request_ids, "owner": OWNER,
        })
        self.assertEqual(search_state["stage"], "close_reading")
        initial_searches = [item for item in search_state["artifacts"]["searches"]
                            if item.get("stage") == "literature_search"]
        self.assertEqual(len(initial_searches), 3)
        self.assertEqual(len({item["query"] for item in initial_searches}), 3)
        self.assertEqual({work_id for item in initial_searches for work_id in item["work_ids"]},
                         {work_id for _, work_id in SEARCHES})

        paper_id, quote = self.make_full_text_citation(suffix)
        citation_id = "reproduction-citation-" + suffix
        citation_state = self.commit_stage(cycle_id, f"reproduction-citation-{suffix}", {
            "citations": [{"id": citation_id, "paper_id": paper_id, "page": 1, "quote": quote}],
        })
        self.assertEqual(citation_state["stage"], "hypothesis")
        self.assertEqual(citation_state["artifacts"]["citations"][0]["id"], citation_id)
        self.assertRegex(citation_state["artifacts"]["citations"][0]["source_sha256"], r"^[0-9a-f]{64}$")

        hypothesis_id = "reproduction-hypothesis-" + suffix
        hyp = {
            "hypothesis_id": hypothesis_id,
            "claim": CLAIM,
            "evidence_ids": [citation_id],
            "metric": "test_rmse",
            "threshold": EXECUTION["max_test_rmse"],
        }
        hypothesis_state = self.commit_stage(cycle_id, f"reproduction-hypothesis-{suffix}", {
            "hypothesis": hyp, "execution": EXECUTION,
        })
        self.assertEqual(hypothesis_state["stage"], "verification")
        self.assertEqual(hypothesis_state["track"], "reproduction")
        return cycle_id, hypothesis_id, citation_id

    def verification_artifact(self, preview, hypothesis_id, citation_id, evaluation_id):
        protocol_id = preview["protocol"]["evidence_id"]
        return {
            "hypothesis_id": hypothesis_id,
            "evaluation_id": evaluation_id,
            "verifier_run_id": f"synthetic-reproduction-verifier-{evaluation_id}",
            "threshold": EXECUTION["max_test_rmse"],
            "verdict": "pass",
            "criteria": [
                {"id": "R1", "verdict": "pass", "evidence_ids": [citation_id]},
                {"id": "R2", "verdict": "pass", "evidence_ids": [protocol_id]},
                {"id": "R3", "verdict": "pass", "evidence_ids": [protocol_id]},
            ],
        }

    def preview(self, cycle_id, artifact, expected_revision=None):
        state = self.workflow(cycle_id)
        revision = state["revision"] if expected_revision is None else expected_revision
        if (artifact.get("verdict") == "pass" and artifact.get("verifier_run_id")
                and "verifier_receipt" not in artifact):
            artifact = self.with_verifier_receipt(cycle_id, revision, artifact)
        body = {"expected_revision": revision,
                "artifact": artifact, "owner": OWNER}
        return self.client.post(f"/api/research-cycles/{cycle_id}/workflow/verification-preview",
                                json=body, headers=HEADERS)

    def verify_twice_and_lock_plan(self, cycle_id, hypothesis_id, citation_id):
        first_preview = self.preview(cycle_id, {
            "hypothesis_id": hypothesis_id, "evaluation_id": "reproduction-eval-1",
            "threshold": EXECUTION["max_test_rmse"], "verdict": "pass", "criteria": [],
        })
        self.assertEqual(first_preview.status_code, 200, first_preview.text)
        first_artifact = self.verification_artifact(first_preview.json(), hypothesis_id,
                                                    citation_id, "reproduction-eval-1")
        first = self.submit(cycle_id, "reproduction-verification-1", first_artifact)
        self.assertEqual(first["stage"], "verification")
        self.assertEqual(first["last_result"]["verdict"], "pass")

        second_preview = self.preview(cycle_id, {
            "hypothesis_id": hypothesis_id, "evaluation_id": "reproduction-eval-2",
            "threshold": EXECUTION["max_test_rmse"], "verdict": "pass", "criteria": [],
        })
        self.assertEqual(second_preview.status_code, 200, second_preview.text)
        second_artifact = self.verification_artifact(second_preview.json(), hypothesis_id,
                                                     citation_id, "reproduction-eval-2")
        second = self.submit(cycle_id, "reproduction-verification-2", second_artifact)
        self.assertEqual(second["stage"], "experiment_plan")
        self.assertEqual(second["last_result"]["consistent_checks"], 2)
        self.assertIsNone(second["artifacts"]["contribution"])

        bad_plan = {**PLAN, "hypothesis": "A paraphrase submitted in place of verified wording."}
        invalid = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", headers=HEADERS, json={
            "action": "submit", "operation_id": "reproduction-plan-bad-claim",
            "expected_revision": second["revision"], "artifact": {"plan": bad_plan},
        })
        self.assertEqual(invalid.status_code, 422, invalid.text)
        self.assertEqual(self.workflow(cycle_id), second)
        plan_body = {key: value for key, value in PLAN.items() if key not in {"hypothesis", "execution"}}
        plan_pending = self.submit(cycle_id, "reproduction-experiment-plan", {"plan": plan_body})
        self.assertEqual(plan_pending["phase"], "awaiting_approval")
        self.assertEqual(plan_pending["pending"]["kind"], "experiment_plan_lock")
        review_protocol = plan_pending["pending"]["artifact"]["method_protocol"]
        self.assertEqual([row["seed"] for row in review_protocol["split"]["per_seed"]], EXECUTION["seeds"])
        self.assertTrue(all(row["train_count"] == 4 and row["test_count"] == 2
                            for row in review_protocol["split"]["per_seed"]))
        locked = self.decide(cycle_id, plan_pending, "reproduction-plan-lock")
        self.assertEqual(locked["stage"], "report")
        saved = self.client.get(f"/api/research-cycles/{cycle_id}/experiment-plan")
        self.assertEqual(saved.status_code, 200, saved.text)
        return saved.json()["plan"]

    def test_start_selects_immutable_reproduction_track_and_legacy_default(self):
        self.set_policy()
        reproduction_cycle = self.create_cycle("reproduction-track-cycle")
        started = self.start_workflow(reproduction_cycle, "reproduction")
        self.assertEqual(started["track"], "reproduction")

        with_track_change = self.client.post(f"/api/research-cycles/{reproduction_cycle}/workflow", json={
            "action": "submit", "operation_id": "reproduction-track-injected",
            "expected_revision": started["revision"], "artifact": {
                "track": "academic", "queries": ["track mutation alpha", "track mutation beta", "track mutation gamma"],
            },
        }, headers=HEADERS)
        self.assertEqual(with_track_change.status_code, 409, with_track_change.text)
        self.assertEqual(self.workflow(reproduction_cycle), started)

        attempted_switch = self.client.post(
            f"/api/research-cycles/{reproduction_cycle}/workflow", json={
                "action": "start", "operation_id": "reproduction-track-switch",
                "expected_revision": started["revision"], "artifact": {"track": "academic"},
            }, headers=HEADERS,
        )
        self.assertEqual(attempted_switch.status_code, 409, attempted_switch.text)
        self.assertEqual(self.workflow(reproduction_cycle)["track"], "reproduction")

        academic_cycle = self.create_cycle("academic-default-cycle")
        legacy = self.start_workflow(academic_cycle)
        self.assertEqual(legacy["track"], "academic")
        self.assertEqual(legacy["stage"], "planning")

    def test_verification_preview_reports_missing_axes_and_evidence_without_mutation(self):
        cycle_id, hypothesis_id, citation_id = self.prepare_reproduction_verification("preview")
        state_before = self.workflow(cycle_id)
        state_counts = None
        with storage.transaction() as con:
            state_counts = {
                "cycle_events": con.execute("SELECT COUNT(*) FROM cycle_events WHERE cycle_id=?",
                                             (cycle_id,)).fetchone()[0],
                "settings": con.execute("SELECT COUNT(*) FROM settings WHERE key LIKE ?",
                                         ("research_experiment_runs:v1:%",)).fetchone()[0],
            }

        seed_artifact = {
            "hypothesis_id": hypothesis_id, "evaluation_id": "preview-eval",
            "threshold": EXECUTION["max_test_rmse"], "verdict": "pass", "criteria": [],
        }
        initial = self.preview(cycle_id, seed_artifact)
        self.assertEqual(initial.status_code, 200, initial.text)
        contract = initial.json()
        self.assertEqual(contract["track"], "reproduction")
        self.assertEqual(contract["revision"], state_before["revision"])
        self.assertEqual(contract["required_criteria"], ["R1", "R2", "R3"])
        self.assertFalse(contract["ready"])
        protocol = contract["protocol"]
        self.assertEqual(protocol["kind"], "cpu_train_mean_v1")
        self.assertEqual(protocol["seeds"], EXECUTION["seeds"])
        self.assertEqual(protocol["threshold"], EXECUTION["max_test_rmse"])
        self.assertEqual(protocol["value_count"], len(VALUES))
        self.assertEqual(len(protocol["execution_sha256"]), 64)
        self.assertNotIn("values", protocol)
        self.assertIn(protocol["evidence_id"], contract["allowed_evidence_ids"])
        self.assertIn(citation_id, contract["allowed_evidence_ids"])

        complete = self.verification_artifact(contract, hypothesis_id, citation_id, "preview-eval")
        ready = self.preview(cycle_id, complete)
        self.assertEqual(ready.status_code, 200, ready.text)
        self.assertTrue(ready.json()["ready"], ready.json()["issues"])
        self.assertEqual(ready.json()["issues"], [])

        for criterion_id in ("R1", "R2", "R3"):
            with self.subTest(missing_criterion=criterion_id):
                missing = dict(complete)
                missing["criteria"] = [item for item in complete["criteria"]
                                       if item["id"] != criterion_id]
                response = self.preview(cycle_id, missing)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertFalse(response.json()["ready"])
                self.assertIn("missing_criterion", {item["code"] for item in response.json()["issues"]})
                self.assertIn(criterion_id, {item.get("criterion_id") for item in response.json()["issues"]})

        for criterion_id in ("R1", "R2", "R3"):
            with self.subTest(missing_evidence=criterion_id):
                missing = json.loads(json.dumps(complete))
                criterion = next(item for item in missing["criteria"] if item["id"] == criterion_id)
                criterion["evidence_ids"] = []
                response = self.preview(cycle_id, missing)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertFalse(response.json()["ready"])
                issues = response.json()["issues"]
                self.assertTrue(any(item.get("criterion_id") == criterion_id and
                                    item["code"] in {"empty_evidence_ids", "r1_citation_required",
                                                      "r2_evidence_required", "r3_evidence_required"}
                                    for item in issues), issues)

        wrong_r1 = json.loads(json.dumps(complete))
        wrong_r1["criteria"][0]["evidence_ids"] = [contract["protocol"]["evidence_id"]]
        wrong_r1_preview = self.preview(cycle_id, wrong_r1)
        self.assertEqual(wrong_r1_preview.status_code, 200, wrong_r1_preview.text)
        self.assertIn("r1_citation_required", {item["code"] for item in wrong_r1_preview.json()["issues"]})

        stale = self.preview(cycle_id, complete, expected_revision=state_before["revision"] - 1)
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual(self.workflow(cycle_id), state_before)
        with storage.transaction() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM cycle_events WHERE cycle_id=?",
                                         (cycle_id,)).fetchone()[0], state_counts["cycle_events"])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM settings WHERE key LIKE ?",
                                         ("research_experiment_runs:v1:%",)).fetchone()[0],
                             state_counts["settings"])

    def test_matching_runs_can_reproduce_a_threshold_failure(self):
        with patch.dict(EXECUTION, {"max_test_rmse": 0.0}):
            cycle_id, hypothesis_id, citation_id = self.prepare_reproduction_verification("ceiling")
            self.verify_twice_and_lock_plan(cycle_id, hypothesis_id, citation_id)

        runs_url = f"/api/research-cycles/{cycle_id}/experiment-runs"
        preview = self.client.get(runs_url).json()["preview"]
        run_ids = []
        for attempt in (1, 2):
            response = self.client.post(runs_url, headers=HEADERS, json={
                "operation_id": f"reproduction-ceiling-run-{attempt}",
                "plan_hash": preview["plan_hash"], "preview_hash": preview["preview_hash"],
            })
            self.assertEqual(response.status_code, 200, response.text)
            run = response.json()["run"]
            self.assertEqual(run["outcome"], "exceeds_threshold")
            run_ids.append(run["id"])
        state = self.submit(cycle_id, "reproduction-ceiling-report", {
            "summary": "The same threshold exceedance was reproduced.",
            "run_id": run_ids[0], "repeat_run_id": run_ids[1],
        })
        self.assertEqual(state["stage"], "lessons")
        report = state["artifacts"]["report"]
        self.assertEqual(report["run"]["metrics"], report["repeat_run"]["metrics"])
        self.assertEqual(report["repeat_run"]["evaluation"]["outcome"], "exceeds_threshold")

    def test_two_actual_cpu_runs_are_distinct_and_report_uses_both_receipts(self):
        cycle_id, hypothesis_id, citation_id = self.prepare_reproduction_verification("pair")
        locked_plan = self.verify_twice_and_lock_plan(cycle_id, hypothesis_id, citation_id)
        self.assertEqual(locked_plan["plan"]["execution"], EXECUTION)
        self.assertEqual(locked_plan["plan"]["hypothesis"], CLAIM)
        self.assertTrue(locked_plan["locked"])

        runs_url = f"/api/research-cycles/{cycle_id}/experiment-runs"
        first_preview = self.client.get(runs_url)
        self.assertEqual(first_preview.status_code, 200, first_preview.text)
        preview = first_preview.json()["preview"]
        self.assertEqual(preview["plan_hash"], locked_plan["plan_hash"])
        self.assertEqual(preview["execution"], EXECUTION)

        first_response = self.client.post(runs_url, json={
            "operation_id": "reproduction-cpu-run-first",
            "plan_hash": preview["plan_hash"], "preview_hash": preview["preview_hash"],
        }, headers=HEADERS)
        self.assertEqual(first_response.status_code, 200, first_response.text)
        first_run = first_response.json()["run"]
        self.assertEqual(first_run["status"], "completed")

        injected_inputs = self.client.post(runs_url, json={
            "operation_id": "reproduction-cpu-run-injected",
            "plan_hash": preview["plan_hash"], "preview_hash": preview["preview_hash"],
            "values": [1000.0, 1001.0], "seeds": [999],
        }, headers=HEADERS)
        self.assertEqual(injected_inputs.status_code, 422, injected_inputs.text)

        second_response = self.client.post(runs_url, json={
            "operation_id": "reproduction-cpu-run-repeat",
            "plan_hash": preview["plan_hash"], "preview_hash": preview["preview_hash"],
        }, headers=HEADERS)
        self.assertEqual(second_response.status_code, 200, second_response.text)
        repeat_run = second_response.json()["run"]
        self.assertEqual(repeat_run["status"], "completed")
        self.assertNotEqual(first_run["id"], repeat_run["id"])
        for receipt in (first_run, repeat_run):
            self.assertEqual(receipt["plan_id"], locked_plan["id"])
            self.assertEqual(receipt["plan_hash"], locked_plan["plan_hash"])
            self.assertEqual(receipt["metric"], "test_rmse")
            self.assertEqual(receipt["threshold"], EXECUTION["max_test_rmse"])
            self.assertRegex(receipt["data_sha256"], r"^[0-9a-f]{64}$")
            self.assertEqual([item["seed"] for item in receipt["seed_results"]], EXECUTION["seeds"])
            self.assertTrue(all(item["status"] == "completed" for item in receipt["seed_results"]))
        self.assertEqual(first_run["preview_hash"], repeat_run["preview_hash"])
        self.assertEqual(first_run["data_sha256"], repeat_run["data_sha256"])
        self.assertEqual(first_run["code_sha256"], repeat_run["code_sha256"])

        report_state = self.workflow(cycle_id)
        self.assertEqual(report_state["stage"], "report")
        duplicate = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "submit", "operation_id": "reproduction-report-duplicate-run",
            "expected_revision": report_state["revision"],
            "artifact": {"summary": "Synthetic repeat comparison.",
                         "run_id": first_run["id"], "repeat_run_id": first_run["id"]},
        }, headers=HEADERS)
        self.assertIn(duplicate.status_code, (409, 422), duplicate.text)
        self.assertEqual(self.workflow(cycle_id), report_state)

        report = self.client.post(f"/api/research-cycles/{cycle_id}/workflow", json={
            "action": "submit", "operation_id": "reproduction-report-submit",
            "expected_revision": report_state["revision"],
            "artifact": {"summary": "The two independently completed runs used the locked CPU inputs.",
                         "run_id": first_run["id"], "repeat_run_id": repeat_run["id"]},
        }, headers=HEADERS)
        self.assertEqual(report.status_code, 200, report.text)
        saved_report = report.json()["state"]["artifacts"]["report"]
        self.assertEqual(saved_report["summary"],
                         "The two independently completed runs used the locked CPU inputs.")
        self.assertEqual(saved_report["run"]["run_id"], first_run["id"])
        self.assertEqual(saved_report["repeat_run"]["run_id"], repeat_run["id"])
        self.assertEqual(saved_report["run"]["plan_hash"], locked_plan["plan_hash"])
        self.assertEqual(saved_report["repeat_run"]["plan_hash"], locked_plan["plan_hash"])
        self.assertEqual(saved_report["run"]["data_sha256"], first_run["data_sha256"])
        self.assertEqual(saved_report["repeat_run"]["data_sha256"], repeat_run["data_sha256"])
        self.assertEqual(saved_report["run"]["metrics"]["test_rmse"], first_run["mean_test_rmse"])
        self.assertEqual(saved_report["repeat_run"]["metrics"]["test_rmse"], repeat_run["mean_test_rmse"])

        backup = self.client.post("/api/backups", headers=HEADERS)
        self.assertEqual(backup.status_code, 201, backup.text)
        downloaded = self.client.get(backup.json()["download_url"])
        self.assertEqual(downloaded.status_code, 200, downloaded.text)
        restored = self.client.post("/api/backups/restore", headers=HEADERS,
                                    files={"file": ("synthetic-reproduction.zip", downloaded.content,
                                                    "application/zip")})
        self.assertEqual(restored.status_code, 201, restored.text)
        restore_root = Path(restored.json()["restore_path"])
        self.restart_server(restore_root)
        restored_state = self.workflow(cycle_id)
        self.assertEqual(restored_state["artifacts"]["report"]["run"]["run_id"], first_run["id"])
        self.assertEqual(restored_state["artifacts"]["report"]["repeat_run"]["run_id"], repeat_run["id"])
        restored_runs = self.client.get(runs_url)
        self.assertEqual(restored_runs.status_code, 200, restored_runs.text)
        self.assertEqual({item["id"] for item in restored_runs.json()["runs"]},
                         {first_run["id"], repeat_run["id"]})
        manuscript = self.client.get(f"/api/research-cycles/{cycle_id}/manuscript")
        self.assertEqual(manuscript.status_code, 200, manuscript.text)
        markdown = manuscript.json()["markdown"]
        self.assertIn(first_run["id"], markdown)
        self.assertIn(repeat_run["id"], markdown)
        self.assertIn("first 4 shuffled rows", markdown)
        for seed_result in first_run["seed_results"]:
            self.assertIn(f"| {seed_result['seed']} | {seed_result['test_rmse']} | {seed_result['test_rmse']} |", markdown)


if __name__ == "__main__":
    unittest.main()
