"""File persistence for Vercel deployments; local development uses disk.

Uses the synchronous Vercel Blob API from the `vercel` Python SDK
(`vercel.blob.sync.put_blob` / `get_blob`). Credentials come from the
BLOB_READ_WRITE_TOKEN environment variable that Vercel injects when a Blob
store is connected to the project.
"""

from __future__ import annotations

from .config import IS_VERCEL


def put_bytes(pathname: str, data: bytes, content_type: str) -> str:
    if not IS_VERCEL:
        raise RuntimeError("Blob storage is only used in Vercel deployments.")
    from vercel.blob.sync import put_blob

    result = put_blob(
        pathname,
        data,
        access="private",
        content_type=content_type,
        add_random_suffix=False,
        allow_overwrite=True,
    )
    return result.pathname


def get_bytes(pathname: str) -> bytes:
    if not IS_VERCEL:
        raise RuntimeError("Blob storage is only used in Vercel deployments.")
    from vercel.blob.sync import BlobNotFoundError, get_blob

    try:
        result = get_blob(pathname, access="private")
    except BlobNotFoundError as exc:
        raise FileNotFoundError(pathname) from exc
    if result is None:
        raise FileNotFoundError(pathname)
    return bytes(result.body)
