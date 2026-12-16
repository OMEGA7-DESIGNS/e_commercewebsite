"""product image validation, processing, and supabase storage management."""

import io
import logging
import secrets
from dataclasses import dataclass

import httpx
from fastapi import UploadFile, HTTPException, status
from PIL import Image, UnidentifiedImageError, ImageOps
from .config import get_settings, Settings

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_PIXELS = 25_000_000  # 25 million pixels
MAX_SIDE = 1200  # 1200 pixels for width and height
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}


@dataclass
class StoredImage:
    """Hold the storage path and public URL of an uploaded image."""

    path: str
    url: str


class ImageStorage:
    """validate, process, and store product images in Supabase storage."""

    TIMEOUT = 15.0  # seconds

    def __init__(self, settings: Settings) -> None:
        """Store the settings used to reach Supabase Storage."""
        self._settings = settings

    def save_product_image(self, product_id: int, upload: UploadFile) -> StoredImage:
        """Validate, resize, and upload an image under a random file name."""
        data = self._read_limited(upload)
        webp_bytes = self._process(data)
        path = f"products/{product_id}/{secrets.token_urlsafe(16)}.webp"
        self._upload(path, webp_bytes)
        return StoredImage(path=path, url=self._public_url(path))

    def delete(self, path: str | None) -> None:
        """Remove a stored file. Failures are logged and never raised."""
        if not path:
            return
        try:
            url, headers = self._object_url(path)
            response = httpx.delete(url, headers=headers, timeout=self.TIMEOUT)
            if response.status_code not in (200, 204, 404):
                response.raise_for_status()
        except (httpx.HTTPError, HTTPException):
            logger.exception("Could not delete stored product image")

    @staticmethod
    def _read_limited(upload: UploadFile) -> bytes:
        """Read the upload, refusing anything above the size limit."""
        data = upload.file.read(MAX_UPLOAD_BYTES + 1)
        if not data:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="The file is empty"
            )
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Image must be 2 MB or smaller",
            )
        return data

    @staticmethod
    def _process(data: bytes) -> bytes:
        """Confirm the bytes are a real image, then re-encode it as WebP."""
        invalid = HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Upload a valid JPEG, PNG, or WebP image",
        )
        try:
            with Image.open(io.BytesIO(data)) as probe:
                if probe.format not in ALLOWED_FORMATS:
                    raise invalid
                if probe.width * probe.height > MAX_PIXELS:
                    raise invalid
                probe.verify()
            with Image.open(io.BytesIO(data)) as image:
                image = ImageOps.exif_transpose(image)
                image.thumbnail((MAX_SIDE, MAX_SIDE))
                has_alpha = image.mode in ("RGBA", "LA") or "transparency" in image.info
                image = image.convert("RGBA" if has_alpha else "RGB")
                output = io.BytesIO()
                image.save(output, format="WEBP", quality=82)
                return output.getvalue()
        except (
            UnidentifiedImageError,
            Image.DecompressionBombError,
            OSError,
            SyntaxError,
            ValueError,
        ):
            raise invalid from None

    def _object_url(self, path: str) -> tuple[str, dict[str, str]]:
        """Build the storage URL and auth headers, or fail if unconfigured."""
        settings = self._settings
        if not settings.supabase_url or settings.supabase_service_role_key is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Image storage is not configured",
            )
        key = settings.supabase_service_role_key.get_secret_value()
        base = settings.supabase_url.rstrip("/")
        url = f"{base}/storage/v1/object/{settings.supabase_storage_bucket}/{path}"
        return url, {"Authorization": f"Bearer {key}", "apikey": key}

    def _upload(self, path: str, data: bytes) -> None:
        """Send the processed image to Supabase Storage."""
        url, headers = self._object_url(path)
        headers = {
            **headers,
            "Content-Type": "image/webp",
            "x-upsert": "false",
            "cache-control": "max-age=31536000",
        }
        try:
            response = httpx.post(
                url, headers=headers, content=data, timeout=self.TIMEOUT
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            logger.exception("Could not upload product image")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Could not store the image",
            ) from error

    def _public_url(self, path: str) -> str:
        """Return the public address of an object in the public bucket."""
        base = (self._settings.supabase_url or "").rstrip("/")
        bucket = self._settings.supabase_storage_bucket
        return f"{base}/storage/v1/object/public/{bucket}/{path}"
