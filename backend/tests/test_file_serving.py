from urllib.parse import quote, unquote

import pytest

from chainlit.file_serving import (
    content_disposition,
    declares_content_disposition,
    downgrade_if_undeclared,
    is_valid_essence,
    mime_essence,
    served_mime_type,
    storage_object_headers,
)


@pytest.mark.parametrize(
    ("claimed", "expected"),
    [
        ("image/png", ("image/png", True)),
        ("IMAGE/PNG ", ("image/png", True)),
        ("application/pdf", ("application/pdf", True)),
        ("text/plain; charset=iso-8859-1", ("text/plain; charset=iso-8859-1", True)),
        ("audio/mpeg", ("audio/mpeg", True)),
        ("video/x-evil+xml", ("video/x-evil+xml", False)),
        ("image/svg+xml", ("image/svg+xml", False)),
        ("text/html", ("text/html", False)),
        ("video/mp4, text/html", ("application/octet-stream", False)),
        ("", ("application/octet-stream", False)),
        (None, ("application/octet-stream", False)),
        # unknown-type sentinels: per the WHATWG MIME Sniffing spec's
        # "unknown-type sniffing algorithm", these trigger a deeper sniff
        # that can resolve to text/html, unlike an ordinary opaque type
        ("unknown/unknown", ("application/octet-stream", False)),
        ("application/unknown", ("application/octet-stream", False)),
        ("UNKNOWN/UNKNOWN", ("application/octet-stream", False)),
        # already rejected by _MIME_ESSENCE_RE ("*" isn't a token
        # character); kept here as an explicit regression test
        ("*/*", ("application/octet-stream", False)),
        # active documents ending in a bare "/xml" (not "+xml") used to
        # slip through the audio/video prefix check and come back inline
        ("audio/xml", ("audio/xml", False)),
        ("video/xml", ("video/xml", False)),
    ],
)
def test_served_mime_type(claimed, expected):
    assert served_mime_type(claimed) == expected


@pytest.mark.parametrize(
    ("mime", "expected"),
    [("Image/PNG; x=1", "image/png"), (None, ""), ("text/html; x=image", "text/html")],
)
def test_mime_essence(mime, expected):
    assert mime_essence(mime) == expected


def test_served_mime_type_drops_a_non_ascii_lookalike_charset():
    """U+212A KELVIN SIGN casefolds to "k" under re.IGNORECASE, so without
    re.ASCII the charset matcher would accept it and produce a header
    Starlette can't encode as latin-1. The valid essence must still
    survive even though the malformed charset parameter is dropped."""
    assert served_mime_type("text/plain; charset=\u212a") == ("text/plain", True)


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("report.pdf", 'inline; filename="report.pdf"'),
        (None, "inline"),
        ("", "inline"),
        ('a"b.pdf', "inline; filename*=utf-8''a%22b.pdf"),
        (
            "x\r\nSet-Cookie: a=b",
            "inline; filename*=utf-8''x%0D%0ASet-Cookie%3A%20a%3Db",
        ),
        ("résumé.pdf", "inline; filename*=utf-8''r%C3%A9sum%C3%A9.pdf"),
        ("reports/r.pdf", "inline; filename*=utf-8''reports%2Fr.pdf"),
    ],
)
def test_content_disposition_encodes_the_filename(filename, expected):
    assert content_disposition("inline", filename) == expected


