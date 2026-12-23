"""Descriptor machinery for the transparent passthrough.

Opinion-free: this module knows how to read the vendor's protobuf
descriptors and how to merge a mapping onto a message. It knows nothing
about which fields fabricgym has opinions on — that lives in _defaults
and _aliases.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from google.protobuf import json_format
from google.protobuf.descriptor import Descriptor, EnumDescriptor, FieldDescriptor
from google.protobuf.message import Message

_REFERENCE_HINT = (
    "See the generated params reference (fabricgym_kaidcb/docs/params-reference.md) for the "
    "fields this vendor wheel accepts."
)


def enum_names(enum: EnumDescriptor, *, drop_zero: bool = True) -> list[str]:
    """Every value name on ``enum``, in declaration order.

    The zero value is a protobuf-mandated "unspecified" sentinel, not a
    user choice, so it is dropped by default — this is what makes
    descriptor-derived CLI ``choices=`` correct without a curated list.
    """
    return [v.name for v in enum.values if not (drop_zero and v.number == 0)]


def resolve_enum(enum: EnumDescriptor, value: str) -> int:
    """Resolve a proto enum value by name (case-insensitive)."""
    wanted = value.strip().upper()
    for v in enum.values:
        if v.name == wanted:
            return int(v.number)
    valid = ", ".join(enum_names(enum))
    raise ValueError(f"Unknown {enum.name} {value!r}; expected one of: {valid}")


def dict_paths(
    data: Mapping[str, Any], descriptor: Descriptor | None, prefix: str = ""
) -> list[tuple[str, bool]]:
    """Every dotted path a mapping touches, paired with whether it is terminal.

    Two behaviors carry the weight here:

    * **Key normalization.** ParseDict accepts lowerCamelCase alongside
      snake_case, so a params file written as ``ipv4Addressing`` reaches the
      same proto field as ``ipv4_addressing``. Anything reasoning about
      paths — ``npu_count_of``'s divisor read above all — must see them as
      one path, or the camelCase spelling is a silent bypass. Unknown keys
      pass through verbatim; merge_dict raises the better error for those.
    * **Terminality.** A value that is not a mapping (a scalar, a list, or
      ``null``) replaces or clears the field outright rather than merging
      into it. A caller that asks what a params fragment *reaches* needs
      that distinction: writing a branch *mapping* only touches the leaves
      enumerated below it, but writing ``null`` at the same place wipes
      everything under it.
    """
    paths: list[tuple[str, bool]] = []
    for key, value in data.items():
        field = None
        if descriptor is not None:
            field = descriptor.fields_by_name.get(str(key)) or (
                descriptor.fields_by_camelcase_name.get(str(key))
            )
        name = field.name if field is not None else str(key)
        path = f"{prefix}.{name}" if prefix else name
        terminal = not isinstance(value, Mapping)
        paths.append((path, terminal))
        if not terminal:
            sub = (
                field.message_type
                if field is not None and field.type == FieldDescriptor.TYPE_MESSAGE
                else None
            )
            paths.extend(dict_paths(value, sub, path))
    return paths


def path_exists(descriptor: Descriptor, path: str) -> bool:
    """True when ``path`` names a real field reachable from ``descriptor``."""
    current: Descriptor | None = descriptor
    for part in path.split("."):
        if current is None:
            return False
        field = current.fields_by_name.get(part)
        if field is None:
            return False
        current = field.message_type if field.type == FieldDescriptor.TYPE_MESSAGE else None
    return True


def merge_dict(message: Message, data: Mapping[str, Any], *, region: str) -> None:
    """Merge ``data`` onto ``message`` in place, rejecting unknown fields.

    Merge semantics: scalars override, untouched nested fields survive,
    repeated *scalar* fields are replaced wholesale, oneofs switch, enums
    resolve by name — all of that is ParseDict's, and leaves are delegated
    to it so enum-by-name and int64-as-string coercion stay vendor-exact.

    Repeated *message* fields deviate: they merge element-wise onto the
    existing slots rather than replacing the list. ParseDict's wholesale
    replace is correct proto semantics but wrong for the binding shell DSE
    returns — slot i arrives carrying fields fabricgym does not model
    (``qos``, ``ipv6_addressing``, ``packet_capture``), and replacing the
    list drops them. A ``None`` entry leaves that slot untouched, so a
    caller can target a subset of ranks without restating the rest. An
    explicitly EMPTY list is a no-op here (nothing to merge element-wise) —
    clearing a repeated message field is expressed with ``null``, which
    ParseDict clears on.

    Singular message fields are recursed into rather than handed to
    ParseDict as a unit, so a repeated-message descendant is reached at its
    own level; presence is marked with ``SetInParent()`` before recursing,
    mirroring what ParseDict does, so a value with no scalar leaf anywhere
    beneath it (``{}``, or an all-message subtree) still marks the field
    present instead of silently doing nothing.
    """
    if not data:
        return
    _merge_onto(message, data, region=region)


def _merge_onto(message: Message, data: Mapping[str, Any], *, region: str) -> None:
    descriptor = message.DESCRIPTOR
    leaves: dict[str, Any] = {}
    for key, value in data.items():
        field = descriptor.fields_by_name.get(str(key)) or (
            descriptor.fields_by_camelcase_name.get(str(key))
        )
        if field is None:
            # Let ParseDict raise the vendor-shaped error for unknown keys
            # rather than inventing a second dialect of that message.
            leaves[str(key)] = value
            continue
        repeated = field.label == FieldDescriptor.LABEL_REPEATED
        is_message = field.type == FieldDescriptor.TYPE_MESSAGE
        if repeated and is_message and isinstance(value, (list, tuple)):
            slots = getattr(message, field.name)
            for index, entry in enumerate(value):
                if entry is None:
                    continue
                while len(slots) <= index:
                    slots.add()
                if not isinstance(entry, Mapping):
                    raise ValueError(
                        f"keysight.kaidcb: {region} passthrough rejected by the "
                        f"vendor schema — {field.name}[{index}] must be a mapping, "
                        f"got {type(entry).__name__}. {_REFERENCE_HINT}"
                    )
                _merge_onto(slots[index], entry, region=region)
        elif is_message and not repeated and isinstance(value, Mapping):
            # Recurse so a repeated-message descendant is reached. ParseDict
            # would handle this level correctly on its own, but it would
            # replace any repeated message list underneath. Mark presence
            # first, mirroring ParseDict's SetInParent() — otherwise a
            # value like ``{}``, with no scalar leaf anywhere beneath it to
            # trigger a leaf write, would recurse into the field without
            # ever marking it present.
            sub = getattr(message, field.name)
            sub.SetInParent()
            _merge_onto(sub, value, region=region)
        else:
            leaves[str(key)] = value
    if leaves:
        try:
            json_format.ParseDict(leaves, message)
        except json_format.ParseError as exc:
            raise ValueError(
                f"keysight.kaidcb: {region} passthrough rejected by the vendor "
                f"schema — {exc}. {_REFERENCE_HINT}"
            ) from exc
