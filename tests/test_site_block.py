"""The ``plugins.kaidcb`` site block and what the definition declares about it.

Wheel-free: the block's schema and the definition load without the DSE
packages. How a block reaches a trial is in ``test_site_settings``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fabricgym.methodologies import site_files_problem
from pydantic import ValidationError

from fabricgym_kaidcb import workload_definition
from fabricgym_kaidcb._site import KaidcbSiteSettings, effective_settings
from fabricgym_kaidcb.site_files import site_files


def test_settings_require_controller_and_storage():
    with pytest.raises(ValidationError) as err:
        KaidcbSiteSettings()
    assert {e["loc"][0] for e in err.value.errors()} == {"controller", "storage"}


def test_settings_refuse_unknown_key():
    with pytest.raises(ValidationError, match="controler"):
        KaidcbSiteSettings(controler="x:1", controller="x:1", storage="x:2")


def test_hook_reply_passes_core_check():
    reply = site_files(Path("/tmp/site.yaml"), {"controller": "x:1"})
    assert site_files_problem(reply, "kaidcb") is None
    assert reply["files"] == []
    assert reply["block_schema"] == KaidcbSiteSettings.model_json_schema()


def test_definition_declares_guide_fields():
    d = workload_definition
    assert d.site_settings.block == "kaidcb"
    assert d.site_settings.model is KaidcbSiteSettings
    assert [x.endpoint for x in d.drives] == ["keysight-aresone"]
    assert set(d.smoke) <= {p.name for p in d.params}
    assert len(d.smoke["sizes"].split(",")) == 1
    assert d.smoke["iteration"] == 2


@pytest.mark.parametrize("name", ["controller", "storage", "speed_mode", "ethernet_mtu"])
def test_lab_flags_default_to_none(name):
    param = next(p for p in workload_definition.params if p.name == name)
    assert param.default is None


def test_falsy_explicit_flag_beats_block():
    assert effective_settings({"ethernet_mtu": 0}, {"ethernet_mtu": 1500})["ethernet_mtu"] == 0


def test_effective_settings_fall_back_to_block_then_none():
    merged = effective_settings({}, {"controller": "blk:1", "speed_mode": "m"})
    assert merged == {
        "controller": "blk:1",
        "storage": None,
        "speed_mode": "m",
        "ethernet_mtu": None,
    }


def test_definition_declares_lab_provenance_artifacts():
    slugs = {s.slug for s in workload_definition.artifacts}
    assert {"controller", "storage", "speed_mode"} <= slugs
