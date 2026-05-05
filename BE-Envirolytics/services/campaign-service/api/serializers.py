from rest_framework import serializers

from .models import Activity, Campaign, Participant


class CampaignSerializer(serializers.ModelSerializer):
    activities_count = serializers.SerializerMethodField()
    created_by = serializers.SerializerMethodField()  # Add as SerializerMethodField

    class Meta:
        model = Campaign
        fields = [
            "id",
            "creator_gov_id",
            "created_by",
            "title",
            "description",
            "start_at",
            "end_at",
            "region_id",
            "status",
            "categories",
            "activities_count",
        ]
        read_only_fields = [
            "id",
            "creator_gov_id",
            "status",
            "activities_count",
            "created_by",
        ]

    def get_activities_count(self, obj):
        return obj.activities.count()

    def get_created_by(self, obj):
        """Return creator info as a nested object"""
        return {"id": str(obj.creator_gov_id), "name": obj.creator_name}

    def create(self, validated_data):
        request = self.context.get("request")
        if request and hasattr(request, "user") and request.user:
            validated_data["creator_gov_id"] = request.user.id
            first_name = getattr(request.user, "first_name", "").strip()
            last_name = getattr(request.user, "last_name", "").strip()
            full_name = f"{first_name} {last_name}".strip()
            creator_name = (
                full_name
                or getattr(request.user, "username", "")
                or getattr(request.user, "email", "")
                or "Unknown User"
            )
            validated_data["creator_name"] = creator_name

        validated_data["status"] = "draft"
        return Campaign.objects.create(**validated_data)


class CampaignListSerializer(CampaignSerializer):
    description = serializers.SerializerMethodField()

    def get_description(self, obj):
        desc = obj.description or ""
        if len(desc) > 200:
            return desc[:200] + "..."
        return desc


class ActivitySerializer(serializers.ModelSerializer):
    participants_count = serializers.SerializerMethodField()
    creator_name = serializers.SerializerMethodField()
    current_participants = serializers.SerializerMethodField()

    class Meta:
        model = Activity
        fields = [
            "id",
            "campaign",
            "title",
            "description",
            "max_participants",
            "category",
            "status",
            "start_at",
            "end_at",
            # 'region_id',
            "creator_name",
            "participants_count",
            "current_participants",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "campaign",
            "status",
            "created_at",
            "updated_at",
            "participants_count",
            "creator_name",
            "current_participants",
        ]

    def get_participants_count(self, obj):
        # Use annotated count if available (from queryset), otherwise count
        return getattr(obj, "participants_count", obj.participants.count())

    def get_current_participants(self, obj):
        # Alias for participants_count to match FE expectations
        return getattr(obj, "participants_count", obj.participants.count())

    def get_creator_name(self, obj):
        """Return creator name from campaign creator (assuming activity inherits from campaign)"""
        if hasattr(obj, "campaign") and obj.campaign:
            return obj.campaign.creator_name
        return "Unknown"

    def create(self, validated_data):
        campaign_id = self.context.get("campaign_id")
        validated_data["status"] = "planned"
        if campaign_id:
            validated_data["campaign_id"] = campaign_id
        return Activity.objects.create(**validated_data)


class ActivityListSerializer(ActivitySerializer):
    description = serializers.SerializerMethodField()

    def get_description(self, obj):
        desc = obj.description or ""
        if len(desc) > 200:
            return desc[:200] + "..."
        return desc


class ParticipantSerializer(serializers.ModelSerializer):
    class Meta:
        model = Participant
        fields = [
            "id",
            "user_id",
            "user_name",
            "user_email",
            "status",
            "description",
            "joined_at",
            "left_at",
        ]
        read_only_fields = [
            "id",
            "joined_at",
            "user_id",
            "user_name",
            "user_email",
            "status",
        ]
        extra_kwargs = {
            "description": {"required": False, "allow_blank": True, "default": ""},
        }
