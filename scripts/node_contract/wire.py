"""Reference check of a wire value against the schema; the Rust and TypeScript outputs decode the same rules."""
from __future__ import annotations

import re


def scalar_valid(kind: str, value: object) -> bool:
    """One scalar encoding's text rules. Byte and numeric bounds are separate (`check`)."""
    if type(value) is not str:
        return False
    if kind == "bytes":
        return re.fullmatch(r"(?:[0-9a-f]{2})*", value) is not None
    if kind == "hex32":
        return re.fullmatch(r"[0-9a-f]{64}", value) is not None
    if kind == "finite-f64-bits":
        return (re.fullmatch(r"[0-9a-f]{16}", value) is not None
                and int(value, 16) & 0x7ff0000000000000 != 0x7ff0000000000000)
    if kind == "uuid":
        return re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value) is not None
    if kind == "i32":
        return (re.fullmatch(r"0|-?[1-9][0-9]*", value) is not None and len(value) <= 11
                and -(2**31) <= int(value) <= 2**31 - 1)
    if kind == "text":
        return not any(ord(c) < 32 or 127 <= ord(c) <= 159 or 0xD800 <= ord(c) <= 0xDFFF for c in value)
    if kind == "utf8":
        return not any(0xD800 <= ord(c) <= 0xDFFF for c in value)
    if kind in {"u32", "u64"}:
        return (re.fullmatch(r"0|[1-9][0-9]*", value) is not None and len(value) <= 20
                and int(value) <= (2 ** (32 if kind == "u32" else 64) - 1))
    return False


def check(rows: list[dict], name: str, value: object) -> None:
    """Raise ValueError unless `value` is exactly a wire `name`: no unknown or missing fields, no wrong types."""
    definitions = {row["name"]: row for row in rows}
    _check(definitions, name, value)


def _check(definitions: dict, name: str, value: object) -> None:
    row = definitions[name]
    kind = row["kind"]
    if kind == "scalar":
        if row["encoding"] == "bool":
            if type(value) is not bool:
                raise ValueError(f"invalid {name}")
            return
        if not scalar_valid(row["encoding"], value):
            raise ValueError(f"invalid {name}")
        if row["encoding"] in {"text", "utf8", "bytes"}:
            size = len(value) // 2 if row["encoding"] == "bytes" else len(value.encode("utf-8"))
            if not row["min_bytes"] <= size <= row["max_bytes"]:
                raise ValueError(f"invalid {name} length")
        if "minimum" in row and not row["minimum"] <= int(value) <= row["maximum"]:
            raise ValueError(f"invalid {name} range")
    elif kind == "record":
        fields = {field["name"]: field["type"] for field in row["fields"]}
        if type(value) is not dict or set(value) != set(fields):
            raise ValueError(f"unknown or missing {name} fields")
        for field, field_type in fields.items():
            _check(definitions, field_type, value[field])
    elif kind == "union":
        variants = {variant["tag"]: variant["type"] for variant in row["variants"]}
        if (type(value) is not dict or set(value) != {"kind", "value"}
                or type(value["kind"]) is not str or value["kind"] not in variants):
            raise ValueError(f"invalid {name} variant")
        _check(definitions, variants[value["kind"]], value["value"])
    elif kind == "optional":
        if value is not None:
            _check(definitions, row["item"], value)
    elif kind == "list":
        if type(value) is not list or not row.get("min_items", 0) <= len(value) <= row["max_items"]:
            raise ValueError(f"invalid {name} list")
        for item in value:
            _check(definitions, row["item"], item)
        if row.get("unique") and any(item in value[:index] for index, item in enumerate(value)):
            raise ValueError(f"duplicate {name} item")
    else:
        raise ValueError(f"unsupported {name} kind")