@pytest.mark.parametrize(
    ("claimed", "safe_disposition", "expected"),
    [
        ("image/png", None, ("image/png", None)),
        ("image/png", "inline", ("image/png", 'inline; filename="f"')),
        ("image/png", "attachment", ("image/png", 'attachment; filename="f"')),
        # script-capable or malformed: always an attachment
        ("image/svg+xml", None, ("image/svg+xml", 'attachment; filename="f"')),
        # active documents are also stored with an opaque type
        (
            "text/html",
            "inline",
            ("application/octet-stream", 'attachment; filename="f"'),
        ),
        (
            "application/rss+xml",
            None,
            ("application/octet-stream", 'attachment; filename="f"'),
        ),
        ("text/xml", None, ("application/octet-stream", 'attachment; filename="f"')),
        (
            "multipart/x-mixed-replace",
            None,
            ("application/octet-stream", 'attachment; filename="f"'),
        ),
        # not an active document: keeps its type, but is a download
        ("application/json", None, ("application/json", 'attachment; filename="f"')),
        (
            "video/mp4, text/html",
            None,
            ("application/octet-stream", 'attachment; filename="f"'),
        ),
        # unknown-type sentinels: never inline, regardless of the caller
        (
            "unknown/unknown",
            "inline",
            ("application/octet-stream", 'attachment; filename="f"'),
        ),
        # an active document ending in a bare "/xml" used to keep an
        # earlier "inline" decision made before the opaque-type override;
        # the opaque type and the disposition must agree
        (
            "audio/xml",
            "inline",
            ("application/octet-stream", 'attachment; filename="f"'),
        ),
        (
            "video/xml",
            "inline",
            ("application/octet-stream", 'attachment; filename="f"'),
        ),
    ],
)
def test_storage_object_headers(claimed, safe_disposition, expected):
    assert storage_object_headers(claimed, "f", safe_disposition) == expected


def test_content_disposition_survives_a_lone_surrogate():
    assert content_disposition("attachment", "a\udc80.html") == (
        "attachment; filename*=utf-8''a%3F.html"
    )


def _quoted_value(header: str) -> str:
    """The `filename*=utf-8''...` value out of a Content-Disposition
    header built with an extended (percent-encoded) filename."""
    assert "filename*=utf-8''" in header
    return header.split("filename*=utf-8''", 1)[1]


