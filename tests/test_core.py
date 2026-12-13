import unittest
from unittest.mock import AsyncMock, patch

import pandas as pd
from fastapi.testclient import TestClient

import main
from preprocessing import apply_preprocessing, suggest_actions
from schema import infer_feature_type


class SchemaAndPreprocessingTests(unittest.TestCase):
    def test_identifier_and_small_mixed_numeric_column_are_not_misclassified(self):
        ids = pd.Series([1001, 1002, 1003])
        mixed = pd.Series(["2", "200", "two hundred"], dtype=object)

        self.assertEqual(infer_feature_type(ids, "Product ID"), "identifier")
        self.assertEqual(infer_feature_type(mixed, "Quantity"), "mixed_numeric")

        suggestions = {item["column"]: item for item in suggest_actions(
            pd.DataFrame({"Product ID": ids, "Quantity": mixed})
        )["columns"]}
        self.assertNotIn("scale", suggestions["Product ID"])
        self.assertNotIn("encode", suggestions["Quantity"])
        self.assertIn("note", suggestions["Quantity"])

    def test_trimmed_values_are_used_for_profiling_and_encoding(self):
        df = pd.DataFrame({"Name": [" Alpha", "Alpha ", "Alpha", "Alpha", "Alpha", "Alpha"]})
        suggestions = suggest_actions(df)["columns"]
        self.assertEqual(suggestions[0]["encode"], "onehot")

        out, log = apply_preprocessing(df, {"drop_duplicates": False, "columns": {"Name": {"encode": "onehot"}}})
        self.assertEqual(list(out.columns), ["Name_Alpha"])
        self.assertIn("whitespace trimmed", log[0])

    def test_reader_detects_semicolon_and_legacy_encoding(self):
        raw = "name;value\ncafé;2\n".encode("cp1252")
        df = main._read_any("legacy.csv", raw)
        self.assertEqual(list(df.columns), ["name", "value"])
        self.assertEqual(df.loc[0, "name"], "café")

    def test_mixed_numeric_only_counts_number_words_and_catches_high_ratio(self):
        high_ratio = pd.Series([str(i) for i in range(19)] + ["two hundred"], dtype=object)
        self.assertEqual(infer_feature_type(high_ratio, "Quantity"), "mixed_numeric")

        word_heavy = pd.Series(["100", "two hundred", "three hundred", "four hundred"], dtype="string")
        self.assertEqual(infer_feature_type(word_heavy, "Quantity"), "mixed_numeric")

        df = pd.DataFrame({
            "Quantity": pd.Series(["300", "two hundred", "100", "two hundred", "Phase one", None], dtype="string")
        })
        sugg = suggest_actions(df)["columns"][0]
        self.assertEqual(sugg["feature_type"], "mixed_numeric")
        self.assertEqual(sugg["number_word_count"], 2)
        self.assertEqual(
            [{"original": p["original"], "converted": p["converted"]} for p in sugg["number_word_preview"]],
            [{"original": "two hundred", "converted": 200}],
        )

    def test_mixed_numeric_apply_handles_string_dtype_and_unapproved_guards(self):
        df = pd.DataFrame({
            "Quantity": pd.Series(["10", "two hundred", "invalid", None, "20"], dtype="string")
        })

        # Unapproved median/keep should skip safely without raising TypeError
        unapproved_out, unapproved_log = apply_preprocessing(df, {
            "drop_duplicates": False,
            "columns": {"Quantity": {"missing_strategy": "median", "outlier_action": "keep"}},
        })
        self.assertEqual(unapproved_out["Quantity"].isna().sum(), 1)
        self.assertTrue(any("Median fill skipped" in line for line in unapproved_log))

        # Approved conversion + median + scaling works end-to-end even on StringDtype
        approved_out, approved_log = apply_preprocessing(df, {
            "drop_duplicates": False,
            "columns": {
                "Quantity": {
                    "normalize_number_words": True,
                    "missing_strategy": "median",
                    "outlier_action": "winsorize",
                    "scale": "none",
                }
            },
        })
        self.assertTrue(pd.api.types.is_numeric_dtype(approved_out["Quantity"]))
        self.assertEqual(int(approved_out["Quantity"].isna().sum()), 0)
        self.assertTrue(any("1 number words converted" in line for line in approved_log))
        self.assertTrue(any("1 non-numeric values converted to NaN" in line for line in approved_log))


