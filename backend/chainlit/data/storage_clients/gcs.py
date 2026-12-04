from typing import Any, Dict, Optional, Union

from google.auth import default
from google.cloud import storage  # type: ignore
from google.oauth2 import service_account

from chainlit import make_async
from chainlit.data.storage_clients.base import BaseStorageClient, storage_expiry_time
from chainlit.file_serving import declares_content_disposition, downgrade_if_undeclared
from chainlit.logger import logger


class GCSStorageClient(BaseStorageClient):
    def __init__(
        self,
        bucket_name: str,
        project_id: Optional[str] = None,
        client_email: Optional[str] = None,
        private_key: Optional[str] = None,
    ):
        if client_email and private_key and project_id:
            # Go to IAM & Admin, click on Service Accounts, and generate a new JSON key
            logger.info("Using Private Key from Environment Variable")
            credentials = service_account.Credentials.from_service_account_info(
                {
                    "type": "service_account",
                    "project_id": project_id,
                    "private_key": private_key,
                    "client_email": client_email,
                    "token_uri": "https://oauth2.googleapis.com/token",
                }
            )
        else:
            # Application Default Credentials (e.g. in Google Cloud Run)
            logger.info("Using Application Default Credentials.")
            credentials, default_project_id = default()
            if not project_id:
                project_id = default_project_id

        self.client = storage.Client(project=project_id, credentials=credentials)
        self.bucket = self.client.bucket(bucket_name)
        logger.info("GCSStorageClient initialized")

    def sync_get_read_url(self, object_key: str) -> str:
        return self.bucket.blob(object_key).generate_signed_url(
            version="v4", expiration=storage_expiry_time, method="GET"
        )

    async def get_read_url(self, object_key: str) -> str:
        return await make_async(self.sync_get_read_url)(object_key)

    def sync_upload_file(
        self,
        object_key: str,
        data: Union[bytes, str],
        mime: str = "application/octet-stream",
        overwrite: bool = True,
        content_disposition: str | None = None,
    ) -> Dict[str, Any]:
        try:
            blob = self.bucket.blob(object_key)
            if content_disposition is not None:
                # Stored as object metadata; GCS serves it with the object.
                blob.content_disposition = content_disposition

            if not overwrite and blob.exists():
                raise Exception(
                    f"File {object_key} already exists and overwrite is False"
                )

            if isinstance(data, str):
                data = data.encode("utf-8")

            blob.upload_from_string(data, content_type=mime)

            # Return signed URL
            return {
                "object_key": object_key,
                "url": self.sync_get_read_url(object_key),
            }

        except Exception as e:
            raise Exception(f"Failed to upload file to GCS: {e!s}")

    async def upload_file(
        self,
        object_key: str,
        data: Union[bytes, str],
        mime: str = "application/octet-stream",
        overwrite: bool = True,
        content_disposition: str | None = None,
    ) -> Dict[str, Any]:
        # A subclass may still override sync_upload_file with the pre-#45
        # 4-argument signature (object_key, data, mime, overwrite): calling
        # it with content_disposition, even as a keyword, raises TypeError.
        # Only pass it to a sync_upload_file that declares the parameter;
        # otherwise fall back the same way an undeclared BaseStorageClient
        # does (SVG downgraded to application/octet-stream, with a
        # warning), and call it the old way.
        if content_disposition is not None:
            mime, downgraded = downgrade_if_undeclared(mime, self.sync_upload_file)
            if downgraded:
                logger.warning(
                    "%s.sync_upload_file does not declare a content_disposition "
                    "parameter; storing %r as application/octet-stream. Declare "
                    "a content_disposition parameter in sync_upload_file (and "
                    "persist it) to keep SVG previews.",
                    type(self).__name__,
                    object_key,
                )
            if declares_content_disposition(self.sync_upload_file):
                return await make_async(self.sync_upload_file)(
                    object_key,
                    data,
                    mime,
                    overwrite,
                    content_disposition=content_disposition,
                )
        return await make_async(self.sync_upload_file)(
            object_key, data, mime, overwrite
        )

    def sync_delete_file(self, object_key: str) -> bool:
        try:
            self.bucket.blob(object_key).delete()
            return True
        except Exception as e:
            logger.warning(f"GCSStorageClient, delete_file error: {e}")
            return False

    async def delete_file(self, object_key: str) -> bool:
        return await make_async(self.sync_delete_file)(object_key)

    async def close(self) -> None:
        self.client.close()
