"""Bounded material resolution for the create wizard.

Remote links and repository-local files are snapshotted into a small excerpt +
SHA-256 digest before an agent draft is requested.  This is a local/dev helper:
deployments still need an explicit allowlist/egress policy for remote URLs.
It never writes to the repository, task, or coordinator. When an explicit
``store`` is supplied, resolved raw bytes and extracted text are additionally
persisted in an immutable content-addressed ``MaterialStore``.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Sequence

MAX_ITEMS = 8
MAX_URL_CHARS = 2048
MAX_PATH_CHARS = 512
MAX_BYTES = 512 * 1024
MAX_EXCERPT = 1200
MAX_TITLE = 160
SAFE_LINK_SCHEMES = {"http", "https"}
TEXT_TYPES = (
    "text/",
    "application/json",
    "application/xml",
    "application/xhtml+xml",
)

Fetched = tuple[str, str, bytes, str]  # final_url, content_type, body, charset


class MaterialError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip += 1
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg"} and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._in_title:
            self.title_parts.append(data)
        else:
            self.parts.append(data)


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def _one_line(text: str, limit: int) -> str:
    value = re.sub(r"\s+", " ", text or "").strip()
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _title_from_text(text: str, fallback: str) -> str:
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            if title:
                return _one_line(title, MAX_TITLE)
        if stripped:
            return _one_line(stripped, MAX_TITLE)
    return _one_line(fallback, MAX_TITLE)


def _is_private_host(host: str, port: int) -> bool:
    """Reject loopback/private/link-local targets unless explicitly allowed."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return True
    return False


def _validate_url(url: str, *, allow_private: bool) -> str:
    value = str(url or "").strip()
    if not value or len(value) > MAX_URL_CHARS or re.search(r"[\x00-\x20\x7f]", value):
        raise MaterialError("INVALID_URL", "URL is empty, too long, or contains whitespace/control characters")
    parts = urllib.parse.urlsplit(value)
    if parts.scheme.lower() not in SAFE_LINK_SCHEMES:
        raise MaterialError("UNSUPPORTED_SCHEME", "only http(s) links are supported")
    if not parts.hostname:
        raise MaterialError("INVALID_URL", "URL has no host")
    if parts.username or parts.password:
        raise MaterialError("URL_CREDENTIALS", "URL credentials are not accepted; use an operator-managed secret instead")
    try:
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    except ValueError as error:
        raise MaterialError("INVALID_URL", str(error)) from error
    if not allow_private and _is_private_host(parts.hostname, port):
        raise MaterialError("PRIVATE_ADDRESS", "private/loopback hosts are blocked")
    return value


def _default_fetch(url: str, *, allow_private: bool) -> Fetched:
    _validate_url(url, allow_private=allow_private)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "SinanMaterialResolver/1.0",
            "Accept": "text/markdown,text/plain,text/html,application/json;q=0.9,*/*;q=0.1",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            final_url = response.geturl()
            _validate_url(final_url, allow_private=allow_private)
            content_type = response.headers.get_content_type() or "text/plain"
            charset = response.headers.get_content_charset() or "utf-8"
            body = response.read(MAX_BYTES + 1)
    except MaterialError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise MaterialError("FETCH_FAILED", _one_line(str(error), 240)) from error
    if len(body) > MAX_BYTES:
        raise MaterialError("TOO_LARGE", f"remote content exceeds {MAX_BYTES} bytes")
    return final_url, content_type, body, charset


