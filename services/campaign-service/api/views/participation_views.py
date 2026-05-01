import json
import logging
import urllib.error
import urllib.request

from django.db import transaction
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ..access import is_campaign_manager
from ..audit import build_changes, build_instance_snapshot, log_audit_event
from ..capacity import COUNTED_PARTICIPANT_STATUSES
from ..models import Activity, Participant
from ..participation_service import cancel_participant, get_cancel_eligibility, get_join_eligibility
from ..permissions import IsOwnerOrAdmin, is_admin_user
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

    def get_serializer_context(self):
        context = super().get_serializer_context()
        campaign = None
        activity = Activity.objects.select_related("campaign").filter(
            id=self.kwargs.get("activity_pk"),
            campaign_id=self.kwargs.get("pk"),
        ).first()
        if activity:
            campaign = activity.campaign
        context["show_full_pii"] = bool(
            is_admin_user(self.request.user)
            or is_campaign_manager(self.request.user, campaign)
        )
        context["full_pii_user_id"] = getattr(self.request.user, "id", None)
        return context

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
                    logger.info("Fetching participant user details")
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

                            logger.info("Fetched participant user details")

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
                                logger.info("Updated participant cached user details")
                except Exception as e:
                    # Log error but don't fail the request
                    logger.error("Failed to fetch participant user details: %s", e)
                    pass


class ActivityParticipantCreateView(generics.CreateAPIView):
    throttle_scope = "campaign_join"
    """
    Create participation entry (join activity).
    Ensures user is authenticated and prevents duplicate joins.
    """

    serializer_class = ParticipantSerializer
    permission_classes = [IsAuthenticated]

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["full_pii_user_id"] = getattr(self.request.user, "id", None)
        return context

    def create(self, request, *args, **kwargs):
        user_id = getattr(request.user, "id", None)
        activity_pk = self.kwargs.get("activity_pk")
        campaign_id = self.kwargs.get("pk")

        if not user_id:
            raise ValidationError(
                {"detail": "User information not available from token"}
            )

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        with transaction.atomic():
            activity = (
                Activity.objects.select_for_update()
                .select_related("campaign")
                .filter(id=activity_pk, campaign_id=campaign_id)
                .first()
            )
            if activity is None:
                raise NotFound("Activity not found in this campaign")

            join_eligibility = get_join_eligibility(activity)
            if not join_eligibility.can_join:
                raise ValidationError({"detail": join_eligibility.reason})

            active_participants = Participant.objects.filter(
                activity_id=activity.id,
                status__in=COUNTED_PARTICIPANT_STATUSES,
            ).count()
            if active_participants >= activity.max_participants:
                raise ValidationError({"detail": "Activity is at capacity"})

            existing_participant = Participant.objects.filter(
                activity_id=activity_pk, user_id=user_id
            ).first()
            if existing_participant:
                if existing_participant.status != Participant.Status.CANCELLED:
                    raise ValidationError(
                        {"detail": "You are already a participant in this activity"}
                    )
                before_snapshot = build_instance_snapshot(existing_participant)
                existing_participant.status = Participant.Status.PENDING
                existing_participant.left_at = None
                existing_participant.description = request.data.get(
                    "description", existing_participant.description
                )
                existing_participant.save(update_fields=["status", "left_at", "description"])
                after_snapshot = build_instance_snapshot(existing_participant)
                participant = existing_participant
                audit_action_code = "campaign.participant.rejoin"
                audit_changes = build_changes(before_snapshot, after_snapshot)
                response_status = status.HTTP_200_OK

            else:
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
                    status=Participant.Status.PENDING,
                )
                audit_action_code = "campaign.participant.create"
                audit_changes = {"after": build_instance_snapshot(participant)}
                response_status = status.HTTP_201_CREATED
        log_audit_event(
            request=request,
            action_code=audit_action_code,
            target_entity="Participant",
            target_id=participant.id,
            changes_json=audit_changes,
        )

        serializer = self.get_serializer(participant)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=response_status, headers=headers)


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

    def get_serializer_context(self):
        context = super().get_serializer_context()
        activity = Activity.objects.select_related("campaign").filter(
            id=self.kwargs.get("activity_pk"),
            campaign_id=self.kwargs.get("pk"),
        ).first()
        campaign = activity.campaign if activity else None
        context["show_full_pii"] = bool(
            is_admin_user(self.request.user)
            or is_campaign_manager(self.request.user, campaign)
        )
        context["full_pii_user_id"] = getattr(self.request.user, "id", None)
        return context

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
        cancel_participant(
            participant=instance,
            request=self.request,
            allow_override=True,
        )


