#!/usr/bin/env python3
"""Generate fabricgym_kaidcb/docs/params-reference.md from the vendor proto descriptors.

A hand-written reference of a passthrough surface rots by construction: the
whole point of the passthrough is that vendor additions arrive without our
involvement, so a curated document would silently fall behind. This script
is the reference's only author. It reads:

* ``fabricgym_kaidcb._params.KaiDcbParams`` — for the carrier's two regions.
* the installed proto descriptors — for each documented region's full field
  surface, walked depth-first, including the vendor's declared bounds.
* ``fabricgym_kaidcb._trial.STRUCTURAL_PATHS`` — for the few paths a
  passthrough write cannot win, and why each one has no alternative.
* ``fabricgym_kaidcb.helpers`` — for the convenience fragments, rendered
  from the live signatures rather than a second, drifting list of them.
* ``fabricgym_kaidcb._defaults`` — for which values are fabricgym's opinion
  rather than the vendor's own proto default, and which of those opinions
  *disagree* with a default the vendor declared.

``fabricgym_kaidcb/docs/params-reference.md`` is checked in; ``tests/test_params_reference.py``
regenerates into memory and compares, so drift fails a test instead of
rotting quietly. Regenerate by hand with:

    uv run python scripts/gen_params_reference.py

Comment extraction. ``source_code_info`` is stripped from the descriptors
embedded in this vendor wheel (protoc strips it), so a field's plain doc
comment cannot be read from the descriptor — only from the ``.proto`` text
files shipped in the wheel next to the ``_pb2`` modules. Tooltips survive
because they are a real, compiled-in extension
(``(options.field).tooltip`` / ``(options.enum).tooltip``), read from
``descriptor.GetOptions()`` — and are preferred over the text comment where
both exist, per the task brief.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Mapping, Sequence
from importlib.metadata import version
from pathlib import Path
from typing import Any

import keysight_dse_models
from google.protobuf.descriptor import Descriptor, FieldDescriptor
from keysight_dse_models import common_pb2, dse_infra_pb2, dse_pb2, options_pb2

from fabricgym_kaidcb import _defaults, helpers
from fabricgym_kaidcb._aliases import collective_choices, speed_mode_choices
from fabricgym_kaidcb._params import KaiDcbParams
from fabricgym_kaidcb._protos import enum_names
from fabricgym_kaidcb._trial import STRUCTURAL_PATHS, STRUCTURAL_REASONS
from fabricgym_kaidcb._validation import _MTU_MAX, _MTU_MIN

_VENDOR_PACKAGE = "keysight-dse-models"
_PROTO_DIR = Path(keysight_dse_models.__file__).parent

# The messages this reference documents, and the target of each. `trial` and
# `infrastructure` are the two passthrough roots — the whole config surface.
# nic/layer1/capture are not regions: each is a per-rank subtree reached
# through `trial.binding.custom_binding`, rendered as a section of its own
# because a rank slot's fields repeated inline under the binding walk would
# be the same 60 rows read twice, in the harder place to find them.
_TARGETS: dict[str, Descriptor] = {
    "trial": dse_pb2.Trial.DESCRIPTOR,
    "nic": common_pb2.NicSettings.DESCRIPTOR,
    "layer1": common_pb2.Layer1.DESCRIPTOR,
    "capture": common_pb2.PacketCapture.DESCRIPTOR,
    "infrastructure": dse_infra_pb2.Infrastructure.DESCRIPTOR,
}

# A naive depth-first walk of dse.Trial can recurse arbitrarily deep through
# the vendor's message graph. What keeps it shallow in practice is the cycle
# guard plus _NOT_ENUMERATED's prunes. This is a defensive backstop for a
# message shape this wheel does not currently have, not a limit this wheel's
# graph is expected to reach.
_MAX_DEPTH = 20

# Paths the walk names but does not descend into, and what to tell the
# reader instead. Each still gets its own row with the exact path, so
# nothing disappears — only the subtree below it is left unrendered.
#
# Three reasons, and they are not the same. The per-rank slot subtrees are
# documented better elsewhere: a reader who has found
# `nic_bindings[].nic_settings` wants the `nic` section, not sixty rows
# inlined at depth five. The binding's own infrastructure fields are the
# shell CreateBinding *returns* — the server derives them from the
# `infrastructure` region, and they carry no vendor doc comments (the wheel
# ships the descriptors for `keysight_chakra/infra/*.proto` but not their
# text), so descending would add ~150 rows of "no description in the vendor
# schema". The two sibling `app_config` arms are the only genuine dead ends
# in this document: writing any leaf below one sets the oneof, and
# `validate_trial` rejects a trial whose arm is not `kccb`. Enumerating
# their 145 fields would be 46% of the trial table describing paths that
# cannot be used.
_NOT_ENUMERATED: dict[str, dict[str, str]] = {
    "trial": {
        "mix_of_collectives": (
            "**writing any field below this rejects the trial.** Setting a leaf "
            "here selects the `mix_of_collectives` arm of the `app_config` "
            "oneof, and the kaidcb definition parses `kccb` only — a future "
            "sibling definition (kaidcb_mix) is where this arm belongs"
        ),
        "workload_replay": (
            "**writing any field below this rejects the trial.** Setting a leaf "
            "here selects the `workload_replay` arm of the `app_config` oneof, "
            "and the kaidcb definition parses `kccb` only — a future sibling "
            "definition (kaidcb_replay) is where this arm belongs"
        ),
        "binding.custom_binding.nic_bindings[].nic_settings": (
            "every field is documented in the `nic` section below; write it with "
            "`helpers.for_all_ranks(n_ranks, nic=...)`"
        ),
        "binding.custom_binding.physical_bindings[].layer1": (
            "every field is documented in the `layer1` section below; write it "
            "with `helpers.for_all_ranks(n_ranks, layer1=...)`"
        ),
        "binding.custom_binding.physical_bindings[].capture": (
            "every field is documented in the `capture` section below; write it "
            "with `helpers.for_all_ranks(n_ranks, capture=...)`"
        ),
        "binding.infrastructure": (
            "the low-level `keysight_chakra.infra` graph the server derives from "
            "the `infrastructure` region — a different message from the "
            "`dse_infra.Infrastructure` root documented below, not another view "
            "of it"
        ),
        "binding.infrastructure_profile": (
            "the server's echo of the `infrastructure` region, documented as a "
            "root of its own below"
        ),
        "binding.infra_annotations": ("annotations on the server's derived infrastructure graph"),
    }
}

_CHOICE_FIELDS: dict[str, Callable[[], Sequence[str]]] = {
    "collective": collective_choices,
    "speed_mode": speed_mode_choices,
}

_SCALAR_TYPE_NAMES: dict[int, str] = {
    FieldDescriptor.TYPE_DOUBLE: "double",
    FieldDescriptor.TYPE_FLOAT: "float",
    FieldDescriptor.TYPE_INT64: "int64",
    FieldDescriptor.TYPE_UINT64: "uint64",
    FieldDescriptor.TYPE_INT32: "int32",
    FieldDescriptor.TYPE_FIXED64: "fixed64",
    FieldDescriptor.TYPE_FIXED32: "fixed32",
    FieldDescriptor.TYPE_BOOL: "bool",
    FieldDescriptor.TYPE_STRING: "string",
    FieldDescriptor.TYPE_BYTES: "bytes",
    FieldDescriptor.TYPE_UINT32: "uint32",
    FieldDescriptor.TYPE_SFIXED32: "sfixed32",
    FieldDescriptor.TYPE_SFIXED64: "sfixed64",
    FieldDescriptor.TYPE_SINT32: "sint32",
    FieldDescriptor.TYPE_SINT64: "sint64",
}

_ZERO_VALUES: dict[int, str] = {
    FieldDescriptor.TYPE_DOUBLE: "0.0",
    FieldDescriptor.TYPE_FLOAT: "0.0",
    FieldDescriptor.TYPE_INT64: "0",
    FieldDescriptor.TYPE_UINT64: "0",
    FieldDescriptor.TYPE_INT32: "0",
    FieldDescriptor.TYPE_FIXED64: "0",
    FieldDescriptor.TYPE_FIXED32: "0",
    FieldDescriptor.TYPE_BOOL: "false",
    FieldDescriptor.TYPE_STRING: '""',
    FieldDescriptor.TYPE_BYTES: '""',
    FieldDescriptor.TYPE_UINT32: "0",
    FieldDescriptor.TYPE_SFIXED32: "0",
    FieldDescriptor.TYPE_SFIXED64: "0",
    FieldDescriptor.TYPE_SINT32: "0",
    FieldDescriptor.TYPE_SINT64: "0",
}

# Tallied while walking, purely to report description-source coverage —
# not consumed by generate() itself.
_DESCRIPTION_STATS = {"tooltip": 0, "comment": 0, "none": 0}


# --------------------------------------------------------------------------
# .proto text parsing — the comment-fallback source.
# --------------------------------------------------------------------------

_OPENER_RE = re.compile(r"^\s*(message|enum)\s+(\w+)\s*\{")
_MEMBER_RE = re.compile(
    r"^\s*(?:repeated\s+|optional\s+)*(?:map\s*<[^>]*>|[\w.]+)\s+(\w+)\s*=\s*-?\d+\s*[;\[]"
)

_comment_cache: dict[str, dict[tuple[str, str], str]] = {}


def _clean_comment(lines: list[str]) -> str:
    """Join contiguous ``//`` / ``/* */`` lines into one description line.

    ``BEGIN PRIVATE`` / ``END PRIVATE`` are structural markers this vendor
    proto uses to bracket internal fields, not part of any field's
    description, so they are dropped rather than surfaced as prose.
    """
    words: list[str] = []
    for line in lines:
        text = line
        for marker in ("/**", "/*", "*/", "//"):
            text = text.replace(marker, "")
        text = text.strip(" *")
        if not text or text in ("BEGIN PRIVATE", "END PRIVATE"):
            continue
        words.append(text)
    return " ".join(words)


def _proto_comments(proto_filename: str) -> dict[tuple[str, str], str]:
    """(container name, member name) -> leading doc comment, for one file.

    None of this vendor's ``.proto`` files nest a message or enum inside
    another (verified across all shipped files), so a top-level block's own
    line range can be found with a plain net-brace count over the whole
    file, and every ``NAME = NUMBER`` line found within that range belongs
    to it — including lines inside a ``oneof``, which contributes braces of
    its own but is not a separate container in the descriptor sense. ``""``
    (empty member) holds the container's own leading comment.

    A descriptor can name a ``.proto`` the wheel does not ship — the
    ``keysight_chakra`` and ``google.protobuf`` graphs are compiled in but
    their text is not — so a missing file yields no comments rather than
    killing the generator. Those fields fall back to the tooltip or to "no
    description", which is the truth about them.
    """
    if proto_filename in _comment_cache:
        return _comment_cache[proto_filename]
    try:
        lines = (_PROTO_DIR / proto_filename).read_text().splitlines()
    except FileNotFoundError:
        _comment_cache[proto_filename] = {}
        return _comment_cache[proto_filename]

    comments: dict[tuple[str, str], str] = {}
    depth = 0
    container: str | None = None
    pending: list[str] = []
    in_block_comment = False

    for raw_line in lines:
        stripped = raw_line.strip()
        if in_block_comment:
            pending.append(stripped)
            if "*/" in stripped:
                in_block_comment = False
            continue
        if stripped.startswith("//"):
            pending.append(stripped)
            continue
        if stripped.startswith("/*"):
            pending.append(stripped)
            if "*/" not in stripped:
                in_block_comment = True
            continue
        if not stripped:
            pending = []
            continue
        if depth == 0:
            opener = _OPENER_RE.match(raw_line)
            if opener:
                container = opener.group(2)
                comments[(container, "")] = _clean_comment(pending)
        elif container is not None:
            member = _MEMBER_RE.match(raw_line)
            if member:
                comments[(container, member.group(1))] = _clean_comment(pending)
        pending = []
        depth += raw_line.count("{") - raw_line.count("}")
        if depth <= 0:
            depth = 0
            container = None

    _comment_cache[proto_filename] = comments
    return comments


# --------------------------------------------------------------------------
# Descriptor rendering.
# --------------------------------------------------------------------------


def _is_map(field: FieldDescriptor) -> bool:
    return field.message_type is not None and field.message_type.GetOptions().map_entry


def _field_meta(field: FieldDescriptor) -> options_pb2.FieldMeta:
    result: options_pb2.FieldMeta = field.GetOptions().Extensions[options_pb2.field]
    return result


def _field_type(field: FieldDescriptor) -> str:
    if _is_map(field):
        assert field.message_type is not None
        key = field.message_type.fields_by_name["key"]
        value = field.message_type.fields_by_name["value"]
        value_name = (
            value.message_type.name
            if value.type == FieldDescriptor.TYPE_MESSAGE
            else _SCALAR_TYPE_NAMES.get(value.type, "?")
        )
        return f"map<{_SCALAR_TYPE_NAMES.get(key.type, '?')}, {value_name}>"
    prefix = "repeated " if field.label == FieldDescriptor.LABEL_REPEATED else ""
    if field.type == FieldDescriptor.TYPE_ENUM:
        # drop_zero hides the "unspecified" sentinel — the right call for an
        # enum with real choices, but for the (rare) enum that declares only
        # the sentinel, dropping it leaves nothing to show at all.
        names = enum_names(field.enum_type) or enum_names(field.enum_type, drop_zero=False)
        return prefix + ", ".join(f"`{name}`" for name in names)
    if field.type == FieldDescriptor.TYPE_MESSAGE:
        return prefix + f"message `{field.message_type.name}`"
    return prefix + _SCALAR_TYPE_NAMES.get(field.type, f"type#{field.type}")


def _field_default(field: FieldDescriptor) -> str:
    meta = _field_meta(field)
    if meta.HasField("default"):
        return f"`{meta.default}`"
    if _is_map(field):
        return "`{}`"
    if field.label == FieldDescriptor.LABEL_REPEATED:
        return "`[]`"
    if field.type == FieldDescriptor.TYPE_MESSAGE:
        return "—"
    if field.type == FieldDescriptor.TYPE_ENUM:
        return f"`{field.enum_type.values[0].name}`"
    return f"`{_ZERO_VALUES.get(field.type, '0')}`"


def _field_constraint(field: FieldDescriptor) -> str:
    """The vendor's declared bounds, rendered as a column.

    These are the constraints ProtoOptionValidator enforces, so publishing
    them is the reference telling the truth about what will be rejected —
    and it comes free with a vendor wheel upgrade.
    """
    meta = _field_meta(field)
    low = meta.min if meta.HasField("min") else None
    high = meta.max if meta.HasField("max") else None
    if low is not None and high is not None:
        return f"`{low}`–`{high}`"
    if low is not None:
        return f"`{low}` or more"
    if high is not None:
        return f"up to `{high}`"
    return "—"


def _field_description(field: FieldDescriptor) -> str:
    meta = _field_meta(field)
    if meta.HasField("tooltip") and meta.tooltip.strip():
        _DESCRIPTION_STATS["tooltip"] += 1
        text = str(meta.tooltip).strip()
    else:
        comments = _proto_comments(field.containing_type.file.name)
        text = comments.get((field.containing_type.name, field.name), "").strip()
        if text:
            _DESCRIPTION_STATS["comment"] += 1
        else:
            _DESCRIPTION_STATS["none"] += 1
            text = "*(no description in the vendor schema)*"
    if field.containing_oneof is not None and not field.containing_oneof.name.startswith("_"):
        # A oneof named "_<field>" is not a real oneof: it is protoc's
        # synthetic, one-member oneof for tracking explicit presence on a
        # proto3 "optional" scalar, not a user-facing choice between
        # alternatives. Noting it here would tell the reader they must pick
        # one of a set of exactly one, which is nonsense.
        text += (
            f" Part of the `{field.containing_oneof.name}` oneof — only one of its "
            "members may be set at a time."
        )
    return text


def _md_cell(text: str) -> str:
    return text.replace("\n", " ").replace("|", "\\|").strip()


def _walk(
    descriptor: Descriptor,
    region: str,
    prefix: str,
    ancestors: frozenset[str],
    rows: list[tuple[str, str, str, str, str]],
    depth: int = 0,
) -> None:
    """Depth-first over ``descriptor``'s fields.

    No path is rejected for *where* it lands — with the fence gone there are
    no owned paths to annotate, only the handful of ``STRUCTURAL_PATHS`` a
    later write beats, which get their own section. What a write may still
    hit is a *value* rule: the two sibling ``app_config`` arms are rejected
    by ``validate_trial``, and ``_NOT_ENUMERATED`` labels them as such rather
    than enumerating fields nobody can use.

    The walk stops wherever ``_NOT_ENUMERATED`` has an entry, and names the
    reason in the row rather than leaving the reader to wonder where the
    fields went.

    Descent through a repeated message field renders ``parent[].child``,
    because that is what the user actually writes: the slot index is part of
    the path, and a dotted ``nic_bindings.nic_settings`` would be a path
    that does not exist.
    """
    pruned = _NOT_ENUMERATED.get(region, {})
    for field in descriptor.fields:
        path = f"{prefix}.{field.name}" if prefix else field.name
        row = (path, _field_type(field), _field_default(field), _field_constraint(field))
        if path in pruned:
            rows.append(
                (*row, f"{_field_description(field)} *(not enumerated here — {pruned[path]})*")
            )
            continue
        rows.append((*row, _field_description(field)))
        if field.type == FieldDescriptor.TYPE_MESSAGE and not _is_map(field):
            target = field.message_type
            child_prefix = f"{path}[]" if field.label == FieldDescriptor.LABEL_REPEATED else path
            if target.full_name in ancestors:
                rows.append(
                    (f"{child_prefix}.*", "—", "—", "—", "*(cycle guard — already on this branch)*")
                )
                continue
            if depth + 1 > _MAX_DEPTH:
                rows.append(
                    (f"{child_prefix}.*", "—", "—", "—", f"*(depth limit {_MAX_DEPTH} reached)*")
                )
                continue
            _walk(target, region, child_prefix, ancestors | {target.full_name}, rows, depth + 1)


def _render_table(headers: tuple[str, ...], rows: Sequence[tuple[str, ...]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_md_cell(cell) for cell in row) + " |")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Section 1: the carrier and the helpers over it.
# --------------------------------------------------------------------------

_REGION_ROOTS: dict[str, str] = {
    "trial": "`dse.Trial`",
    "infrastructure": "`Infrastructure`",
}


def _carrier_section() -> str:
    """The carrier's regions, read off the model rather than listed here.

    A third region added to ``KaiDcbParams`` shows up as a row with no
    described root, which is exactly the prompt to document it — the
    alternative, a hand-kept list in this file, would simply omit it.
    """
    rows = [
        (f"`{name}`", _REGION_ROOTS.get(name, "*(undocumented root)*"), "`{}`")
        for name in KaiDcbParams.model_fields
    ]
    table = _render_table(("Region", "Rooted at", "Default"), rows)
    return f"""## The params carrier

