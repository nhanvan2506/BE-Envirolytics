from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

from django.utils import timezone
from rest_framework.response import Response
from rest_framework.test import force_authenticate

from api.models import Activity, Campaign, Participant


def build_user(*, user_id=None, role="Civilian", **attrs):
    resolved_id = user_id or uuid4()
    defaults = {
        "id": resolved_id,
        "pk": resolved_id,
        "role": role,
        "is_authenticated": True,
        "is_active": True,
        "first_name": "Test",
        "last_name": "User",
        "username": "test-user",
        "email": "test@example.com",
    }
    defaults.update(attrs)
    return SimpleNamespace(**defaults)


def create_campaign(*, creator_gov_id=None, title="Campaign", status=Campaign.Status.PUBLISHED, start_delta_days=1, end_delta_days=10, **attrs):
    today = timezone.localdate()
    defaults = {
        "creator_gov_id": creator_gov_id or uuid4(),
        "creator_name": "Campaign Owner",
        "title": title,
        "description": "Campaign description",
        "start_at": today + timedelta(days=start_delta_days),
        "end_at": today + timedelta(days=end_delta_days),
        "region_id": 1,
        "status": status,
        "categories": "community",
    }
    defaults.update(attrs)
    return Campaign.objects.create(**defaults)


def create_activity(*, campaign, title="Activity", status=Activity.Status.OPEN, start_delta_days=2, end_delta_days=3, **attrs):
    today = timezone.localdate()
    defaults = {
        "campaign": campaign,
        "title": title,
        "description": "Activity description",
        "max_participants": 10,
        "category": "environment",
        "status": status,
        "start_at": today + timedelta(days=start_delta_days),
        "end_at": today + timedelta(days=end_delta_days),
    }
    defaults.update(attrs)
    return Activity.objects.create(**defaults)


def create_participant(*, activity, user_id=None, status=Participant.Status.PENDING, **attrs):
    defaults = {
        "activity": activity,
        "user_id": user_id or uuid4(),
        "user_name": "Participant",
        "user_email": "participant@example.com",
        "status": status,
        "description": "Joined",
    }
    defaults.update(attrs)
    return Participant.objects.create(**defaults)


def authenticated_response(factory, view, method, url, user, *, data=None, format=None, view_kwargs=None, query=None):
    request_builder = getattr(factory, method)
    request_data = data if data is not None else query
    if request_data is None:
        request = request_builder(url)
    elif format is None:
        request = request_builder(url, request_data)
    else:
        request = request_builder(url, request_data, format=format)
    force_authenticate(request, user=user)
    response = view(request, **(view_kwargs or {}))
    if isinstance(response, Response):
        response.render()
    return response
