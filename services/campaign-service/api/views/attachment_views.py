"""
Attachment Views for Campaign Service.

Provides endpoints for:
- Uploading attachments to MinIO S3
- Listing attachments for a specific owner (Campaign, Activity, Participant)
- Retrieving a single attachment
- Soft-deleting attachments (audit trail preserved)

All endpoints require authentication.
"""

import logging
import uuid

from django.contrib.contenttypes.models import ContentType
from rest_framework import generics, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response

from ..access import attachments_for_owner, can_manage_attachment_owner, can_read_attachment, resolve_attachment_owner
from ..audit import build_instance_snapshot, log_audit_event
from ..models import Activity, Attachment, Campaign, Participant
from ..permissions import IsAuthenticated, IsLocalGovernment
from ..utils import generate_presigned_download_url
from ..serializers import (
    AttachmentReadSerializer,
    AttachmentUploadSerializer,
)

logger = logging.getLogger(__name__)


class AttachmentPagination(PageNumberPagination):
    """
    Custom pagination for attachments.
    """

    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100
    page_query_param = "page"


class AttachmentUploadView(generics.CreateAPIView):
    """
    Upload a new attachment to MinIO S3.

    Accepts multipart/form-data with:
    - file: The file to upload
    - owner_type: One of 'campaign', 'activity', 'participant'
    - owner_id: UUID of the owner object

    Returns the created attachment with file URL.
    """

    serializer_class = AttachmentUploadSerializer
    permission_classes = [IsLocalGovernment]
    parser_classes = [MultiPartParser, FormParser]
    throttle_scope = "campaign_upload"

    def perform_create(self, serializer):
        attachment = serializer.save()
        log_audit_event(
            request=self.request,
            action_code="campaign.attachment.create",
            target_entity="Attachment",
            target_id=attachment.id,
            changes_json={"after": build_instance_snapshot(attachment)},
        )


class AttachmentListView(generics.ListAPIView):
    """
    List attachments for a specific owner.

    Query Parameters:
    - owner_type: One of 'campaign', 'activity', 'participant' (required)
    - owner_id: UUID of the owner object (required)
    - include_deleted: 'true' to include soft-deleted attachments (optional)

    Examples:
    - GET /api/attachments/?owner_type=campaign&owner_id=<uuid>
    - GET /api/attachments/?owner_type=activity&owner_id=<uuid>&include_deleted=true
    """

    serializer_class = AttachmentReadSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = AttachmentPagination

    def get_queryset(self):
        owner_type_str = self.request.query_params.get("owner_type")
        owner_id = self.request.query_params.get("owner_id")
        include_deleted = (
            self.request.query_params.get("include_deleted", "").lower() == "true"
        )

        if not owner_type_str or not owner_id:
            raise ValidationError({"detail": "owner_type and owner_id are required."})

        # Validate UUID format to avoid 500 Server Error
        try:
            uuid.UUID(str(owner_id))
        except ValueError:
            raise ValidationError({"owner_id": "Invalid UUID format."})

        model_map = {
            "campaign": Campaign,
            "activity": Activity,
            "participant": Participant,
        }

        model_class = model_map.get(owner_type_str.lower())
        if not model_class:
            raise ValidationError({"owner_type": "Invalid owner type."})

        # Verify owner exists (safe query thanks to UUID validation above)
        if not model_class.objects.filter(id=owner_id).exists():
            raise NotFound(f"{owner_type_str.capitalize()} not found.")

        queryset, _ = attachments_for_owner(owner_type_str.lower(), owner_id, include_deleted)
        allowed_ids = [item.id for item in queryset if can_read_attachment(self.request.user, item)]
        return queryset.filter(id__in=allowed_ids).order_by("-created_at")


