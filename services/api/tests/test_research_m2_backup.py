"""M2 v7/v8 backup migration and private approval-data exclusion tests."""
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import storage
from app.main import app


HEADERS = {"X-EasyResearch": "1"}
OWNER = "d" * 64
PRIVATE_TEXT = "Synthetic approval preview must never enter a backup archive."
OPENALEX_KEY = "m2-synthetic-openalex-key-0123456789"
SOURCE_BYTES = b"%PDF-1.4\nsynthetic M2 backup source bytes\n%%EOF\n"


class ResearchM2BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="easyresearch-m2-backup-")
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"EASYRESEARCH_DATA_DIR": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.project = self.client.post("/api/projects", json={"name": "Synthetic M2 backup project"},
                                        headers=HEADERS).json()["id"]
        sha, size, key = storage.store_stream(io.BytesIO(SOURCE_BYTES))
        self.source_hash = sha
        self.source_path = storage.file_path(key)
        self.paper_id = "synthetic-paper-backup-m2"
        with storage.transaction() as con:
            con.execute("INSERT INTO files(id,sha256,size,storage_key) VALUES(?,?,?,?)",
                        ("synthetic-file-backup-m2", sha, size, key))
            con.execute("INSERT INTO papers(id,file_id,title,doi,page_count) VALUES(?,?,?,?,?)",
                        (self.paper_id, "synthetic-file-backup-m2", "Synthetic backup paper",
                         "10.5555/synthetic.backup", 1))
            con.execute("INSERT INTO project_papers(project_id,paper_id) VALUES(?,?)", (self.project, self.paper_id))
            con.execute("INSERT INTO pages(paper_id,page_index,label,text,status) VALUES(?,?,?,?,?)",
                        (self.paper_id, 0, "i", "Synthetic source page text.", "done"))
        cycle = self.client.post("/api/research-cycles", json={
            "topic": "Synthetic M2 backup cycle", "project_id": self.project,
            "operation_id": "backup-cycle-create",
        }, headers=HEADERS)
        self.assertEqual(cycle.status_code, 201, cycle.text)
        self.cycle_id = cycle.json()["cycle"]["id"]
        event = self.client.post(f"/api/research-cycles/{self.cycle_id}/events", json={
            "operation_id": "backup-cycle-event", "expected_revision": 0,
            "stage": "verification", "kind": "citation_check",
            "artifact": {"paper_id": self.paper_id, "source_hash": self.source_hash},
            "status": "recorded",
        }, headers=HEADERS)
        self.assertEqual(event.status_code, 200, event.text)

    def pending_approval(self):
        response = self.client.post("/api/research-approvals", json={
            "action": "claude_export",
            "payload": {"tool": "get_page_text", "data": {"text": PRIVATE_TEXT}},
            "owner": OWNER,
        }, headers=HEADERS)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["status"], "approval_required")
        return response.json()["request_id"]

    def create_backup_bytes(self):
        backup = self.client.post("/api/backups", headers=HEADERS)
        self.assertEqual(backup.status_code, 201, backup.text)
        result = self.client.get(backup.json()["download_url"])
        self.assertEqual(result.status_code, 200, result.text)
        return result.content

    def v7_archive_from_v8(self, archive):
        with zipfile.ZipFile(io.BytesIO(archive)) as source:
            entries = {name: source.read(name) for name in source.namelist()}
        database = Path(self.temp.name) / "synthetic-v7.sqlite3"
        database.write_bytes(entries["library.sqlite3"])
        with closing(sqlite3.connect(str(database))) as con:
            con.execute("PRAGMA foreign_keys=OFF")
            for table in ("experiment_plan_operations", "experiment_plans", "cycle_events",
                          "failure_ledger", "lessons", "research_cycles", "gate_policy"):
                con.execute("DROP TABLE " + table)
            con.execute("PRAGMA user_version=7")
            con.commit()
            self.assertEqual(storage.validate_schema_connection(con)["source_version"], 7)
        entries["library.sqlite3"] = database.read_bytes()
        manifest = json.loads(entries["manifest.json"])
        manifest["database_sha256"] = hashlib.sha256(entries["library.sqlite3"]).hexdigest()
        entries["manifest.json"] = json.dumps(manifest).encode("utf-8")
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as result:
            for name, contents in entries.items():
                result.writestr(name, contents)
        return output.getvalue()

    def restore(self, archive):
        return self.client.post("/api/backups/restore", headers=HEADERS,
                                files={"file": ("synthetic-backup.zip", archive, "application/zip")})

    def test_v8_round_trip_preserves_cycle_paper_hash_and_source_pdf(self):
        pending_id = self.pending_approval()
        self.assertEqual(self.client.put("/api/settings/openalex", json={"api_key": OPENALEX_KEY},
                                         headers=HEADERS).status_code, 200)
        live_database = storage.data_dir() / "library.sqlite3"
        live_database_hash = hashlib.sha256(live_database.read_bytes()).hexdigest()
        original_pdf_hash = hashlib.sha256(self.source_path.read_bytes()).hexdigest()
        self.assertEqual(original_pdf_hash, self.source_hash)

        archive = self.create_backup_bytes()
        archive_hash = hashlib.sha256(archive).hexdigest()
        with zipfile.ZipFile(io.BytesIO(archive)) as zf:
            self.assertIsNone(zf.testzip())
            for name in zf.namelist():
                contents = zf.read(name)
                self.assertNotIn(PRIVATE_TEXT.encode("utf-8"), contents, name)
                self.assertNotIn(OWNER.encode("utf-8"), contents, name)
                self.assertNotIn(OPENALEX_KEY.encode("utf-8"), contents, name)
            db = Path(self.temp.name) / "roundtrip.sqlite3"
            db.write_bytes(zf.read("library.sqlite3"))
        with closing(sqlite3.connect(str(db))) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 8)
            self.assertEqual(con.execute("SELECT count(*) FROM research_cycles").fetchone()[0], 1)
            cycle_row = con.execute("SELECT topic,revision FROM research_cycles WHERE id=?", (self.cycle_id,)).fetchone()
            self.assertEqual(cycle_row, ("Synthetic M2 backup cycle", 1))
            event_artifact = json.loads(con.execute("SELECT artifact_json FROM cycle_events WHERE cycle_id=?",
                                                    (self.cycle_id,)).fetchone()[0])
            self.assertEqual(event_artifact["source_hash"], self.source_hash)
            source = con.execute("SELECT f.sha256,f.storage_key FROM papers p JOIN files f ON f.id=p.file_id WHERE p.id=?",
                                 (self.paper_id,)).fetchone()
            self.assertEqual(source[0], self.source_hash)
            self.assertEqual(con.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name LIKE '%approval%'").fetchone()[0], 0)
        restored = self.restore(archive)
        self.assertEqual(restored.status_code, 201, restored.text)
        restored_root = Path(restored.json()["restore_path"])
        with closing(sqlite3.connect(str(restored_root / "library.sqlite3"))) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 8)
            self.assertEqual(con.execute("SELECT count(*) FROM cycle_events WHERE cycle_id=?", (self.cycle_id,)).fetchone()[0], 1)
            restored_source = con.execute("SELECT f.sha256,f.storage_key FROM papers p JOIN files f ON f.id=p.file_id WHERE p.id=?",
                                          (self.paper_id,)).fetchone()
            self.assertEqual(restored_source[0], self.source_hash)
            self.assertEqual((restored_root / restored_source[1]).read_bytes(), SOURCE_BYTES)
            self.assertEqual(con.execute("SELECT count(*) FROM gate_policy").fetchone()[0], 1)
        self.assertEqual(hashlib.sha256(self.source_path.read_bytes()).hexdigest(), original_pdf_hash)
        self.assertEqual(hashlib.sha256(live_database.read_bytes()).hexdigest(), live_database_hash)
        self.assertEqual(hashlib.sha256(archive).hexdigest(), archive_hash)
        self.assertEqual(self.client.get(f"/api/research-approvals/{pending_id}").json()["status"], "approval_required")

    def test_v7_backup_migrates_in_an_isolated_restore_and_keeps_originals(self):
        archive_v8 = self.create_backup_bytes()
        v7_archive = self.v7_archive_from_v8(archive_v8)
        archive_hash = hashlib.sha256(v7_archive).hexdigest()
        live_database = storage.data_dir() / "library.sqlite3"
        live_database_hash = hashlib.sha256(live_database.read_bytes()).hexdigest()
        original_pdf_hash = hashlib.sha256(self.source_path.read_bytes()).hexdigest()

        inspected = self.client.post("/api/backups/inspect", headers=HEADERS,
                                     files={"file": ("synthetic-v7.zip", v7_archive, "application/zip")})
        self.assertEqual(inspected.status_code, 200, inspected.text)
        self.assertEqual(inspected.json()["database_version"], 7)
        self.assertEqual(inspected.json()["target_database_version"], 8)
        self.assertTrue(inspected.json()["requires_migration"])

        restored = self.restore(v7_archive)
        self.assertEqual(restored.status_code, 201, restored.text)
        restored_root = Path(restored.json()["restore_path"])
        with closing(sqlite3.connect(str(restored_root / "library.sqlite3"))) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 8)
            self.assertEqual(con.execute("SELECT title FROM papers WHERE id=?", (self.paper_id,)).fetchone()[0],
                             "Synthetic backup paper")
            self.assertEqual(con.execute("SELECT count(*) FROM research_cycles").fetchone()[0], 0)
            source_hash, storage_key = con.execute(
                "SELECT f.sha256,f.storage_key FROM papers p JOIN files f ON f.id=p.file_id WHERE p.id=?",
                (self.paper_id,),
            ).fetchone()
            self.assertEqual(source_hash, self.source_hash)
            self.assertEqual(con.execute("SELECT library_export_consent FROM gate_policy WHERE singleton=1").fetchone()[0], 1)
        self.assertEqual(hashlib.sha256((restored_root / storage_key).read_bytes()).hexdigest(), self.source_hash)
        self.assertEqual(hashlib.sha256(self.source_path.read_bytes()).hexdigest(), original_pdf_hash)
        self.assertEqual(hashlib.sha256(live_database.read_bytes()).hexdigest(), live_database_hash)
        self.assertEqual(hashlib.sha256(v7_archive).hexdigest(), archive_hash)

    def test_v7_startup_migration_keeps_the_pre_migration_snapshot_and_pdf(self):
        v7_archive = self.v7_archive_from_v8(self.create_backup_bytes())
        archive_hash = hashlib.sha256(v7_archive).hexdigest()
        isolated = Path(self.temp.name) / "isolated-v7-workspace"
        with zipfile.ZipFile(io.BytesIO(v7_archive)) as zf:
            for name in zf.namelist():
                if name == "manifest.json":
                    continue
                target = isolated / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(name))
        original_database_hash = hashlib.sha256((isolated / "library.sqlite3").read_bytes()).hexdigest()
        original_pdf = isolated / "files" / self.source_hash[:2] / (self.source_hash + ".pdf")
        self.assertEqual(hashlib.sha256(original_pdf.read_bytes()).hexdigest(), self.source_hash)

        script = (
            "import json, sqlite3; from pathlib import Path; from app import storage; "
            "storage.init_db(); root=storage.data_dir(); "
            "con=sqlite3.connect(root/'library.sqlite3'); version=con.execute('PRAGMA user_version').fetchone()[0]; "
            "paper=con.execute('SELECT title FROM papers WHERE id=?', ('synthetic-paper-backup-m2',)).fetchone()[0]; con.close(); "
            "snapshots=list((root/'migration-backups').glob('*.sqlite3')); "
            "snap=sqlite3.connect(snapshots[0]); old=snap.execute('PRAGMA user_version').fetchone()[0]; "
            "old_paper=snap.execute('SELECT title FROM papers WHERE id=?', ('synthetic-paper-backup-m2',)).fetchone()[0]; snap.close(); "
            "print(json.dumps({'version':version,'paper':paper,'snapshot_count':len(snapshots),'snapshot_version':old,'snapshot_paper':old_paper}))"
        )
        env = os.environ.copy()
        env["EASYRESEARCH_DATA_DIR"] = str(isolated)
        result = subprocess.run([sys.executable, "-B", "-c", script],
                                cwd=str(Path(__file__).resolve().parents[1]), env=env,
                                text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        status = json.loads(result.stdout)
        self.assertEqual(status, {"version": 8, "paper": "Synthetic backup paper", "snapshot_count": 1,
                                  "snapshot_version": 7, "snapshot_paper": "Synthetic backup paper"})
        self.assertNotEqual(hashlib.sha256((isolated / "library.sqlite3").read_bytes()).hexdigest(),
                            original_database_hash)
        self.assertEqual(hashlib.sha256(original_pdf.read_bytes()).hexdigest(), self.source_hash)
        self.assertEqual(hashlib.sha256(v7_archive).hexdigest(), archive_hash)


if __name__ == "__main__":
    unittest.main()
