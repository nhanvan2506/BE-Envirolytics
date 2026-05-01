from __future__ import annotations

from typing import cast

from django.test import TestCase
from django.urls import reverse
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory

from api.models import MasterDataItem
from api.tests.helpers import authenticated_response, build_user
from api.views import master_data_views


class MasterDataViewTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.admin_user = build_user(role="admin")
        self.user = build_user(role="Civilian")

    def test_lists_active_master_data_by_type(self):
        MasterDataItem.objects.create(
            type="campaign_category",
            code="inactive",
            name="Inactive",
            is_active=False,
            sort_order=99,
        )
        response = cast(
            Response,
            authenticated_response(
                self.factory,
                master_data_views.MasterDataListView.as_view(),
                "get",
                reverse("master-data-list"),
                self.user,
                query={"type": "campaign_category"},
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["type"], "campaign_category")
        codes = [item["code"] for item in response.data["items"]]
        self.assertIn("community", codes)
        self.assertNotIn("inactive", codes)

    def test_admin_can_create_master_data_item(self):
        response = cast(
            Response,
            authenticated_response(
                self.factory,
                master_data_views.AdminMasterDataListCreateView.as_view(),
                "post",
                reverse("admin-master-data-list-create"),
                self.admin_user,
                data={
                    "type": "severity_level",
                    "code": "critical",
                    "name": "Critical",
                    "is_active": True,
                    "sort_order": 40,
                },
                format="json",
            ),
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(MasterDataItem.objects.filter(type="severity_level", code="critical").exists())
