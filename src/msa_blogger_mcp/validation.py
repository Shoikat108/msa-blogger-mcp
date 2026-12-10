"""Strict, zero-dependency JSON Schema input validator for MCP tool calls."""

import re
from datetime import datetime
from typing import Any, Dict

ISO_8601_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})$"
)


class ValidationError(ValueError):
    """Raised when tool arguments fail input schema validation."""


def is_valid_iso8601(value: str) -> bool:
    text = value.strip()
    if not ISO_8601_RE.match(text):
        return False
    norm = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        datetime.fromisoformat(norm)
        return True
    except ValueError:
        return False


def validate_tool_Input(tool_name: str, schema: Dict[str, Any], args: Any) -> Dict[str, Any]:
    """Validate MCP tool arguments against an object inputSchema and apply defaults."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValidationError(f"[{tool_name}] Arguments must be a JSON object, got {type(args).__name__}.")

    properties: Dict[str, Dict[str, Any]] = schema.get("properties", {})
    required = schema.get("required", [])
    allow_extra = schema.get("additionalProperties", True)

    if allow_extra is False:
        unknown = sorted(set(args.keys()) - set(properties.keys()))
        if unknown:
            allowed = ", ".join(sorted(properties.keys())) or "(none)"
            raise ValidationError(
                f"[{tool_name}] Unknown parameter(s): {', '.join(unknown)}. Allowed parameters: {allowed}."
            )

    for req_key in required:
        if req_key not in args or args[req_key] is None:
            raise ValidationError(f"[{tool_name}] Missing required parameter '{req_key}'.")

    validated: Dict[str, Any] = {}
    for key, prop in properties.items():
        if key not in args or args[key] is None:
            if "default" in prop:
                validated[key] = prop["default"]
            continue

        val = args[key]
        _validate_value(tool_name, key, val, prop)
        validated[key] = val

    if allow_extra is not False:
        for k, v in args.items():
            if k not in validated and v is not None:
                validated[k] = v

    return validated


def _validate_value(tool_name: str, field: str, val: Any, prop: Dict[str, Any]) -> None:
    expected_type = prop.get("type")

    if expected_type == "string":
        if not isinstance(val, str):
            raise ValidationError(f"[{tool_name}] Parameter '{field}' must be a string, got {type(val).__name__}.")
        min_len = prop.get("minLength")
        if min_len is not None and len(val.strip()) < min_len:
            raise ValidationError(
                f"[{tool_name}] Parameter '{field}' must be a non-empty string (minLength={min_len})."
            )
        max_len = prop.get("maxLength")
        if max_len is not None and len(val) > max_len:
            raise ValidationError(f"[{tool_name}] Parameter '{field}' exceeds maxLength={max_len}.")
        if prop.get("format") == "date-time" and val.strip():
            if not is_valid_iso8601(val):
                raise ValidationError(
                    f"[{tool_name}] Parameter '{field}' must be a valid RFC 3339 / ISO-8601 timestamp "
                    "(e.g., '2026-12-15T10:00:00+06:00' or '2026-12-15T04:00:00Z')."
                )

    elif expected_type == "integer":
        if isinstance(val, bool) or not isinstance(val, int):
            raise ValidationError(f"[{tool_name}] Parameter '{field}' must be an integer, got {type(val).__name__}.")
        if "minimum" in prop and val < prop["minimum"]:
            raise ValidationError(f"[{tool_name}] Parameter '{field}' must be >= {prop['minimum']} (got {val}).")
        if "maximum" in prop and val > prop["maximum"]:
            raise ValidationError(f"[{tool_name}] Parameter '{field}' must be <= {prop['maximum']} (got {val}).")

    elif expected_type == "boolean":
        if not isinstance(val, bool):
            raise ValidationError(f"[{tool_name}] Parameter '{field}' must be a boolean (true/false), got {type(val).__name__}.")

    elif expected_type == "array":
        if not isinstance(val, list):
            raise ValidationError(f"[{tool_name}] Parameter '{field}' must be an array, got {type(val).__name__}.")
        if "minItems" in prop and len(val) < prop["minItems"]:
            raise ValidationError(f"[{tool_name}] Parameter '{field}' must contain at least {prop['minItems']} item(s).")
        if "maxItems" in prop and len(val) > prop["maxItems"]:
            raise ValidationError(f"[{tool_name}] Parameter '{field}' must contain at most {prop['maxItems']} item(s).")
        item_schema = prop.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(val):
                _validate_value(tool_name, f"{field}[{idx}]", item, item_schema)

    if "enum" in prop and val not in prop["enum"]:
        allowed = ", ".join(repr(x) for x in prop["enum"])
        raise ValidationError(f"[{tool_name}] Parameter '{field}' must be one of [{allowed}], got {val!r}.")
