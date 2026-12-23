# Usage

## Command line

```bash
fabricgym run kaidcb \
    --topology fabric/deployed/physical-l2-aresone@example-aresone-lab.yaml \
    --iteration 2 \
    --ethernet-mtu 4500 \
    --tag smoke-test
```

Everyday knobs are flags; `fabricgym run kaidcb --help` lists them all
(`--collective`, `--sizes`, `--iteration`, `--iteration-delay`,
`--ethernet-mtu`, `--dscp`, `--pfc-priorities`, `--vlan-id`,
`--vlan-priority`, `--speed-mode`, `--npu-per-host`, `--tag`,
`--controller`, `--storage`, plus the generic `run` flags). Each flag is
sugar: it emits a `helpers` fragment into the same passthrough everything
else goes through, so no flag closes off a vendor path. `--collective` and
`--speed-mode` accept every value the installed vendor wheel supports.
Their choices are generated from the proto descriptors at CLI startup, so
a newer wheel grows the CLI with no code change.

### Lab settings in the site file

The lab facts, `--controller`, `--storage`, `--speed-mode` and
`--ethernet-mtu`, can live in the site file's `plugins.kaidcb` block instead
of on every command line:

```yaml
plugins:
  kaidcb:
    controller: dse.example:50011
    storage: dse.example:49909
    speed_mode: 100g_nrz_rs_fec   # optional
    ethernet_mtu: 4500            # optional
```

`controller` and `storage` are required in the block; an unknown key is
refused and named. A flag you give always wins over the block, and a
`--params-module` value wins over the block too. The run
records the controller, storage and speed mode it actually used (and the
resolved MTU) in its artifacts. With neither a block nor a flag the
controller is `localhost:50001` and the storage is the controller's host on
port 49999.

To reach anything beyond the everyday knobs, pass `--params-module`:

```bash
fabricgym run kaidcb \
    --topology fabric/deployed/physical-l2-aresone@example-aresone-lab.yaml \
    --params-module examples/params_dcqcn_sweep.py \
    --tag dcqcn-smoke
```

A params module is a Python file exposing `params(n_ranks)`, not YAML.
Every real config sets per-rank values, whose list length is the rank
count, and a static file cannot know that. Give several, comma-separated,
to compose them. They are applied in order and a later module wins, so a
fabric contract, an operating point and a workload shape can stay three
separate files:

```bash
fabricgym run kaidcb \
    --topology fabric/deployed/physical-l2-aresone@example-aresone-lab.yaml \
    --params-module fabric.py,dcqcn-reference.py,all-to-all.py
```

A flag always wins over the same setting in a params module, which always
wins over FabricGym's own defaults.

## Python library

```python
from pathlib import Path

from fabricgym import trials
from fabricgym.fabric import DeployedTopology
from fabricgym.workloads import endpoints
from fabricgym_kaidcb import KaiDcbParams, KaiDcbSession, helpers

topology = DeployedTopology.load_yaml(
    Path("fabric/deployed/physical-l2-aresone@example-aresone-lab.yaml")
)


def kaidcb_trial(ctx):
    eps = endpoints(topology)
    params = KaiDcbParams(
        trial=helpers.deep_merge(
            helpers.iterations(2),
            helpers.for_all_ranks(len(eps), nic=helpers.mtu(4500)),
            {"tags": ["callable-smoke"]},
        )
    )
    with KaiDcbSession("localhost", 50001) as session:
        trial_id = session.configure(params, topology, eps)
        session.start(trial_id)
        session.wait(trial_id)
        result = session.collect(trial_id, measured_bandwidth_gbps=topology.measured_bandwidth_gbps)
    ctx.save_artifact("kaidcb_summary", result.frames["summary"])
    return {"jct_seconds": result.metrics.jct_seconds}


run = trials.run(kaidcb_trial, topology=topology, repetitions=3)
```

The pieces from core are [`DeployedTopology`][fabricgym.fabric.DeployedTopology],
[`endpoints`][fabricgym.workloads.endpoints] and
[`trials.run`][fabricgym.trials.run].

## Params

`KaiDcbParams` is two passthrough regions and nothing else: `trial`, rooted
at `dse.Trial`, and `infrastructure`, rooted at `dse_infra.Infrastructure`.
`infrastructure` is split out only because it is an input to
`CreateBinding`, which runs before a `Trial` exists. Both are plain dicts
merged onto their target message with unknown fields rejected, so the rest
of the vendor `keysight-dse-models` schema is reachable verbatim. There is
no hand-mirrored typed shadow of the vendor API to fall behind: every field
is read from the installed wheel's own descriptors. The
[KAI DCB Params Reference](params-reference.md) lists them field by field.