class ApiWorkflowTests(unittest.TestCase):
    def test_join_can_be_downloaded_before_preprocessing(self):
        left = b"id,value_a\n1,10\n2,20\n"
        right = b"id,value_b\n1,100\n2,200\n"
        with patch.object(main.storage, "upload_file", new=AsyncMock(return_value=None)):
            with TestClient(main.app) as client:
                upload = client.post("/api/upload", files=[
                    ("files", ("left.csv", left, "text/csv")),
                    ("files", ("right.csv", right, "text/csv")),
                ])
                self.assertEqual(upload.status_code, 200)
                session_id = upload.json()["session_id"]

                merge = client.post(f"/api/merge/{session_id}", json={
                    "operation": "join", "file_a": "left.csv", "file_b": "right.csv",
                    "column_a": "id", "column_b": "id", "how": "inner",
                    "new_name": "joined.csv",
                })
                self.assertEqual(merge.status_code, 200)

                preview = client.get(f"/api/preview/{session_id}/joined.csv")
                self.assertEqual(preview.status_code, 200)
                self.assertEqual(preview.json()["preview_rows"], 2)
                self.assertEqual(preview.json()["rows"][0], {"id": 1, "value_a": 10, "value_b": 100})

                merged_download = client.get(f"/api/download-merged/{session_id}/joined.csv")
                self.assertEqual(merged_download.status_code, 200)
                self.assertIn('filename="joined.csv"', merged_download.headers["content-disposition"])
                self.assertEqual(
                    merged_download.text.splitlines(),
                    ["id,value_a,value_b", "1,10,100", "2,20,200"],
                )

                suggestions = client.get(f"/api/preprocess-suggestions/{session_id}/joined.csv")
                self.assertEqual(suggestions.status_code, 200)
                processed = client.post(f"/api/preprocess/{session_id}/joined.csv", json={
                    "drop_duplicates": False, "columns": {},
                })
                self.assertEqual(processed.status_code, 200)
                cleaned = client.get(f"/api/download/{session_id}/joined.csv")
                self.assertEqual(cleaned.status_code, 200)
                self.assertIn('filename="joined_cleaned.csv"', cleaned.headers["content-disposition"])

    def test_single_file_can_proceed_without_a_merge(self):
        with patch.object(main.storage, "upload_file", new=AsyncMock(return_value=None)):
            with TestClient(main.app) as client:
                upload = client.post("/api/upload", files=[
                    ("files", ("one.csv", b"id,value\n1,2\n", "text/csv")),
                ])
                self.assertEqual(upload.status_code, 200)
                session_id = upload.json()["session_id"]
                suggestions = client.get(f"/api/preprocess-suggestions/{session_id}/one.csv")
                self.assertEqual(suggestions.status_code, 200)


class LoggingSummaryTests(unittest.TestCase):
    def test_logs_summarize_payload_without_logging_cell_values(self):
        request = main._request_summary(
            b'{"operation":"join","column_a":"private-col","how":"inner"}',
            "application/json",
        )
        response = main._response_summary(b'{"status":"ok","filename":"private.csv","rows":4,"cols":2}')

        self.assertIn('"operation": "join"', request)
        self.assertNotIn("private-col", request)
        self.assertIn('"rows": 4', response)
        self.assertNotIn("private.csv", response)

    def test_middleware_logs_correlated_request_and_response(self):
        with TestClient(main.app) as client:
            with self.assertLogs("dag_mile", level="INFO") as captured:
                result = client.get("/api/health")
        self.assertEqual(result.status_code, 200)
        inbound = next(line for line in captured.output if "HTTP IN" in line)
        outbound = next(line for line in captured.output if "HTTP OUT" in line)
        self.assertIn("path=/api/health", inbound)
        self.assertIn("status=200", outbound)
        self.assertEqual(inbound.split("id=")[1][:8], outbound.split("id=")[1][:8])


if __name__ == "__main__":
    unittest.main()
