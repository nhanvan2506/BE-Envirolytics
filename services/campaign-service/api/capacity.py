from __future__ import annotations

from django.db.models import Count, Q

from .models import Participant

COUNTED_PARTICIPANT_STATUSES = (Participant.Status.APPROVED,)


def counted_participants_filter(prefix: str = "participants") -> Q:
    return Q(**{f"{prefix}__status__in": COUNTED_PARTICIPANT_STATUSES})


def annotate_counted_participants(queryset, alias: str = "active_participants"):
    return queryset.annotate(
        **{
            alias: Count(
                "participants",
                filter=counted_participants_filter(),
                distinct=True,
            )
        }
    )


def participant_consumes_capacity(status: str | None) -> bool:
    return status in COUNTED_PARTICIPANT_STATUSES