class AttachmentDownloadView(generics.RetrieveAPIView):
    """Return file URL only after attachment permission checks."""

    permission_classes = [IsAuthenticated]
    queryset = Attachment.objects.filter(is_deleted=False)
    lookup_field = "id"

    def get_object(self):
        attachment = super().get_object()
        if not can_read_attachment(self.request.user, attachment):
            raise PermissionDenied("You do not have permission to download this attachment.")
        return attachment

    def retrieve(self, request, *args, **kwargs):
        attachment = self.get_object()
        response = Response(
            {
                "id": str(attachment.id),
                "file_url": generate_presigned_download_url(
                    attachment.file_key,
                    filename=attachment.file_name,
                ),
            },
            status=status.HTTP_200_OK,
        )
        response["Cache-Control"] = "no-store"
        log_audit_event(
            request=request,
            action_code="campaign.attachment.download",
            target_entity="Attachment",
            target_id=attachment.id,
            changes_json={
                "attachment": build_instance_snapshot(
                    attachment,
                    include_fields=("id", "owner_id", "file_name", "file_size", "mime_type"),
                )
            },
        )
        return response


class AttachmentDetailView(generics.RetrieveAPIView):
    """
    Retrieve a single attachment by ID.
    """

    serializer_class = AttachmentReadSerializer
    permission_classes = [IsAuthenticated]
    queryset = Attachment.objects.filter(is_deleted=False)
    lookup_field = "id"

    def get_object(self):
        attachment = super().get_object()
        if not can_read_attachment(self.request.user, attachment):
            raise PermissionDenied("You do not have permission to view this attachment.")
        return attachment


class AttachmentDeleteView(generics.GenericAPIView):
    """
    Soft-delete an attachment.

    Only the uploader or campaign owner can delete attachments.
    The attachment is marked as deleted but preserved for audit purposes.

    Accepts both DELETE and PATCH methods.
    """

    permission_classes = [IsLocalGovernment]
    queryset = Attachment.objects.filter(is_deleted=False)
    lookup_field = "id"

    def get_object(self):
        attachment = super().get_object()
        owner = resolve_attachment_owner(attachment)
        if can_manage_attachment_owner(self.request.user, owner):
            return attachment
        logger.warning("Permission denied for attachment delete request")
        raise PermissionDenied("You do not have permission to delete this attachment.")

    def delete(self, request, *args, **kwargs):
        instance = self.get_object()
        self.perform_destroy(instance)
        return Response(status=status.HTTP_204_NO_CONTENT)

    def patch(self, request, *args, **kwargs):
        instance = self.get_object()
        self.perform_destroy(instance)
        return Response(status=status.HTTP_204_NO_CONTENT)

    def perform_destroy(self, instance):
        """
        Override default destroy to perform soft delete instead of hard delete.
        """
        before_snapshot = build_instance_snapshot(instance)
        target_id = instance.id
        user_id = getattr(self.request.user, "id", None)
        instance.soft_delete(user_id)
        log_audit_event(
            request=self.request,
            action_code="campaign.attachment.delete",
            target_entity="Attachment",
            target_id=target_id,
            changes_json={"before": before_snapshot},
        )


class AttachmentsByOwnerView(generics.ListAPIView):
    """
    List attachments for a specific owner using URL path parameters.

    URL: /api/<owner_type>/<owner_id>/attachments/

    Examples:
    - GET /api/campaigns/<uuid>/attachments/
    - GET /api/activities/<uuid>/attachments/
    """

    serializer_class = AttachmentReadSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = AttachmentPagination

    def get_queryset(self):
        owner_type_str = self.kwargs.get("owner_type")
        owner_id = self.kwargs.get("owner_id")

        # Validate UUID format
        try:
            uuid.UUID(str(owner_id))
        except ValueError:
            raise ValidationError({"owner_id": "Invalid UUID format."})

        model_map = {
            "campaigns": Campaign,
            "campaign": Campaign,
            "activities": Activity,
            "activity": Activity,
            "participants": Participant,
            "participant": Participant,
        }

        model_class = model_map.get(owner_type_str.lower())
        if not model_class:
            raise NotFound(f"Invalid owner type: {owner_type_str}")

        # Verify owner exists
        if not model_class.objects.filter(id=owner_id).exists():
            raise NotFound(f"{owner_type_str.capitalize()} not found.")

        queryset, _ = attachments_for_owner(model_class.__name__.lower(), owner_id, False)
        allowed_ids = [item.id for item in queryset if can_read_attachment(self.request.user, item)]
        return queryset.filter(id__in=allowed_ids).order_by("-created_at")
