"""Codex proposals need the hash of the preview the user saw, like other outward sends."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from app.main import app
from app import experiment_runner


class CodexPreviewGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"EASYRESEARCH_DATA_DIR": self.temp.name})
        self.env.start()
        self.client = TestClient(app)
        self.client.__enter__()
        self.headers = {"X-EasyResearch": "1"}
        response = self.client.post("/api/projects", json={"name": "codex gate"}, headers=self.headers)
        self.assertLess(response.status_code, 300, response.text)
        self.project = response.json()["id"]
        self.sent = []
        self.provider = patch.object(experiment_runner, "codex_cli_proposal", side_effect=self._fake_provider)
        self.provider.start()

    def tearDown(self):
        self.provider.stop()
        self.client.__exit__(None, None, None)
        self.env.stop()
        self.temp.cleanup()

    def _fake_provider(self, prompt):
        self.sent.append(prompt)
        return "proposal text"

    def body(self, prompt="small CPU experiment", **extra):
        return {"project_id": self.project, "prompt": prompt, "user_requested": True, **extra}

    def test_send_without_preview_hash_is_refused_and_nothing_is_sent(self):
        response = self.client.post("/api/experiments/codex-proposal", json=self.body(), headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.sent, [])

    def test_hash_for_different_text_is_refused(self):
        preview = self.client.post("/api/experiments/codex-proposal/preview", json=self.body("shown text"), headers=self.headers).json()
        response = self.client.post("/api/experiments/codex-proposal",
                                    json=self.body("changed text", preview_hash=preview["preview_hash"]), headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.sent, [])

    def test_preview_shows_exact_text_and_matching_hash_sends_once(self):
        preview = self.client.post("/api/experiments/codex-proposal/preview", json=self.body(), headers=self.headers)
        self.assertEqual(preview.status_code, 200)
        data = preview.json()
        self.assertTrue(data["external_send"])
        self.assertEqual(data["sent_text"], "small CPU experiment")
        response = self.client.post("/api/experiments/codex-proposal",
                                    json=self.body(preview_hash=data["preview_hash"]), headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "proposed")
        self.assertEqual(self.sent, ["small CPU experiment"])

    def test_not_requested_still_sends_nothing(self):
        response = self.client.post("/api/experiments/codex-proposal",
                                    json=self.body(user_requested=False), headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "not_requested")
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
