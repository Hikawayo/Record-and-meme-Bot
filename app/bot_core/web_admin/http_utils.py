"""HTTP header helpers (RFC 5987 Content-Disposition encoding, etc.)."""

from __future__ import annotations

import re
from urllib.parse import quote


def build_content_disposition(filename: str, *, fallback: str = "download.zip") -> str:
    """Build an ASCII-safe RFC 5987 Content-Disposition attachment header.

    Prevents latin-1 encoding crashes in ASGI/HTTP servers when filenames contain
    non-ASCII characters (e.g. Chinese collection names or account nicknames).
    """
    clean_name = re.sub(r'[\r\n\x00"\\/:*?<>|]+', "_", (filename or "").strip()).strip(" ._")
    if not clean_name:
        clean_name = fallback

    # Derive pure-ASCII fallback preserving extension when possible
    dot_idx = clean_name.rfind(".")
    if dot_idx > 0:
        stem, ext = clean_name[:dot_idx], clean_name[dot_idx:]
    else:
        stem, ext = clean_name, ""
    ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    ascii_ext = re.sub(r"[^A-Za-z0-9.]+", "", ext)
    if ascii_stem:
        ascii_fallback = f"{ascii_stem}{ascii_ext}"
    else:
        ascii_fallback = fallback

    encoded = quote(clean_name, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'
