"""Persistent local manuscript edit drafts and backup compatibility."""

import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
import sys
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.main import app


HEADERS = {"X-EasyResearch": "1"}


class ResearchManuscriptDraftTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="easyresearch-manuscript-draft-")
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"EASYRESEARCH_DATA_DIR": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.close_client)
        created = self.client.post("/api/research-cycles", json={
            "topic": "Synthetic manuscript draft cycle",
            "operation_id": "manuscript-draft-cycle",
        }, headers=HEADERS)
        self.assertEqual(created.status_code, 201, created.text)
        self.cycle_id = created.json()["cycle"]["id"]
        self.url = f"/api/research-cycles/{self.cycle_id}/manuscript/draft"

    def close_client(self):
        self.client.__exit__(None, None, None)

    def restart_server(self, data_dir=None):
        self.client.__exit__(None, None, None)
        if data_dir is not None:
            os.environ["EASYRESEARCH_DATA_DIR"] = str(data_dir)
        self.client = TestClient(app)
        self.client.__enter__()

    def save(self, markdown, expected_revision, source_revision=0):
        return self.client.put(self.url, headers=HEADERS, json={
            "markdown": markdown,
            "expected_revision": expected_revision,
            "source_revision": source_revision,
        })

    def backup_bytes(self):
        response = self.client.post("/api/backups", headers=HEADERS)
        self.assertEqual(response.status_code, 201, response.text)
        downloaded = self.client.get(response.json()["download_url"])
        self.assertEqual(downloaded.status_code, 200, downloaded.text)
        with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
            self.assertIsNone(archive.testzip())
        return downloaded.content

    def test_draft_conflicts_preserve_latest_edit_and_survive_reopen_and_restore(self):
        opened = self.client.get(self.url)
        self.assertEqual(opened.status_code, 200, opened.text)
        self.assertIsNone(opened.json()["draft"])

        first_text = "# Synthetic draft\n\nFirst saved paragraph."
        first = self.save(first_text, expected_revision=0)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["draft"]["markdown"], first_text)
        self.assertEqual(first.json()["draft"]["revision"], 1)

        second_text = "# Synthetic draft\n\nUpdated paragraph from the newer editor."
        second = self.save(second_text, expected_revision=1)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["draft"]["revision"], 2)

        stale_text = "# Synthetic draft\n\nStale editor must not overwrite this."
        stale = self.save(stale_text, expected_revision=1)
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual(stale.json()["detail"]["current_draft"]["markdown"], second_text)
        self.assertEqual(self.client.get(self.url).json()["draft"]["markdown"], second_text)

        self.restart_server()
        reopened = self.client.get(self.url)
        self.assertEqual(reopened.status_code, 200, reopened.text)
        self.assertEqual(reopened.json()["draft"]["markdown"], second_text)
        self.assertEqual(reopened.json()["draft"]["revision"], 2)

        archive = self.backup_bytes()
        restored = self.client.post("/api/backups/restore", headers=HEADERS,
                                    files={"file": ("synthetic-manuscript-draft.zip", archive,
                                                    "application/zip")})
        self.assertEqual(restored.status_code, 201, restored.text)
        restored_root = Path(restored.json()["restore_path"])
        self.restart_server(restored_root)
        restored_draft = self.client.get(self.url)
        self.assertEqual(restored_draft.status_code, 200, restored_draft.text)
        self.assertEqual(restored_draft.json()["draft"]["markdown"], second_text)
        self.assertEqual(restored_draft.json()["draft"]["revision"], 2)


if __name__ == "__main__":
    unittest.main()
