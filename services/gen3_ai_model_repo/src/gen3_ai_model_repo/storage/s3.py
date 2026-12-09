"""S3 storage for the Gen3 AI model repo service."""

import asyncio
import base64

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from gen3_ai_model_repo import config
from gen3_ai_model_repo.storage.provider import StorageProvider

_S3_SHORT_CONCURRENCY = asyncio.Semaphore(8)


async def _s3_call(function, *args, semaphore=None, **kwargs):
    async with semaphore or _S3_SHORT_CONCURRENCY:
        return await asyncio.to_thread(function, *args, **kwargs)


class S3StorageProvider(StorageProvider):
    """AWS S3-compatible storage provider using boto3."""

    def __init__(
        self,
        bucket_name: str,
        region: str = "us-east-1",
        endpoint_url: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        session_token: str | None = None,
        create_bucket_if_missing: bool = True,
    ):
        """Initialize the provider with S3 connection settings."""
        self.bucket_name = bucket_name
        self.region = region
        self.create_bucket_if_missing = create_bucket_if_missing
        self._upload_concurrency = asyncio.Semaphore(max(1, config.S3_UPLOAD_CONCURRENCY))
        session = boto3.session.Session()
        self.client = session.client(
            "s3",
            region_name=region,
            endpoint_url=endpoint_url or None,
            aws_access_key_id=access_key_id or None,
            aws_secret_access_key=secret_access_key or None,
            aws_session_token=session_token or None,
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )

    async def ensure_container(self):
        """
        Ensure the configured S3 bucket exists.

        Raises:
            FileNotFoundError: If the bucket doesn't exist and create_bucket_if_missing is False.
            ClientError: If an unexpected S3 error occurs.
        """
        try:
            await _s3_call(self.client.head_bucket, Bucket=self.bucket_name)
            return
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            if error_code not in {"404", "NoSuchBucket"}:
                raise

        if not self.create_bucket_if_missing:
            raise FileNotFoundError(f"Bucket does not exist: {self.bucket_name}")

        create_kwargs: dict[str, object] = {"Bucket": self.bucket_name}
        if self.region and self.region != "us-east-1":
            create_kwargs["CreateBucketConfiguration"] = {"LocationConstraint": self.region}
        await _s3_call(self.client.create_bucket, **create_kwargs)

    async def upload_stream(self, stream, object_key: str):
        """
        Upload a stream directly to S3.

        Args:
            stream (Any): Binary stream positioned at the start of the object contents.
            object_key (str): S3 key under which the stream is stored.

        """
        await _s3_call(
            self.client.upload_fileobj,
            stream,
            self.bucket_name,
            object_key,
            ExtraArgs={"ChecksumAlgorithm": "SHA256"},
            semaphore=self._upload_concurrency,
        )

    async def download_file(
        self,
        object_key: str,
        local_path: str,
    ):
        """
        Download an object from S3 to disk.

        Args:
            object_key (str): S3 key to download.

            local_path (str): Destination filesystem path for the downloaded object.
        """
        await _s3_call(self.client.download_file, self.bucket_name, object_key, local_path)

    async def list_files(
        self,
        prefix: str,
    ) -> list[str]:
        """
                List object keys under a prefix in S3.

                Args:
            prefix (str): S3 key prefix whose objects should be listed.

        Returns:
                    list[str]: List of object keys under the prefix.
        """
        paginator = await _s3_call(self.client.get_paginator, "list_objects_v2")
        keys: list[str] = []
        pages = await _s3_call(lambda: list(paginator.paginate(Bucket=self.bucket_name, Prefix=prefix)))
        for page in pages:
            for item in page.get("Contents", []):
                key = item.get("Key")
                if key:
                    keys.append(key)
        return keys

    async def file_exists(
        self,
        object_key: str,
    ) -> bool:
        """
        Return whether an object key exists in S3.

        Args:
            object_key (str): S3 key whose existence is checked.

        Returns:
            bool: Whether the object exists.
        """
        try:
            await _s3_call(self.client.head_object, Bucket=self.bucket_name, Key=object_key)
            return True
        except Exception:
            return False

    async def delete_file(
        self,
        object_key: str,
    ):
        """
        Delete an object from S3.

        Args:
            object_key (str): S3 key to delete.

        """
        await _s3_call(self.client.delete_object, Bucket=self.bucket_name, Key=object_key)

    async def delete_prefix(
        self,
        prefix: str,
    ):
        """
        Delete all objects under a prefix in S3.

        Args:
            prefix (str): S3 key prefix whose objects should be deleted.
        """
        keys = await self.list_files(prefix)
        if not keys:
            return

        # S3 delete_objects supports batches of up to 1000 keys.
        for idx in range(0, len(keys), 1000):
            chunk = keys[idx : idx + 1000]
            await _s3_call(
                self.client.delete_objects,
                Bucket=self.bucket_name,
                Delete={"Objects": [{"Key": key} for key in chunk]},
            )

    async def generate_signed_url(
        self,
        object_key: str,
        expiry_seconds: int = 3600,
    ) -> str:
        """
        Generate a pre-signed download URL for an S3 object.

        Args:
            object_key (str): S3 key for the generated download URL.
            expiry_seconds (int): URL validity period in seconds.

        Returns:
            str: A presigned URL for downloading the object.
        """
        return await _s3_call(
            self.client.generate_presigned_url,
            ClientMethod="get_object",
            Params={"Bucket": self.bucket_name, "Key": object_key},
            ExpiresIn=expiry_seconds,
        )

    async def get_file_path(self, object_key: str):
        """
        Remote S3 objects have no local response path.

        Args:
            object_key (str): S3 key for which no local path exists.
        """
        del object_key
        return None

    async def generate_upload_url(
        self,
        object_key: str,
        expiry_seconds: int = 3600,
        checksum_sha256: str | None = None,
    ) -> str:
        """
                Generate a pre-signed upload URL for an S3 object.

                Args:
            object_key (str): S3 key that the caller will upload.
            expiry_seconds (int): Number of seconds for which the URL is valid.
            checksum_sha256 (str | None): Optional base64-encoded SHA-256 checksum.

        Returns:
                    str: A presigned URL for uploading the object.
        """
        return await _s3_call(
            self.client.generate_presigned_url,
            ClientMethod="put_object",
            Params={
                "Bucket": self.bucket_name,
                "Key": object_key,
                "ChecksumAlgorithm": "SHA256",
                **({"ChecksumSHA256": checksum_sha256} if checksum_sha256 else {}),
            },
            ExpiresIn=expiry_seconds,
        )

    async def get_file_metadata(
        self,
        object_key: str,
    ) -> dict:
        """
        Return metadata for an S3 object key.

        Args:
            object_key (str): S3 key whose metadata is returned.

        Returns:
            dict: Metadata returned by the S3 head-object operation.
        """
        response = await _s3_call(
            self.client.head_object,
            Bucket=self.bucket_name,
            Key=object_key,
            ChecksumMode="ENABLED",
        )
        checksum = response.get("ChecksumSHA256")
        try:
            checksum = base64.b64decode(checksum, validate=True).hex() if checksum else None
        except (ValueError, TypeError):
            checksum = None
        return {
            "size": int(response.get("ContentLength", 0)),
            "etag": str(response.get("ETag", "")).strip('"') or None,
            "checksum_sha256": checksum,
            "last_modified": response.get("LastModified"),
        }
