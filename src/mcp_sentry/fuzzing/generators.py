import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)
MAX_FUZZ_STRING_LEN = 10_000


def resolve_schema_type(prop_schema: dict[str, Any]) -> str | None:
    """Resolve JSON Schema type, unwrapping type lists and anyOf/oneOf nullable unions."""
    raw_type = prop_schema.get("type")
    if isinstance(raw_type, str):
        return raw_type
    if isinstance(raw_type, list):
        for entry in raw_type:
            if isinstance(entry, str) and entry != "null":
                return entry
    for union_key in ("anyOf", "oneOf"):
        branches = prop_schema.get(union_key)
        if isinstance(branches, list):
            for branch in branches:
                if isinstance(branch, dict):
                    branch_type = resolve_schema_type(branch)
                    if branch_type and branch_type != "null":
                        return branch_type
    return None


def generate_edge_cases(
    schema: dict[str, Any],
    default_overrides: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    properties = schema.get("properties", {})

    baseline: dict[str, Any] = {}
    for prop_name, prop_schema in properties.items():
        if default_overrides and prop_name in default_overrides:
            baseline[prop_name] = default_overrides[prop_name]
        else:
            prop_type = resolve_schema_type(prop_schema)
            baseline[prop_name] = DEFAULT_VALUES.get(prop_type) if prop_type else None

    results: list[dict[str, Any]] = []
    for prop_name, prop_schema in properties.items():
        prop_type = resolve_schema_type(prop_schema)
        generator = TYPE_TO_GENERATOR.get(prop_type) if prop_type else None

        if generator is None:
            logger.warning(
                f"Skipping property '{prop_name}': no edge-case generator for type {prop_type!r}"
            )
            continue

        for edge_value in generator():
            case = baseline.copy()
            case[prop_name] = edge_value
            results.append(case)

    return results


DEFAULT_VALUES: dict[str, Any] = {
    "string": "default",
    "integer": 1,
    "boolean": False,
    "object": {},
    "array": [],
}


def _string_edge_cases() -> list[str]:
    return [
        "",
        "a" * MAX_FUZZ_STRING_LEN,
        "特殊字符",
        "null\0byte",
        "newline\ncharacter",
        "tab\tcharacter",
        "emoji😊",
        "\x00",
    ]


def _integer_edge_cases() -> list[int]:
    return [
        0,
        -1,
        1,
        -(2**31),
        2**31 - 1,
        -(2**63),
        2**63 - 1,
    ]


def _boolean_edge_cases() -> list[Any]:
    return [True, False, "true", "false", 1, 0, None]


def _build_nested(depth: int) -> dict[str, Any] | str:
    if depth == 0:
        return "leaf"
    return {"nested": _build_nested(depth - 1)}


def _object_edge_cases() -> list[dict[str, Any]]:
    nested: dict[str, Any] = {"nested": "leaf"}
    for _ in range(9):
        nested = {"nested": nested}

    return [{}, nested]


def _array_edge_cases() -> list[list[Any]]:
    return [
        [],
        [i for i in range(MAX_FUZZ_STRING_LEN)],
    ]


TYPE_TO_GENERATOR: dict[str, Callable[[], list[Any]]] = {
    "string": _string_edge_cases,
    "integer": _integer_edge_cases,
    "boolean": _boolean_edge_cases,
    "object": _object_edge_cases,
    "array": _array_edge_cases,
}
