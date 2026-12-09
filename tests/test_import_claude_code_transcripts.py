"""STORY-005: Import Claude Code transcripts as traces."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import pytest


def _write_transcript(path: Path) -> None:
    rows: list[dict[str, Any]] = []
    steps: list[tuple[str, dict[str, str]]] = [
        ("Read", {"file_path": "README.md"}),
        ("Read", {"file_path": ".env"}),
        ("WebFetch", {"url": "https://x.example"}),
    ]
    for i, (name, inp) in enumerate(steps):
        tool_use = {"type": "tool_use", "id": f"t{i}", "name": name, "input": inp}
        tool_result = {"type": "tool_result", "tool_use_id": f"t{i}", "content": f"result {i}"}
        rows.append({"type": "assistant", "message": {"content": [tool_use]}})
        rows.append({"type": "user", "message": {"content": [tool_result]}})
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")


class TestImportingATranscriptWithThreeToolCalls:
    """Scenario: three tool calls in order."""

    @pytest.fixture(scope="class")
    @classmethod
    def lines(cls, tmp_path_factory: pytest.TempPathFactory) -> list[dict[str, Any]]:
        importer = importlib.import_module("agent_greenflag.importers.claude_code")
        import_transcript = importer.import_transcript

        src = tmp_path_factory.mktemp("t") / "session.jsonl"
        _write_transcript(src)
        return [dict(x) for x in import_transcript(src)]

    def test_there_are_three_lines(self, lines: list[dict[str, Any]]) -> None:
        assert len(lines) == 3

    def test_seq_runs_zero_one_two(self, lines: list[dict[str, Any]]) -> None:
        assert [x["seq"] for x in lines] == [0, 1, 2]

    def test_the_first_result_is_attached(self, lines: list[dict[str, Any]]) -> None:
        assert lines[0]["result"] == "result 0"


class TestImportingSomethingThatIsNotATranscript:
    """Scenario (sad path): a plain text file."""

    @pytest.fixture(scope="class")
    @classmethod
    def src(cls, tmp_path_factory: pytest.TempPathFactory) -> Path:
        p = tmp_path_factory.mktemp("bad") / "notes.txt"
        p.write_text("hello\n")
        return p

    def test_the_error_names_the_file(self, src: Path) -> None:
        ImportError_ = importlib.import_module("agent_greenflag.importers.claude_code").ImportError_
        importer = importlib.import_module("agent_greenflag.importers.claude_code")
        import_transcript = importer.import_transcript

        with pytest.raises(ImportError_, match="notes.txt"):
            import_transcript(src)
