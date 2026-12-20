"""Limits on what a user can send (spec 005 R4, plan section 3; constitution section 5,
upload limits).

T10: the size of one file. T11 adds the daily audio quota.
"""
from fastapi import HTTPException, UploadFile

# MB = 10^6 bytes (plan P4), the unit people read in the error and in the OpenAPI text.
# /upload: one whole recording. 30 MB (raised from 25 on 2026-12-20) is the most that fits
# under Cloud Run's 32 MiB HTTP/1 request limit with room for the multipart overhead.
MAX_UPLOAD_BYTES = 30 * 1000 * 1000
MAX_BROADCAST_BYTES = 2 * 1000 * 1000    # /broadcast: one chunk of a real-time session


def check_size(upload: UploadFile, limit: int) -> None:
    """413 if the file is larger than `limit` bytes, or if its size is unknown (spec 005
    AC-4.1).

    Call it before `await upload.read()`. By then Starlette has written the file to a
    SpooledTemporaryFile (at most 1 MB in memory, the rest on disk) and set
    `upload.size`, so the check costs nothing and a big file never gets into memory.
    What it can't prevent: the bytes were already received and spooled (spec gap G3).
    `size` can be None by the constructor's signature; rejecting it is the safe side.
    """
    if upload.size is None or upload.size > limit:
        raise HTTPException(
            status_code=413,   # Content Too Large (RFC 9110, section 15.5.14)
            detail=f"File too large: the limit is {limit // 1_000_000} MB",
        )
