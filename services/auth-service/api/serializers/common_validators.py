import json
import os
import re
from io import BytesIO
from uuid import uuid4

import boto3
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image, UnidentifiedImageError
from django.utils import timezone
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from ..models import Agency, AgencyReport, AuditLog, User, VerifyToken
# ============================================================================
# MinIO S3 Configuration
# ============================================================================
MINIO_ENDPOINT_INTERNAL = settings.MINIO_ENDPOINT_INTERNAL
MINIO_ENDPOINT_EXTERNAL = settings.MINIO_ENDPOINT_EXTERNAL
MINIO_ACCESS_KEY = settings.MINIO_ACCESS_KEY
MINIO_SECRET_KEY = settings.MINIO_SECRET_KEY
MINIO_BUCKET_IAM = settings.MINIO_BUCKET_IAM
Image.MAX_IMAGE_PIXELS = 12_000_000
MAX_IMAGE_DIMENSION_PIXELS = 4096
AGENCY_LOGO_ALLOWED_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".tiff",
}
AGENCY_LOGO_MAX_SIZE_BYTES = 2 * 1024 * 1024
AVATAR_ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff"}
AVATAR_MAX_SIZE_BYTES = getattr(settings, "AVATAR_MAX_SIZE_BYTES", 2 * 1024 * 1024)
AGENCY_REPORT_JSON_MAX_BYTES = getattr(settings, "AGENCY_REPORT_JSON_MAX_BYTES", 16384)
AGENCY_REPORT_JSON_MAX_DEPTH = getattr(settings, "AGENCY_REPORT_JSON_MAX_DEPTH", 6)
AGENCY_REPORT_JSON_MAX_KEYS = getattr(settings, "AGENCY_REPORT_JSON_MAX_KEYS", 80)
AGENCY_REPORT_JSON_MAX_ARRAY_LENGTH = getattr(settings, "AGENCY_REPORT_JSON_MAX_ARRAY_LENGTH", 100)
AGENCY_CONTACT_ALLOWED_KEYS = {"phone", "phoneNumber", "phone_number", "email", "address", "website", "contact_person"}

USERNAME_FORMAT_ERROR = (
    "Username must be 3-20 characters, use lowercase letters, digits, and "
    "underscores only, and start with a lowercase letter."
)
PASSWORD_FORMAT_ERROR = (
    "Password must be 8-128 characters and include uppercase, lowercase, digit, "
    "and special character with no spaces."
)

EMAIL_LOCAL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+$")
EMAIL_DOMAIN_LABEL_RE = re.compile(r"^[A-Za-z0-9-]+$")
USERNAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,19}$")
AGENCY_PHONE_KEYS = ("phone", "phoneNumber", "phone_number")

VIETNAM_REGION_IDS = {
    1,
    2,
    4,
    6,
    8,
    10,
    11,
    12,
    14,
    15,
    17,
    19,
    20,
    22,
    24,
    25,
    26,
    27,
    30,
    31,
    33,
    34,
    35,
    36,
    37,
    38,
    40,
    42,
    44,
    45,
    46,
    48,
    49,
    51,
    52,
    54,
    56,
    58,
    60,
    62,
    64,
    66,
    67,
    68,
    70,
    72,
    74,
    75,
    77,
    79,
    80,
    82,
    83,
    84,
    86,
    87,
    89,
    91,
    92,
    93,
    94,
    95,
    96,
}



def _validate_image_dimensions(image, field_label):
    width, height = image.size
    if width * height > Image.MAX_IMAGE_PIXELS:
        raise serializers.ValidationError(
            f"{field_label} must be 12,000,000 pixels or smaller."
        )
    if width > MAX_IMAGE_DIMENSION_PIXELS or height > MAX_IMAGE_DIMENSION_PIXELS:
        raise serializers.ValidationError(
            f"{field_label} width and height must be 4096 pixels or smaller."
        )


def strip_uploaded_image_metadata(value, field_label):
    current_position = value.tell() if hasattr(value, "tell") else None
    try:
        if hasattr(value, "seek"):
            value.seek(0)
        with Image.open(value) as image:
            _validate_image_dimensions(image, field_label)
            stripped_image = image.copy()
            output = BytesIO()
            output_format = image.format or "PNG"
            save_kwargs = {}
            if output_format.upper() in {"JPEG", "JPG"}:
                save_kwargs["quality"] = 95
            stripped_image.save(output, format=output_format, **save_kwargs)
            content = output.getvalue()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise serializers.ValidationError(f"{field_label} must be a valid image file.") from exc
    finally:
        if hasattr(value, "seek"):
            value.seek(current_position or 0)

    return SimpleUploadedFile(
        getattr(value, "name", "upload"),
        content,
        content_type=getattr(value, "content_type", ""),
    )



