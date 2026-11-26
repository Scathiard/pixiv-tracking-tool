"""Conditional local media responses, called only after normal access checks."""
from email.utils import parsedate_to_datetime
from hashlib import sha256

from fastapi.responses import FileResponse, Response
from ..core import diagnostics

_EXPLICIT_MEDIA_TYPES = {
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".zip": "application/zip",
}


def local_media_response(request, path):
    with diagnostics.span('media.response.stat') as observation:
        stat = path.stat()
        observation['file_bytes'] = stat.st_size
    media_type = _EXPLICIT_MEDIA_TYPES.get(path.suffix.lower())
    response = FileResponse(path, stat_result=stat, media_type=media_type)
    version = f"{stat.st_mtime_ns}:{stat.st_size}:{stat.st_ino}"
    etag = '"' + sha256(version.encode()).hexdigest() + '"'
    response.headers["etag"] = etag
    response.headers["cache-control"] = "private, max-age=0, must-revalidate"
    none_match = request.headers.get("if-none-match")
    matched = False
    if none_match is not None:
        matched = any(value.strip().removeprefix("W/") in (etag, "*") for value in none_match.split(","))
    elif request.headers.get("if-modified-since"):
        try:
            matched = int(stat.st_mtime) <= parsedate_to_datetime(request.headers["if-modified-since"]).timestamp()
        except (ValueError, TypeError, OverflowError):
            pass
    if matched:
        return Response(status_code=304, headers={name: response.headers[name]
            for name in ("etag", "last-modified", "cache-control")})
    return response