def _decode(body: bytes, charset: str) -> str:
    if b"\x00" in body:
        raise MaterialError("UNSUPPORTED_CONTENT", "binary content is not accepted as a text material")
    try:
        return body.decode(charset or "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def _read_body(kind: str, content_type: str, body: bytes, charset: str) -> tuple[str, str]:
    content = _decode(body, charset)
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if kind == "url" and (ctype == "text/html" or ctype == "application/xhtml+xml"):
        parser = _TextExtractor()
        try:
            parser.feed(content)
        except Exception:
            pass
        title = _one_line(" ".join(parser.title_parts), MAX_TITLE)
        text = _clean(" ".join(parser.parts))
        return title or _title_from_text(text, "remote material"), text
    if ctype and not any(ctype.startswith(prefix) for prefix in TEXT_TYPES):
        raise MaterialError("UNSUPPORTED_CONTENT", f"content type {ctype!r} is not text")
    text = _clean(content)
    return _title_from_text(text, "remote material" if kind == "url" else "local material"), text


def _material(
    kind: str,
    source: str,
    raw: bytes,
    title: str,
    text: str,
    *,
    role: str = "reference",
) -> dict[str, Any]:
    digest = _digest(raw)
    return {
        "id": "material:" + digest.split(":", 1)[1][:16],
        "kind": kind,
        "source": source,
        "title": _one_line(title or source, MAX_TITLE),
        "digest": digest,
        "chars": len(text),
        "excerpt": text[:MAX_EXCERPT],
        "role": role,
    }


def _persist_material(
    store: Any,
    item: dict[str, Any],
    raw: bytes,
    text: str,
    *,
    media_type: str,
) -> None:
    if store is None:
        return
    try:
        snapshot = store.put(
            raw=raw,
            text=text,
            locator=item["source"],
            kind=item["kind"],
            title=item["title"],
            media_type=str(media_type)[:120] or "text/plain",
            role=item.get("role", "reference"),
        )
    except Exception as error:
        raise MaterialError(
            "STORE_FAILED",
            _one_line(str(error), 240) or "material snapshot store failed",
        ) from error
    if getattr(snapshot, "id", None) != item["id"] or getattr(snapshot, "digest", None) != item["digest"]:
        raise MaterialError("STORE_CONFLICT", "material snapshot id/digest mismatch")
    item["stored"] = True


def _local_file(path: str, repo_root: Path) -> tuple[bytes, str]:
    value = str(path or "").strip()
    if not value or len(value) > MAX_PATH_CHARS:
        raise MaterialError("INVALID_PATH", "path is empty or too long")
    if value.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", value) or "\\" in value:
        raise MaterialError("INVALID_PATH", "path must be repo-relative POSIX")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise MaterialError("INVALID_PATH", "path contains empty or traversal segment")
    if re.search(r"[\x00-\x1f\x7f]", value):
        raise MaterialError("INVALID_PATH", "path contains control characters")
    try:
        target = (repo_root / value).resolve()
        target.relative_to(repo_root)
    except (OSError, RuntimeError) as error:
        raise MaterialError("READ_FAILED", "cannot resolve local file") from error
    except ValueError as error:
        raise MaterialError("PATH_ESCAPE", "path escapes the repository") from error
    if not target.is_file():
        raise MaterialError("NOT_FOUND", "local file does not exist")
    try:
        if target.stat().st_size > MAX_BYTES:
            raise MaterialError("TOO_LARGE", f"local file exceeds {MAX_BYTES} bytes")
        with target.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise MaterialError("TOO_LARGE", f"local file exceeds {MAX_BYTES} bytes")
    except OSError as error:
        raise MaterialError("READ_FAILED", "cannot read local file") from error
    if b"\x00" in raw:
        raise MaterialError("UNSUPPORTED_CONTENT", "binary content is not accepted as a text material")
    return raw, value


def _string_list(payload: dict[str, Any], key: str) -> list[str]:
    value = payload.get(key, [])
    if value is None:
        return []
    if not isinstance(value, list):
        raise MaterialError("INVALID_REQUEST", f"{key} must be an array")
    if len(value) > MAX_ITEMS:
        raise MaterialError("TOO_MANY_MATERIALS", f"{key} has more than {MAX_ITEMS} entries")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise MaterialError("INVALID_REQUEST", f"{key} entries must be non-empty strings")
        out.append(item.strip())
    return out


def resolve_materials(
    payload: Any,
    *,
    repo_root: Path | Callable[[str | None], Path] | None = None,
    fetch: Callable[[str], Fetched] | None = None,
    allow_private: bool = False,
    store: Any | None = None,
) -> dict[str, Any]:
    """Return snapshotted materials and per-item errors.

    ``repo_root`` is a single configured directory or a function that authorizes
    and returns a canonical directory for this request's project. Only resolve
    it for valid requests with local paths, before fetching or storing any item.

    ``fetch`` exists for tests and operator adapters; the default uses urllib
    with private-address blocking and a 10s timeout. ``store`` is an optional
    ``MaterialStore``-compatible object; when omitted nothing is written.
    """
    if not isinstance(payload, dict):
        raise MaterialError("INVALID_REQUEST", "request body must be an object")
    unknown = set(payload) - {"links", "paths", "projectId"}
    if unknown:
        raise MaterialError("INVALID_REQUEST", "unknown material field(s): " + ", ".join(sorted(unknown)))
    links = _string_list(payload, "links")
    paths = _string_list(payload, "paths")
    if len(links) + len(paths) > MAX_ITEMS:
        raise MaterialError("TOO_MANY_MATERIALS", f"at most {MAX_ITEMS} materials per request")
    project_id = payload.get("projectId")
    if "projectId" in payload and (
        not isinstance(project_id, str) or not project_id.strip()
    ):
        raise MaterialError("INVALID_REQUEST", "projectId must be a non-empty string")
    if paths:
        if repo_root is None:
            raise MaterialError("INVALID_REQUEST", "local paths require a repository root")
        root = repo_root(project_id) if callable(repo_root) else repo_root.resolve()
    materials: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    seen: set[str] = set()
    for url in links:
        try:
            if fetch is None:
                final_url, content_type, body, charset = _default_fetch(url, allow_private=allow_private)
            else:
                final_url, content_type, body, charset = fetch(url)
            title, text = _read_body("url", content_type, body, charset)
            item = _material("url", final_url, body, title or url, text)
            _persist_material(
                store, item, body, text, media_type=content_type or "text/plain"
            )
        except MaterialError as error:
            errors.append({"source": _one_line(url, 240), "code": error.code, "message": str(error)})
            continue
        except Exception as error:  # defensive: untrusted fetch adapters
            errors.append({"source": _one_line(url, 240), "code": "FETCH_FAILED", "message": _one_line(str(error), 240)})
            continue
        if item["digest"] not in seen:
            seen.add(item["digest"])
            materials.append(item)
    for path in paths:
        try:
            raw, source = _local_file(path, root)
            title, text = _read_body("repo_path", "text/markdown", raw, "utf-8")
            item = _material("repo_path", source, raw, title or source, text)
            _persist_material(
                store, item, raw, text, media_type="text/markdown"
            )
        except MaterialError as error:
            errors.append({"source": _one_line(path, 240), "code": error.code, "message": str(error)})
            continue
        if item["digest"] not in seen:
            seen.add(item["digest"])
            materials.append(item)
    return {"materials": materials, "errors": errors}
