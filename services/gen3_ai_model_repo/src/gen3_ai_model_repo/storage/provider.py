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
            object_key (str): Object key used by this operation.
            local_path (str): Local path used by this operation.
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
            prefix (str): Prefix used by this operation.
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
            stream (Any): Stream used by this operation.
            object_key (str): Object key used by this operation.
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
            object_key (str): Object key used by this operation.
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
            object_key (str): Object key used by this operation.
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
            prefix (str): Prefix used by this operation.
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
            object_key (str): Object key used by this operation.
            expiry_seconds (int): Expiry seconds used by this operation.
        """
        pass

    @abstractmethod
    async def get_file_path(self, object_key: str) -> Path | None:
        """
        Return a safe local path for an object, or ``None`` for remote storage.

        Args:
            object_key (str): Object key used by this operation.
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
            object_key (str): Object key used by this operation.
            expiry_seconds (int): Expiry seconds used by this operation.
            checksum_sha256 (str | None): Checksum sha256 used by this operation.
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
            object_key (str): Object key used by this operation.
        """
        pass