Everyday knobs are `fabricgym_kaidcb.helpers` fragments over those same two
regions: `collective`, `sizes`, `iterations`, `mtu`, `dscp`, `pfc`, `vlan`,
`speed_mode`, plus `deep_merge` to compose them and `for_all_ranks` to fan a
per-rank fragment out to every rank. A helper returns a plain dict rooted at
the vendor message it configures, so a fragment can equally be merged,
composed, or written by hand at the same path. Nothing a helper writes is
unreachable without it.

```python
from fabricgym_kaidcb import helpers


def params(n_ranks):
    return {
        "trial": helpers.deep_merge(
            helpers.collective("all_to_all"),
            helpers.sizes(start="128MB", end="2GB", step=2),
            helpers.iterations(5),
            helpers.for_all_ranks(
                n_ranks,
                nic=helpers.deep_merge(helpers.mtu(4500), helpers.dscp(3), helpers.pfc([3])),
            ),
        )
    }
```

`dscp` and `pfc_priorities` have to agree. PFC pauses per priority, and
under stock SONiC's AZURE `DSCP_TO_TC_MAP` only DSCP 3 and 4 reach the
lossless traffic classes at all. Marking traffic into a lossy class while
pausing a lossless one fails on ACK timeouts with every PFC counter reading
zero, which looks like a buffer or MTU problem and is not one. Both default
to the coherent pairing (PFC on at priority 3, DSCP 3), and `validate_trial`
rejects the incoherent combinations rather than letting them run.

`helpers.sizes` (and the `--sizes` flag) accepts three shapes:

- one size: `512MB`;
- an explicit list, the vendor `DatasizeList`: `--sizes 512MB,1GB,2GB` or
  `helpers.sizes(values=["512MB", "1GB", "2GB"])`;
- a geometric sweep: `--sizes 128MB..2GB:2` or
  `helpers.sizes(start="128MB", end="2GB", step=2)`. The step defaults to 2.

On the command line, a malformed step in the sweep form (such as
`128MB..2GB:abc`) raises a bare `ValueError` rather than an error naming
the flag.

Three of the reference's sections, `nic`, `layer1` and `capture`, are not
regions of the carrier. Each is a per-rank subtree reached through
`trial.binding.custom_binding` and written with `helpers.for_all_ranks`.
They are tabled separately only so the `trial` walk can point at them
instead of inlining the same sixty fields at depth five.

The repository's `examples/params_dcqcn_sweep.py` (a size sweep plus a
per-rank DCQCN/ECN override) and `examples/params_multi_priority_pfc.py`
(an algorithm and a multi-priority PFC configuration) are two params
modules the test suite validates and assembles into a trial.

### Validation by value

A params module that disagrees with the fabric it runs against (a wrong
gateway, a mismatched VLAN) produces a trial that blackholes with the same
symptom as an MTU mismatch: hours of triage for a one-line typo, with
nothing in the error to point at the cause. `validate_trial` turns that
into an immediate, named error by checking the *assembled* trial against
the deployed topology. A bad value is caught whoever produced it, FabricGym
included, and an override that is actually correct is allowed rather than
refused for where it came from.

Almost nothing is off-limits: a value you write reaches the wire as
written. The exceptions are four **structural** paths (slot identity, the
platform, the provenance tags and the derived host count), which have no
user-expressible alternative and are re-asserted after your values merge.
The reference lists them, with the reason each has no alternative, under
"structural writes". Allowing everything else means anything no rule names
is permitted. The repository's `docs/validation-gaps.md` inventories what
that costs, and is the place to start when a trial misbehaves in a way that
looks like a params problem with nothing in the error to point at.

## Requirements

- Docker (`docker compose` v2 or later).
- An accessible Keysight DSE controller container image. It is
  parameterized by the `DSE_IMAGE` environment variable in
  `docker/docker-compose.yml` and exposes gRPC on ports 443, 50001 and
  49999.
- A fabric whose [`WorkloadEndpoint`][fabricgym.workloads.WorkloadEndpoint]s
  carry:
  - `control_address`: the chassis REST/DSE address, one per logical host;
  - `fabric_ip`: the IP each rank sources traffic from;
  - `peer_ip`: the next-hop or gateway IP;
  - `port_id`: the chassis-local port identifier;
  - `l1_speed_mode`: the link mode, such as `100g_pam4_rs_fec`.
