import json
import unittest

from app.engine.executor import (
    FLOW_SAFE_REWRITE_CATEGORIES,
    flow_safe_rewrite_audit,
    parse_flow_safe_rewrites,
)


class FlowSafeRewriteTests(unittest.TestCase):
    def test_audit_contains_catalog_observed_error_and_original_prompt(self):
        text = flow_safe_rewrite_audit({
            24: ("Taylor Swift in a dangerous fight",
                 "PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED"),
        })

        self.assertGreaterEqual(len(FLOW_SAFE_REWRITE_CATEGORIES), 15)
        self.assertIn("Trẻ em", text)
        self.assertIn("Người thật", text)
        self.assertIn("Bạo lực", text)
        self.assertIn("PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED", text)
        self.assertIn("[FLOW_ID 24]", text)
        self.assertIn("Taylor Swift in a dangerous fight", text)

    def test_parser_accepts_json_lines_and_preserves_global_numbers(self):
        content = "\n".join([
            json.dumps({"number": 24, "prompt": "fictional adult in a calm scene"}),
            json.dumps({"number": 81, "prompt": "abstract nonviolent tension"}),
        ])

        result = parse_flow_safe_rewrites(content, {24, 81})

        self.assertEqual(set(result), {24, 81})
        self.assertIn("fictional adult", result[24])

    def test_parser_rejects_missing_extra_duplicate_or_empty_rows(self):
        bad_values = [
            '{"number": 24, "prompt": "safe"}',
            ('{"number": 24, "prompt": "safe"}\n'
             '{"number": 24, "prompt": "again"}'),
            '{"number": 24, "prompt": ""}',
            '{"number": 999, "prompt": "safe"}',
        ]
        for content in bad_values:
            with self.subTest(content=content):
                with self.assertRaises(RuntimeError):
                    parse_flow_safe_rewrites(content, {24, 81})


if __name__ == "__main__":
    unittest.main()
