"""Generic storage provider interfaces for the Gen3 AI model repo service."""

from abc import ABC, abstractmethod
from pathlib import Path


class StorageProvider(ABC):
    """Base storage provider interface."""

    @abstractmethod
    async def ensure_container(self):
        """Ensure backing container (bucket/root directory) exists."""
        pass

    @abstractmethod
    async def download_file(
        self,
        object_key: str,
        local_path: str,
    ):
        """
        Download an object from the backing storage to disk.

        Args:
            object_key (str): Storage key of the object to download.
            local_path (str): Destination filesystem path.
        """
        pass

    @abstractmethod
    async def list_files(
        self,
        prefix: str,
    ) -> list[str]:
        """
        List objects under a prefix in the backing storage.

        Args:
            prefix (str): Storage-key prefix to enumerate.
        """
        pass

    @abstractmethod
    async def upload_stream(
        self,
        stream,
        object_key: str,
    ):
        """
        Upload a stream to the backing storage.

        Args:
            stream (Any): Binary file-like object positioned at the content start.
            object_key (str): Destination storage key.
        """
        pass

    @abstractmethod
    async def file_exists(
        self,
        object_key: str,
    ) -> bool:
        """
        Return whether an object exists in the backing storage.

        Args:
            object_key (str): Storage key whose existence is checked.
        """
        pass

    @abstractmethod
    async def delete_file(
        self,
        object_key: str,
    ):
        """
        Delete an object from the backing storage.

        Args:
            object_key (str): Storage key to delete.
        """
        pass

    @abstractmethod
    async def delete_prefix(
        self,
        prefix: str,
    ):
        """
        Delete all objects with a given prefix.

        Args:
            prefix (str): Storage-key prefix whose objects are deleted.
        """
        pass

    @abstractmethod
    async def generate_signed_url(
        self,
        object_key: str,
        expiry_seconds: int = 3600,
    ) -> str:
        """
        Generate a signed URL for downloading an object.

        Args:
            object_key (str): Storage key authorized by the URL.
            expiry_seconds (int): URL validity period in seconds.
        """
        pass

    @abstractmethod
    async def get_file_path(self, object_key: str) -> Path | None:
        """
        Return a safe local path for an object, or ``None`` for remote storage.

        Args:
            object_key (str): Storage key to resolve to a local path.
        """
        pass

    @abstractmethod
    async def generate_upload_url(
        self,
        object_key: str,
        expiry_seconds: int = 3600,
        checksum_sha256: str | None = None,
    ) -> str:
        """
        Generate a signed URL for uploading an object.

        Args:
            object_key (str): Destination storage key.
            expiry_seconds (int): URL validity period in seconds.
            checksum_sha256 (str | None): Optional SHA-256 checksum required by the upload.
        """
        pass

    @abstractmethod
    async def get_file_metadata(
        self,
        object_key: str,
    ) -> dict:
        """
        Return metadata for an object in the backing storage.

        Args:
            object_key (str): Storage key whose size and checksum are returned.
        """
        pass
