import json
import os
import re
from uuid import uuid4

import boto3
from django.conf import settings
from django.utils import timezone
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from ..audit import redact_audit_payload
from ..models import Agency, AgencyReport, AuditLog, User, VerifyToken
from .common_validators import *

class AuditLogReadSerializer(serializers.ModelSerializer):
    """Read-only serializer for audit log records."""

    changes_json = serializers.SerializerMethodField()

    def get_changes_json(self, obj):
        return redact_audit_payload(obj.changes_json or {})

    class Meta:
        model = AuditLog
        fields = [
            "id",
            "service_name",
            "actor_id",
            "action_code",
            "target_entity",
            "target_id",
            "changes_json",
            "ip_address",
            "created_at",
        ]
        read_only_fields = fields
