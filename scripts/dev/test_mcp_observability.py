from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.mcp.errors import classify_error
from src.mcp.experience import build_experience_candidates
from src.mcp.observability import EventRecorder
from src.mcp.schemas import base_response


class MCPObservabilityTests(unittest.TestCase):
    def test_base_response_keeps_legacy_error_and_adds_stable_error_code(self):
        response = base_response(
            False,
            "superplc_connect",
            error="No PLC project is connected. Run superplc_connect first.",
        )

        self.assertEqual(
            "No PLC project is connected. Run superplc_connect first.",
            response["data"]["error"],
        )
        self.assertEqual("PRECONDITION.NOT_CONNECTED", response["error"]["code"])
        self.assertFalse(response["error"]["retryable"])

    def test_mutating_disposed_error_marks_outcome_unknown(self):
        error = classify_error(
            "EngineeringObjectDisposedException: object disposed",
            tool_name="superplc_vci_push",
        )

        self.assertEqual("TIA.OBJECT_DISPOSED", error.code)
        self.assertEqual("unknown", error.outcome)
        self.assertTrue(error.next_actions)

    def test_event_recorder_redacts_tokens_and_writes_correlated_jsonl(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            recorder = EventRecorder(
                Path(temp_dir), enabled=True, max_bytes=100000, backup_count=1, server_version="test"
            )
            event_id = recorder.new_event_id()
            recorder.record(
                "tool.call.started",
                event_id=event_id,
                tool="superplc_s7_write_apply",
                arguments={
                    "write_token": "secret-token",
                    "token": "generic-secret-token",
                    "target": "DB1.DBW0",
                },
            )

            payload = json.loads(recorder.path.read_text(encoding="utf-8").strip())
            self.assertEqual(event_id, payload["event_id"])
            self.assertEqual("<redacted>", payload["arguments"]["write_token"])
            self.assertEqual("<redacted>", payload["arguments"]["token"])
            self.assertEqual("DB1.DBW0", payload["arguments"]["target"])
            self.assertEqual("test", payload["server_version"])

    def test_experience_candidates_require_independent_evidence_and_never_auto_promote(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            recorder = EventRecorder(Path(temp_dir), enabled=True, max_bytes=100000, backup_count=1)
            for _ in range(2):
                recorder.record(
                    "tool.call.failed",
                    event_id=recorder.new_event_id(),
                    tool="superplc_vci_push",
                    error_code="TIA.OBJECT_DISPOSED",
                    message="disposed",
                )

            index = build_experience_candidates(Path(temp_dir))
            candidate = index["candidates"][0]
            self.assertEqual("review_ready", candidate["review_state"])
            self.assertFalse(candidate["promotion_allowed"])
            self.assertFalse(index["policy"]["automatic_promotion"])


if __name__ == "__main__":
    unittest.main()
