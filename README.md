# fabricgym-kaidcb

Keysight KAI DCBuilder workload plugin for `fabricgym`.

This plugin registers the `keysight.kaidcb` workload, which drives collective traffic
(All-to-All, AllReduce, etc.) on Keysight AresONE / similar chassis via Keysight's DSE
(Data Stream Engine) controller running in Docker.

## Installation

```bash
uv pip install fabricgym-kaidcb
# or, from source:
uv pip install -e .
```

Running a trial also needs the Keysight DSE packages (`keysight-dse-client`,
`keysight-dse-models`, `keysight-chakra`), which Keysight provides directly.
Install them beside the plugin from the wheels Keysight gave you:

```bash
uv pip install keysight_chakra-*.whl keysight_dse_client-*.whl keysight_dse_models-*.whl
```

They are not a declared extra: uv resolves every extra when it locks, so
naming packages that exist only as Keysight wheels would break `uv sync` for
anyone without them. Without them the plugin still installs, registers the
workload and renders kaidcb reports, and a run stops with an error naming the
three packages.

After installation, `fabricgym` discovers the plugin automatically via the
`fabricgym.workloads` entry point.

## Usage

```bash
fabricgym run kaidcb \
    --topology fabric/deployed/physical-l2-aresone@example-aresone-lab.yaml \
    --iteration 2 \
    --ethernet-mtu 4500 \
    --tag smoke-test
```

The full documentation (the command line, params modules, the Python
library, validation and what the fabric must provide) is this package's
docs bundle in `fabricgym_kaidcb/docs/`, which FabricGym's docs site
mounts under the plugin's page. The generated
[params reference](fabricgym_kaidcb/docs/params-reference.md) lists every
field the installed vendor wheel accepts.

## Plugin contract

The plugin uses fabricgym's `WorkloadDefinition`-based plugin interface:

- Registered via `[project.entry-points."fabricgym.workloads"]` in `pyproject.toml`.
- The public session API (`KaiDcbSession`, `KaiDcbParams`, `KaiDcbTrialResult`) drives
  the DSE controller directly via `keysight_dse_client` over gRPC (no intermediate
  pytest subprocess or sidecar container).
- CLI workload name is `kaidcb`: everyday flags emit `helpers` fragments,
  and `--params-module` reaches the rest of the vendor surface.
- Docs are registered via `[project.entry-points."fabricgym.docs"]`, naming
  the `fabricgym_kaidcb.docs` bundle (`public: true`).

## Development

The committed `pyproject.toml` pins `fabricgym` to an immutable git tag so fresh
clones work without a sibling checkout. To develop against a local editable
fabricgym source tree:

```
~/your-git-dir/
├── fabricgym/                  ← sibling checkout for dev-link
└── fabricgym-kaidcb/          ← you are here
```

```bash
pre-commit install --hook-type pre-commit --hook-type post-commit --hook-type pre-push
uv sync                         # FabricGym from PyPI
just dse                        # the DSE packages, if you have them (below)

just dev-link                   # rewrite pyproject to path = "../fabricgym"
uv run pytest                   # tests against your local fabricgym source
```

kaidcb drives DSE through three packages Keysight provides directly:
`keysight-dse-client`, `keysight-dse-models` and `keysight-chakra`. List the
wheel files you received in `wheels/requirements.txt` and run `just dse`, or
install them with `uv pip install`.
A plain `uv sync` removes them again (it is exact); `just setup`, `just
dev-link` and `just unlink` sync with `--inexact` and keep them, and `uv run`
never removes them. Tests that need them skip with "needs the Keysight DSE
wheels" when they are absent; CI accepts that skip only in the `test:no-dse`
job (`KAIDCB_DSE_ABSENT_OK=1`), and fails the full job on any skip.

`just dev-link` adds a `[tool.uv.sources]` block pointing FabricGym at
`../fabricgym` (editable); `just unlink` removes it, so FabricGym comes from
PyPI again. You generally don't need to `unlink` manually — `git commit`
is transparent: the pre-commit hook swaps pyproject out of dev-link mode
for the commit and the post-commit hook restores it. The swap is no-op when
pyproject is already in release form. (Requires the `pre-commit install`
above; without it the dev-link state would leak into a commit.)
