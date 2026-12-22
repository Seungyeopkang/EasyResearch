"""Offline checks for the research benchmark scorers and answer-leak guards (no network, no Claude)."""

import json
import random
import sys
import unittest
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BENCH))
import citation  # noqa: E402
import literature  # noqa: E402
import verifier  # noqa: E402


def item(item_id, kind):
    return {"item_id": item_id, "type": kind, "expected_verdict": "valid" if kind == "valid" else "invalid"}


class CitationScoreTests(unittest.TestCase):
    def test_score_counts_detection_and_false_alarms(self):
        items = [item("A", "valid"), item("B", "valid"), item("C", "wrong_page"), item("D", "overclaim")]
        result = citation.score(items, {"A": "valid", "B": "invalid", "C": "invalid", "D": "valid"})
        self.assertEqual(result["confusion"], {"tp": 1, "fp": 1, "fn": 1, "tn": 1})
        self.assertEqual(result["invalid_detection"]["recall"], 0.5)
        self.assertEqual(result["false_alarm_rate_on_valid"], 0.5)
        self.assertEqual(result["by_type"]["overclaim"], {"correct": 0, "total": 1})

    def test_packet_leak_guard_rejects_labels(self):
        clean = {"item_id": "C001", "claim": "x", "quote": "x", "cited_page_text": "x"}
        citation.check_no_leak(clean)
        with self.assertRaises(RuntimeError):
            citation.check_no_leak({**clean, "type": "valid"})
        with self.assertRaises(RuntimeError):
            citation.check_no_leak({**clean, "claim": "an overclaim example"})

    def test_altered_number_changes_a_non_year_number(self):
        sentence = "In 2021 the model reached 88.15 accuracy on 24 tasks."
        for seed in range(20):
            altered = citation.alter_number(sentence, random.Random(seed))
            self.assertNotEqual(altered, sentence)
            self.assertIn("2021", altered)

    def test_baseline_only_checks_the_quote_on_the_page(self):
        packet = {"quote": "Rank 8 works well.", "claim": "Rank 8 always wins.", "cited_page_text": "x Rank 8 works well. y"}
        self.assertEqual(citation.baseline(packet), "valid")
        self.assertEqual(citation.baseline({**packet, "cited_page_text": "other"}), "invalid")


class VerifierTests(unittest.TestCase):
    def setUp(self):
        self.card = json.loads((BENCH / "verifier" / "base_cards.json").read_text(encoding="utf-8"))[0]

    def test_each_defect_changes_only_its_field_group(self):
        for defect in verifier.DEFECTS:
            flawed = verifier.inject(self.card, defect)
            self.assertNotEqual(flawed, self.card, defect)
            self.assertEqual(flawed["evidence"], self.card["evidence"], "evidence bundle must stay the same")

    def test_packet_has_no_answer_fields(self):
        key = json.loads((BENCH / "verifier" / "answer_key.json").read_text(encoding="utf-8"))
        for entry in key["items"]:
            verifier.check_no_leak(verifier.packet(entry))

    def test_paired_scoring_uses_severity(self):
        base = {"item_id": "V-base", "base_card": "V", "defect": "none", "target_criterion": None}
        flawed = {"item_id": "V-unfa", "base_card": "V", "defect": "unfalsifiable", "target_criterion": "C5"}

        def output(c5, rec):
            return {"criteria": [{"id": cid, "result": c5 if cid == "C5" else "needs_revision", "rationale": ""}
                                 for cid in verifier.CRITERIA], "recommendation": rec}
        summary = verifier.summarize([base, flawed], {"V-base": output("needs_revision", "needs_revision"),
                                                      "V-unfa": output("fail", "fail")})
        self.assertEqual(summary["paired_target_detection_rate"], 1.0)
        self.assertEqual(summary["flawed_recommendation_fail_rate"], 1.0)
        self.assertEqual(summary["base_pass_rate"], 0.0)


class LiteratureTests(unittest.TestCase):
    def test_score_precision_and_core_recall(self):
        survey = {"references": ["W1", "W2", "W3"], "core": ["W1"] + [f"C{i}" for i in range(19)]}
        result = literature.score(["W1", "W2", "X"], survey)
        self.assertEqual(result["precision_at_20"], 0.1)
        self.assertEqual(result["core_recall_at_20"], 0.05)

    def test_topics_do_not_name_their_survey(self):
        for survey in json.loads((BENCH / "literature" / "surveys.json").read_text(encoding="utf-8")):
            self.assertNotIn(survey["title"].casefold(), survey["topic"].casefold())


if __name__ == "__main__":
    unittest.main()
