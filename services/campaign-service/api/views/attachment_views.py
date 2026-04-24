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

from ..audit import build_instance_snapshot, log_audit_event
from ..models import Activity, Attachment, Campaign, Participant
from ..permissions import IsAuthenticated, IsLocalGovernment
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
            return Attachment.objects.none()

        # Validate UUID format to avoid 500 Server Error
        try:
            uuid.UUID(str(owner_id))
        except ValueError:
            return Attachment.objects.none()

        model_map = {
            "campaign": Campaign,
            "activity": Activity,
            "participant": Participant,
        }

        model_class = model_map.get(owner_type_str.lower())
        if not model_class:
            return Attachment.objects.none()

        # Verify owner exists (safe query thanks to UUID validation above)
        if not model_class.objects.filter(id=owner_id).exists():
            return Attachment.objects.none()

        content_type = ContentType.objects.get_for_model(model_class)

        queryset = Attachment.objects.filter(
            owner_type=content_type,
            owner_id=owner_id,
        )

        if not include_deleted:
            queryset = queryset.filter(is_deleted=False)

        return queryset.order_by("-created_at")


class AttachmentDetailView(generics.RetrieveAPIView):
    """
    Retrieve a single attachment by ID.
    """

    serializer_class = AttachmentReadSerializer
    permission_classes = [IsAuthenticated]
    queryset = Attachment.objects.filter(is_deleted=False)
    lookup_field = "id"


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

    def delete(self, request, *args, **kwargs):
        """Handle DELETE request for soft-delete."""
        return self._perform_soft_delete()

    def patch(self, request, *args, **kwargs):
        """Handle PATCH request for soft-delete."""
        return self._perform_soft_delete()

    def _perform_soft_delete(self):
        """Perform the soft delete operation."""
        instance = self.get_object()
        self.perform_destroy(instance)
        return Response(status=status.HTTP_204_NO_CONTENT)

    def get_object(self):
        attachment = super().get_object()
        user_id = getattr(self.request.user, "id", None)

        logger.info(
            f"AttachmentDeleteView.get_object - User ID: {user_id}, type: {type(user_id)}"
        )
        logger.info(
            f"AttachmentDeleteView.get_object - Attachment uploader_id: {attachment.uploader_id}, type: {type(attachment.uploader_id)}"
        )
        logger.info(
            f"AttachmentDeleteView.get_object - Match: {attachment.uploader_id == user_id}"
        )

        # Check if user is the uploader
        if str(attachment.uploader_id) == str(user_id):
            logger.info("Permission granted: user is uploader")
            return attachment

        # Check if user is the owner of the parent object using ContentType
        owner_type = attachment.owner_type
        model_class = owner_type.model_class()
        logger.info(
            f"AttachmentDeleteView.get_object - Owner type: {model_class}, Owner ID: {attachment.owner_id}"
        )

        # For Campaign: check creator_gov_id
        if model_class == Campaign:
            campaign = Campaign.objects.filter(id=attachment.owner_id).first()
            if campaign:
                logger.info(
                    f"Campaign creator_gov_id: {campaign.creator_gov_id}, User ID: {user_id}"
                )
                if str(campaign.creator_gov_id) == str(user_id):
                    logger.info("Permission granted: user is campaign creator")
                    return attachment

        # For Activity: check campaign creator
        elif model_class == Activity:
            activity = (
                Activity.objects.select_related("campaign")
                .filter(id=attachment.owner_id)
                .first()
            )
            if activity and activity.campaign:
                logger.info(
                    f"Activity's campaign creator_gov_id: {activity.campaign.creator_gov_id}, User ID: {user_id}"
                )
                if str(activity.campaign.creator_gov_id) == str(user_id):
                    logger.info(
                        "Permission granted: user is activity's campaign creator"
                    )
                    return attachment

        # For Participant: check if user is the participant
        elif model_class == Participant:
            participant = Participant.objects.filter(id=attachment.owner_id).first()
            if participant:
                logger.info(
                    f"Participant user_id: {participant.user_id}, User ID: {user_id}"
                )
                if str(participant.user_id) == str(user_id):
                    logger.info("Permission granted: user is participant")
                    return attachment

        logger.warning(
            f"Permission denied for user {user_id} to delete attachment {attachment.id}"
        )
        raise PermissionDenied("You do not have permission to delete this attachment.")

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

        content_type = ContentType.objects.get_for_model(model_class)

        return Attachment.objects.filter(
            owner_type=content_type,
            owner_id=owner_id,
            is_deleted=False,
        ).order_by("-created_at")
