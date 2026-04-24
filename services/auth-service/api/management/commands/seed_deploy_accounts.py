from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TypedDict, cast

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from api.models import User
from api.serializers import (
    StrictRegionIDField,
    validate_email_value,
    validate_name_value,
    validate_password_value,
    validate_phone_value,
    validate_username_value,
)


class SeedAccountData(TypedDict):
    username: str
    password: str
    email: str
    first_name: str
    last_name: str
    phone: str
    region_id: int


@dataclass(frozen=True)
class SeedAccountConfig:
    label: str
    env_prefix: str
    role: str


class Command(BaseCommand):
    help = "Create or update deploy-time seeded auth accounts."

    seed_configs = (
        SeedAccountConfig(
            label="admin",
            env_prefix="AUTH_SEED_ADMIN",
            role=User.Role.ADMIN,
        ),
        SeedAccountConfig(
            label="local government",
            env_prefix="AUTH_SEED_LOCAL_GOV",
            role=User.Role.LOCAL_GOV,
        ),
    )

    def handle(self, *args, **options):
        for seed_config in self.seed_configs:
            user, created = self._seed_account(seed_config)
            action = "created" if created else "updated"
            self.stdout.write(
                self.style.SUCCESS(
                    f"{action.title()} {seed_config.label} deploy account: {user.username}"
                )
            )

    @transaction.atomic
    def _seed_account(self, seed_config: SeedAccountConfig) -> tuple[User, bool]:
        raw_data = self._load_raw_data(seed_config.env_prefix)
        existing_user = self._find_existing_user(
            username=raw_data["username"],
            email=raw_data["email"],
        )
        validated_data = self._validate_seed_data(raw_data, existing_user)

        username = validated_data["username"]
        email = validated_data["email"]
        first_name = validated_data["first_name"]
        last_name = validated_data["last_name"]
        phone = validated_data["phone"]
        region_id = validated_data["region_id"]
        password = validated_data["password"]

        created = existing_user is None
        user = existing_user or User()
        user.username = username
        user.email = email
        user.first_name = first_name
        user.last_name = last_name
        user.phone = phone
        user.region_id = region_id
        user.role = seed_config.role
        user.status = User.Status.ACTIVE
        user.email_verified_at = timezone.now()
        user.failed_login_count = 0
        user.locked_until = None
        user.deleted_at = None
        user.set_password(password)
        user.save()
        return user, created

    def _load_raw_data(self, env_prefix: str) -> dict[str, str]:
        return {
            "username": self._get_required_env(f"{env_prefix}_USERNAME"),
            "password": self._get_required_env(f"{env_prefix}_PASSWORD"),
            "email": self._get_required_env(f"{env_prefix}_EMAIL"),
            "first_name": self._get_required_env(f"{env_prefix}_FIRST_NAME"),
            "last_name": self._get_required_env(f"{env_prefix}_LAST_NAME"),
            "phone": self._get_required_env(f"{env_prefix}_PHONE"),
            "region_id": self._get_required_env(f"{env_prefix}_REGION_ID"),
        }

    def _get_required_env(self, name: str) -> str:
        value = os.environ.get(name)
        if value is None or value == "":
            raise CommandError(f"Environment variable {name} is required.")
        return value

    def _find_existing_user(self, *, username: str, email: str) -> User | None:
        username_match = User.objects.filter(username=username).first()
        email_match = User.objects.filter(email__iexact=email).first()

        matches = {}
        if username_match is not None:
            matches[username_match.pk] = username_match
        if email_match is not None:
            matches[email_match.pk] = email_match

        if len(matches) > 1:
            raise CommandError(
                "Seed account username and email match different existing users. Resolve conflict before seeding."
            )

        return next(iter(matches.values()), None)

    def _validate_seed_data(
        self,
        raw_data: dict[str, str],
        instance: User | None,
    ) -> SeedAccountData:
        try:
            validated_data: SeedAccountData = {
                "username": validate_username_value(
                    raw_data["username"],
                    check_unique=True,
                    instance=instance,
                ),
                "password": validate_password_value(raw_data["password"]),
                "email": validate_email_value(
                    raw_data["email"],
                    check_unique=True,
                    instance=instance,
                ),
                "first_name": validate_name_value(raw_data["first_name"], "First name"),
                "last_name": validate_name_value(raw_data["last_name"], "Last name"),
                "phone": validate_phone_value(raw_data["phone"]),
                "region_id": self._validate_region_id(raw_data["region_id"]),
            }
            return validated_data
        except serializers.ValidationError as exc:
            if isinstance(exc.detail, list):
                message = " ".join(str(item) for item in exc.detail)
            else:
                message = str(exc.detail)
            raise CommandError(message) from exc

    def _validate_region_id(self, value: str) -> int:
        try:
            parsed_value = int(value)
        except (TypeError, ValueError) as exc:
            raise CommandError("Region must be an integer.") from exc

        try:
            region_value = StrictRegionIDField().to_internal_value(parsed_value)
            return cast(int, region_value)
        except serializers.ValidationError as exc:
            if isinstance(exc.detail, list):
                message = " ".join(str(item) for item in exc.detail)
            else:
                message = str(exc.detail)
            raise CommandError(message) from exc
