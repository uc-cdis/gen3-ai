"""Response helpers for the Gen3 AI model repo service."""

from fastapi.responses import RedirectResponse


def build_file_metadata_headers(commit_hash: str, etag: str, size: int) -> dict[str, str]:
    """
        Build Hugging Face file identity headers for local and remote responses.

        Args:
        commit_hash (str): Commit hash used by this operation.
        etag (str): Etag used by this operation.
        size (int): Size used by this operation.

    Returns:
            dict[str, str]: Headers describing the revision, content identity, and size.
    """
    return {
        "X-Repo-Commit": commit_hash,
        "X-Linked-Etag": etag,
        "X-Linked-Size": str(size),
    }


def build_head_response(commit_hash: str, etag: str, size: int, signed_url: str) -> RedirectResponse:
    """
        Build a HEAD-style redirect response for repository file access.

        Args:
        commit_hash (str): Commit hash used by this operation.
        etag (str): Etag used by this operation.
        size (int): Size used by this operation.
        signed_url (str): Signed url used by this operation.

    Returns:
            RedirectResponse: A redirect response with custom headers for file metadata.
    """
    headers = build_file_metadata_headers(commit_hash, etag, size)
    headers["Location"] = signed_url
    return RedirectResponse(url=signed_url, headers=headers, status_code=302)
