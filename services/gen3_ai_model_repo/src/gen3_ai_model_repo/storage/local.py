"""Local filesystem storage for the Gen3 AI model repo service."""

import asyncio
import shutil
from datetime import datetime
from pathlib import Path

from gen3_ai_model_repo.storage.provider import StorageProvider


class LocalStorageProvider(StorageProvider):
    """Local filesystem storage provider."""

    def __init__(self, root_directory: str):
        """Initialize the provider with a root directory for file storage."""
        self.root_directory = Path(root_directory)

    def _resolve_object_path(self, object_key: str) -> Path:
        """
        Resolve an object key while keeping it inside the storage root.

        Returns:
            The resolved local filesystem path.

        Raises:
            ValueError: If the object key escapes the storage root.
        """
        root = self.root_directory.resolve()
        path = (root / object_key).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Storage object key escapes the local storage root")
        return path

    async def get_file_path(self, object_key: str) -> Path | None:
        """
        Return a validated path for an authorized local-file response.

        Args:
            object_key (str): Storage key of the object to resolve.

        Returns:
            dict: Object metadata including size and modification time.

        Returns:
            Path | None: Validated local path, if the object exists.
        """
        return self._resolve_object_path(object_key)

    async def ensure_container(self):
        """Ensure the local root directory exists."""
        self.root_directory.mkdir(parents=True, exist_ok=True)

    async def upload_stream(self, stream, object_key: str):
        """
        Upload a data stream to the local storage root.

        Args:
            stream (Any): Binary stream containing the object bytes.
            object_key (str): Destination storage key.

        """
        destination = self._resolve_object_path(object_key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(_copy_stream, stream, destination)

    async def download_file(
        self,
        object_key: str,
        local_path: str,
    ):
        """
        Download a stored object to a local path.

        Args:
            object_key (str): Storage key of the object to download.

            local_path (str): Destination filesystem path.
        """
        source = self._resolve_object_path(object_key)
        await asyncio.to_thread(shutil.copyfile, source, local_path)

    async def list_files(
        self,
        prefix: str,
    ) -> list[str]:
        """
                List files stored under a prefix.

                Args:
            prefix (str): Storage-key prefix to enumerate.

        Returns:
                    list[str]: List of object keys under the prefix.
        """
        base = self._resolve_object_path(prefix)

        if not base.exists():
            return []

        return [str(path.relative_to(self.root_directory)) for path in base.rglob("*") if path.is_file()]

    async def file_exists(
        self,
        object_key: str,
    ) -> bool:
        """
        Return whether an object exists in local storage.

        Args:
            object_key (str): Storage key whose existence is checked.

        Returns:
            bool: Whether the object exists.
        """
        return self._resolve_object_path(object_key).exists()

    async def delete_file(
        self,
        object_key: str,
    ):
        """
        Delete a stored object from local storage.

        Args:
            object_key (str): Storage key to delete.
        """
        target = self._resolve_object_path(object_key)
        if target.exists():
            target.unlink()

    async def delete_prefix(
        self,
        prefix: str,
    ):
        """
        Delete all stored objects beneath a prefix.

        Args:
            prefix (str): Storage-key prefix whose objects are deleted.
        """
        base = self._resolve_object_path(prefix)
        if not base.exists():
            return
        for path in sorted(base.rglob("*"), reverse=True):
            if path.is_file():
                path.unlink()
        for path in sorted(base.rglob("*"), reverse=True):
            if path.is_dir():
                path.rmdir()

    async def generate_signed_url(
        self,
        object_key: str,
        expiry_seconds: int = 3600,
    ) -> str:
        """
        Local storage cannot generate URLs for filesystem objects.

        Args:
            object_key (str): Storage key authorized by the URL.
            expiry_seconds (int): URL validity period in seconds.
        """
        del object_key, expiry_seconds
        raise NotImplementedError("Signed URLs are not supported by local storage; use get_file_path")

    async def generate_upload_url(
        self,
        object_key: str,
        expiry_seconds: int = 3600,
        checksum_sha256: str | None = None,
    ) -> str:
        """
                Generate an upload URL for an object in local storage.

                Args:
            object_key (str): Destination storage key.
            expiry_seconds (int): URL validity period in seconds.
            checksum_sha256 (str | None): Optional SHA-256 checksum required by the upload.

        Raises:
                    NotImplementedError: Direct uploads are unavailable for local storage.
        """
        del object_key, expiry_seconds, checksum_sha256
        raise NotImplementedError("Direct upload URLs are not supported by local storage; use multipart upload")

    async def get_file_metadata(
        self,
        object_key: str,
    ) -> dict:
        """
        Return file metadata for an object in local storage.

        Args:
            object_key (str): Storage key whose metadata is returned.

        Returns:
            dict: Object metadata including size and modification time.
        """
        path = self._resolve_object_path(object_key)
        stat = path.stat()
        return {
            "size": stat.st_size,
            "etag": None,
            "last_modified": datetime.fromtimestamp(stat.st_mtime),
        }


def _copy_stream(stream, destination: Path) -> None:
    """Copy a file-like upload stream without blocking the event loop."""
    with destination.open("wb") as dst:
        shutil.copyfileobj(stream, dst, length=1024 * 1024)
