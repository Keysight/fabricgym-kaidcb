"""Each shipped example assembles to a committed request."""

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)

import json
import os
import subprocess
import sys
from pathlib import Path

import jsonschema
import yaml

from fabricgym_kaidcb._dse import _serialize_trial_json
from fabricgym_kaidcb._params import KaiDcbParams, to_spec
from fabricgym_kaidcb._runner import load_and_merge
from fabricgym_kaidcb._trial import build_trial
from tests.test_golden_request import GOLDEN_UUID, golden_binding, golden_ranks

pytestmark = pytest.mark.dse

EXAMPLES = Path(__file__).parents[1] / "examples"
#: Variables core's installation code reads; none may leak in from the caller.
_CORE_ENV = {"FABRICGYM_BOOTSTRAP_DIR", "FABRICGYM_PINNED_VERSION", "FABRICGYM_RESULTS_ROOT"}
GOLDEN_DIR = Path(__file__).parent / "golden" / "examples"
PARAMS_EXAMPLES = sorted(EXAMPLES.glob("params_*.py"))


def assemble_example(path: Path) -> str:
    """The serialized request one example assembles to, with the golden ranks."""
    params = KaiDcbParams.model_validate(load_and_merge([path], n_ranks=2))
    spec = to_spec(params, golden_ranks(), GOLDEN_UUID)
    return _serialize_trial_json(build_trial(golden_binding(2), spec))


def test_the_glob_finds_the_known_examples():
    stems = {p.stem for p in PARAMS_EXAMPLES}
    assert {"params_dcqcn_sweep", "params_multi_priority_pfc"} <= stems


@pytest.mark.parametrize("path", PARAMS_EXAMPLES, ids=lambda p: p.stem)
def test_example_assembles_to_golden(path):
    expected = json.loads((GOLDEN_DIR / f"{path.stem}.json").read_text())
    assert json.loads(assemble_example(path)) == expected, (
        f"{path.name} no longer assembles to its golden. If deliberate, review "
        "the diff and regenerate with `uv run python scripts/regen_golden.py`."
    )


@pytest.fixture(scope="session")
def core_workspace(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The workspace the installed core's ``fabricgym setup`` wrote, schemas included."""
    workspace = tmp_path_factory.mktemp("core-setup")
    home = tmp_path_factory.mktemp("core-home")
    boot = tmp_path_factory.mktemp("core-boot")
    # Nothing from the caller's environment may steer core's installation lookup.
    env = {k: v for k, v in os.environ.items() if k not in _CORE_ENV}
    env.update(HOME=str(home), FABRICGYM_BOOTSTRAP_DIR=str(boot))
    exe = Path(sys.executable).parent / "fabricgym"  # the installed core's CLI
    result = subprocess.run(
        [str(exe), "setup", "--dir", str(workspace), "--non-interactive"],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return workspace


def test_example_yaml_loads(core_workspace):
    """The example is a bound topology, not a params file (``load_and_merge``
    takes Python modules only), so it is validated against the schema the
    installed core publishes for that kind."""
    schema_path = next(core_workspace.rglob("bound_topology.json"))
    schema = json.loads(schema_path.read_text())
    doc = yaml.safe_load((EXAMPLES / "flat-1h-kaidcb.example.yaml").read_text())
    jsonschema.validate(doc, schema)