Two fields, both plain dicts merged onto their target message, documented
as their own sections below. There is nothing else on the carrier: no
friendly scalar shadows a vendor field, so no convenience closes off a
vendor path.

{table}

The everyday knobs are CLI flags — `--collective`, `--sizes`, `--dscp`,
`--pfc-priorities`, `--vlan-id`, `--ethernet-mtu`, `--speed-mode` and the
rest — which emit `helpers` fragments into the `trial` region rather than
carrying types of their own. Writing the same proto path directly is a
precedence question, not an error: the flags and the passthrough merge in a
defined order (module, then flag), and the last write wins. `--collective`
and `--speed-mode` accept either a fabricgym short alias or any canonical
vendor enum name reachable in this wheel, so a vendor addition (e.g.
`ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE`) is usable immediately with no code
change here.
"""


def _signature_of(fn: Callable[..., Any]) -> str:
    """``name(params)``, from the live signature.

    Rendered from ``inspect`` rather than transcribed, so a helper whose
    arguments change cannot be documented wrongly. The return annotation is
    dropped — every helper returns the same ``dict[str, Any]`` fragment, so
    the column would be a constant.
    """
    signature = inspect.signature(fn).replace(return_annotation=inspect.Signature.empty)
    return f"{fn.__name__}{signature}".replace("'", "")


def _first_docstring_line(fn: Callable[..., Any]) -> str:
    return (inspect.getdoc(fn) or "").strip().split("\n")[0]


def _helpers_section() -> str:
    """Every public helper, with its live signature and summary line.

    Driven by ``helpers.__all__``: a helper added without a line here is
    impossible, and one deleted cannot linger as documentation for a
    function that no longer exists.
    """
    rows = [
        (
            f"`helpers.{_signature_of(getattr(helpers, name))}`",
            _first_docstring_line(getattr(helpers, name)),
        )
        for name in helpers.__all__
    ]
    table = _render_table(("Helper", "What it returns"), rows)
    choices = "\n".join(
        f"* `helpers.{name}` accepts: " + ", ".join(f"`{c}`" for c in fn())
        for name, fn in _CHOICE_FIELDS.items()
    )
    return f"""## Helpers

