from __future__ import annotations

import asyncio
from typing import Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from botocore.handlers import add_expect_header

from app.config import Settings


class StorageProtocol(Protocol):
    async def put_object(
        self,
        *,
        key: str,
        data: bytes,
        content_type: str,
    ) -> None: ...

    async def get_object(self, *, key: str) -> bytes: ...

    async def head_object(self, *, key: str) -> bool: ...

    async def delete_object(self, *, key: str) -> None: ...

    def generate_presigned_get_url(self, *, key: str) -> str: ...

    def presign_read(self, key: str, ttl: int = 3600) -> str: ...


class S3StorageService:
    """S3-compatible object storage service configured for Backblaze B2."""

    def __init__(self, settings: Settings) -> None:
        self.bucket = settings.s3_bucket
        self.presigned_ttl_seconds = settings.s3_presigned_url_ttl_seconds
        client_config = Config(
            signature_version="s3v4",
            s3={"addressing_style": settings.s3_addressing_style},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            retries={"max_attempts": 3, "mode": "standard"},
            connect_timeout=5,
            read_timeout=30,
        )

        common_kwargs: dict[str, object] = {
            "service_name": "s3",
            "region_name": settings.s3_region,
            "aws_access_key_id": settings.s3_access_key_id or None,
            "aws_secret_access_key": settings.s3_secret_access_key or None,
            "config": client_config,
        }
        if settings.s3_endpoint_url:
            common_kwargs["endpoint_url"] = settings.s3_endpoint_url

        self._client = boto3.client(**common_kwargs)
        # Avoid botocore Expect: 100-continue parsing bug (#3811) on Backblaze B2
        # when responses omit HTTP/1.1 reason phrases.
        self._client.meta.events.unregister("before-call.s3", add_expect_header)

        if (
            settings.s3_public_endpoint_url
            and settings.s3_public_endpoint_url != settings.s3_endpoint_url
        ):
            public_kwargs = dict(common_kwargs)
            public_kwargs["endpoint_url"] = settings.s3_public_endpoint_url
            self._public_client = boto3.client(**public_kwargs)
        else:
            self._public_client = self._client

    def _put_sync(self, key: str, data: bytes, content_type: str) -> None:
        self._client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
        )

    def _get_sync(self, key: str) -> bytes:
        resp = self._client.get_object(Bucket=self.bucket, Key=key)
        body = resp["Body"]
        try:
            return bytes(body.read())
        finally:
            body.close()

    def _head_sync(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            status_code = exc.response.get("ResponseMetadata", {}).get(
                "HTTPStatusCode"
            )
            if error_code in {"404", "NoSuchKey", "NotFound"} or status_code == 404:
                return False
            raise

    def _delete_sync(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            status_code = exc.response.get("ResponseMetadata", {}).get(
                "HTTPStatusCode"
            )
            if error_code in {"404", "NoSuchKey", "NotFound"} or status_code == 404:
                return
            raise

    async def put_object(
        self,
        *,
        key: str,
        data: bytes,
        content_type: str,
    ) -> None:
        await asyncio.to_thread(self._put_sync, key, data, content_type)

    async def get_object(self, *, key: str) -> bytes:
        return await asyncio.to_thread(self._get_sync, key)

    async def head_object(self, *, key: str) -> bool:
        return await asyncio.to_thread(self._head_sync, key)

    async def delete_object(self, *, key: str) -> None:
        await asyncio.to_thread(self._delete_sync, key)

    def generate_presigned_get_url(self, *, key: str) -> str:
        """Short-lived user download presigned GET URL (default 15 min)."""
        return str(
            self._public_client.generate_presigned_url(
                ClientMethod="get_object",
                Params={"Bucket": self.bucket, "Key": key},
                ExpiresIn=self.presigned_ttl_seconds,
            )
        )

    def presign_read(self, key: str, ttl: int = 3600) -> str:
        """Direct bucket presigned GET URL for external providers (default 1h).

        Separate from user download signing. Never log the returned URL.
        """
        url = str(
            self._public_client.generate_presigned_url(
                ClientMethod="get_object",
                Params={"Bucket": self.bucket, "Key": key},
                ExpiresIn=ttl,
            )
        )
        if len(url) >= 4096:
            raise ValueError(
                f"Presigned read URL exceeds 4096-character limit ({len(url)} chars)."
            )
        return url
