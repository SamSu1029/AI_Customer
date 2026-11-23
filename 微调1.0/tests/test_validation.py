"""仅测试校验与评分；不调用模型，不代表模型评测成绩。"""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trading_support_ft.evaluate import score_evaluation, score_reply
from trading_support_ft.validation import load_validator


class StructureValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.validator = load_validator()
        with (ROOT / "data/raw/development_probe.jsonl").open(encoding="utf-8") as file:
            cls.sample = json.loads(next(file))
        cls.target = cls.sample["target"]

    def score(self, prediction):
        return score_reply(json.dumps(prediction), self.target, self.validator)

    def test_valid_reference(self):
        result = self.score(self.target)
        self.assertTrue(result["schema_valid"])
        self.assertTrue(result["exact_match"])

    def test_missing_required_field(self):
        prediction = copy.deepcopy(self.target)
        del prediction["route"]
        result = self.score(prediction)
        self.assertTrue(result["json_parse_success"])
        self.assertFalse(result["schema_valid"])
        self.assertTrue(result["validation_errors"])

    def test_wrong_type_and_extra_field(self):
        for mutate in (
            lambda value: value["route"].update(needs_clarification="false"),
            lambda value: value.update(invented_field=True),
            lambda value: value.update(base_revision=True),
        ):
            prediction = copy.deepcopy(self.target)
            mutate(prediction)
            self.assertFalse(self.score(prediction)["schema_valid"])

    def test_invalid_json_and_duplicate_keys(self):
        for raw in ('not JSON', '{"x": NaN}', '{"x": 1, "x": 2}'):
            with self.subTest(raw=raw):
                result = score_reply(raw, self.target, self.validator)
                self.assertFalse(result["json_parse_success"])
                self.assertFalse(result["schema_valid"])

    def test_valid_json_wrong_root(self):
        for prediction in ([], None, 1):
            result = self.score(prediction)
            self.assertTrue(result["json_parse_success"])
            self.assertFalse(result["schema_valid"])

    def test_structure_does_not_prove_business_correctness(self):
        prediction = copy.deepcopy(self.target)
        prediction["route"]["entities"]["order_id"] = "ord_wrong_999"
        result = self.score(prediction)
        self.assertTrue(result["schema_valid"])
        self.assertFalse(result["exact_match"])

    def test_aggregate_and_completeness(self):
        records = [
            {"id": "ok", "raw_reply": json.dumps(self.target)},
            {"id": "missing", "raw_reply": '{"intent":"TRADE"}'},
            {"id": "invalid", "raw_reply": 'not JSON'},
        ]
        dataset = [{"id": row["id"], "target": self.target} for row in records]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic_check.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
            metrics = score_evaluation(path, dataset)
            self.assertEqual(metrics["total"], 3)
            self.assertEqual(metrics["json_parse_success_count"], 2)
            self.assertEqual(metrics["schema_valid_count"], 1)
            self.assertEqual(metrics["exact_match_count"], 1)
            self.assertEqual(len(metrics["results"]), 3)
            with self.assertRaises(ValueError):
                score_evaluation(path, dataset[:2])

    def test_existing_targets_and_embedded_schema(self):
        for name in ("train", "validation", "development_probe"):
            with (ROOT / f"data/raw/{name}.jsonl").open(encoding="utf-8") as file:
                for line in file:
                    sample = json.loads(line)
                    self.assertTrue(self.validator.is_valid(sample["target"]), sample["id"])
                    payload = json.loads(sample["model_messages"][1]["content"])
                    self.assertEqual(payload["output_schema"], self.validator.schema, sample["id"])


if __name__ == "__main__":
    unittest.main()
