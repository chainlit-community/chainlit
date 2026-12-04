"""How Chainlit serves files whose type a user may control.

Uploads carry whatever MIME type the uploader claimed. Serving them inline
with that type would let an uploaded HTML or SVG file run script on the
origin it is served from (CVE-2026-110699). This module decides, in one
place, the Content-Type and Content-Disposition for such files: for
`/project/file` responses, and for objects that data layers persist to a
storage provider.
"""

import inspect
import re
from typing import Any, Literal, Optional
from urllib.parse import quote

# Types rendered inline: browsers display them without running script.
# Notably absent: text/html, image/svg+xml, XML and JavaScript.
INLINE_SAFE_MIME_TYPES = frozenset(
    {
        "application/pdf",
        "image/apng",
        "image/avif",
        "image/bmp",
        "image/gif",
        "image/jpeg",
        "image/png",
        "image/webp",
        "text/plain",
    }
)
INLINE_SAFE_MIME_PREFIXES = ("audio/", "video/")
# A single RFC 9110 `type/subtype` token. Anything else (a comma-separated
# list, which browsers may read as its last entry, or stray characters) is
# served as an opaque download.
_MIME_ESSENCE_RE = re.compile(
    r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$"
)
_CHARSET_PARAM_RE = re.compile(
    r"^\s*charset\s*=\s*\"?([A-Za-z0-9._:-]{1,40})\"?\s*$", re.IGNORECASE
)
# A client that sent no meaningful type (an unset <input type=file>, or a
# browser's generic default) rather than omitting it. Per the WHATWG MIME
# Sniffing spec's "unknown-type sniffing algorithm", a response claiming
# one of these gets sniffed more aggressively than an ordinary opaque
# type, which can resolve to text/html; `*/*` is already rejected by
# _MIME_ESSENCE_RE (the `*` isn't an allowed token character), listed here
# only for clarity.
_UNKNOWN_TYPE_SENTINELS = frozenset({"unknown/unknown", "application/unknown", "*/*"})


_MAX_FILENAME_CHARS = 200

# Types a browser renders as a document that can run script (other than
# SVG, which <img> needs under its own type). Storage providers serve
# objects without `nosniff`, and a CDN or proxy may drop the disposition,
# so these are stored with an opaque type as well as `attachment`.
_ACTIVE_DOCUMENT_TYPES = frozenset(
    {
        "application/xhtml+xml",
        "application/xml",
        "application/xslt+xml",
        "text/html",
        "text/xml",
        "text/xsl",
    }
)


def is_active_document(mime: Optional[str]) -> bool:
    essence = mime_essence(mime)
    return essence != "image/svg+xml" and (
        essence in _ACTIVE_DOCUMENT_TYPES
        or essence.endswith(("+xml", "/xml"))
        # multipart/x-mixed-replace renders its HTML parts in WebKit
        or essence.startswith("multipart/")
    )


def mime_essence(mime: Optional[str]) -> str:
    """The lowercase `type/subtype` of a MIME type, without parameters."""
    return (mime or "").split(";", 1)[0].strip().lower()


def is_valid_essence(essence: str) -> bool:
    """Whether `essence` (already lowercase, no parameters) is a single
    well-formed `type/subtype` token, as opposed to, for example, a
    comma-separated list a browser may read as its last entry."""
    return bool(_MIME_ESSENCE_RE.match(essence))


def served_mime_type(claimed: Optional[str]) -> tuple[str, bool]:
    """Return the Content-Type to serve a file with, and whether it may be
    rendered inline."""
    essence = mime_essence(claimed)
    params = claimed.split(";")[1:] if claimed else []
    if not is_valid_essence(essence) or essence in _UNKNOWN_TYPE_SENTINELS:
        return "application/octet-stream", False
    inline = essence in INLINE_SAFE_MIME_TYPES or (
        essence.startswith(INLINE_SAFE_MIME_PREFIXES) and not essence.endswith("+xml")
    )
    # Keep a well-formed charset, so non-UTF-8 text isn't served as UTF-8
    # (Starlette adds `charset=utf-8` to text/* types that have none).
    for param in params:
        if match := _CHARSET_PARAM_RE.match(param):
            return f"{essence}; charset={match.group(1)}", inline
    return essence, inline


def content_disposition(
    disposition_type: Literal["inline", "attachment"], filename: Optional[str]
) -> str:
    """A Content-Disposition value; a filename that isn't plain ASCII is
    percent-encoded (RFC 6266 / RFC 8187), so it can't break the header."""
    if not filename:
        return disposition_type
    # Bound the header's length (percent-encoding can triple it), keeping
    # a short extension.
    if len(filename) > _MAX_FILENAME_CHARS:
        stem, dot, ext = filename.rpartition(".")
        if dot and stem and len(ext) <= 16:
            filename = stem[: _MAX_FILENAME_CHARS - len(ext) - 1] + "." + ext
        else:
            filename = filename[:_MAX_FILENAME_CHARS]
    # safe="": RFC 8187 allows no literal "/" in an extended value.
    # errors="replace": a lone surrogate must not make the upload fail.
    quoted = quote(filename, safe="", errors="replace")
    if quoted != filename:
        return f"{disposition_type}; filename*=utf-8''{quoted}"
    return f'{disposition_type}; filename="{filename}"'


def storage_object_headers(
    claimed_mime: Optional[str],
    filename: Optional[str],
    safe_disposition: Optional[Literal["inline", "attachment"]] = None,
) -> tuple[str, Optional[str]]:
    """The Content-Type and Content-Disposition to store a user-influenced
    file with in a storage provider (S3, GCS, Azure), which serves it with
    these.

    The type is normalized as for `/project/file`, and active document
    types (HTML, XHTML, XML) are stored as `application/octet-stream`. Every
    type outside the inline allowlist is an `attachment`. For the types on
    it the disposition is `safe_disposition`, or None to set none (the
    provider's default, which browsers render inline).
    """
    mime, inline = served_mime_type(claimed_mime)
    if is_active_document(mime):
        mime = "application/octet-stream"
    disposition_type = safe_disposition if inline else "attachment"
    if disposition_type is None:
        return mime, None
    return mime, content_disposition(disposition_type, filename)


def declares_content_disposition(upload_file: Any) -> bool:
    """Whether `upload_file` declares a `content_disposition` parameter by
    name: a positional-or-keyword or keyword-only parameter named
    `content_disposition`. A bare `**kwargs` does not count: a client that
    only accepts arbitrary keywords may silently ignore ones it doesn't
    recognize, so we can't be sure it persists this one."""
    try:
        params = inspect.signature(upload_file).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        p.name == "content_disposition"
        and p.kind
        in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        for p in params
    )


def downgrade_if_undeclared(mime: str, upload_file: Any) -> tuple[str, bool]:
    """If `mime` is `image/svg+xml` and `upload_file` does not declare a
    `content_disposition` parameter (see `declares_content_disposition`),
    return `("application/octet-stream", True)`: SVG is the one
    script-capable type a storage client might still store under its own
    type even without a disposition, since `<img>` needs it to keep that
    type. Otherwise return `(mime, False)`.

    The caller is expected to log why when the second element is `True`.
    """
    if mime_essence(mime) == "image/svg+xml" and not declares_content_disposition(
        upload_file
    ):
        return "application/octet-stream", True
    return mime, False
