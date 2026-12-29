"""Run full JSON Schema validation in addition to the runtime checks."""

import json

from jsonschema import Draft202012Validator, validators
from referencing import Registry, Resource

from services.coordinator.acceptance.boundary import (
    ROOT, SPEC, BoundaryError, Frozen, check_revision, freeze as _freeze,
    instances, loads, read,
)


def _schema():
    goal = read(ROOT / "policy/v1/goal.schema.json")
    registry = Registry().with_resource(goal["$id"], Resource.from_contents(goal))
    schema = read(SPEC / "boundary.schema.json")
    Draft202012Validator.check_schema(schema)
    # JSON Schema normally permits 1.0 as an integer. The project digest
    # distinguishes 1.0 from 1, so require the wire representation to agree.
    types = Draft202012Validator.TYPE_CHECKER.redefine(
        "integer", lambda _, value: type(value) is int
    )
    validator = validators.extend(Draft202012Validator, type_checker=types)
    return validator(schema, registry=registry)


SCHEMA = _schema()


def validate(sample):
    # Also check callers supplying Python objects instead of JSON bytes.
    try:
        json.dumps(sample, allow_nan=False, ensure_ascii=False).encode()
    except (ValueError, TypeError) as exc:
        raise BoundaryError("INVALID_JSON", "sample") from exc
    problem = next(SCHEMA.iter_errors(sample), None)
    if problem:
        raise BoundaryError("INVALID_FIELD", problem.json_path) from problem


def freeze(sample, catalog):
    validate(sample)
    return _freeze(sample, catalog)
