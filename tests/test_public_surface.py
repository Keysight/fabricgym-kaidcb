"""The package's public export list must be exactly the session API surface."""

from __future__ import annotations

from tests.dse import dse


def test_package_exports_exactly_the_public_surface():
    import fabricgym_kaidcb as pkg

    assert sorted(pkg.__all__) == sorted(
        [
            "KaiDcbParams",
            "KaiDcbSession",
            "KaiDcbTrialResult",
            "helpers",
            "workload_definition",
            "workload_result",
        ]
    )
    assert not hasattr(pkg, "definition")


@dse
def test_every_export_resolves():
    import fabricgym_kaidcb as pkg

    for name in pkg.__all__:
        assert getattr(pkg, name) is not None
    from fabricgym_kaidcb import KaiDcbSession
    from fabricgym_kaidcb._session import KaiDcbSession as defined

    assert KaiDcbSession is defined
