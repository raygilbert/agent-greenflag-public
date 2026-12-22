"""Architecture rules, checked on the AST of every module under src/agent_greenflag.

Rule 1: only agent_greenflag.gate.*, agent_greenflag.cli, agent_greenflag.examples_support (the
example composition root) and agent_greenflag.bench (the benchmark composition root) may import
agent_greenflag.gate or agent_greenflag.cli.
Rule 3: only agent_greenflag.cli, agent_greenflag.examples_support, agent_greenflag.bench and the
agent_greenflag.examples package may import agent_greenflag.examples. So the example data stays out
of importers/, engine/ and the rest.
Rule 2: only agent_greenflag.engine.dogwood may import a Dogwood binding (a module name containing
"dogwood"). Importing the adapter module itself is allowed: it is the one place that wraps Dogwood.
Rule 4: only agent_greenflag.prove.solver may import z3 (or z3.*).
Rule 5: only agent_greenflag.cli, agent_greenflag.prove.* and agent_greenflag.learn.verify may
import agent_greenflag.prove.
Rule 6: only agent_greenflag.prove.* and agent_greenflag.policy_tests.suite (the policy test
file reader, loaded lazily by `greenflag test`) may import yaml (or yaml.*).
Rule 7: only agent_greenflag.cli and agent_greenflag.learn.* may import agent_greenflag.learn.
Rule 8: agent_greenflag.learn.mine is pure: it imports only agent_greenflag.model and
agent_greenflag.rules.
Rule 9: only agent_greenflag.learn.interventions calls read_interventions (others use
incident_sessions).
Rule 10: agent_greenflag.rulediff is pure: it imports only the model, the rules, the engine package,
the workspace, the traces and the replay modules.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

SRC_PACKAGE = Path(__file__).resolve().parents[1] / "src" / "agent_greenflag"
GATE_PACKAGE = "agent_greenflag.gate"
CLI_MODULE = "agent_greenflag.cli"
EXAMPLES_MODULE = "agent_greenflag.examples_support"
EXAMPLES_PACKAGE = "agent_greenflag.examples"
BENCH_MODULE = "agent_greenflag.bench"
DOGWOOD_ADAPTER = "agent_greenflag.engine.dogwood"
PROVE_PACKAGE = "agent_greenflag.prove"
SOLVER_MODULE = "agent_greenflag.prove.solver"
VERIFY_MODULE = "agent_greenflag.learn.verify"
Z3_PACKAGE = "z3"
YAML_PACKAGE = "yaml"
LEARN_PACKAGE = "agent_greenflag.learn"
POLICY_SUITE_MODULE = "agent_greenflag.policy_tests.suite"


def _within(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def _breaks_prove_seams(importer: str, imported: str) -> bool:
    if _within(imported, Z3_PACKAGE) and importer != SOLVER_MODULE:
        return True
    if _within(imported, YAML_PACKAGE) and not (
        _within(importer, PROVE_PACKAGE) or importer == POLICY_SUITE_MODULE
    ):
        return True
    return (
        _within(imported, PROVE_PACKAGE)
        and importer not in (CLI_MODULE, VERIFY_MODULE)
        and not _within(importer, PROVE_PACKAGE)
    )


def _forbidden(importer: str, imported: str) -> bool:
    # One-way: examples_support is a composition root that nothing in src imports (tests may).
    if _within(imported, EXAMPLES_MODULE):
        return True
    if _within(imported, EXAMPLES_PACKAGE):
        may_import_examples = importer in (CLI_MODULE, EXAMPLES_MODULE, BENCH_MODULE) or _within(
            importer, EXAMPLES_PACKAGE
        )
        if not may_import_examples:
            return True
    gate_or_cli = _within(imported, GATE_PACKAGE) or _within(imported, CLI_MODULE)
    importer_may_use_gate = _within(importer, GATE_PACKAGE) or importer in (
        CLI_MODULE,
        EXAMPLES_MODULE,
        BENCH_MODULE,
    )
    if gate_or_cli and not importer_may_use_gate:
        return True
    if _breaks_prove_seams(importer, imported):
        return True
    if (
        _within(imported, LEARN_PACKAGE)
        and importer != CLI_MODULE
        and not _within(importer, LEARN_PACKAGE)
    ):
        return True
    if _within(importer, DOGWOOD_ADAPTER) or _within(imported, DOGWOOD_ADAPTER):
        return False
    return "dogwood" in imported.lower()


def _resolve_base(module: str, is_package: bool, level: int) -> str:
    if level == 0:
        return ""
    parts = module.split(".")
    package = parts if is_package else parts[:-1]
    return ".".join(package[: len(package) - (level - 1)])


def _import_statements(source: str, module: str, is_package: bool) -> list[tuple[int, list[str]]]:
    """Return (line, candidate absolute names) per import statement, broadest name first."""
    found: list[tuple[int, list[str]]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, [alias.name]) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_base(module, is_package, node.level)
            target = ".".join(part for part in (base, node.module or "") if part)
            candidates = [target] if target else []
            for alias in node.names:
                candidates.append(f"{target}.{alias.name}" if target else alias.name)
            found.append((node.lineno, candidates))
    return found


def find_violations(module: str, source: str, *, is_package: bool = False) -> list[str]:
    """Return one message per forbidden import in source, empty when the module is clean."""
    violations: list[str] = []
    for line, candidates in _import_statements(source, module, is_package):
        for name in candidates:
            if _forbidden(module, name):
                violations.append(f"{module}:{line} imports {name}")
                break
    return violations


def _source_files() -> list[Path]:
    return sorted(SRC_PACKAGE.rglob("*.py"))


def _module_name(path: Path) -> tuple[str, bool]:
    parts = list(path.relative_to(SRC_PACKAGE.parent).with_suffix("").parts)
    is_package = parts[-1] == "__init__"
    if is_package:
        parts = parts[:-1]
    return ".".join(parts), is_package


def _repo_violations() -> list[str]:
    violations: list[str] = []
    for path in _source_files():
        module, is_package = _module_name(path)
        violations += find_violations(module, path.read_text(), is_package=is_package)
    return violations


def test_the_scan_finds_the_package() -> None:
    assert SRC_PACKAGE / "__init__.py" in _source_files()


def test_no_module_breaks_an_architecture_rule() -> None:
    assert _repo_violations() == []


def test_a_core_module_importing_gate_is_caught() -> None:
    source = "from agent_greenflag.gate.core import decide\n"
    assert find_violations("agent_greenflag.engine.builtin", source) == [
        "agent_greenflag.engine.builtin:1 imports agent_greenflag.gate.core"
    ]


def test_a_relative_import_of_cli_is_caught() -> None:
    assert find_violations("agent_greenflag.rules", "from . import cli\n") == [
        "agent_greenflag.rules:1 imports agent_greenflag.cli"
    ]


def test_a_gate_module_importing_gate_is_allowed() -> None:
    assert (
        find_violations("agent_greenflag.gate.hook", "from agent_greenflag.gate import core\n")
        == []
    )


def test_the_examples_composition_root_may_import_gate() -> None:
    source = "from agent_greenflag.gate.core import Gate\n"
    assert find_violations("agent_greenflag.examples_support", source) == []


def test_the_bench_composition_root_may_import_gate() -> None:
    source = "from agent_greenflag.gate.core import Gate\n"
    assert find_violations("agent_greenflag.bench", source) == []


def test_the_bench_composition_root_may_import_the_examples_package() -> None:
    source = "from agent_greenflag.examples.rules import REFUND_RULES\n"
    assert find_violations("agent_greenflag.bench", source) == []


def test_an_engine_module_importing_gate_still_fails_next_to_bench() -> None:
    source = "from agent_greenflag.gate import core\n"
    assert find_violations("agent_greenflag.engine.builtin", source) == [
        "agent_greenflag.engine.builtin:1 imports agent_greenflag.gate"
    ]


def test_a_src_module_importing_examples_support_is_caught() -> None:
    source = "from agent_greenflag import examples_support\n"
    assert find_violations("agent_greenflag.cli", source) == [
        "agent_greenflag.cli:1 imports agent_greenflag.examples_support"
    ]


def test_an_engine_module_importing_the_examples_package_is_caught() -> None:
    source = "from agent_greenflag.examples.refunds import SEED\n"
    assert find_violations("agent_greenflag.engine.builtin", source) == [
        "agent_greenflag.engine.builtin:1 imports agent_greenflag.examples.refunds"
    ]


def test_the_cli_may_import_the_examples_package() -> None:
    source = "from agent_greenflag.examples import refunds\n"
    assert find_violations("agent_greenflag.cli", source) == []


def test_a_third_party_dogwood_import_outside_the_adapter_is_caught() -> None:
    assert find_violations("agent_greenflag.gate.core", "import dogwood\n") == [
        "agent_greenflag.gate.core:1 imports dogwood"
    ]


def test_the_adapter_may_import_dogwood() -> None:
    assert find_violations("agent_greenflag.engine.dogwood", "import dogwood\n") == []


def test_importing_the_adapter_module_is_not_a_dogwood_binding() -> None:
    source = "from agent_greenflag.engine.dogwood import Adapter\n"
    assert find_violations("agent_greenflag.engine.builtin", source) == []


def test_a_prove_module_other_than_the_solver_importing_z3_is_caught() -> None:
    assert find_violations("agent_greenflag.prove.check", "import z3\n") == [
        "agent_greenflag.prove.check:1 imports z3"
    ]


def test_a_submodule_import_of_z3_outside_the_solver_is_caught() -> None:
    assert find_violations("agent_greenflag.engine.builtin", "from z3.z3 import Int\n") == [
        "agent_greenflag.engine.builtin:1 imports z3.z3"
    ]


def test_the_solver_may_import_z3() -> None:
    assert find_violations(SOLVER_MODULE, "import z3\nfrom z3 import Int\n") == []


def test_an_engine_module_importing_the_prove_package_is_caught() -> None:
    assert find_violations(
        "agent_greenflag.engine.builtin", "from agent_greenflag import prove\n"
    ) == ["agent_greenflag.engine.builtin:1 imports agent_greenflag.prove"]


def test_a_gate_module_importing_a_prove_module_is_caught() -> None:
    source = "from agent_greenflag.prove.check import run\n"
    assert find_violations("agent_greenflag.gate.core", source) == [
        "agent_greenflag.gate.core:1 imports agent_greenflag.prove.check"
    ]


def test_the_cli_may_import_the_prove_package() -> None:
    source = "from agent_greenflag.prove.check import run_check\n"
    assert find_violations("agent_greenflag.cli", source) == []


def test_a_prove_module_may_import_a_prove_module() -> None:
    source = "from agent_greenflag.prove.check import run_check\n"
    assert find_violations("agent_greenflag.prove.witness", source) == []


def test_a_prove_module_may_import_a_sibling_relatively() -> None:
    assert find_violations("agent_greenflag.prove.check", "from . import solver\n") == []


def test_a_prove_module_may_import_core_modules() -> None:
    source = (
        "from agent_greenflag.engine.builtin import BuiltinEngine\n"
        "from agent_greenflag import rules\n"
    )
    assert find_violations("agent_greenflag.prove.check", source) == []


def test_a_prove_module_importing_gate_is_caught() -> None:
    assert find_violations(
        "agent_greenflag.prove.check", "from agent_greenflag.gate import core\n"
    ) == ["agent_greenflag.prove.check:1 imports agent_greenflag.gate"]


def test_a_prove_module_importing_cli_is_caught() -> None:
    assert find_violations("agent_greenflag.prove.check", "from agent_greenflag import cli\n") == [
        "agent_greenflag.prove.check:1 imports agent_greenflag.cli"
    ]


def test_a_prove_module_importing_examples_is_caught() -> None:
    source = "from agent_greenflag.examples import refunds\n"
    assert find_violations("agent_greenflag.prove.check", source) == [
        "agent_greenflag.prove.check:1 imports agent_greenflag.examples"
    ]


def test_the_cli_importing_yaml_is_caught() -> None:
    assert find_violations("agent_greenflag.cli", "import yaml\n") == [
        "agent_greenflag.cli:1 imports yaml"
    ]


def test_a_core_module_importing_from_yaml_is_caught() -> None:
    assert find_violations("agent_greenflag.rules", "from yaml import safe_load\n") == [
        "agent_greenflag.rules:1 imports yaml"
    ]


def test_a_prove_module_may_import_yaml() -> None:
    assert find_violations("agent_greenflag.prove.tool_model", "import yaml\n") == []


def test_the_prove_package_init_may_import_yaml() -> None:
    assert find_violations("agent_greenflag.prove", "import yaml\n", is_package=True) == []


def test_the_policy_suite_reader_may_import_yaml() -> None:
    assert find_violations(POLICY_SUITE_MODULE, "import yaml\n") == []


def test_another_policy_tests_module_importing_yaml_is_caught() -> None:
    assert find_violations("agent_greenflag.policy_tests.runner", "import yaml\n") == [
        "agent_greenflag.policy_tests.runner:1 imports yaml"
    ]


def test_a_policy_tests_module_importing_z3_or_the_prover_is_caught() -> None:
    assert find_violations(POLICY_SUITE_MODULE, "import z3\nimport agent_greenflag.prove\n") == [
        "agent_greenflag.policy_tests.suite:1 imports z3",
        "agent_greenflag.policy_tests.suite:2 imports agent_greenflag.prove",
    ]


def test_importing_the_cli_loads_neither_z3_nor_yaml() -> None:
    code = "import agent_greenflag.cli, sys; print('z3' in sys.modules, 'yaml' in sys.modules)"
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert result.stdout.strip() == "False False"


def test_importing_the_cli_loads_no_learn_or_prove_module() -> None:
    code = (
        "import agent_greenflag.cli, sys; "
        "print([m for m in sys.modules "
        "if m.startswith(('agent_greenflag.learn', 'agent_greenflag.prove'))])"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert result.stdout.strip() == "[]"


def test_a_core_module_importing_learn_is_caught() -> None:
    source = "from agent_greenflag.learn.interventions import read_interventions\n"
    assert find_violations("agent_greenflag.init", source) == [
        "agent_greenflag.init:1 imports agent_greenflag.learn.interventions"
    ]


def test_the_cli_may_import_learn() -> None:
    source = "from agent_greenflag.learn.interventions import read_interventions\n"
    assert find_violations("agent_greenflag.cli", source) == []


def test_a_learn_module_may_import_a_sibling_learn_module() -> None:
    source = "from agent_greenflag.learn import interventions\n"
    assert find_violations("agent_greenflag.learn.mine", source) == []


MINE_MODULE = "agent_greenflag.learn.mine"
MINE_MAY_IMPORT = frozenset({"agent_greenflag.model", "agent_greenflag.rules"})


def _first_party_imports(module: str, source: str) -> set[str]:
    targets = (names[0] for _, names in _import_statements(source, module, is_package=False))
    return {name for name in targets if _within(name, "agent_greenflag")}


def test_the_miner_imports_only_the_model_and_the_rules() -> None:
    source = (SRC_PACKAGE / "learn" / "mine.py").read_text()
    assert _first_party_imports(MINE_MODULE, source) <= MINE_MAY_IMPORT


def test_the_miner_check_catches_a_prover_import() -> None:
    source = "from agent_greenflag.engine.builtin import BuiltinEngine\n"
    assert _first_party_imports(MINE_MODULE, source) - MINE_MAY_IMPORT == {
        "agent_greenflag.engine.builtin"
    }


def test_the_verifier_may_import_the_prove_package() -> None:
    source = "from agent_greenflag.prove.solver import find_violation\n"
    assert find_violations(VERIFY_MODULE, source) == []


def test_another_learn_module_importing_the_prove_package_is_caught() -> None:
    source = "from agent_greenflag.prove.solver import find_violation\n"
    assert find_violations("agent_greenflag.learn.proposals", source) == [
        "agent_greenflag.learn.proposals:1 imports agent_greenflag.prove.solver"
    ]


def test_the_miner_importing_the_prove_package_is_caught() -> None:
    assert find_violations(MINE_MODULE, "from agent_greenflag import prove\n") == [
        "agent_greenflag.learn.mine:1 imports agent_greenflag.prove"
    ]


def test_the_verifier_importing_z3_is_caught() -> None:
    assert find_violations(VERIFY_MODULE, "import z3\n") == [
        "agent_greenflag.learn.verify:1 imports z3"
    ]


def test_the_verifier_importing_yaml_is_caught() -> None:
    assert find_violations(VERIFY_MODULE, "import yaml\n") == [
        "agent_greenflag.learn.verify:1 imports yaml"
    ]


READER_MODULE = "agent_greenflag.learn.interventions"


def _modules_calling_the_reader() -> list[str]:
    callers = []
    for path in _source_files():
        module, _ = _module_name(path)
        if module != READER_MODULE and "read_interventions(" in path.read_text():
            callers.append(module)
    return callers


def test_only_the_interventions_module_calls_read_interventions() -> None:
    assert _modules_calling_the_reader() == []


RULEDIFF_MODULE = "agent_greenflag.rulediff"
RULEDIFF_MAY_IMPORT = ("agent_greenflag.model", "agent_greenflag.rules", "agent_greenflag.engine")
RULEDIFF_MAY_IMPORT_EXACT = frozenset(
    {"agent_greenflag.workspace", "agent_greenflag.traces", "agent_greenflag.replay"}
)


def _rulediff_extras(source: str) -> set[str]:
    return {
        name
        for name in _first_party_imports(RULEDIFF_MODULE, source)
        if name not in RULEDIFF_MAY_IMPORT_EXACT
        and not any(_within(name, allowed) for allowed in RULEDIFF_MAY_IMPORT)
    }


def test_rulediff_imports_only_the_allowed_modules() -> None:
    source = (SRC_PACKAGE / "rulediff.py").read_text()
    assert _rulediff_extras(source) == set()


def test_the_rulediff_check_catches_a_gate_import() -> None:
    source = "from agent_greenflag.gate.core import decide\n"
    assert _rulediff_extras(source) == {"agent_greenflag.gate.core"}


def test_the_rulediff_check_allows_the_engine_and_replay() -> None:
    source = (
        "from agent_greenflag.engine.builtin import BuiltinEngine\n"
        "from agent_greenflag.replay import replay_session\n"
    )
    assert _rulediff_extras(source) == set()


def test_rulediff_importing_the_cli_is_caught() -> None:
    assert find_violations(RULEDIFF_MODULE, "from agent_greenflag import cli\n") == [
        "agent_greenflag.rulediff:1 imports agent_greenflag.cli"
    ]


def test_rulediff_importing_the_prove_package_is_caught() -> None:
    assert find_violations(RULEDIFF_MODULE, "from agent_greenflag.prove import check\n") == [
        "agent_greenflag.rulediff:1 imports agent_greenflag.prove"
    ]


def test_rulediff_importing_learn_is_caught() -> None:
    assert find_violations(RULEDIFF_MODULE, "from agent_greenflag.learn import mine\n") == [
        "agent_greenflag.rulediff:1 imports agent_greenflag.learn"
    ]


def test_rulediff_importing_z3_or_yaml_is_caught() -> None:
    assert find_violations(RULEDIFF_MODULE, "import z3\nimport yaml\n") == [
        "agent_greenflag.rulediff:1 imports z3",
        "agent_greenflag.rulediff:2 imports yaml",
    ]
