from __future__ import annotations

from typing import cast

from django.test import TestCase
from django.urls import reverse
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory

from api.tests.helpers import authenticated_response, build_user, create_campaign
from api.views import campaign_views


class CampaignUpdateViewTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.owner_user = build_user(role="LocalGovernment")
        self.campaign = create_campaign(
            creator_gov_id=self.owner_user.id,
            creator_name="Campaign Owner",
            title="Original title",
            description="Original description",
            start_delta_days=5,
            end_delta_days=6,
        )

    def test_campaign_detail_route_accepts_patch_for_creator(self):
        response = cast(
            Response,
            authenticated_response(
                self.factory,
                campaign_views.CampaignRetrieveUpdateDestroyView.as_view(),
                "patch",
                reverse("campaign-detail", kwargs={"pk": self.campaign.id}),
                self.owner_user,
                data={"title": "Updated title", "categories": "environment"},
                format="json",
                view_kwargs={"pk": self.campaign.id},
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.campaign.refresh_from_db()
        self.assertEqual(self.campaign.title, "Updated title")
        self.assertEqual(self.campaign.categories, "environment")
