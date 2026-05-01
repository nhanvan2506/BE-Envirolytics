from __future__ import annotations

from typing import cast
from uuid import uuid4

from django.test import TestCase
from django.urls import reverse
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory

from api.models import Activity, Participant
from api.tests.helpers import authenticated_response, build_user, create_activity, create_campaign, create_participant
from api.views import participation_views


class MyParticipationSummaryViewTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.view = participation_views.MyParticipationSummaryView.as_view()
        self.url = reverse("my-participation-summary")
        self.user = build_user(role="civilian")

    def test_returns_only_approved_participation_count_for_authenticated_user(self):
        campaign = create_campaign(title="Community Cleanup", start_delta_days=0, end_delta_days=1)
        first_activity = create_activity(
            campaign=campaign,
            title="Morning Shift",
            description="First activity",
            start_delta_days=0,
            end_delta_days=1,
        )
        second_activity = create_activity(
            campaign=campaign,
            title="Afternoon Shift",
            description="Second activity",
            start_delta_days=0,
            end_delta_days=1,
        )

        create_participant(
            activity=first_activity,
            user_id=self.user.id,
            status=Participant.Status.APPROVED,
            description="Approved participation one",
        )
        create_participant(
            activity=second_activity,
            user_id=self.user.id,
            status=Participant.Status.APPROVED,
            description="Approved participation two",
        )
        create_participant(
            activity=second_activity,
            user_id=uuid4(),
            status=Participant.Status.APPROVED,
            description="Another user's participation",
        )

        pending_campaign = create_campaign(
            title="Pending Campaign",
            start_delta_days=0,
            end_delta_days=1,
            region_id=2,
            categories="environment",
        )
        pending_activity = create_activity(
            campaign=pending_campaign,
            title="Pending Activity",
            description="Pending participation",
            max_participants=5,
            start_delta_days=0,
            end_delta_days=1,
        )
        create_participant(
            activity=pending_activity,
            user_id=self.user.id,
            status=Participant.Status.PENDING,
            description="Pending participation",
        )

        response = cast(
            Response,
            authenticated_response(self.factory, self.view, "get", self.url, self.user),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"participated_activities": 2})


class ActivityParticipantCancelTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = build_user(
            role="LocalGovernment",
            first_name="Local",
            last_name="User",
            username="local-user",
            email="local@example.com",
        )
        self.campaign = create_campaign(start_delta_days=5, end_delta_days=6)

    def _create_activity(self, activity_status, start_delta_days=5):
        return create_activity(
            campaign=self.campaign,
            status=activity_status,
            start_delta_days=start_delta_days,
            end_delta_days=start_delta_days + 1,
        )

    def test_check_joined_returns_participant_status_and_cancel_eligibility(self):
        activity = self._create_activity(Activity.Status.OPEN)
        participant = create_participant(activity=activity, user_id=self.user.id, status=Participant.Status.PENDING)
        response = cast(
            Response,
            authenticated_response(
                self.factory,
                participation_views.ActivityParticipantCheckJoinedView.as_view(),
                "get",
                reverse("activity-participant-check-joined", kwargs={"pk": self.campaign.id, "activity_pk": activity.id}),
                self.user,
                view_kwargs={"pk": self.campaign.id, "activity_pk": activity.id},
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["participant_id"], str(participant.id))
        self.assertEqual(response.data["status"], "pending")
        self.assertTrue(response.data["can_cancel"])

    def test_self_cancel_sets_cancelled_and_left_at_before_start(self):
        activity = self._create_activity(Activity.Status.OPEN)
        participant = create_participant(activity=activity, user_id=self.user.id, status=Participant.Status.PENDING)
        response = cast(
            Response,
            authenticated_response(
                self.factory,
                participation_views.ActivityParticipantSelfCancelView.as_view(),
                "post",
                reverse("activity-participant-self-cancel", kwargs={"pk": self.campaign.id, "activity_pk": activity.id}),
                self.user,
                view_kwargs={"pk": self.campaign.id, "activity_pk": activity.id},
            ),
        )

        self.assertEqual(response.status_code, 200)
        participant.refresh_from_db()
        self.assertEqual(participant.status, Participant.Status.CANCELLED)
        self.assertIsNotNone(participant.left_at)

    def test_self_cancel_in_progress_is_blocked_with_contact_message(self):
        activity = self._create_activity(Activity.Status.IN_PROGRESS, start_delta_days=-1)
        create_participant(activity=activity, user_id=self.user.id, status=Participant.Status.APPROVED)
        response = cast(
            Response,
            authenticated_response(
                self.factory,
                participation_views.ActivityParticipantSelfCancelView.as_view(),
                "post",
                reverse("activity-participant-self-cancel", kwargs={"pk": self.campaign.id, "activity_pk": activity.id}),
                self.user,
                view_kwargs={"pk": self.campaign.id, "activity_pk": activity.id},
            ),
        )

        self.assertEqual(response.status_code, 409)
        self.assertIn("contact person in charge", response.data["detail"])
        self.assertIn("contact", response.data)
