import hashlib
import logging
import os
import re
import uuid
from urllib.parse import quote

import boto3
from botocore.exceptions import ClientError
from django.conf import settings

logger = logging.getLogger(__name__)

# ============================================================================
# MinIO S3 Configuration
# ============================================================================
MINIO_ENDPOINT_INTERNAL = settings.MINIO_ENDPOINT_INTERNAL
MINIO_ENDPOINT_EXTERNAL = settings.MINIO_ENDPOINT_EXTERNAL
MINIO_ACCESS_KEY = settings.MINIO_ACCESS_KEY
MINIO_SECRET_KEY = settings.MINIO_SECRET_KEY
MINIO_BUCKET_CAMPAIGN = settings.MINIO_BUCKET_CAMPAIGN


def get_s3_client():
    """
    Initialize and return a boto3 S3 client configured for MinIO.
    """
    return boto3.client(
        "s3",
        endpoint_url=MINIO_ENDPOINT_INTERNAL,
        aws_access_key_id=MINIO_ACCESS_KEY,
        aws_secret_access_key=MINIO_SECRET_KEY,
        region_name="us-east-1",
    )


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
    return f'attachment; filename="{ascii_filename}"; filename*=UTF-8\'\'{encoded_filename}'


def generate_presigned_download_url(file_key, filename=None, ttl_seconds=None):
    if not file_key:
        return None
    expires_in = ttl_seconds or getattr(settings, "CAMPAIGN_ATTACHMENT_PRESIGNED_URL_TTL_SECONDS", 300)
    s3_client = get_s3_client()
    return s3_client.generate_presigned_url(
        "get_object",
        Params={
            "Bucket": MINIO_BUCKET_CAMPAIGN,
            "Key": file_key,
            "ResponseContentDisposition": _build_content_disposition(filename),
        },
        ExpiresIn=expires_in,
    )


def generate_file_url(file_key, is_deleted=False, filename=None):
    """
    Generate full S3 URL for a file.

    Args:
        file_key: The S3 object key for the file
        is_deleted: Whether the file has been soft-deleted

    Returns:
        The full URL to access the file, or None if deleted/no key
    """
    if file_key and not is_deleted:
        return f"{MINIO_ENDPOINT_EXTERNAL}/{MINIO_BUCKET_CAMPAIGN}/{file_key}"
    return None


def calculate_file_hash(file):
    """
    Calculate SHA256 hash of a file.

    Args:
        file: A file-like object

    Returns:
        The hexadecimal SHA256 hash string
    """
    file_content = file.read()
    file_hash = hashlib.sha256(file_content).hexdigest()
    file.seek(0)  # Reset file pointer
    return file_hash


def upload_file_to_s3(file, file_key, content_type=None, filename=None):
    """
    Upload a file to MinIO S3.

    Args:
        file: A file-like object to upload
        file_key: The S3 object key (path) for the file
        content_type: Optional MIME type for the file
        filename: Optional download filename for Content-Disposition

    Returns:
        The response from the S3 upload operation
    """
    s3_client = get_s3_client()

    extra_args = {"ContentDisposition": _build_content_disposition(filename)}
    if content_type:
        extra_args["ContentType"] = content_type

    return s3_client.upload_fileobj(
        file,
        MINIO_BUCKET_CAMPAIGN,
        file_key,
        ExtraArgs=extra_args if extra_args else None,
    )


def delete_file_from_s3(file_key):
    """
    Delete a file from MinIO S3 with error handling.

    Args:
        file_key: The S3 object key (path) for the file to delete

    Returns:
        The response from the S3 delete operation

    Raises:
        ClientError: If S3 operation fails
        Exception: For unexpected errors
    """
    s3_client = get_s3_client()
    try:
        response = s3_client.delete_object(
            Bucket=MINIO_BUCKET_CAMPAIGN,
            Key=file_key,
        )
        return response
    except ClientError as e:
        # Log detailed error but re-raise for caller to handle
        logger.error("S3 delete failed for attachment object")
        raise e
    except Exception as e:
        logger.error("Unexpected S3 delete failure for attachment object")
        raise e


def generate_file_key(
    owner_type,
    owner_id,
    filename,
    campaign_id=None,
    activity_id=None,
):
    """
    Generate a file key rooted at the campaign ID.

    Args:
        owner_type: The type of owner (e.g., 'campaign', 'activity', 'participant')
        owner_id: The UUID of the owner
        filename: The original filename
        campaign_id: The parent campaign UUID for nested resources
        activity_id: The parent activity UUID for participant resources

    Returns:
        A file key string
    """
    sanitized_filename = os.path.basename(str(filename)).replace("\\", "_")
    sanitized_filename = "".join(char if char.isprintable() and char not in "\r\n" else "_" for char in sanitized_filename) or "attachment"
    unique_filename = f"{uuid.uuid4().hex}-{sanitized_filename}"
    owner_id_str = str(owner_id)
    campaign_id_str = str(campaign_id) if campaign_id else None
    activity_id_str = str(activity_id) if activity_id else None

    if owner_type == "campaign":
        return f"{owner_id_str}/{unique_filename}"

    if owner_type == "activity":
        if not campaign_id_str:
            raise ValueError("campaign_id is required for activity attachments")
        return f"{campaign_id_str}/{owner_id_str}/{unique_filename}"

    if owner_type == "participant":
        if not campaign_id_str or not activity_id_str:
            raise ValueError(
                "campaign_id and activity_id are required for participant attachments"
            )
        return f"{campaign_id_str}/{activity_id_str}/{owner_id_str}/{unique_filename}"

    raise ValueError(f"Unsupported owner_type: {owner_type}")


def get_user_display_name(user):
    """
    Get a display name for a user object.

    Args:
        user: A user object with potential first_name, last_name, username, or email attributes

    Returns:
        A string representing the user's display name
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
