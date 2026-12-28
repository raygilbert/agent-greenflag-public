"""Run the published setup examples without executing the Bash payloads."""

import re
import shlex
import sys
from pathlib import Path

import pytest

from agent_greenflag.cli import main
from agent_greenflag.prove.tool_model import load_tools

ROOT = Path(__file__).resolve().parents[1]


def test_walkthrough_hook_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from io import StringIO

    guide = (ROOT / "GETTING_STARTED.md").read_text()
    monkeypatch.chdir(tmp_path)
    assert main(["init", "coding"]) == 0
    rule = re.findall(r"^forbid no-recursive-delete .+$", guide, re.MULTILINE)[-1]
    Path("rules/mine.dw").write_text(rule + "\n")
    requests = [
        line for line in guide.splitlines() if "| greenflag hook --traces guide-check/" in line
    ]
    capsys.readouterr()
    for line, expected in zip(requests, [2, 0], strict=True):
        send, hook = line.split(" | ")
        monkeypatch.setattr(sys, "stdin", StringIO(shlex.split(send)[2]))
        assert main(shlex.split(hook)[1:]) == expected
        assert ("Denied by no-recursive-delete" in capsys.readouterr().err) == (expected == 2)


def test_discovery_without_python_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert main(["discover", "--demo"]) == 0
    model = tmp_path / "tools.yaml"
    model.write_text(capsys.readouterr().out)
    assert {"echo", "refund"} <= {tool.name for tool in load_tools(model).tools}
    assert main(["discover", "--demo", "--", "unexpected"]) == 2