Convenience over the passthrough, as *fragments* — never a second schema.
Each returns a plain dict rooted at the vendor message it configures, so a
fragment is merged, composed with `helpers.deep_merge`, or written by hand
at the same path, interchangeably. Nothing a helper writes is unreachable
without it.

The per-rank helpers return `NicSettings`- and `Layer1`-rooted fragments;
`helpers.for_all_ranks` is the only one that knows the binding path,
lifting those to the `trial` root for every rank at once. It also lifts a
`capture` fragment, which no helper produces — packet capture has no
everyday knob to expand, so it is written by hand at its own path.

{table}

The two alias-taking helpers accept a fabricgym short alias or any
canonical vendor enum name in this wheel — both lists are read from the
installed descriptors, so a vendor addition is usable with no code change:

{choices}
"""


# --------------------------------------------------------------------------
# Section 2: passthrough regions.
# --------------------------------------------------------------------------

_REGION_INTROS: dict[str, str] = {
    "trial": (
        "The whole `dse.Trial` root: the transport, the KCCB benchmark "
        "shape, workspace naming, impairments, simulation settings, and — "
        "through `binding.custom_binding` — every per-rank setting. Every "
        "path below is writable. Two of them are worth knowing before you "
        "write them: `app_config` is a oneof and the kaidcb definition "
        "parses its `kccb` arm only, so selecting `mix_of_collectives` or "
        "`workload_replay` picks a trial model whose results this "
        "definition cannot read (`validate_trial` says so by name rather "
        "than letting the run produce an unreadable shape); and `platform` "
        "and `tags` are re-asserted after your values merge — see "
        '"structural writes" below.'
    ),
    "nic": (
        "Per-rank NIC settings: addressing, congestion control (ECN / PFC "
        "/ DCQCN), VLAN tagging, QoS, packet capture, and transport-"
        "specific settings. Reached at "
        "`trial.binding.custom_binding.nic_bindings[i].nic_settings`, or "
        "written for every rank at once with "
        "`helpers.for_all_ranks(n_ranks, nic=...)`. "
        "`mac_address`, `ipv4_addressing`, `ethernet_mtu`, "
        "the PFC off-state and `roce_transport_settings` are *seeded* from "
        "the deployed topology and from fabricgym's defaults before your "
        "values merge, so writing one overrides the seed. `validate_trial` "
        "then checks the assembled result by value — a gateway that "
        "disagrees with the fabric SVI is an error whoever wrote it."
    ),
    "layer1": (
        "Port-level PHY settings, per rank, at "
        "`trial.binding.custom_binding.physical_bindings[i].layer1`. "
        "`speed_mode` is seeded from the deployed topology and overridable "
        "— write the path, or use `--speed-mode` / "
        "`helpers.for_all_ranks(n_ranks, layer1=helpers.speed_mode(...))`. "
        "A wrong speed drops the link, which is loud, so seeding it rather "
        "than enforcing it is safe."
    ),
    "capture": (
        "Packet capture configuration, per rank, at "
        "`trial.binding.custom_binding.physical_bindings[i].capture` — or "
        "`helpers.for_all_ranks(n_ranks, capture=...)`. fabricgym holds no "
        "default here and never writes the field, so a capture config the "
        "server's binding shell arrived with survives assembly untouched."
    ),
    "infrastructure": (
        "The host and fabric shape described to DSE, and an input to "
        "`CreateBinding` rather than a field of `Trial` — which is why it "
        "is a region of its own. `fabric` is derived from the deployed "
        "topology as a *seed*, so writing it is how a deliberate blackbox "
        "comparison against that derived Clos is expressed. `host.count` "
        "is derived from the endpoint list and `host.<arm>.npu_count`, and "
        'is re-asserted after your values merge — see "structural writes" '
        "below. Set the npu_count instead; it is the input the count is "
        "computed from."
    ),
}


def _passthrough_regions_section() -> str:
    # Not "## Passthrough regions": there are two of those, as "The params
    # carrier" says two sections above, and this heading covers five
    # sections. The three extra are per-rank subtrees inside `trial`, given
    # sections of their own only so the trial walk can point at them instead
    # of inlining sixty fields at depth five. The old heading reproduced the
    # pre-passthrough framing, in which nic/layer1/capture were regions of
    # the carrier — which is exactly the shape this branch removed.
    parts = [
        "## Passthrough regions, and the per-rank subtrees inside `trial`\n\n"
        "`trial` and `infrastructure` are the two regions. `nic`, `layer1` and\n"
        "`capture` are not: each is a per-rank subtree reached through\n"
        "`trial.binding.custom_binding` and written with\n"
        "`helpers.for_all_ranks`, tabled here so the `trial` walk can name the\n"
        "slot path and point at it rather than inline it.\n"
    ]
    for region, descriptor in _TARGETS.items():
        rows: list[tuple[str, str, str, str, str]] = []
        _walk(descriptor, region, "", frozenset({descriptor.full_name}), rows)
        table = _render_table(
            ("Path", "Type", "Vendor default", "Vendor bounds", "Description"), rows
        )
        parts.append(
            f"### `{region}` — `{descriptor.full_name}`\n\n{_REGION_INTROS[region]}\n\n{table}\n"
        )
    return "\n".join(parts)


# --------------------------------------------------------------------------
# Section 3: structural writes.
# --------------------------------------------------------------------------


def _structural_writes_section() -> str:
    """The paths a passthrough write cannot win, from ``STRUCTURAL_PATHS``.

    Rendered from the tuple the assembly itself declares, so this section
    cannot claim a path is structural after the code stopped treating it
    that way — or miss one it started treating that way.
    """
    rows = [(f"`{path}`", STRUCTURAL_REASONS[path]) for path in STRUCTURAL_PATHS]
    table = _render_table(("Path", "Why it is not a parameter"), rows)
    return f"""## Structural writes