def validate_uploaded_image_content(value, field_label):
    current_position = value.tell() if hasattr(value, "tell") else None
    try:
        if hasattr(value, "seek"):
            value.seek(0)
        with Image.open(value) as image:
            _validate_image_dimensions(image, field_label)
            image.verify()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise serializers.ValidationError(f"{field_label} must be a valid image file.") from exc
    finally:
        if hasattr(value, "seek"):
            value.seek(current_position or 0)
    return value

def validate_username_value(value, *, check_unique=False, instance=None):
    if not isinstance(value, str) or not value:
        raise serializers.ValidationError("Username is required.")
    if not USERNAME_RE.fullmatch(value):
        raise serializers.ValidationError(USERNAME_FORMAT_ERROR)

    if check_unique:
        queryset = User.objects.filter(username=value)
        if instance is not None:
            queryset = queryset.exclude(pk=instance.pk)
        if queryset.exists():
            raise serializers.ValidationError("Username is already in use.")

    return value


def validate_login_password_value(value):
    if not isinstance(value, str) or not value:
        raise serializers.ValidationError("Password is required.")
    if any(char.isspace() for char in value):
        raise serializers.ValidationError("Password must not contain spaces.")
    if len(value) < 8 or len(value) > 128:
        raise serializers.ValidationError("Password must be 8-128 characters.")
    return value


def validate_password_value(value):
    validate_login_password_value(value)
    if not re.search(r"[A-Z]", value):
        raise serializers.ValidationError(PASSWORD_FORMAT_ERROR)
    if not re.search(r"[a-z]", value):
        raise serializers.ValidationError(PASSWORD_FORMAT_ERROR)
    if not re.search(r"\d", value):
        raise serializers.ValidationError(PASSWORD_FORMAT_ERROR)
    if not re.search(r"[^A-Za-z0-9]", value):
        raise serializers.ValidationError(PASSWORD_FORMAT_ERROR)
    return value


def validate_email_value(value, *, check_unique=False, instance=None):
    if not isinstance(value, str) or not value:
        raise serializers.ValidationError("Email is required.")
    if value != value.strip() or any(char.isspace() for char in value):
        raise serializers.ValidationError("Email must not contain spaces.")
    if len(value) > 254:
        raise serializers.ValidationError("Email must be 254 characters or fewer.")
    if value.count("@") == 0:
        raise serializers.ValidationError("Email must contain a single @ symbol.")
    if value.count("@") > 1:
        raise serializers.ValidationError("Email must contain only one @ symbol.")

    local_part, domain = value.rsplit("@", 1)
    if not local_part:
        raise serializers.ValidationError("Email must include a local part before @.")
    if not domain:
        raise serializers.ValidationError("Email must include a domain after @.")
    if ".." in local_part or ".." in domain:
        raise serializers.ValidationError("Email must not contain consecutive dots.")
    if local_part.startswith(".") or local_part.endswith("."):
        raise serializers.ValidationError("Email local part must not start or end with a dot.")
    if domain.startswith(".") or domain.endswith("."):
        raise serializers.ValidationError("Email domain must not start or end with a dot.")
    if not EMAIL_LOCAL_RE.fullmatch(local_part):
        raise serializers.ValidationError("Email local part contains invalid characters.")
    if "." not in domain:
        raise serializers.ValidationError("Email domain must include a top-level domain.")

    domain_labels = domain.split(".")
    for label in domain_labels:
        if not label:
            raise serializers.ValidationError("Email domain contains an empty section.")
        if not EMAIL_DOMAIN_LABEL_RE.fullmatch(label):
            raise serializers.ValidationError("Email domain contains invalid characters.")
        if label.startswith("-") or label.endswith("-"):
            raise serializers.ValidationError("Email domain sections must not start or end with hyphens.")

    top_level_domain = domain_labels[-1]
    if not re.fullmatch(r"[A-Za-z]{2,63}", top_level_domain):
        raise serializers.ValidationError("Email top-level domain is invalid.")

    normalized_value = value.lower()
    if check_unique:
        queryset = User.objects.filter(
            email__iexact=normalized_value,
            deleted_at__isnull=True,
        )
        if instance is not None:
            queryset = queryset.exclude(pk=instance.pk)
        if queryset.exists():
            raise serializers.ValidationError("Email is already in use.")

    return normalized_value


def validate_name_value(value, field_label):
    if not isinstance(value, str) or not value:
        raise serializers.ValidationError(f"{field_label} is required.")
    if value != value.strip():
        raise serializers.ValidationError(f"{field_label} must not start or end with spaces.")
    if "  " in value:
        raise serializers.ValidationError(f"{field_label} must not contain multiple consecutive spaces.")
    if len(value) < 2:
        raise serializers.ValidationError(f"{field_label} must be at least 2 characters.")
    if len(value) > 50:
        raise serializers.ValidationError(f"{field_label} must be 50 characters or fewer.")

    for char in value:
        if char == " ":
            continue
        if char.isdigit():
            raise serializers.ValidationError(f"{field_label} must not contain digits.")
        if not char.isalpha():
            raise serializers.ValidationError(
                f"{field_label} must contain only letters and single spaces."
            )

    return value


