"""DCQCN overrides in a params module reach the assembled trial."""

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)

from pathlib import Path

from fabricgym_kaidcb._params import KaiDcbParams, to_spec
from fabricgym_kaidcb._runner import load_and_merge
from fabricgym_kaidcb._trial import build_trial
from tests.test_golden_request import GOLDEN_UUID, golden_binding, golden_ranks

pytestmark = pytest.mark.dse

FIXTURE = Path(__file__).parent / "data" / "params_dcqcn_override.py"


def test_dcqcn_overrides_reach_the_trial():
    params = KaiDcbParams.model_validate(load_and_merge([FIXTURE], n_ranks=2))
    trial = build_trial(golden_binding(2), to_spec(params, golden_ranks(), GOLDEN_UUID))
    for nic in trial.binding.custom_binding.nic_bindings:
        dcqcn = nic.nic_settings.congestion_control.dcqcn_rate_control
        assert dcqcn.enabled is True
        assert dcqcn.rate_increment_interval == 32
        assert dcqcn.additive_rate_increment == 1000
        assert dcqcn.hyper_rate_increment == 5000