Everything in the tables above is writable, and a value you write reaches
the wire as written. These four paths are the exception, and they are the
whole exception: fabricgym writes them *after* your values merge, so a
passthrough write to one is silently overwritten rather than rejected.

They are here because there is no user-expressible alternative — each is
identity or provenance rather than configuration. Nothing else is
re-asserted: the topology-derived speed, addressing, congestion control and
`infrastructure.fabric` are all *seeds*, merged before your values, so
writing one of those paths overrides it. That is how a deliberate blackbox
comparison, a per-rank address plan, or a non-default port speed is
expressed.

Whether a value is *correct* is a separate question from who wrote it:
`validate_trial` checks the assembled trial by value, so a gateway that
disagrees with the fabric SVI is an error whether you wrote it or fabricgym
computed it.

{table}
"""


# --------------------------------------------------------------------------
# Section 4: our defaults.
# --------------------------------------------------------------------------


def _flatten(prefix: str, data: Mapping[str, Any]) -> list[tuple[str, Any]]:
    items: list[tuple[str, Any]] = []
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, Mapping):
            items.extend(_flatten(path, value))
        else:
            items.append((path, value))
    return items


def _render_leaf_value(value: Any) -> str:
    if isinstance(value, bool):
        return f"`{str(value)}`"
    if isinstance(value, list):
        return f"`{value!r}`"
    return f"`{value!r}`" if not isinstance(value, str) else f"`{value}`"


_DEFAULTS_BY_REGION: dict[str, dict[str, Any]] = {
    "trial": _defaults.TRIAL_DEFAULTS,
    "nic": _defaults.NIC_DEFAULTS,
    "layer1": _defaults.LAYER1_DEFAULTS,
    "infrastructure": _defaults.INFRASTRUCTURE_DEFAULTS,
}


def _resolve_field(region: str, path: str) -> FieldDescriptor | None:
    """The descriptor field at ``region.path``, or None if it does not resolve.

    Not resolving is not an error here: a oneof arm spelled as a key, or a
    field a future wheel drops, simply has no vendor opinion to compare
    against.
    """
    descriptor: Descriptor | None = _TARGETS.get(region)
    field: FieldDescriptor | None = None
    for part in path.split("."):
        if descriptor is None:
            return None
        field = descriptor.fields_by_name.get(part)
        if field is None:
            return None
        descriptor = field.message_type
    return field


def _vendor_bounds(region: str, path: str) -> str:
    """``` `low` ``` to ``` `high` ``` for prose, read from the descriptor.

    The tables get their bounds from ``_field_constraint``; prose that wants
    to name the same numbers must not retype them, or the one hand-typed
    vendor range in this file rots on the next wheel upgrade — in a document
    whose whole thesis is that ranges are not transcribed.
    """
    field = _resolve_field(region, path)
    if field is None:
        return "the range its descriptor declares"
    meta = _field_meta(field)
    low = f"`{meta.min}`" if meta.HasField("min") else "its declared minimum"
    high = f"`{meta.max}`" if meta.HasField("max") else "its declared maximum"
    return f"{low} to {high}"


def _agrees_with_vendor(field: FieldDescriptor, ours: Any, vendor: str) -> bool:
    """Do our value and the vendor's declared default mean the same thing?

    Two normalizations, because the vendor writes its defaults for a human
    reading a tooltip rather than for a string compare, and without them the
    reference would cry "we diverge" over spellings:

    * An enum default is qualified (``RDMAVerb.VERB_WRITE``) where a params
      dict names the value alone (``VERB_WRITE``).
    * A numeric default is written in whatever form reads best (``50``),
      while ours carries its Python type (``50.0``).
    """
    if field.type == FieldDescriptor.TYPE_ENUM:
        return str(ours) == vendor.rsplit(".", 1)[-1]
    try:
        return float(str(ours)) == float(vendor)
    except ValueError:
        return str(ours) == vendor


def _divergence(region: str, path: str, value: Any) -> str:
    """Mark an opinion that contradicts a default the vendor declared.

    Computed by comparing our value with the descriptor's own ``default``
    option rather than from a curated list of known divergences: a vendor
    wheel that changes its mind about `pfc.enabled` shows up here on the
    next regeneration, which a hand-kept list would not.
    """
    field = _resolve_field(region, path)
    if field is None:
        return "—"
    meta = _field_meta(field)
    if not meta.HasField("default"):
        return "—"
    vendor = str(meta.default)
    if _agrees_with_vendor(field, value, vendor):
        return f"`{vendor}`"
    return f"`{vendor}` — **we diverge**"


def _our_defaults_section() -> str:
    parts = ["## Our defaults\n"]
    parts.append(
        "Every value below is fabricgym's opinion, applied before a "
        "params file's own passthrough values are merged on top — not a "
        "vendor proto default. Any field *not* listed here takes the "
        "vendor's own proto default instead (shown in the passthrough "
        "tables above).\n\n"
        "`infrastructure.fabric` is deliberately absent rather than merely "
        "unmentioned: it is derived from the deployed topology, so it "
        "belongs in the seed layer rather than the opinions layer. It is "
        "still overridable — the derived value merges before your "
        "passthrough, exactly like the values listed here.\n\n"
        "The DCQCN values under `nic.congestion_control.dcqcn_rate_control` "
        "are the recorded reference operating point (0 ReTx at "
        "approximately 95 Gbps on the reference RoCEv2 lab run) — changing "
        "any of them is a default operating-point change, not a docs fix.\n\n"
        "The third column is the vendor's own declared default, and the "
        "rows marked **we diverge** are the ones where fabricgym "
        "deliberately disagrees with it. Those are the rows to read first: "
        "a trial that behaves unlike the vendor's documented out-of-the-box "
        "shape does so *because of a row marked here*, and writing the path "
        "yourself puts you back on the vendor's value.\n\n"
        f"One divergence is a range rather than a value and so is not in the "
        f"tables: the vendor accepts an `ethernet_mtu` from "
        f"{_vendor_bounds('nic', 'ethernet_mtu')}, and `validate_trial` "
        f"rejects anything outside `{_MTU_MIN}`–"
        f"`{_MTU_MAX}`. The lower bound is the smallest IB MTU worth "
        "measuring plus the RoCEv2 WRITE headers that ride under it, so it "
        "rejects a typo like the vendor's own floor of `68` while leaving "
        "every IBTA tier a sweep might vary reachable — including 1024, "
        "which a rounder-looking floor of 1500 would have excluded. Above "
        "the upper bound no NIC in this lab carries. Note that the band says "
        "nothing about whether the *fabric* carries what you set: an MTU "
        "inside the range but larger than the fabric's own is the classic "
        "silent failure, and values off the common set warn for that reason.\n"
    )
    for region, defaults in _DEFAULTS_BY_REGION.items():
        leaves = _flatten("", defaults)
        if not leaves:
            continue
        rows = [
            (f"`{region}.{path}`", _render_leaf_value(value), _divergence(region, path, value))
            for path, value in leaves
        ]
        table = _render_table(("Path", "Our value", "Vendor default"), rows)
        parts.append(f"### `{region}`\n\n{table}\n")
    return "\n".join(parts)


# --------------------------------------------------------------------------
# Assembly.
# --------------------------------------------------------------------------


def generate() -> str:
    vendor_version = version(_VENDOR_PACKAGE)
    header = f"""# KAI DCB Params Reference

