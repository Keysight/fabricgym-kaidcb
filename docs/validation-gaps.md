# What validation does not catch

The params surface is a transparent passthrough over the vendor
`keysight-dse-models` schema: a value you write reaches the wire as written,
and `_validation` judges the *assembled* proto by value. That is
allow-by-default. It replaced a deny-by-default ownership fence, which
rejected any write into a fabricgym-computed proto path regardless of the
value it carried.

The trade is deliberate and it is stated in `_validation`'s own module
docstring: a wrong value is now caught whoever produced it, including
fabricgym itself, and a correct override is allowed instead of refused for
its provenance. The cost is that anything no rule names is permitted.

This document is the inventory of what that costs. It exists because the
list is only useful *before* something bites in the lab, and because
enumerating what the old guard covered — rather than asking whether the
replacement works — is what found the last three holes. If a trial ever
misbehaves in a way that looks like a params problem with nothing in the
error to point at, start here.

## Covered — rules that replaced a fence row

Recorded because the list below is otherwise misleading about how large the
hole is. Each of these is a live rule with a test.

| What it catches | Where |
| --- | --- |
| `pfc.enabled` true with empty `priorities` — PFC that pauses nothing | `validate_trial` |
| `ack_dscp`/`nack_dscp` diverging from `data_dscp` (hard error with PFC on, warning with PFC off) | `validate_trial` |
| The transport oneof switched away from `rocev2`, silently discarding its defaults | `validate_trial` |
| The `app_config` oneof switched away from `kccb`, selecting a results shape this definition cannot read | `validate_trial` |
| `vlan_tags` non-empty while `vlan.enabled` is false — the IxNetwork gateway-ARP blackhole | `validate_trial` |
| A VLAN tag priority outside the PFC paused set | `validate_trial` |
| A host `ip_address` outside every declared SVI — which also *shadowed* the VLAN checks | `validate_trial` |
| A gateway outside every declared SVI subnet | `validate_trial` |
| Duplicate `ip_address`/`mac_address` across ranks — the `for_all_ranks` foot-gun | `validate_trial` |
| The `ip_addressing` oneof emptied, which silences the addressing rules above it rather than tripping them (error); or switched to `ipv6_addressing` (warning naming the slots that stopped being checked) | `validate_trial` |
| Fewer binding slots than ranks, from a `null` clearing a repeated field | `validate_trial` |
| `iterations` at its proto3 zero, and a malformed geometric `datasize` range | `validate_trial` |
| `ethernet_mtu` outside fabricgym's 1084-9216 band (error) or off the common set (warning) | `validate_trial` |
| DCQCN enabled with `ecn.data_ecn_bits` at `ECN_DISABLED` | `validate_trial` |
| `infrastructure: {host: null}` clearing the host arm while the derived `host.count` still lands | `validate_infrastructure` |
| A host arm that declares no `npu_count` (`zionex`), whose divisor would silently be 1 | `validate_infrastructure` |
| A passthrough naming two `host_type` arms, where the divisor and the assembled arm can disagree | `npu_count_source` |
| A passthrough write clobbering `chassis_location` | Structural — re-asserted after the merge |

The `infrastructure: {host: null}` row is worth singling out. The fence
guarded *terminal ancestors* of owned paths, not just exact paths, so
clearing `host` reached `host.count` below it. Nothing replaced that
dimension when the fence went, and it surfaced only when the inventory was
walked row by row. The same is true of the `ip_addressing` row: emptying the
oneof silenced five rules at once — gateway-in-SVI, address-in-SVI, both
VLAN/SVI rules, and the duplicate-*address* check — and no rule about a wrong
value could have found it, because there was no wrong value. (The
duplicate-MAC check survives, since the MAC is a sibling field. There is no
prefix rule in `validate_trial` to silence: prefix is checked by
`validate_rank_plan` against topology-derived rank configs, and clearing the
oneof does not reach it.)

## Accepted gaps

Each is real. Each was judged not worth a rule, for the reason given. They
are listed so the judgement can be revisited with evidence rather than
rediscovered from a failed run.

1. **A surplus NIC slot past the rank count is exempt from exactly one
   rule: the `ip_addressing` arm check.** Every other per-slot rule reaches
   it, so this gap is far narrower than "surplus slots are unchecked" — do
   not start a triage from that assumption. The per-slot loop discriminates
   on *content*, not on index: it skips a slot past the rank count only when
   that slot is byte-empty. A surplus slot a passthrough actually wrote is
   checked for MTU, PFC/DSCP coherence, DCQCN/ECN, VLAN and SVI containment
   like any other, and reports against its real index.

   The arm check is the one exception, and deliberately so: it reports that
   the topology-derived `ipv4_addressing` seed was *cleared*, which is only
   true of a slot that was seeded. `_apply_nic_settings` seeds the slots
   below the rank count and no others, so applying it to the surplus would
   report a clearing that never happened.

   What genuinely has no per-slot rules is the **physical** binding: nothing
   under `physical_bindings[]` is walked per slot, so a `layer1` or `capture`
   write is unexamined at any index, surplus or not. That is gap 2 seen from
   the other side.

2. **`chassis_location` and `layer1` have no fabricgym value rules on any
   slot.** `chassis_location` is structural — a user write cannot win — so
   this only becomes live if some future change makes slot identity
   writable, at which point it needs a rule *in the same change*. That
   condition is recorded beside `STRUCTURAL_PATHS` in `_trial.py`, where
   someone making the change will see it.