def test_content_disposition_bounds_the_filename_in_encoded_bytes():
    """A 2-byte UTF-8 character percent-encodes to 6 bytes (%XX%XX); the
    bound is on that encoded form, not on the character count, since S3
    rejects a PUT whose total system metadata exceeds 2 KiB."""
    value = content_disposition("attachment", "é" * 1000)
    quoted = _quoted_value(value)
    assert len(quoted) <= 1024
    # actually exercises the bound (not a no-op on a short filename)
    assert len(quoted) > 1000
    # whole characters only: every byte group decodes back to "é"
    assert unquote(quoted) == "é" * (len(quoted) // 6)


def test_content_disposition_bounds_3byte_characters():
    value = content_disposition("attachment", "€" * 1000 + ".txt")
    quoted = _quoted_value(value)
    assert len(quoted) <= 1024
    assert quoted.endswith(".txt")
    assert unquote(quoted).endswith(".txt")


def test_content_disposition_bounds_4byte_characters():
    value = content_disposition("attachment", "😀" * 1000 + ".pdf")
    quoted = _quoted_value(value)
    assert len(quoted) <= 1024
    assert quoted.endswith(".pdf")
    assert unquote(quoted).endswith(".pdf")


def test_content_disposition_bounds_a_long_ascii_filename():
    """An ASCII-only filename isn't percent-encoded at all (quote() of it
    equals itself), so it keeps the plain `filename="..."` form; the byte
    bound still applies to it."""
    value = content_disposition("attachment", "a" * 2000 + ".txt")
    assert value.startswith('attachment; filename="')
    assert value.endswith('.txt"')
    inner = value[len('attachment; filename="') : -1]
    assert len(inner) <= 1024
    assert len(inner) > 1000


def test_content_disposition_keeps_the_extension_when_truncating():
    value = content_disposition("attachment", "a" * 1999 + "é.html")
    # the truncated stem may end up pure ASCII (the lone "é" cut off),
    # which keeps the plain `filename="..."` form instead of the extended
    # one; either way the extension and the overall bound matter here.
    if "filename*=utf-8''" in value:
        assert unquote(_quoted_value(value)).endswith(".html")
    else:
        assert value.endswith('.html"')
    assert len(value) < 1100


@pytest.mark.parametrize(
    "filename",
    ["é" * 5_000_000 + ".txt", "é" * 5_000_000, "a" * 5_000_000 + ".pdf"],
    ids=["non-ascii-with-ext", "non-ascii-no-ext", "ascii-with-ext"],
)
def test_content_disposition_never_encodes_a_huge_filename_whole(monkeypatch, filename):
    """A client can upload a file with a multi-megabyte name. Bounding it
    must not percent-encode the whole name first (several times its size
    in memory): only as many characters as can fit are encoded."""
    import chainlit.file_serving as file_serving

    real_quote = file_serving.quote
    longest = 0

    def counting_quote(s, *args, **kwargs):
        nonlocal longest
        longest = max(longest, len(s))
        return real_quote(s, *args, **kwargs)

    monkeypatch.setattr(file_serving, "quote", counting_quote)
    value = content_disposition("attachment", filename)
    assert longest <= 1024
    assert len(value) < 1100


def test_bound_filename_matches_whole_name_bounding():
    """Encoding only what can fit gives the same result as bounding the
    whole name the straightforward way."""
    from chainlit.file_serving import _bound_encoded_bytes, _bound_filename

    for name in [
        "é" * 1000 + ".txt",
        "a" * 2000,
        "a" * 1999 + "é.html",
        ".hidden" + "é" * 1000,
        "x." + "é" * 1000,
        "😀" * 300 + "." + "b" * 16,
        "😀" * 300 + "." + "b" * 17,
    ]:
        stem, dot, ext = name.rpartition(".")
        if dot and stem and len(ext) <= 16:
            budget = 1024 - len(quote(ext, safe="", errors="replace")) - 1
            expected = _bound_encoded_bytes(stem, budget) + "." + ext
        else:
            expected = _bound_encoded_bytes(name, 1024)
        assert _bound_filename(name, 1024) == expected


class _DeclaresByKeyword:
    async def upload_file(
        self, object_key, data, mime, overwrite, content_disposition=None
    ):
        pass


class _DeclaresPositionalOnly:
    async def upload_file(self, content_disposition=None, /, *, object_key, data, mime):
        pass


class _OnlyKwargs:
    async def upload_file(self, **kwargs):
        pass


class _NoDisposition:
    async def upload_file(self, object_key, data, mime, overwrite=True):
        pass


@pytest.mark.parametrize(
    ("client", "expected"),
    [
        (_DeclaresByKeyword(), True),
        # positional-only doesn't count: it can't be passed by keyword
        (_DeclaresPositionalOnly(), False),
        (_OnlyKwargs(), False),
        (_NoDisposition(), False),
    ],
)
def test_declares_content_disposition(client, expected):
    assert declares_content_disposition(client.upload_file) is expected


@pytest.mark.parametrize(
    "client", [_DeclaresPositionalOnly(), _OnlyKwargs(), _NoDisposition()]
)
def test_downgrade_if_undeclared_downgrades_svg_for_undeclared_clients(client):
    assert downgrade_if_undeclared("image/svg+xml", client.upload_file) == (
        "application/octet-stream",
        True,
    )


def test_downgrade_if_undeclared_keeps_svg_for_a_declaring_client():
    client = _DeclaresByKeyword()
    assert downgrade_if_undeclared("image/svg+xml", client.upload_file) == (
        "image/svg+xml",
        False,
    )


def test_downgrade_if_undeclared_only_applies_to_svg():
    client = _OnlyKwargs()
    assert downgrade_if_undeclared("application/json", client.upload_file) == (
        "application/json",
        False,
    )


def test_is_valid_essence():
    assert is_valid_essence("image/png")
    assert not is_valid_essence("video/mp4, text/html")
    assert not is_valid_essence("*/*")
    assert not is_valid_essence("")
