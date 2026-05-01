from __future__ import annotations

from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .audit import build_changes, build_instance_snapshot, log_audit_event
from .models import Activity, Campaign, Participant
from .permissions import is_admin_user


@dataclass(frozen=True)
class CancelEligibility:
    can_cancel: bool
    reason: str | None = None


@dataclass(frozen=True)
class JoinEligibility:
    can_join: bool
    reason: str | None = None


def get_join_eligibility(activity: Activity) -> JoinEligibility:
    if activity.campaign.status not in (
        Campaign.Status.PUBLISHED,
        Campaign.Status.IN_PROGRESS,
    ):
        return JoinEligibility(False, "Campaign is not open for participation.")
    if activity.status != Activity.Status.OPEN:
        return JoinEligibility(False, "Activity is not open for participation.")
    if activity.end_at < timezone.localdate():
        return JoinEligibility(False, "Activity has already ended.")
    return JoinEligibility(True)


def get_cancel_eligibility(activity: Activity, participant: Participant) -> CancelEligibility:
    if participant.status == Participant.Status.CANCELLED:
        return CancelEligibility(False, "Participation is already cancelled.")
    if activity.status == Activity.Status.IN_PROGRESS:
        return CancelEligibility(False, "Activity is in progress. Please contact person in charge to leave.")
    if activity.status not in (Activity.Status.PLANNED, Activity.Status.OPEN):
        return CancelEligibility(False, "Activity cannot be cancelled in its current status.")
    if activity.start_at <= timezone.localdate():
        return CancelEligibility(False, "Activity has already started. Please contact person in charge to leave.")
    return CancelEligibility(True)


def cancel_participant(*, participant: Participant, request, allow_override: bool = False) -> Participant:
    actor_is_admin = is_admin_user(getattr(request, "user", None))
    override_allowed = bool(allow_override and actor_is_admin)

    with transaction.atomic():
        locked_participant = (
            Participant.objects.select_for_update()
            .select_related("activity__campaign")
            .get(id=participant.id)
        )
        eligibility = get_cancel_eligibility(locked_participant.activity, locked_participant)
        if not eligibility.can_cancel and not override_allowed:
            raise ValidationError({"detail": eligibility.reason})

        before_snapshot = build_instance_snapshot(locked_participant)
        locked_participant.status = Participant.Status.CANCELLED
        locked_participant.left_at = timezone.now()
        locked_participant.save(update_fields=["status", "left_at"])
        after_snapshot = build_instance_snapshot(locked_participant)

    changes = build_changes(before_snapshot, after_snapshot)
    if override_allowed and not eligibility.can_cancel:
        changes["override"] = {
            "before": None,
            "after": {
                "allowed": True,
                "reason": eligibility.reason,
                "actor_role": "admin",
            },
        }
    log_audit_event(
        request=request,
        action_code="campaign.participant.cancel.override" if override_allowed and not eligibility.can_cancel else "campaign.participant.cancel",
        target_entity="Participant",
        target_id=locked_participant.id,
        changes_json=changes,
    )
    return locked_participant