def validate_phone_value(value):
    if not isinstance(value, str) or not value:
        raise serializers.ValidationError("Phone is required.")
    if any(char.isspace() for char in value):
        raise serializers.ValidationError("Phone must not contain spaces.")
    if value.count("+") > 1 or ("+" in value and not value.startswith("+")):
        raise serializers.ValidationError("Phone can include + only at the start.")

    digits = value[1:] if value.startswith("+") else value
    if not digits.isdigit():
        raise serializers.ValidationError(
            "Phone must contain digits only, with an optional + at the start."
        )
    if len(digits) < 10 or len(digits) > 15:
        raise serializers.ValidationError("Phone must contain 10-15 digits.")
    if not (value.startswith("0") or value.startswith("+84")):
        raise serializers.ValidationError("Phone must start with 0 or +84.")

    return value


def normalize_agency_phone_value(value):
    if not isinstance(value, str) or not value.strip():
        return ""

    normalized_value = re.sub(r"[\s().-]+", "", value.strip())
    if normalized_value.startswith("84") and not normalized_value.startswith("+84"):
        normalized_value = f"+{normalized_value}"
    return normalized_value


def get_agency_contact_phone_value(agency):
    contact_information = getattr(agency, "contact_information", {})
    if not isinstance(contact_information, dict):
        return ""

    for key in AGENCY_PHONE_KEYS:
        normalized_value = normalize_agency_phone_value(contact_information.get(key))
        if normalized_value:
            return normalized_value

    return ""


def hydrate_user_phone_from_agency(data):
    normalized_data = data.copy() if hasattr(data, "copy") else dict(data)
    agency_id = normalized_data.get("agency")
    phone = normalized_data.get("phone")

    if not agency_id:
        return normalized_data

    if isinstance(phone, str) and phone.strip():
        return normalized_data

    try:
        agency = Agency.objects.filter(pk=agency_id).only("contact_information").first()
    except (DjangoValidationError, TypeError, ValueError):
        return normalized_data

    if agency is None:
        return normalized_data

    agency_phone = get_agency_contact_phone_value(agency)
    if agency_phone:
        normalized_data["phone"] = agency_phone

    return normalized_data


def validate_bounded_json_payload(value, field_name, *, allowed_keys=None):
    if not isinstance(value, (dict, list)):
        raise serializers.ValidationError(f"{field_name} must be a JSON object or array.")

    encoded = json.dumps(value, default=str, separators=(",", ":")).encode("utf-8")
    if len(encoded) > AGENCY_REPORT_JSON_MAX_BYTES:
        raise serializers.ValidationError(f"{field_name} is too large.")

    total_keys = 0

    def visit(item, depth):
        nonlocal total_keys
        if depth > AGENCY_REPORT_JSON_MAX_DEPTH:
            raise serializers.ValidationError(f"{field_name} nesting is too deep.")
        if isinstance(item, dict):
            total_keys += len(item)
            if total_keys > AGENCY_REPORT_JSON_MAX_KEYS:
                raise serializers.ValidationError(f"{field_name} has too many keys.")
            if allowed_keys is not None:
                unknown_keys = set(item) - allowed_keys
                if unknown_keys:
                    raise serializers.ValidationError(f"{field_name} contains unsupported keys.")
            for nested in item.values():
                visit(nested, depth + 1)
        elif isinstance(item, list):
            if len(item) > AGENCY_REPORT_JSON_MAX_ARRAY_LENGTH:
                raise serializers.ValidationError(f"{field_name} array is too long.")
            for nested in item:
                visit(nested, depth + 1)
        elif isinstance(item, str) and len(item) > 1024:
            raise serializers.ValidationError(f"{field_name} contains an oversized string.")

    visit(value, 0)
    return value


class StrictRegionIDField(serializers.Field):
    default_error_messages = {
        "required": "Region is required.",
        "null": "Region is required.",
        "empty": "Region is required.",
        "integer": "Region must be an integer.",
        "range": "Region must be between 0 and 99.",
        "missing_region": "Selected region does not exist.",
    }

    def to_internal_value(self, data):
        if data == "":
            self.fail("empty")
        if isinstance(data, bool) or not isinstance(data, int):
            self.fail("integer")
        if data < 0 or data > 99:
            self.fail("range")
        if data not in VIETNAM_REGION_IDS:
            self.fail("missing_region")
        return data

    def to_representation(self, value):
        return value


class UserProfileValidationMixin:
    def validate_first_name(self, value):
        return validate_name_value(value, "First name")

    def validate_last_name(self, value):
        return validate_name_value(value, "Last name")

    def validate_phone(self, value):
        return validate_phone_value(value)

    def validate_region_id(self, value):
        return value

