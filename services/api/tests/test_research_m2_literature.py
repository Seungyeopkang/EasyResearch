"""M2 local quote verification and approved literature adapter tests."""
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import scholarly, storage
from app.main import app


OWNER = "c" * 64
OWNER_HEADERS = {"X-EasyResearch": "1"}
SYNTHETIC_OPENALEX = json.dumps({
    "results": [
        {"id": "https://openalex.org/W901", "display_name": "Synthetic related result",
         "publication_year": 2025, "doi": None, "authorships": [],
         "abstract_inverted_index": None, "best_oa_location": None}
    ]
}).encode("utf-8")


class ResearchM2LiteratureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="easyresearch-m2-literature-")
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"EASYRESEARCH_DATA_DIR": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.close_client)
        self.provider_calls = []
        self.provider_responses = []
        scholarly.clear_openalex_cache()
        scholarly._budget = None
        self.get_patch = patch.object(scholarly, "_get", side_effect=self.fake_get)
        self.get_patch.start()
        self.addCleanup(self.get_patch.stop)
        self.paper_id, self.pdf_path, self.pdf_hash = self.make_paper_with_pages()

    def tearDown(self):
        scholarly.clear_openalex_cache()
        scholarly._budget = None

    def close_client(self):
        self.client.__exit__(None, None, None)

    def fake_get(self, source, url, headers=None, *, allow_redirects=True):
        self.provider_calls.append({"source": source, "url": url, "headers": headers,
                                    "allow_redirects": allow_redirects})
        body = self.provider_responses.pop(0) if self.provider_responses else SYNTHETIC_OPENALEX
        if isinstance(body, BaseException):
            raise body
        if source == "openalex":
            scholarly._record_budget({
            "X-RateLimit-Remaining-USD": "0.77",
            "X-RateLimit-Limit-USD": "1.00",
            "X-RateLimit-Credits-Used": "23",
            }, bool(headers and "Authorization" in headers))
        return body

    def make_paper_with_pages(self):
        pdf_data = b"%PDF-1.4\nsynthetic original source bytes\n%%EOF\n"
        sha, size, key = storage.store_stream(io.BytesIO(pdf_data))
        paper_id = "synthetic-paper-m2"
        page_texts = [
            ("A", "Introduction. The method improves the precision of the result."),
            ("iii", "Repeated phrase occurs here. Repeated phrase occurs there.\nA normalized   phrase on this page."),
            ("17", "Neighbor page contains the unique adjacent finding."),
            ("18", ""),
            ("19", ""),
        ]
        with storage.transaction() as con:
            con.execute("INSERT INTO files(id,sha256,size,storage_key) VALUES(?,?,?,?)",
                        ("synthetic-file-m2", sha, size, key))
            con.execute("INSERT INTO papers(id,file_id,title,page_count) VALUES(?,?,?,?)",
                        (paper_id, "synthetic-file-m2", "Synthetic citation fixture", len(page_texts)))
            con.executemany("INSERT INTO pages(paper_id,page_index,label,text,status) VALUES(?,?,?,?,?)",
                            [(paper_id, index, label, text, "done" if text else "image_only")
                             for index, (label, text) in enumerate(page_texts)])
            con.execute("INSERT INTO page_extraction_details(paper_id,page_index,parser_version,warning_json,image_count) VALUES(?,?,?,?,?)",
                        (paper_id, 1, "synthetic-parser", "[]", 0))
            con.execute("INSERT INTO evidence(id,paper_id,page_index,quote,note,status) VALUES(?,?,?,?,?,?)",
                        ("synthetic-evidence-m2", paper_id, 1, "Repeated phrase", "preserve this note", "verified"))
            con.execute("INSERT INTO evidence_provenance(evidence_id,capture_method,original_checked,file_sha256) VALUES(?,?,?,?)",
                        ("synthetic-evidence-m2", "synthetic_original", 1, sha))
            con.execute("INSERT INTO evidence_revisions(evidence_id,page_index,quote,note,prefix,suffix,status) VALUES(?,?,?,?,?,?,?)",
                        ("synthetic-evidence-m2", 1, "Repeated phrase", "prior revision", "", "", "verified"))
            con.execute("INSERT INTO revision_provenance(revision_id,capture_method,original_checked,file_sha256) VALUES(?,?,?,?)",
                        (1, "synthetic_original", 1, sha))
            con.execute("INSERT INTO jobs(id,kind,target_id,status) VALUES(?,?,?,?)",
                        ("synthetic-ocr-job-m2", "ocr", paper_id, "completed"))
            con.execute("INSERT INTO ocr_pages(job_id,paper_id,page_index,text,language,source,status) VALUES(?,?,?,?,?,?,?)",
                        ("synthetic-ocr-job-m2", paper_id, 1, "OCR copy", "eng", "synthetic", "completed"))
        path = storage.file_path(key)
        self.assertEqual(path.read_bytes(), pdf_data)
        return paper_id, path, sha

    def snapshot_source_rows(self):
        tables = ("files", "papers", "pages", "page_extraction_details", "evidence", "evidence_provenance",
                  "evidence_revisions", "revision_provenance", "ocr_pages")
        result = {}
        with storage.transaction() as con:
            for table in tables:
                if table == "files":
                    where, value = "id=?", "synthetic-file-m2"
                elif table == "papers":
                    where, value = "id=?", self.paper_id
                elif table in {"pages", "page_extraction_details", "ocr_pages"}:
                    where, value = "paper_id=?", self.paper_id
                elif table == "evidence":
                    where, value = "id=?", "synthetic-evidence-m2"
                elif table == "revision_provenance":
                    where, value = "revision_id IN (SELECT id FROM evidence_revisions WHERE evidence_id=?)", "synthetic-evidence-m2"
                else:
                    where, value = "evidence_id=?", "synthetic-evidence-m2"
                result[table] = [tuple(row) for row in con.execute(f"SELECT * FROM {table} WHERE {where}", (value,))]
        return result

    def verify(self, page, quote):
        return self.client.post("/api/research-literature/verify-quote",
                                json={"paper_id": self.paper_id, "page": page, "quote": quote},
                                headers=OWNER_HEADERS)

    def test_quote_verifier_uses_physical_pages_and_returns_real_locations_without_mutation(self):
        before_rows = self.snapshot_source_rows()
        before_hash = hashlib.sha256(self.pdf_path.read_bytes()).hexdigest()

        ambiguous = self.verify(2, "Repeated phrase")
        self.assertEqual(ambiguous.status_code, 200, ambiguous.text)
        result = ambiguous.json()
        self.assertEqual(result["requested_page"], 2)
        self.assertEqual(result["status"], "ambiguous")
        self.assertEqual(result["source_sha256"], self.pdf_hash)
        self.assertFalse(result["fallback_used"])
        self.assertEqual([match["page"] for match in result["matches"]], [2, 2])
        self.assertNotIn("Repeated phrase", ambiguous.text)
        self.assertNotIn("Repeated phrase occurs", ambiguous.text)

        normalized = self.verify(2, "normalized phrase")
        self.assertEqual(normalized.status_code, 200, normalized.text)
        self.assertEqual(normalized.json()["status"], "normalized")
        self.assertEqual(normalized.json()["source_sha256"], self.pdf_hash)
        self.assertFalse(normalized.json()["fallback_used"])
        self.assertEqual(normalized.json()["matches"][0]["page"], 2)

        adjacent = self.verify(2, "unique adjacent finding")
        self.assertEqual(adjacent.status_code, 200, adjacent.text)
        self.assertEqual(adjacent.json()["status"], "exact")
        self.assertEqual(adjacent.json()["source_sha256"], self.pdf_hash)
        self.assertTrue(adjacent.json()["fallback_used"])
        selected = adjacent.json()["matches"][0]
        self.assertEqual(selected["page"], 3, "page is a 1-based physical PDF page, not printed label 17")
        self.assertEqual(selected["start"], len("Neighbor page contains the "))
        self.assertEqual(selected["end"] - selected["start"], len("unique adjacent finding"))

        missing = self.verify(2, "a phrase absent from all three pages")
        self.assertEqual(missing.status_code, 200, missing.text)
        self.assertEqual(missing.json()["status"], "not_found")
        unavailable = self.verify(5, "text on an image-only page")
        self.assertEqual(unavailable.status_code, 200, unavailable.text)
        self.assertEqual(unavailable.json()["status"], "unavailable")
        self.assertEqual(unavailable.json()["matches"], [])

        with self.subTest("source rows and original PDF remain unchanged"):
            self.assertEqual(self.snapshot_source_rows(), before_rows)
            self.assertEqual(hashlib.sha256(self.pdf_path.read_bytes()).hexdigest(), before_hash)
            self.assertEqual(before_hash, self.pdf_hash)

    def test_unknown_physical_page_is_rejected_and_requests_are_local(self):
        response = self.verify(6, "not present")
        self.assertIn(response.status_code, (404, 422), response.text)
        self.assertEqual(self.provider_calls, [], "local quote verification must not contact OpenAlex")

    def approval(self, action, payload):
        response = self.client.post("/api/research-approvals", json={
            "action": action, "payload": payload, "owner": OWNER,
        }, headers=OWNER_HEADERS)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["request_id"]

    def approve_and_redeem(self, request_id):
        preview = self.client.get(f"/api/research-approvals/{request_id}").json()
        approved = self.client.post(
            f"/api/research-approvals/{request_id}/decision",
            json={"hash": preview["hash"], "decision": "approve"}, headers=OWNER_HEADERS,
        )
        self.assertEqual(approved.status_code, 200, approved.text)
        return self.client.post(f"/api/research-approvals/{request_id}/redeem",
                                json={"owner": OWNER}, headers=OWNER_HEADERS), preview

    def test_related_references_return_most_cited_metadata_from_one_previewed_request(self):
        self.provider_responses.append(json.dumps({"results": [
            {"id": "https://openalex.org/W901", "display_name": "Foundational work", "publication_year": 2017,
             "cited_by_count": 9000},
            {"id": "https://openalex.org/W902", "display_name": "Later work", "publication_year": 2019,
             "cited_by_count": 40},
        ]}).encode("utf-8"))
        request_id = self.approval("get_related", {
            "work_id": "W900", "direction": "references", "limit": 2,
        })
        self.assertEqual(self.provider_calls, [])
        response, preview = self.approve_and_redeem(request_id)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "approved")
        data = response.json()["data"]
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["direction"], "references")
        self.assertEqual([item["id"] for item in data["results"]], ["W901", "W902"])
        self.assertEqual(data["results"][0]["title"], "Foundational work")
        self.assertEqual(data["results"][0]["year"], 2017)
        self.assertTrue(all(item["evidence_level"] == "bibliographic_metadata" for item in data["results"]))
        self.assertEqual(len(self.provider_calls), 1, "metadata must come from the single previewed request")
        self.assertEqual(self.provider_calls[0]["url"], preview["destination"])
        self.assertFalse(self.provider_calls[0]["allow_redirects"])
        url = urlparse(self.provider_calls[0]["url"])
        self.assertEqual(url.path, "/works")
        self.assertEqual(parse_qs(url.query)["filter"], ["cited_by:W900"])
        self.assertEqual(parse_qs(url.query)["sort"], ["cited_by_count:desc"])

    def test_related_cited_by_uses_openalex_cites_filter_and_preserves_provenance(self):
        request_id = self.approval("get_related", {
            "work_id": "W900", "direction": "cited_by", "limit": 1,
        })
        response, preview = self.approve_and_redeem(request_id)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertEqual(data["direction"], "cited_by")
        item = data["results"][0]
        self.assertEqual(item["id"], "W901")
        self.assertEqual(item["source_id"], "https://openalex.org/W901")
        self.assertEqual(item["evidence_level"], "bibliographic_metadata")
        parsed = urlparse(preview["destination"])
        self.assertEqual(parsed.path, "/works")
        self.assertEqual(parse_qs(parsed.query), {"filter": ["cites:W900"], "per-page": ["1"]})
        self.assertEqual(self.provider_calls[0]["url"], preview["destination"])
        self.assertFalse(self.provider_calls[0]["allow_redirects"])


if __name__ == "__main__":
    unittest.main()
