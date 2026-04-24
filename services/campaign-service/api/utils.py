import hashlib
import logging
import os

import boto3
from botocore.exceptions import ClientError
from django.conf import settings

logger = logging.getLogger(__name__)

# ============================================================================
# MinIO S3 Configuration
# ============================================================================
MINIO_ENDPOINT_INTERNAL = settings.MINIO_ENDPOINT_INTERNAL
MINIO_ENDPOINT_EXTERNAL = settings.MINIO_ENDPOINT_EXTERNAL
MINIO_ACCESS_KEY = settings.MINIO_ROOT_USER
MINIO_SECRET_KEY = settings.MINIO_ROOT_PASSWORD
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


def generate_file_url(file_key, is_deleted=False):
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


def upload_file_to_s3(file, file_key, content_type=None):
    """
    Upload a file to MinIO S3.

    Args:
        file: A file-like object to upload
        file_key: The S3 object key (path) for the file
        content_type: Optional MIME type for the file

    Returns:
        The response from the S3 upload operation
    """
    s3_client = get_s3_client()

    extra_args = {}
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
        logger.error(f"S3 Delete Error for key {file_key}: {e}")
        raise e
    except Exception as e:
        logger.error(f"Unexpected error deleting S3 key {file_key}: {e}")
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
    sanitized_filename = os.path.basename(filename)
    owner_id_str = str(owner_id)
    campaign_id_str = str(campaign_id) if campaign_id else None
    activity_id_str = str(activity_id) if activity_id else None

    if owner_type == "campaign":
        return f"{owner_id_str}/{sanitized_filename}"

    if owner_type == "activity":
        if not campaign_id_str:
            raise ValueError("campaign_id is required for activity attachments")
        return f"{campaign_id_str}/{owner_id_str}/{sanitized_filename}"

    if owner_type == "participant":
        if not campaign_id_str or not activity_id_str:
            raise ValueError(
                "campaign_id and activity_id are required for participant attachments"
            )
        return f"{campaign_id_str}/{activity_id_str}/{owner_id_str}/{sanitized_filename}"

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