3. **`ip_prefix` disagreeing with the SVI's prefix length.** The retired
   pre-flight checked prefix equality; `validate_trial` checks subnet
   containment but not prefix equality.

4. **The gateway rule is weaker than the retired pre-flight's.** The
   pre-flight required `rank.gw_ip == svi.ip` exactly; `validate_trial`
   requires only subnet containment. A gateway that is in-subnet but is not
   the SVI address is exactly the "blackholes like an MTU mismatch" symptom
   the fence's motivating docstring described. **This is the sharpest edge on
   the list.** It is currently masked because `validate_rank_plan` still runs
   and still requires the exact match; it becomes live if that pre-flight is
   ever skipped or retired.

5. **`congestion_control` cleared wholesale** (`congestion_control: null`)
   strips the DCQCN reference operating point. The fence caught this with a
   null-at-a-branch rule. With PFC then disabled, no current rule fires.

6. **`ipv6_addressing` is entirely unvalidated.** No fabricgym addressing
   rule covers the arm. Selecting it is no longer *silent* — `validate_trial`
   warns that the IPv4 rules stopped running — but nothing checks what is
   written there.

7. **Proto3-zero blindness.** `ProtoOptionValidator` fills a declared default
   before checking, so a `min` constraint never fires on a field sitting at
   its proto3 zero. This is a property of the vendor's validator. The rules
   that must catch one of those (`iterations`, `ethernet_mtu`) read the real
   message instead of the validated copy.

8. **`trial.platform`, custom collectives, and an empty `datasize_list`.**
   Each was a fence row and each is now reachable. `platform` is re-asserted
   structurally, so the practical exposure is the other two.

9. **`host.count` is a silently-ignored write.** It is computed last, so a
   user value is overwritten rather than honoured, with no error. A usability
   wart rather than a lab risk.

10. **`trial.binding.infrastructure_profile` is unvalidated.** `_session`
    reads it back for `fabric_model` on the detached-collect path and
    degrades to "unknown" if it is clobbered. The consequence is a wrong
    Ideal (%) in reporting rather than a misaimed trial, and the right fix is
    at the read rather than by fencing the write.

11. **`infrastructure.fabric` is unvalidated by design.** It is what replaced
    the `fabric_override` field, and validating it against anything but the
    vendor schema would defeat the blackbox-comparison use it exists for.

12. **`npu_count_source` and the wire can still disagree about the
    *value*, in two narrow shapes.** Naming two `host_type` arms is
    rejected, so the reader and the assembly cannot disagree about which
    *arm* is live. They can still disagree about the number on it:

    * **Both key spellings inside one arm.**
      `{"generic": {"npu_count": 8, "npuCount": 4}}` — the reader prefers
      `npu_count` and returns 8; `ParseDict` takes the last key and wires 4.
      This is reachable through composed params modules, which is the
      headline feature: one module writing `npu_count: 8` and a later one
      writing `npuCount: 4` both survive `load_and_merge`, because they are
      different dict keys.
    * **An arm switched without a count on it.** `{"rackplane": {}}` — the
      reader finds no `npu_count` and falls back to a divisor of 1, while the
      oneof switch discards the `generic` seed, so the wire carries
      `npu_count=0`. `validate_infrastructure` passes it: `rackplane` is a
      legal arm, and although the vendor *does* declare `min: 1` on
      `npu_count`, that constraint cannot fire on a zero — the validator
      fills the declared default of 1 before checking, which is gap 7.

    Both are pre-existing and neither is reachable by accident, which is why
    they are recorded rather than fixed. The failure mode is the same as the
    two-arm case: fabricgym divides the rank count by one number while the
    server is sent another, producing a wrong `host.count` and so a wrong
    ideal baseline, with nothing in the run to point at it.

13. **The two-arm rule matches arm names snake_case only.** `_HOST_TYPE_ARMS`
    is read from the descriptor precisely so a vendor wheel that adds an arm
    is covered without a code change — but the passthrough is matched against
    those names literally, and `ParseDict` also accepts lowerCamelCase. Inert
    in this wheel, where all four arms (`zionex`, `generic`, `rackplane`,
    `trayrack`) are single words and the two spellings coincide. A future
    multi-word arm would not: `superPod` alongside `generic` would slip past
    the two-arm check while still switching the oneof.

## One capability this surface does not express

**Intentionally uniform per-rank addressing.**

The duplicate-addressing rule rejects identical `ip_address` or
`mac_address` across ranks. It is a **by-value** check, so writing the
per-rank slots out longhand with identical values is rejected too — there is
no shape that says "I meant this".

That shape is what the deleted `addressing_override` flag's help text
described as supported: every rank getting the same address and MAC, usable
for L2-only trials and useless for anything needing per-rank addresses.

The rule was kept anyway, for three reasons. A genuine L2-only trial that
simply does not set addresses is skipped by the rule and still works. There
is no evidence in this repo or the lab configs that anyone runs deliberately
uniform addressing. And the fanned-uniform shape is the single most likely
way a `for_all_ranks` addressing write goes wrong, silently.

If that judgement turns out to be wrong, the fix is an explicit opt-out — a
named marker that suppresses this one rule. That is cheaper to add later
than the silent misconfiguration would be to diagnose, which is why it was
not added speculatively. But it is a real reduction in what the surface can
express, and it is the only one, so it belongs here as a decision rather
than a side effect.
