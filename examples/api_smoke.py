#!/usr/bin/env python3
"""API-driven kaidcb smoke: the same trial the CLI runs, driven as a library call.

Why this exists
---------------
``fabricgym run kaidcb --params-file ...`` reaches DSE through the CLI ->
orchestrator -> ``KaiDcbRunner`` path. Embedders don't have that path: a
harness (a sonic-mgmt pytest case, for one) drives ``KaiDcbSession``
directly inside a ``trials.run()`` callable. This script is that callable,
standalone, so the API path can be proven and debugged with no test
harness in the way.

The ``trial()`` body below is deliberately the whole embedded-test body.
Lifting it into a pytest case should be mechanical: swap the topology and
controller for fixtures and keep the four session calls as they are.

Settings are inline (see "inline settings") on purpose -- no params file,
no external dependency. Translating a params YAML to this shape is a
transcription, not a conversion: the CLI loads a ``--params-file`` with a
plain ``yaml.safe_load`` and hands the mapping to
``KaiDcbParams.model_validate``, which is exactly what happens to the
mapping ``build_params`` returns here.

The run is persisted, so it lands in the same results tree and the same
numbering as CLI runs and ``fabricgym results`` lists it afterwards. That
takes one argument (``storage=``) and is not the default: without it
``trials.run`` keeps everything in memory and the artifacts go to temp
space. Persisting also gives the run a claimed directory up front, which
is what lets the trial write its provenance dump *before* the first RPC
-- see ``ctx.plugin_dir`` below.

Two things this does NOT reproduce from a CLI run, so that neither reads
as a regression:

- No ``ArtifactSpec``/``ChartSpec`` output. Those belong to
  ``KaiDcbRunner``; here you get the summary frame and the printed
  scalars. Charts and the per-artifact CSVs will be absent.
- The trial's first tag names the artifact files DSE writes, so this
  trial's artifacts are named for ``build_params``'s ``"api-smoke"`` tag
  below, not for whatever a CLI run used.

Preconditions
-------------
- A DSE controller reachable at ``CONTROLLER`` -- container running and
  licensed -- and its storage port reachable at ``STORAGE``. Both are
  probed before the run (see ``_probe``).
- A deployed topology whose HOST-role nodes carry the chassis
  ``control_address`` and ``port_id`` that the ``endpoints()`` contract
  needs.
- Run from a host that can reach chassis management and the license
  server directly. DSE placement is the lab host, not a workstation.

Usage
-----
    python examples/api_smoke.py <deployed-topology.yaml>

The topology is an argument rather than an inline setting because it is
the one genuinely site-specific input; everything else is a workload
setting and lives inline.

Only public API is imported here -- ``fabricgym.{trials,fabric,workloads}``
and the names ``fabricgym_kaidcb`` exports. That is a deliberate
constraint, not an accident: an embedding suite may forbid private
fabricgym imports, and a body needing an underscore import here would not
be liftable there.
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path
from typing import Any

from fabricgym import trials
from fabricgym.fabric import DeployedTopology
from fabricgym.trials import FileSystemRepository
from fabricgym.workloads import ProgressEvent, endpoints

from fabricgym_kaidcb import KaiDcbParams, KaiDcbSession, KaiDcbTrialResult, helpers

# --- inline settings ------------------------------------------------------

#: DSE controller as (host, port). The container's published gRPC port.
CONTROLLER = ("localhost", 50001)

#: DSE storage as (host, port). A host of None means "same as the
#: controller", matching KaiDcbSession's own default.
STORAGE: tuple[str | None, int] = (None, 49999)

#: Link rate the run is measured against, in Gbps, or None to take the
#: topology's own measured_bandwidth_gbps. This mirrors the CLI, where
#: --measured-bandwidth-gbps overrides the deployed YAML and the YAML is
#: used otherwise -- except that the API path has to hand the value to
#: collect() itself rather than copying it onto the topology.
#:
#: An explicit value is usually needed for a chassis topology: there is no
#: SSH-iperf3 path to measure one, so the deployed YAML's field stays None
#: and bandwidth_utilization_pct cannot be computed without this.
MEASURED_BANDWIDTH_GBPS: float | None = 100.0

#: Ceiling on the run itself. wait() with timeout=None waits forever, so an
#: explicit value is what turns a wedged trial into a failure instead of a
#: hang. Size this above the whole sweep, not one iteration.
WAIT_TIMEOUT_S = 900.0

#: Per-socket connect timeout for the pre-run reachability probe.
PROBE_TIMEOUT_S = 5.0

#: Trials in the run. More than one exercises the per-repetition artifact
#: naming; only the last one stays reachable for the detached collect
#: below, since by-id access reaches DSE's current trial and nothing else.
REPETITIONS = 2

#: The results root this run goes in (its ``runs/``), or None for the
#: standard one (``FABRICGYM_RESULTS_ROOT``, else the installation's) so this
#: run interleaves with CLI runs and ``fabricgym results`` lists it. Give an
#: absolute path if you override it: a relative one resolves against the
#: working directory every time it is used.
RESULTS_ROOT: Path | None = None


def build_params(n_ranks: int) -> dict[str, Any]:
    """The workload settings, composed from helper fragments.

    ``n_ranks`` comes from the topology -- it is not known until ``eps``
    is resolved in ``main`` below, which is why this is a function and
    not a module-level constant.
    """
    return {
        "trial": helpers.deep_merge(
            {"tags": ["api-smoke"]},
            helpers.collective("all_to_all"),
            helpers.sizes(start="256MB", end="256MB", step=2),
            helpers.iterations(2),
            helpers.for_all_ranks(
                n_ranks,
                nic=helpers.deep_merge(
                    # DSCP has to land in a lossless traffic class. Under a
                    # stock SONiC AZURE DSCP_TO_TC_MAP only 3 and 4 reach
                    # TC3/TC4, where the lossless buffers and PFC are; 32
                    # maps to TC0 (lossy), and a run marked 32 fails on ACK
                    # timeouts with every PFC counter reading zero -- which
                    # looks like a buffer or MTU problem and is not one.
                    helpers.dscp(3),
                    # PFC is set directly through the passthrough now, not
                    # layered over an assembly seed: this is the whole
                    # priorities list, not an override of one. What is
                    # still checked is the assembled value: validate_trial
                    # rejects PFC enabled with no priorities, and ack/nack
                    # DSCP diverging from data DSCP.
                    helpers.pfc([3]),
                    # DCQCN is the mechanism that takes retransmits to
                    # zero, but the vendor defaults over-throttle badly:
                    # the first CNP collapses each QP's rate, and the
                    # stock additive/hyper increments are small enough
                    # that it never climbs back toward line rate. These
                    # three are the tuned operating point --
                    # hyper_rate_increment matters most, since it is the
                    # Hyper Increase phase step.
                    {
                        "congestion_control": {
                            "dcqcn_rate_control": {
                                "enabled": True,
                                "rate_increment_interval": 32,  # vendor default 300 (microseconds)
                                "additive_rate_increment": 1000,  # vendor default 5 (Mbps)
                                "hyper_rate_increment": 5000,  # vendor default 50 (Mbps)
                            }
                        }
                    },
                ),
            ),
        )
    }


# --- helpers --------------------------------------------------------------


def _probe(label: str, host: str, port: int, timeout: float) -> None:
    """Fail fast if nothing is listening at ``host:port``.

    The vendor client is constructed, never dialled -- grpc.aio binds the
    channel lazily -- so a stopped DSE container does not surface until the
    first RPC inside configure(), where it presents as an indefinite hang
    rather than an error. A plain TCP connect turns that into a message.

    Both ports are worth probing: storage is not touched until collect(),
    so an unreachable storage port would otherwise be reported only after
    the entire trial has already run.
    """
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return
    except OSError as exc:
        raise SystemExit(
            f"{label} at {host}:{port} is not accepting connections ({exc}).\n"
            "Check that the DSE container is running and that its gRPC and "
            "storage ports are published."
        ) from exc


def _print_progress(event: ProgressEvent) -> None:
    """Render one DSE progress event.

    This is the reason the primary path does not need a hand-rolled poll()
    loop: progress has a purpose-built channel, so wait() staying silent
    costs nothing.
    """
    parts = [
        f"{lv.label} {lv.current}/{lv.total}" + (f" ({lv.detail})" if lv.detail else "")
        for lv in event.levels
    ]
    print("  progress: " + "   ".join(parts), flush=True)


def _report(label: str, result: KaiDcbTrialResult) -> None:
    """Print what this trial measured. Its own numbers only."""
    print(f"\n{label}")
    print(f"  trial       {result.trial_id}")
    print(f"  fabric      {result.fabric_model}")
    print(f"  request     {'captured' if result.request_json else 'not available'}")
    jct_ms = result.metrics.jct_seconds * 1000.0
    print(f"  jct         {jct_ms:.2f} ms")
    if result.metrics.throughput_gbps is not None:
        print(f"  throughput  {result.metrics.throughput_gbps:.2f} Gbps")
    for row in result.metrics.sweep_results:
        size_mb = row.get("message_size_mb")
        print(f"  -- {size_mb:g} MB x{row.get('repetitions')}")
        for key, fmt, unit in (
            ("throughput_gbps", "{:.2f}", "Gbps"),
            ("ideal_pct_mean", "{:.2f}", "% of ideal"),
            ("bandwidth_utilization_pct", "{:.2f}", "% of measured"),
        ):
            value = row.get(key)
            if value is not None:
                print(f"     {key:<28} {fmt.format(value)} {unit}")
        # The congestion columns are DISCOVERED, not required: DSE has
        # rotted them across storage versions, and _congestion_by_size
        # deliberately contributes nothing rather than a zero when a
        # column is absent. Printing an absent value as 0 would read as
        # "measured no retransmits" -- the exact conclusion this smoke is
        # meant to establish honestly, so it must say so instead.
        for key in ("frames_retx", "ecn_ce_rx", "cnp_tx", "nack_rx", "pfc_pause_frames_rx"):
            value = row.get(key)
            shown = "not reported" if value is None else f"{int(value)}"
            print(f"     {key:<28} {shown}")


# --- the run --------------------------------------------------------------


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(f"usage: {Path(argv[0]).name} <deployed-topology.yaml>", file=sys.stderr)
        return 2

    topology = DeployedTopology.load_yaml(Path(argv[1]))
    eps = endpoints(topology)

    # The one validation boundary. Everything a params file can say is
    # checked here, before any RPC -- a bad setting costs nothing.
    params = KaiDcbParams.model_validate(build_params(len(eps)))

    controller_host, controller_port = CONTROLLER
    storage_host = STORAGE[0] or controller_host
    storage_port = STORAGE[1]
    measured_bw = (
        MEASURED_BANDWIDTH_GBPS
        if MEASURED_BANDWIDTH_GBPS is not None
        else topology.measured_bandwidth_gbps
    )

    # Header before the probe, so a probe failure arrives with the context
    # of what was about to run against which controller.
    print(f"topology    {topology.name} ({topology.platform})")
    print(f"ranks       {len(eps)}")
    print(f"controller  {controller_host}:{controller_port}")
    print(f"storage     {storage_host}:{storage_port}")
    print(f"measured    {'unset' if measured_bw is None else f'{measured_bw:.1f} Gbps'}")
    tag = (params.trial.get("tags") or ["single"])[0]
    print(f"tag         {tag}")
    print()

    _probe("DSE controller", controller_host, controller_port, PROBE_TIMEOUT_S)
    _probe("DSE storage", storage_host, storage_port, PROBE_TIMEOUT_S)

    trial_ids: list[str] = []

    def trial(ctx: Any) -> dict[str, Any]:
        """One DSE trial. This is the embedded-test body.

        Attached session: the session that configures a trial is the only
        one allowed to start it, so wait() here takes its attached branch
        and awaits the DSE run stream -- which re-raises the stream's real
        exception on failure. A hand-rolled poll() loop would see only a
        coarse state string and throw that cause away.

        Artifact names are unique across the whole run, not per trial, so
        every name a repetition writes carries ctx.repetition.
        """
        # Provenance goes to disk before the first RPC, not after collect:
        # this copy survives a trial that dies mid-run, which the in-memory
        # request_json on the result does not. plugin_dir is the private
        # namespace for exactly this -- None only if storage could not
        # preallocate a run directory.
        dump = (
            None if ctx.plugin_dir is None else ctx.plugin_dir / f"request-rep{ctx.repetition}.json"
        )

        with KaiDcbSession(
            controller_host,
            controller_port,
            storage_host,
            storage_port,
            progress=_print_progress,
        ) as session:
            trial_id = session.configure(params, topology, eps, request_dump_path=dump)
            trial_ids.append(trial_id)
            session.start(trial_id)
            try:
                session.wait(trial_id, timeout=WAIT_TIMEOUT_S)
            except BaseException:
                # Never strand a live DSE trial. BaseException rather than
                # Exception on purpose: Ctrl-C is the case this matters
                # most for, and abort() waits for the server to settle
                # before we propagate.
                session.abort(trial_id)
                raise
            result = session.collect(trial_id, measured_bandwidth_gbps=measured_bw)

        ctx.save_artifact(f"kaidcb_summary_rep{ctx.repetition}", result.frames["summary"])
        if dump is not None:
            # attach, not save: the file is already on disk under the name
            # and extension it should have, and re-saving it would write
            # the same bytes twice.
            ctx.attach_artifact(f"trial_request_rep{ctx.repetition}", dump)
        _report(f"attached collect (rep {ctx.repetition})", result)
        return {
            "jct_seconds": result.metrics.jct_seconds,
            "throughput_gbps": result.metrics.throughput_gbps,
        }

    run = trials.run(
        trial,
        topology=topology,
        repetitions=REPETITIONS,
        name="kaidcb-api-smoke",
        # Persisting is a deliberate choice, not a default: it puts this
        # run in the same tree, and the same numbering, as CLI runs, so
        # `fabricgym results` finds it afterwards. Without it the run is
        # discarded and the artifacts land in temp space.
        storage=FileSystemRepository(results_root=RESULTS_ROOT),
    )

    # --- detached collect: the by-id contract -----------------------------
    # A fresh session, after the configuring one has closed. This is the
    # branch poll() exists for: collect() finds no local record, so it
    # verifies the id against the server's current trial and recovers
    # fabric_model from the fetched binding instead of a local one.
    # request_json is unavailable here by design -- it was never sent from
    # this session.
    #
    # Only the most recent trial is reachable this way: by-id access
    # reaches DSE's current trial and nothing else, so this is the last
    # repetition's id regardless of how many ran.
    trial_id = trial_ids[-1]
    with KaiDcbSession(controller_host, controller_port, storage_host, storage_port) as detached:
        print(f"\ndetached poll  {detached.poll(trial_id)}")
        result = detached.collect(trial_id, measured_bandwidth_gbps=measured_bw)
    _report("detached collect (by id, fresh session)", result)

    print(f"\nexperiment  {run.results.experiment_id}")
    print(f"run         {run.results.run_id}  (id {run.results.id})")
    for name, stats in run.stats.items():
        print(f"  {name:<20} n={stats.n}")
    print("\nartifacts")
    for name, handle in sorted(run.artifacts.items()):
        print(f"  {name:<28} {handle.path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