class ActivityParticipantDetailView(generics.RetrieveAPIView):
    """
    Retrieve a participant's details (read-only).
    Scoped by campaign and activity to prevent unauthorized access.
    """

    serializer_class = ParticipantSerializer
    permission_classes = [IsAuthenticated]
    lookup_url_kwarg = "participant_pk"

    def get_serializer_context(self):
        context = super().get_serializer_context()
        activity = Activity.objects.select_related("campaign").filter(
            id=self.kwargs.get("activity_pk"),
            campaign_id=self.kwargs.get("pk"),
        ).first()
        campaign = activity.campaign if activity else None
        context["show_full_pii"] = bool(
            is_admin_user(self.request.user)
            or is_campaign_manager(self.request.user, campaign)
        )
        context["full_pii_user_id"] = getattr(self.request.user, "id", None)
        return context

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

        eligibility = get_cancel_eligibility(participant.activity, participant)
        can_cancel, cancel_reason = eligibility.can_cancel, eligibility.reason
        return Response(
            {
                "is_joined": participant.status != Participant.Status.CANCELLED,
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

        eligibility = get_cancel_eligibility(participant.activity, participant)
        if not eligibility.can_cancel:
            response_data: dict[str, object] = {"detail": eligibility.reason}
            if participant.activity.status == Activity.Status.IN_PROGRESS:
                response_data["contact"] = {"message": "Please contact person in charge or local government to leave."}
            return Response(response_data, status=status.HTTP_409_CONFLICT)

        participant = cancel_participant(participant=participant, request=request)
        return Response(
            {"status": participant.status, "left_at": participant.left_at},
            status=status.HTTP_200_OK,
        )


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
            status=Participant.Status.APPROVED,
        ).count()

        return Response(
            {"participated_activities": participated_activities},
            status=status.HTTP_200_OK,
        )


class ActivityParticipantApprovalView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_scope = "campaign_write"

    def post(self, request, *args, **kwargs):
        target_status = kwargs.get("target_status")
        if target_status not in {Participant.Status.APPROVED, Participant.Status.REJECTED}:
            raise ValidationError({"status": "Unsupported participant status transition."})
        target_status = str(target_status)

        with transaction.atomic():
            participant = (
                Participant.objects.select_for_update()
                .select_related("activity__campaign")
                .filter(
                    id=kwargs.get("participant_pk"),
                    activity_id=kwargs.get("activity_pk"),
                    activity__campaign_id=kwargs.get("pk"),
                )
                .first()
            )
            if participant is None:
                raise NotFound("Participant not found")
            campaign = participant.activity.campaign
            if not (is_admin_user(request.user) or is_campaign_manager(request.user, campaign)):
                from rest_framework.exceptions import PermissionDenied
                raise PermissionDenied("You do not have permission to manage this participant.")
            if participant.status != Participant.Status.PENDING:
                raise ValidationError({"status": "Only pending participants can be approved or rejected."})
            activity = (
                Activity.objects.select_for_update()
                .filter(id=participant.activity.id)
                .first()
            )
            if activity is None:
                raise NotFound("Activity not found")
            active_participants = Participant.objects.filter(
                activity_id=activity.id,
                status__in=COUNTED_PARTICIPANT_STATUSES,
            ).count()
            if target_status == Participant.Status.APPROVED and active_participants >= activity.max_participants:
                raise ValidationError({"detail": "Activity is at capacity"})
            before_snapshot = build_instance_snapshot(participant)
            participant.status = target_status
            if target_status == Participant.Status.REJECTED:
                participant.left_at = timezone.now()
                participant.save(update_fields=["status", "left_at"])
            else:
                participant.left_at = None
                participant.save(update_fields=["status", "left_at"])
            after_snapshot = build_instance_snapshot(participant)
        log_audit_event(
            request=request,
            action_code=f"campaign.participant.{target_status}",
            target_entity="Participant",
            target_id=participant.id,
            changes_json=build_changes(before_snapshot, after_snapshot),
        )
        return Response(
            ParticipantSerializer(
                participant,
                context={"request": request, "show_full_pii": True},
            ).data,
            status=status.HTTP_200_OK,
        )
