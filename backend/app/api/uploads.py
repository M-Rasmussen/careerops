"""Shared request guards for raw-body file uploads. (Host and cross-site checks for every route are in app.main.)"""

from fastapi import HTTPException, Request, status

UPLOAD_TYPES = {"application/octet-stream", "application/pdf",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


async def read_body(request: Request, limit: int) -> bytes:
    """The raw body, never buffering more than `limit` bytes (+ one chunk). 413 if larger."""
    data = bytearray()
    async for chunk in request.stream():
        if len(data) <= limit:
            data += chunk
        # Past the limit the rest is read and discarded (memory stays bounded): answering before the upload finishes
        # breaks the pipe in the dev/preview proxy, which then reports a bare 500 instead of this message.
    if len(data) > limit:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE,
                            f"The file is larger than {limit / (1024 * 1024):.0f} MB. Upload a smaller PDF or DOCX.")
    return bytes(data)


def require_upload_type(request: Request) -> None:
    """Raw-body uploads must be a binary upload type. (Cross-site requests are refused app-wide in app.main.)"""
    if request.headers.get("content-type", "").split(";")[0].strip().lower() not in UPLOAD_TYPES:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Send the file as application/octet-stream.")
