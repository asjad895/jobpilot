"""Cloudflare R2 client.

When R2 credentials are absent (development / CI) the client falls back
to a clearly-flagged stub URL rather than silently returning a plausible-
looking but non-functional URL.  The caller receives a response dict with
a ``mock`` flag so the upload router can surface a warning to the client
and log the situation through structlog.
"""
import structlog
import boto3
from botocore.config import Config
from jobpilot.core.config import get_settings

logger = structlog.get_logger(__name__)

_MOCK_INDICATOR = "MOCK_R2_NO_CREDENTIALS"


class CloudflareR2Client:
    """Handles secure file uploads to Cloudflare R2 object storage."""

    def __init__(self) -> None:
        self.config = get_settings()
        self.s3_client = None

        if self.config.R2_ACCOUNT_ID and self.config.R2_ACCESS_KEY_ID:
            self.s3_client = boto3.client(
                "s3",
                endpoint_url=f"https://{self.config.R2_ACCOUNT_ID}.r2.cloudflarestorage.com",
                aws_access_key_id=self.config.R2_ACCESS_KEY_ID,
                aws_secret_access_key=self.config.R2_SECRET_ACCESS_KEY,
                config=Config(signature_version="s3v4"),
                region_name="auto",
            )

    def generate_presigned_url(
        self, file_name: str, expiration: int = 3600
    ) -> dict:
        """Return a presigned-URL response dict.

        Keys:
            url   (str)  – presigned upload URL (or stub when mocked)
            mock  (bool) – True when R2 credentials are missing
            warning (str | None) – human-readable notice when mocked
        """
        if not self.s3_client:
            logger.warning(
                "r2_presigned_url_mocked",
                reason="R2 credentials not configured",
                file_name=file_name,
            )
            return {
                "url": f"https://{_MOCK_INDICATOR}.invalid/{file_name}",
                "mock": True,
                "warning": (
                    "R2 credentials are not configured. "
                    "This is a stub URL — direct upload will not work. "
                    "Set R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, and R2_SECRET_ACCESS_KEY in .env."
                ),
            }

        try:
            url = self.s3_client.generate_presigned_url(
                "put_object",
                Params={
                    "Bucket": self.config.R2_BUCKET_NAME,
                    "Key": file_name,
                    "ContentType": "application/pdf",
                },
                ExpiresIn=expiration,
            )
            return {"url": url, "mock": False, "warning": None}
        except Exception as e:
            raise Exception(f"Failed to generate R2 presigned URL: {e}") from e
