---
public: true
---
# KAI DCBuilder

`fabricgym-kaidcb` registers the `kaidcb` workload. It drives collective
traffic (All-to-All, AllReduce and the rest of the vendor's collectives)
from Keysight AresONE and similar chassis, through the Keysight DSE
controller running in Docker.

There are three ways in:

- **The command line.** `fabricgym run kaidcb` with everyday flags such as
  `--collective`, `--sizes` and `--ethernet-mtu`.
- **Params modules.** Python files passed with `--params-module` that reach
  the whole vendor schema, not only the flags.
- **The Python library.** `KaiDcbSession` drives one trial from your own
  code, for example inside a callable run by
  [`trials.run`][fabricgym.trials.run].

[Usage](usage.md) covers all three, the params model, and what the fabric
must provide. The [KAI DCB Params Reference](params-reference.md) lists every
field the installed vendor wheel accepts. It is generated from the wheel's
own descriptors, so it cannot fall behind the wheel.
