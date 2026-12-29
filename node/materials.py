"""Immutable, content-addressed material snapshots for task inputs.

The web material resolver produces short excerpts plus a SHA-256 digest. This
module adds an explicit, local snapshot store so a task can reference an
immutable material by ``material:<id>`` and a reviewer or node can later verify
that the content still matches its digest. It deliberately performs no network
fetching and writes nothing unless a caller supplies a store directory.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

SCHEMA_VERSION = "1"
MAX_RAW_BYTES = 512 * 1024
MAX_TEXT_CHARS = 512 * 1024
MAX_EXCERPT_CHARS = 1200
MAX_TITLE_CHARS = 160
MAX_LOCATOR_CHARS = 2048
MAX_MEDIA_TYPE_CHARS = 120
MAX_ROLE_CHARS = 32
MAX_LIST_LIMIT = 200
ROLES = ("spec", "reference", "test-data", "counterexample")
DEFAULT_ROLE = "reference"
KINDS = ("url", "repo_path", "other")
_MATERIAL_ID_RE = re.compile(r"^material:([0-9a-f]{16})$")
_DIGEST_RE = re.compile(r"^sha256:([0-9a-f]{64})$")


class MaterialStoreError(ValueError):
    """A material snapshot or reference is invalid or cannot be verified."""


def _now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _bounded_text(value: Any, limit: int, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MaterialStoreError(f"{label} must be a non-empty string")
    if len(value) > limit:
        raise MaterialStoreError(f"{label} exceeds {limit} characters")
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise MaterialStoreError(f"{label} contains control characters")
    return value


def _sha256_bytes(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _material_id(digest: str) -> str:
    match = _DIGEST_RE.fullmatch(digest)
    if match is None:
        raise MaterialStoreError("digest must be sha256:<64 hex>")
    return "material:" + match.group(1)[:16]


@dataclass(frozen=True)
class MaterialRef:
    """A reference to an immutable snapshot plus where/how it was used."""

    id: str
    digest: str
    locator: str
    role: str = DEFAULT_ROLE
    title: str | None = None

    def __post_init__(self) -> None:
        if _MATERIAL_ID_RE.fullmatch(self.id) is None:
            raise MaterialStoreError("material id is invalid")
        if _DIGEST_RE.fullmatch(self.digest) is None:
            raise MaterialStoreError("material digest is invalid")
        if _material_id(self.digest) != self.id:
            raise MaterialStoreError("material id does not match digest")
        _bounded_text(self.locator, MAX_LOCATOR_CHARS, "locator")
        if self.role not in ROLES:
            raise MaterialStoreError(
                "role must be one of " + ", ".join(ROLES)
            )

    def to_source_ref(self) -> dict[str, str]:
        """Serialize to the Goal sourceRefs shape ({ref, locator})."""
        locator = f"{self.digest} {self.locator}".strip()
        if len(locator) > MAX_LOCATOR_CHARS:
            locator = locator[:MAX_LOCATOR_CHARS]
        return {"ref": self.id, "locator": locator}

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": self.id,
            "digest": self.digest,
            "locator": self.locator,
            "role": self.role,
        }
        if self.title:
            result["title"] = self.title
        return result


@dataclass(frozen=True)
class MaterialSnapshot:
    id: str
    digest: str
    locator: str
    kind: str
    title: str
    media_type: str
    role: str
    chars: int
    excerpt: str
    text: str
    raw_base64: str
    bytes: int
    retrieved_at: str
    schema_version: str = SCHEMA_VERSION

    def raw(self) -> bytes:
        try:
            return base64.b64decode(self.raw_base64.encode("ascii"), validate=True)
        except (binascii.Error, ValueError) as error:
            raise MaterialStoreError("snapshot raw content is not valid base64") from error

    def verify(self) -> None:
        raw = self.raw()
        if len(raw) != self.bytes:
            raise MaterialStoreError("snapshot byte count does not match content")
        digest = _sha256_bytes(raw)
        if digest != self.digest:
            raise MaterialStoreError("snapshot content digest does not match")
        if _material_id(digest) != self.id:
            raise MaterialStoreError("snapshot id does not match digest")
        if self.chars != len(self.text):
            raise MaterialStoreError("snapshot character count does not match text")
        if not self.text.startswith(self.excerpt) and self.excerpt:
            raise MaterialStoreError("snapshot excerpt does not match text")
        if self.role not in ROLES:
            raise MaterialStoreError("snapshot role is invalid")
        if self.kind not in KINDS:
            raise MaterialStoreError("snapshot kind is invalid")

    def ref(self, *, locator: str | None = None, role: str | None = None) -> MaterialRef:
        return MaterialRef(
            id=self.id,
            digest=self.digest,
            locator=locator if locator is not None else self.locator,
            role=role if role is not None else self.role,
            title=self.title,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "id": self.id,
            "digest": self.digest,
            "locator": self.locator,
            "kind": self.kind,
            "title": self.title,
            "mediaType": self.media_type,
            "role": self.role,
            "chars": self.chars,
            "excerpt": self.excerpt,
            "text": self.text,
            "rawBase64": self.raw_base64,
            "bytes": self.bytes,
            "retrievedAt": self.retrieved_at,
        }

    @classmethod
    def from_dict(cls, value: Any) -> "MaterialSnapshot":
        if not isinstance(value, Mapping):
            raise MaterialStoreError("snapshot must be an object")
        if value.get("schemaVersion") != SCHEMA_VERSION:
            raise MaterialStoreError("unsupported snapshot schemaVersion")
        required = (
            "id",
            "digest",
            "locator",
            "kind",
            "title",
            "mediaType",
            "role",
            "chars",
            "excerpt",
            "text",
            "rawBase64",
            "bytes",
            "retrievedAt",
        )
        for key in required:
            if key not in value:
                raise MaterialStoreError(f"snapshot is missing {key}")
        if not isinstance(value["chars"], int) or not isinstance(value["bytes"], int):
            raise MaterialStoreError("snapshot counts must be integers")
        snapshot = cls(
            id=value["id"],
            digest=value["digest"],
            locator=value["locator"],
            kind=value["kind"],
            title=value["title"],
            media_type=value["mediaType"],
            role=value["role"],
            chars=value["chars"],
            excerpt=value["excerpt"],
            text=value["text"],
            raw_base64=value["rawBase64"],
            bytes=value["bytes"],
            retrieved_at=value["retrievedAt"],
        )
        snapshot.verify()
        return snapshot


class MaterialStore:
    """Content-addressed snapshots stored as JSON files under ``root``."""

    def __init__(self, root: str | os.PathLike[str]) -> None:
        raw = Path(root).expanduser()
        if not str(raw).strip():
            raise MaterialStoreError("material store root must not be empty")
        self.root = raw.resolve()

    def _path_for_id(self, material_id: str) -> Path:
        match = _MATERIAL_ID_RE.fullmatch(material_id)
        if match is None:
            raise MaterialStoreError("material id is invalid")
        return self.root / f"{match.group(1)}.json"

    def _path_for_digest(self, digest: str) -> Path:
        return self._path_for_id(_material_id(digest))

    def put(
        self,
        *,
        raw: bytes,
        text: str,
        locator: str,
        kind: str = "repo_path",
        title: str | None = None,
        media_type: str = "text/plain",
        role: str = DEFAULT_ROLE,
        retrieved_at: str | None = None,
    ) -> MaterialSnapshot:
        if not isinstance(raw, (bytes, bytearray)):
            raise MaterialStoreError("raw material content must be bytes")
        raw = bytes(raw)
        if len(raw) > MAX_RAW_BYTES:
            raise MaterialStoreError(f"raw material exceeds {MAX_RAW_BYTES} bytes")
        if not isinstance(text, str):
            raise MaterialStoreError("material text must be a string")
        if len(text) > MAX_TEXT_CHARS:
            raise MaterialStoreError(f"material text exceeds {MAX_TEXT_CHARS} characters")
        if any(ord(ch) < 32 and ch not in "\n\t" for ch in text):
            raise MaterialStoreError("material text contains control characters")
        locator = _bounded_text(locator, MAX_LOCATOR_CHARS, "locator")
        if kind not in KINDS:
            raise MaterialStoreError("kind must be one of " + ", ".join(KINDS))
        if role not in ROLES:
            raise MaterialStoreError("role must be one of " + ", ".join(ROLES))
        media_type = _bounded_text(media_type, MAX_MEDIA_TYPE_CHARS, "mediaType")
        resolved_title = (
            title.strip()[:MAX_TITLE_CHARS]
            if isinstance(title, str) and title.strip()
            else locator[:MAX_TITLE_CHARS]
        )
        digest = _sha256_bytes(raw)
        material_id = _material_id(digest)
        snapshot = MaterialSnapshot(
            id=material_id,
            digest=digest,
            locator=locator,
            kind=kind,
            title=resolved_title,
            media_type=media_type,
            role=role,
            chars=len(text),
            excerpt=text[:MAX_EXCERPT_CHARS],
            text=text,
            raw_base64=base64.b64encode(raw).decode("ascii"),
            bytes=len(raw),
            retrieved_at=retrieved_at if isinstance(retrieved_at, str) and retrieved_at else _now(),
        )
        path = self._path_for_id(material_id)
        if path.exists():
            existing = self.get(material_id)
            if existing.digest != digest or existing.text != text:
                raise MaterialStoreError(
                    f"material id collision for {material_id}"
                )
            return existing
        self.root.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            raise MaterialStoreError(f"refusing to write through a symlink: {path}")
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
        try:
            temporary.write_text(
                json.dumps(snapshot.to_dict(), indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink(missing_ok=True)
        return snapshot

    def get(self, reference: str | Mapping[str, Any]) -> MaterialSnapshot:
        if isinstance(reference, Mapping):
            reference = reference.get("ref") or reference.get("id") or ""
        if not isinstance(reference, str) or not reference:
            raise MaterialStoreError("material reference is required")
        if reference.startswith("sha256:"):
            material_id = _material_id(reference)
        else:
            material_id = reference
        path = self._path_for_id(material_id)
        if path.is_symlink() or not path.is_file():
            raise MaterialStoreError(f"material snapshot not found: {material_id}")
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as error:
            raise MaterialStoreError(f"cannot read material snapshot: {error}") from error
        snapshot = MaterialSnapshot.from_dict(value)
        if snapshot.id != material_id:
            raise MaterialStoreError("material snapshot id does not match its file")
        return snapshot

    def has(self, reference: str | Mapping[str, Any]) -> bool:
        try:
            self.get(reference)
        except MaterialStoreError:
            return False
        return True

    def list(self, *, limit: int = 50) -> list[dict[str, Any]]:
        if not isinstance(limit, int) or not 1 <= limit <= MAX_LIST_LIMIT:
            raise MaterialStoreError(f"limit must be 1..{MAX_LIST_LIMIT}")
        if not self.root.is_dir():
            return []
        items: list[dict[str, Any]] = []
        for path in sorted(self.root.glob("*.json")):
            if path.name.startswith("."):
                continue
            try:
                snapshot = self.get(path.stem if path.stem.startswith("material:") else "material:" + path.stem)
            except MaterialStoreError:
                continue
            items.append(
                {
                    "id": snapshot.id,
                    "digest": snapshot.digest,
                    "locator": snapshot.locator,
                    "role": snapshot.role,
                    "title": snapshot.title,
                    "chars": snapshot.chars,
                    "bytes": snapshot.bytes,
                    "retrievedAt": snapshot.retrieved_at,
                }
            )
            if len(items) >= limit:
                break
        return items

    def verify_all(self) -> dict[str, Any]:
        checked = 0
        errors: list[dict[str, str]] = []
        if self.root.is_dir():
            for path in sorted(self.root.glob("*.json")):
                if path.name.startswith("."):
                    continue
                checked += 1
                try:
                    self.get("material:" + path.stem)
                except MaterialStoreError as error:
                    errors.append({"file": path.name, "error": str(error)})
        return {"checked": checked, "errors": errors, "ok": not errors}

    def resolve_source_ref(
        self,
        source_ref: Mapping[str, Any],
    ) -> tuple[MaterialSnapshot, MaterialRef]:
        """Verify a Goal sourceRef pointing at ``material:<id>``."""
        if not isinstance(source_ref, Mapping):
            raise MaterialStoreError("sourceRef must be an object")
        ref = source_ref.get("ref")
        if not isinstance(ref, str) or _MATERIAL_ID_RE.fullmatch(ref) is None:
            raise MaterialStoreError("sourceRef is not a material reference")
        snapshot = self.get(ref)
        locator_raw = source_ref.get("locator")
        if not isinstance(locator_raw, str) or not locator_raw.strip():
            raise MaterialStoreError("material sourceRef requires a locator with digest")
        parts = locator_raw.split(" ", 1)
        digest = parts[0]
        source = parts[1] if len(parts) > 1 else ""
        if _DIGEST_RE.fullmatch(digest) is None:
            raise MaterialStoreError("material locator must start with the snapshot digest")
        if digest != snapshot.digest:
            raise MaterialStoreError("material sourceRef digest does not match snapshot")
        material_ref = MaterialRef(
            id=snapshot.id,
            digest=snapshot.digest,
            locator=source or snapshot.locator,
            role=snapshot.role,
            title=snapshot.title,
        )
        return snapshot, material_ref


def verify_goal_materials(
    goal: Mapping[str, Any] | None,
    store: MaterialStore,
) -> dict[str, Any]:
    """Check every ``material:`` sourceRef in a Goal against the store."""
    checked = 0
    errors: list[dict[str, str]] = []
    for item in (goal or {}).get("sourceRefs") or []:
        if not isinstance(item, Mapping):
            continue
        ref = item.get("ref")
        if not isinstance(ref, str) or not ref.startswith("material:"):
            continue
        checked += 1
        try:
            store.resolve_source_ref(item)
        except MaterialStoreError as error:
            errors.append({"ref": ref, "error": str(error)})
    return {"checked": checked, "errors": errors, "ok": not errors}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect and verify immutable material snapshots."
    )
    parser.add_argument("--store", required=True, metavar="DIR")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--list", action="store_true")
    action.add_argument("--show", metavar="MATERIAL_ID")
    action.add_argument("--verify", action="store_true")
    action.add_argument("--verify-goal", metavar="GOAL_JSON")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--limit", type=int, default=50)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        store = MaterialStore(args.store)
        if args.list:
            items = store.list(limit=args.limit)
            if args.json:
                print(json.dumps({"materials": items}, ensure_ascii=False, indent=2))
            elif not items:
                print("No material snapshots recorded.")
            else:
                for item in items:
                    print(
                        f"{item['id']}  {item['role']:13}  {item['title']}  ({item['locator']})"
                    )
            return 0
        if args.show:
            snapshot = store.get(args.show)
            if args.json:
                print(json.dumps(snapshot.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(f"{snapshot.id}  {snapshot.digest}")
                print(f"locator: {snapshot.locator}")
                print(f"role: {snapshot.role}  kind: {snapshot.kind}  bytes: {snapshot.bytes}")
                print(f"title: {snapshot.title}")
                print(snapshot.excerpt)
            return 0
        if args.verify:
            report = store.verify_all()
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["ok"] else 1
        goal_path = Path(args.verify_goal)
        goal = json.loads(goal_path.read_text(encoding="utf-8"))
        report = verify_goal_materials(goal, store)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1
    except (MaterialStoreError, OSError, ValueError) as error:
        print(f"error: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
