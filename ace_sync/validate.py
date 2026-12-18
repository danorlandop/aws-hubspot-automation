"""Validate request payloads against AWS's own Partner Central API model.

Uses the service definition that ships with botocore, so the checks follow
whatever AWS publishes: required fields, allowed values, patterns and lengths.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

import botocore.session


@lru_cache(maxsize=1)
def _model():
    return botocore.session.get_session().get_service_model("partnercentral-selling")


def _check(shape, value: Any, path: str, errors: list[str]) -> None:
    t = shape.type_name
    if t == "structure":
        if not isinstance(value, dict):
            errors.append(f"{path}: expected object")
            return
        for req in shape.required_members:
            if req not in value or value[req] in (None, ""):
                errors.append(f"{path}.{req}: required")
        for key, sub in value.items():
            if key not in shape.members:
                errors.append(f"{path}.{key}: unknown field")
                continue
            _check(shape.members[key], sub, f"{path}.{key}", errors)
    elif t == "list":
        if not isinstance(value, list):
            errors.append(f"{path}: expected list")
            return
        lo, hi = shape.metadata.get("min"), shape.metadata.get("max")
        if lo is not None and len(value) < lo:
            errors.append(f"{path}: at least {lo} item(s)")
        if hi is not None and len(value) > hi:
            errors.append(f"{path}: at most {hi} item(s)")
        for i, item in enumerate(value):
            _check(shape.member, item, f"{path}[{i}]", errors)
    elif t == "string":
        if not isinstance(value, str):
            errors.append(f"{path}: expected string")
            return
        enum = getattr(shape, "enum", None)
        if enum and value not in enum:
            errors.append(f"{path}: '{value}' not an allowed value")
        lo, hi = shape.metadata.get("min"), shape.metadata.get("max")
        if lo is not None and len(value) < lo:
            errors.append(f"{path}: shorter than {lo}")
        if hi is not None and len(value) > hi:
            errors.append(f"{path}: longer than {hi}")
        pattern = shape.metadata.get("pattern")
        if pattern:
            try:
                ok = re.fullmatch(pattern, value) is not None
            except re.error:
                ok = True  # pattern uses syntax Python's re lacks (e.g. \p{L}); skip
            if not ok:
                errors.append(f"{path}: does not match pattern {pattern}")
    elif t in ("integer", "long"):
        if not isinstance(value, int):
            errors.append(f"{path}: expected integer")


def validate(operation: str, payload: dict[str, Any]) -> list[str]:
    """Return a list of problems; empty means the payload is valid."""
    errors: list[str] = []
    _check(_model().operation_model(operation).input_shape, payload, operation, errors)
    return errors
