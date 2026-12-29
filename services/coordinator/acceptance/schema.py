"""Evaluate the closed, repository-owned acceptance/v1 wire vocabulary.

Only local references are resolved. Changes to the schema vocabulary must
also pass the independent Draft 2020-12 checks in quality/contracts.
"""
from __future__ import annotations

import re
from functools import lru_cache

from ..sops import canonical_json
from .boundary import ROOT, SPEC, BoundaryError, read

_TYPES = {"array": list, "object": dict, "string": str, "integer": int, "boolean": bool}
_KEYWORDS = {
    "$schema", "$id", "$ref", "$defs", "title", "description", "type", "properties",
    "required", "additionalProperties", "propertyNames", "items", "uniqueItems",
    "minItems", "maxItems", "minProperties", "maxProperties", "minLength", "maxLength",
    "minimum", "maximum", "pattern", "allOf", "oneOf", "const", "enum",
}


@lru_cache(maxsize=1)
def _documents():
    return read(SPEC / "boundary.schema.json"), read(ROOT / "policy/v1/goal.schema.json")


def _check(value, rule, root, path):
    if rule.keys() - _KEYWORDS:
        raise RuntimeError("unsupported acceptance schema keyword")
    if "$ref" in rule:
        ref = rule["$ref"]
        if ref.startswith("#/$defs/"):
            return _check(value, root["$defs"][ref[8:]], root, path)
        goal = _documents()[1]
        if ref != goal["$id"]:
            raise RuntimeError("unexpected acceptance schema reference")
        return _check(value, goal, goal, path)

    def require(condition, location=path):
        if not condition:
            raise BoundaryError("INVALID_FIELD", location)

    if "type" in rule:
        require(type(value) is _TYPES[rule["type"]])
    if "const" in rule:
        require(type(value) is type(rule["const"]) and value == rule["const"])
    if "enum" in rule:
        require(value in rule["enum"])
    for branch in rule.get("allOf", []):
        _check(value, branch, root, path)
    if "oneOf" in rule:
        matches = 0
        for branch in rule["oneOf"]:
            try:
                _check(value, branch, root, path)
                matches += 1
            except BoundaryError:
                continue
        require(matches == 1)
    if type(value) is int:
        require(rule.get("minimum", value) <= value <= rule.get("maximum", value))
    if isinstance(value, (str, list, dict)):
        unit = {str: "Length", list: "Items", dict: "Properties"}[type(value)]
        require(rule.get("min" + unit, 0) <= len(value) <= rule.get("max" + unit, len(value)))
    if isinstance(value, str) and "pattern" in rule:
        require(re.search(rule["pattern"], value))
    if isinstance(value, list):
        if rule.get("uniqueItems"):
            require(len({canonical_json(item) for item in value}) == len(value))
        if "items" in rule:
            for i, item in enumerate(value):
                _check(item, rule["items"], root, f"{path}[{i}]")
    if isinstance(value, dict):
        for key in rule.get("required", []):
            require(key in value, f"{path}.{key}")
        for key, item in value.items():
            location = f"{path}.{key}"
            require(isinstance(key, str))
            if "propertyNames" in rule:
                _check(key, rule["propertyNames"], root, location)
            child = rule.get("properties", {}).get(key, rule.get("additionalProperties", True))
            require(child is not False, location)
            if isinstance(child, dict):
                _check(item, child, root, location)


def validate_document(value, field=None):
    schema, _ = _documents()
    if field is None:
        rule = schema
    elif field in schema["properties"]:
        rule = schema["properties"][field]
    else:
        rule = schema["$defs"][field]
    _check(value, rule, schema, "$" if not field else "$." + field)
