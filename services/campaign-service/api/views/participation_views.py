import json
import logging
import urllib.error
import urllib.request

from django.utils import timezone
from rest_framework import generics, status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ..audit import build_changes, build_instance_snapshot, log_audit_event
from ..models import Activity, Participant
from ..permissions import IsOwnerOrAdmin
from ..serializers import ParticipantSerializer

logger = logging.getLogger(__name__)


class ActivityParticipantListView(generics.ListAPIView):
    """
    List participants for a specific activity.
    Scoped by both activity_pk and campaign_pk to prevent access to participants from other activities/campaigns.
    """

    serializer_class = ParticipantSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        """
        Filter participants by activity and campaign to prevent data leakage.
        """
        campaign_id = self.kwargs.get("pk")
        activity_pk = self.kwargs.get("activity_pk")

        return Participant.objects.filter(
            activity_id=activity_pk, activity__campaign_id=campaign_id
        ).select_related("activity__campaign")

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())

        page = self.paginate_queryset(queryset)
        if page is not None:
            self._populate_user_details(page, request)
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        self._populate_user_details(queryset, request)
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    def _populate_user_details(self, participants, request):
        token = None
        auth_header = request.headers.get("Authorization")
        if auth_header:
            token = auth_header
        else:
            cookie_token = request.COOKIES.get("access_token")
            if cookie_token:
                token = f"Bearer {cookie_token}"

        if not token:
            logger.warning("No token found for user details population")
            return

        for participant in participants:
            if not participant.user_name or not participant.user_email:
                try:
                    logger.info(f"Fetching details for user {participant.user_id}")
                    # Call auth-service
                    url = f"http://auth-service:8000/api/auth/users/{participant.user_id}/name/"
                    req = urllib.request.Request(url)
                    req.add_header("Authorization", token)

                    with urllib.request.urlopen(req, timeout=2) as response:
                        if response.status == 200:
                            data = json.loads(response.read().decode())
                            first_name = data.get("first_name", "")
                            last_name = data.get("last_name", "")
                            email = data.get("email", "")
                            full_name = f"{first_name} {last_name}".strip()

                            logger.info(
                                f"Got details for {participant.user_id}: {full_name} <{email}>"
                            )

                            updated = False
                            if full_name and not participant.user_name:
                                participant.user_name = full_name
                                updated = True

                            if email and not participant.user_email:
                                participant.user_email = email
                                updated = True

                            if updated:
                                participant.save(
                                    update_fields=["user_name", "user_email"]
                                )
                                logger.info(
                                    f"Updated participant {participant.user_id}"
                                )
                except Exception as e:
                    # Log error but don't fail the request
                    logger.error(
                        f"Failed to fetch user details for {participant.user_id}: {e}"
                    )
                    pass


class ActivityParticipantCreateView(generics.CreateAPIView):
    """
    Create participation entry (join activity).
    Ensures user is authenticated and prevents duplicate joins.
    """

    serializer_class = ParticipantSerializer
    permission_classes = [IsAuthenticated]

    def create(self, request, *args, **kwargs):
        user_id = getattr(request.user, "id", None)
        activity_pk = self.kwargs.get("activity_pk")
        campaign_id = self.kwargs.get("pk")

        if not user_id:
            raise ValidationError(
                {"detail": "User information not available from token"}
            )

        # check activity belongs to campaign
        if not Activity.objects.filter(
            id=activity_pk, campaign_id=campaign_id
        ).exists():
            raise NotFound("Activity not found in this campaign")

        existing_participant = Participant.objects.filter(
            activity_id=activity_pk, user_id=user_id
        ).first()
        if existing_participant:
            if existing_participant.status != "cancelled":
                raise ValidationError(
                    {"detail": "You are already a participant in this activity"}
                )
            existing_participant.status = "pending"
            existing_participant.left_at = None
            existing_participant.description = request.data.get("description", existing_participant.description)
            existing_participant.save(update_fields=["status", "left_at", "description"])
            serializer = self.get_serializer(existing_participant)
            return Response(serializer.data, status=status.HTTP_200_OK)

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # set server-side (do not trust request.data for user_id or activity_id)
        first_name = getattr(request.user, "first_name", "").strip()
        last_name = getattr(request.user, "last_name", "").strip()
        full_name = f"{first_name} {last_name}".strip()
        user_name = (
            full_name
            or getattr(request.user, "username", "")
            or getattr(request.user, "email", "")
            or "Unknown User"
        )
        user_email = getattr(request.user, "email", "")

        participant = serializer.save(
            user_id=user_id,
            user_name=user_name,
            user_email=user_email,
            activity_id=activity_pk,
            status="pending",
        )
        log_audit_event(
            request=request,
            action_code="campaign.participant.create",
            target_entity="Participant",
            target_id=participant.id,
            changes_json={"after": build_instance_snapshot(participant)},
        )

        headers = self.get_success_headers(serializer.data)
        return Response(
            serializer.data, status=status.HTTP_201_CREATED, headers=headers
        )