Generated from `{_VENDOR_PACKAGE}` version `{vendor_version}` — this is the
contract version this reference describes. **Do not hand-edit**: regenerate
with `uv run python scripts/gen_params_reference.py`, from the source of
truth in `scripts/gen_params_reference.py`. A checked-in test regenerates
this file and compares, so drift between this document and the installed
vendor wheel fails a test instead of rotting quietly.

A kaidcb params module returns two passthrough regions — `trial`, rooted at
`dse.Trial`, and `infrastructure`, rooted at `Infrastructure` — which reach
the vendor surface verbatim. The everyday knobs are CLI flags and
`fabricgym_kaidcb.helpers` fragments over those same regions, so no
convenience closes off a vendor path. There is no hand-mirrored typed
shadow of the vendor schema: every field below is read from this wheel's
own descriptors, so a vendor addition is documented the moment this
reference is regenerated against the new wheel — not whenever someone
remembers to transcribe it.

The tables below still list `nic`, `layer1` and `capture` separately. They
are not regions: each is a per-rank subtree reached through
`trial.binding.custom_binding`, written with `helpers.for_all_ranks`. They
are rendered on their own because the `trial` walk names the slot path and
then points here rather than inlining the same sixty fields at depth five.

**No path is refused because fabricgym computed it.** A value you write
reaches the wire as written, and `validate_trial` then judges the assembled
result *by value*, so a mistake is caught whoever made it and a correct
override is allowed.

Two kinds of path are still not ordinary parameters, and both are called out
where they appear. Four are **structural** — identity and provenance with no
user-expressible alternative, written after your values merge and listed in
"structural writes". Two are **rejected by value**: the `mix_of_collectives`
and `workload_replay` arms of `app_config` select a trial model this
definition cannot read, so writing any field below either one fails
validation by name.
"""
    sections = [
        header,
        _carrier_section(),
        _helpers_section(),
        _passthrough_regions_section(),
        _structural_writes_section(),
        _our_defaults_section(),
    ]
    return "\n".join(sections).rstrip() + "\n"


if __name__ == "__main__":
    out = Path(__file__).parent.parent / "fabricgym_kaidcb" / "docs" / "params-reference.md"
    out.write_text(generate())
    print(f"wrote {out}")
    print(f"description sources: {_DESCRIPTION_STATS}")
