from __future__ import annotations

from django.contrib.contenttypes.models import ContentType
from django.db.models import Q

from .models import Activity, Attachment, Campaign, Participant
from .permissions import is_admin_user, normalize_role_name

LOCAL_GOVERNMENT_ROLE = "localgovernment"


def ids_match(left, right) -> bool:
    return str(left) == str(right) if left is not None and right is not None else False


def is_local_government_user(user) -> bool:
    role = normalize_role_name(getattr(user, "role", None))
    return bool(getattr(user, "is_authenticated", False) and role == LOCAL_GOVERNMENT_ROLE)


def is_campaign_manager(user, campaign: Campaign | None) -> bool:
    if not campaign:
        return False
    if is_admin_user(user):
        return True
    return ids_match(getattr(user, "id", None), campaign.creator_gov_id)


def campaign_visibility_q(user) -> Q:
    if is_admin_user(user):
        return Q()
    return Q(
        status__in=(
            "published",
            "in_progress",
            "completed",
        )
    ) | Q(creator_gov_id=getattr(user, "id", None))


def visible_campaigns_for_user(user):
    return Campaign.objects.filter(campaign_visibility_q(user))


def resolve_owner_campaign(owner) -> Campaign | None:
    if isinstance(owner, Campaign):
        return owner
    if isinstance(owner, Activity):
        return owner.campaign
    if isinstance(owner, Participant):
        return owner.activity.campaign if owner.activity else None
    return None


def can_manage_attachment_owner(user, owner) -> bool:
    if is_admin_user(user):
        return True
    campaign = resolve_owner_campaign(owner)
    if is_campaign_manager(user, campaign):
        return True
    if isinstance(owner, Participant):
        return ids_match(getattr(user, "id", None), owner.user_id)
    return False


def resolve_attachment_owner(attachment: Attachment):
    model_class = attachment.owner_type.model_class() if attachment.owner_type else None
    if model_class == Campaign:
        return Campaign.objects.filter(id=attachment.owner_id).first()
    if model_class == Activity:
        return Activity.objects.select_related("campaign").filter(id=attachment.owner_id).first()
    if model_class == Participant:
        return (
            Participant.objects.select_related("activity__campaign")
            .filter(id=attachment.owner_id)
            .first()
        )
    return None


def can_read_attachment(user, attachment: Attachment) -> bool:
    if is_admin_user(user) or ids_match(getattr(user, "id", None), attachment.uploader_id):
        return True

    owner = resolve_attachment_owner(attachment)
    if can_manage_attachment_owner(user, owner):
        return True

    campaign = resolve_owner_campaign(owner)
    if not campaign:
        return False
    return visible_campaigns_for_user(user).filter(id=campaign.id).exists()


def can_view_full_participant_profile(user, participant: Participant) -> bool:
    if is_admin_user(user) or ids_match(getattr(user, "id", None), participant.user_id):
        return True
    return is_campaign_manager(user, participant.activity.campaign if participant.activity else None)


def can_view_participant_email(user, participant: Participant) -> bool:
    return can_view_full_participant_profile(user, participant)


def attachments_for_owner(owner_type: str, owner_id, include_deleted=False):
    model_map = {
        "campaign": Campaign,
        "activity": Activity,
        "participant": Participant,
    }
    model_class = model_map.get(owner_type)
    if model_class is None:
        return Attachment.objects.none(), None
    content_type = ContentType.objects.get_for_model(model_class)
    queryset = Attachment.objects.filter(owner_type=content_type, owner_id=owner_id)
    if not include_deleted:
        queryset = queryset.filter(is_deleted=False)
    return queryset, model_class