class ActivityParticipantRetrieveUpdateDestroyView(
    generics.RetrieveUpdateDestroyAPIView
):
    """
    Retrieve, Update, or Delete a specific participant.
    Only the participant (owner) or admin can modify.
    """

    serializer_class = ParticipantSerializer
    permission_classes = [IsOwnerOrAdmin]
    lookup_url_kwarg = "participant_pk"

    def get_queryset(self):
        """
        Scope queryset to prevent accessing participants from other activities/campaigns.
        """
        campaign_id = self.kwargs.get("pk")
        activity_pk = self.kwargs.get("activity_pk")

        return Participant.objects.filter(
            activity_id=activity_pk, activity__campaign_id=campaign_id
        ).select_related("activity__campaign")

    def perform_update(self, serializer):
        participant = self.get_object()
        before_snapshot = build_instance_snapshot(participant)
        updated_participant = serializer.save()
        after_snapshot = build_instance_snapshot(updated_participant)
        log_audit_event(
            request=self.request,
            action_code="campaign.participant.update",
            target_entity="Participant",
            target_id=updated_participant.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )

    def perform_destroy(self, instance):
        before_snapshot = build_instance_snapshot(instance)
        target_id = instance.id
        instance.delete()
        log_audit_event(
            request=self.request,
            action_code="campaign.participant.delete",
            target_entity="Participant",
            target_id=target_id,
            changes_json={"before": before_snapshot},
        )


class ActivityParticipantDetailView(generics.RetrieveAPIView):
    """
    Retrieve a participant's details (read-only).
    Scoped by campaign and activity to prevent unauthorized access.
    """

    serializer_class = ParticipantSerializer
    permission_classes = [IsAuthenticated]
    lookup_url_kwarg = "participant_pk"

    def get_queryset(self):
        """
        Scope queryset to only participants from the requested activity/campaign.
        """
        campaign_id = self.kwargs.get("pk")
        activity_pk = self.kwargs.get("activity_pk")

        return Participant.objects.filter(
            activity_id=activity_pk, activity__campaign_id=campaign_id
        ).select_related("activity__campaign")


class ActivityParticipantCheckJoinedView(generics.GenericAPIView):
    """
    Check if the current user has joined a specific activity.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        user_id = getattr(request.user, "id", None)
        activity_pk = self.kwargs.get("activity_pk")
        campaign_id = self.kwargs.get("pk")

        if not user_id:
            return Response({"is_joined": False}, status=status.HTTP_200_OK)

        participant = (
            Participant.objects.select_related("activity")
            .filter(
                activity_id=activity_pk,
                activity__campaign_id=campaign_id,
                user_id=user_id,
            )
            .first()
        )
        if not participant:
            return Response(
                {
                    "is_joined": False,
                    "participant_id": None,
                    "status": None,
                    "can_cancel": False,
                    "cancel_reason": "Not joined.",
                },
                status=status.HTTP_200_OK,
            )

        can_cancel, cancel_reason = get_cancel_eligibility(participant.activity, participant)
        return Response(
            {
                "is_joined": participant.status != "cancelled",
                "participant_id": str(participant.id),
                "status": participant.status,
                "can_cancel": can_cancel,
                "cancel_reason": cancel_reason,
            },
            status=status.HTTP_200_OK,
        )


class ActivityParticipantSelfCancelView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        user_id = getattr(request.user, "id", None)
        activity_pk = self.kwargs.get("activity_pk")
        campaign_id = self.kwargs.get("pk")

        if not user_id:
            raise ValidationError({"detail": "User information not available from token"})

        participant = (
            Participant.objects.select_related("activity")
            .filter(
                activity_id=activity_pk,
                activity__campaign_id=campaign_id,
                user_id=user_id,
            )
            .first()
        )
        if not participant:
            raise NotFound("Participant not found")

        can_cancel, cancel_reason = get_cancel_eligibility(participant.activity, participant)
        if not can_cancel:
            response_data = {"detail": cancel_reason}
            if participant.activity.status == "in_progress":
                response_data["contact"] = {"message": "Please contact person in charge or local government to leave."}
            return Response(response_data, status=status.HTTP_409_CONFLICT)

        before_snapshot = build_instance_snapshot(participant)
        participant.status = "cancelled"
        participant.left_at = timezone.now()
        participant.save(update_fields=["status", "left_at"])
        log_audit_event(
            request=request,
            action_code="campaign.participant.cancel",
            target_entity="Participant",
            target_id=participant.id,
            changes_json=build_changes(before_snapshot, build_instance_snapshot(participant)),
        )
        return Response(
            {"status": participant.status, "left_at": participant.left_at},
            status=status.HTTP_200_OK,
        )


def get_cancel_eligibility(activity, participant):
    if participant.status == "cancelled":
        return False, "Participation is already cancelled."
    if activity.status == "in_progress":
        return False, "Activity is in progress. Please contact person in charge to leave."
    if activity.status not in ("planned", "open"):
        return False, "Activity cannot be cancelled in its current status."
    if activity.start_at <= timezone.localdate():
        return False, "Activity has already started. Please contact person in charge to leave."
    return True, None


class MyParticipationSummaryView(APIView):
    """
    Return the authenticated user's approved activity participation count.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        user_id = getattr(request.user, "id", None)

        if not user_id:
            raise ValidationError({"detail": "User information not available from token"})

        participated_activities = Participant.objects.filter(
            user_id=user_id,
            status="approved",
        ).count()

        return Response(
            {"participated_activities": participated_activities},
            status=status.HTTP_200_OK,
        )
