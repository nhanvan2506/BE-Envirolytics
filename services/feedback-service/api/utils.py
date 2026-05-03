import hashlib
import logging
import mimetypes
import os
import re
import uuid
from pathlib import Path
from urllib.parse import quote

import boto3
from botocore.exceptions import ClientError
from django.conf import settings
from rest_framework.exceptions import ValidationError

logger = logging.getLogger(__name__)

# ============================================================================
# MinIO S3 Configuration
# ============================================================================
MINIO_ENDPOINT_INTERNAL = settings.MINIO_ENDPOINT_INTERNAL
MINIO_ENDPOINT_EXTERNAL = settings.MINIO_ENDPOINT_EXTERNAL
MINIO_ACCESS_KEY = settings.MINIO_ACCESS_KEY
MINIO_SECRET_KEY = settings.MINIO_SECRET_KEY
MINIO_BUCKET_FEEDBACK = settings.MINIO_BUCKET_FEEDBACK

MAGIC_BYTES_BY_EXTENSION = {
    ".pdf": [b"%PDF-"],
    ".png": [b"\x89PNG\r\n\x1a\n"],
    ".jpg": [b"\xff\xd8\xff"],
    ".jpeg": [b"\xff\xd8\xff"],
    ".gif": [b"GIF87a", b"GIF89a"],
}


def get_s3_client(endpoint_url=None):
    """
    Initialize and return a boto3 S3 client configured for MinIO.
    """
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url or MINIO_ENDPOINT_INTERNAL,
        aws_access_key_id=MINIO_ACCESS_KEY,
        aws_secret_access_key=MINIO_SECRET_KEY,
        region_name="us-east-1",
    )


def get_presigned_download_s3_client():
    return get_s3_client(endpoint_url=MINIO_ENDPOINT_EXTERNAL)


def _build_content_disposition(filename=None):
    if not filename:
        return "attachment"
    safe_filename = str(filename).replace("\\", "/")
    safe_filename = os.path.basename(safe_filename).replace('"', "_")
    safe_filename = re.sub(r"[\r\n]+", "_", safe_filename)
    safe_filename = "".join(char if char.isprintable() else "_" for char in safe_filename)
    if not safe_filename:
        return "attachment"
    ascii_filename = safe_filename.encode("ascii", "ignore").decode("ascii") or "download"
    encoded_filename = quote(safe_filename)
    return f"attachment; filename=\"{ascii_filename}\"; filename*=UTF-8''{encoded_filename}"


def generate_presigned_download_url(file_key, filename=None, ttl_seconds=None):
    if not file_key:
        return None
    expires_in = ttl_seconds or getattr(
        settings,
        "FEEDBACK_ATTACHMENT_PRESIGNED_URL_TTL_SECONDS",
        300,
    )
    s3_client = get_presigned_download_s3_client()
    return s3_client.generate_presigned_url(
        "get_object",
        Params={
            "Bucket": MINIO_BUCKET_FEEDBACK,
            "Key": file_key,
            "ResponseContentDisposition": _build_content_disposition(filename),
        },
        ExpiresIn=expires_in,
    )


def generate_file_url(file_key, is_deleted=False, filename=None):
    """
    Generate a presigned S3 URL for a file.
    """
    if file_key and not is_deleted:
        return generate_presigned_download_url(file_key, filename=filename)
    return None


def calculate_file_hash(file):
    """
    Calculate SHA256 hash of a file without loading the whole file into memory.
    """
    file_hash = hashlib.sha256()
    for chunk in file.chunks() if hasattr(file, "chunks") else iter(lambda: file.read(1024 * 1024), b""):
        file_hash.update(chunk)
    file.seek(0)
    return file_hash.hexdigest()


def upload_file_to_s3(file, file_key, content_type=None, filename=None):
    """
    Upload a file to MinIO S3.
    """
    s3_client = get_s3_client()

    extra_args = {"ContentDisposition": _build_content_disposition(filename)}
    if content_type:
        extra_args["ContentType"] = content_type

    return s3_client.upload_fileobj(
        file,
        MINIO_BUCKET_FEEDBACK,
        file_key,
        ExtraArgs=extra_args if extra_args else None,
    )


def delete_file_from_s3(file_key):
    """
    Delete a file from MinIO S3 with error handling.
    """
    s3_client = get_s3_client()
    try:
        response = s3_client.delete_object(
            Bucket=MINIO_BUCKET_FEEDBACK,
            Key=file_key,
        )
        return response
    except ClientError as e:
        logger.error("S3 delete failed for feedback attachment object")
        raise e
    except Exception as e:
        logger.error("Unexpected S3 delete failure for feedback attachment object")
        raise e


def generate_file_key(owner_type, owner_id, filename):
    """
    Generate a safe, unique feedback-scoped file key for S3 storage.
    """
    sanitized_filename = os.path.basename(str(filename)).replace("\\", "_")
    sanitized_filename = "".join(
        char if char.isprintable() and char not in "\r\n" else "_"
        for char in sanitized_filename
    ) or "attachment"
    unique_filename = f"{uuid.uuid4().hex}-{sanitized_filename}"
    return f"{owner_id}/{unique_filename}"


def _read_file_prefix(file, size=16):
    position = file.tell() if hasattr(file, "tell") else None
    prefix = file.read(size)
    if position is not None and hasattr(file, "seek"):
        file.seek(position)
    return prefix


def _matches_magic_bytes(file, extension):
    signatures = MAGIC_BYTES_BY_EXTENSION.get(extension)
    if not signatures:
        return True
    prefix = _read_file_prefix(file)
    return any(prefix.startswith(signature) for signature in signatures)


def validate_attachment_file(file):
    max_size = getattr(settings, "FEEDBACK_ATTACHMENT_MAX_UPLOAD_SIZE_BYTES", 5 * 1024 * 1024)
    if file.size > max_size:
        raise ValidationError({"file": f"File size exceeds the {max_size} byte limit."})

    extension = Path(file.name or "").suffix.lower()
    allowed_extensions = set(getattr(settings, "FEEDBACK_ATTACHMENT_ALLOWED_EXTENSIONS", []))
    if allowed_extensions and extension not in allowed_extensions:
        raise ValidationError({"file": "File extension is not allowed."})

    allowed_mime_types = set(getattr(settings, "FEEDBACK_ATTACHMENT_ALLOWED_MIME_TYPES", []))
    client_mime_type = (getattr(file, "content_type", "") or "").lower()
    guessed_mime_type = (mimetypes.guess_type(file.name or "")[0] or "").lower()
    if allowed_mime_types and client_mime_type not in allowed_mime_types:
        raise ValidationError({"file": "File MIME type is not allowed."})
    if guessed_mime_type and client_mime_type and guessed_mime_type != client_mime_type:
        raise ValidationError({"file": "File extension does not match the MIME type."})
    if not _matches_magic_bytes(file, extension):
        raise ValidationError({"file": "File content does not match the declared file type."})


def get_user_display_name(user):
    """
    Get a display name for a user object.
    """
    if not user:
        return "Unknown User"

    first_name = getattr(user, "first_name", "").strip()
    last_name = getattr(user, "last_name", "").strip()
    full_name = f"{first_name} {last_name}".strip()

    return (
        full_name
        or getattr(user, "username", "")
        or getattr(user, "email", "")
        or "Unknown User"
    )
