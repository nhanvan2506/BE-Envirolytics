from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from api.models import AuditLog, UserSession, VerifyToken


class Command(BaseCommand):
    help = "Clean expired security-sensitive auth-service records."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report counts without deleting records.")
        parser.add_argument(
            "--verify-token-retention-days",
            type=int,
            default=getattr(settings, "VERIFY_TOKEN_RETENTION_DAYS", 7),
        )
        parser.add_argument(
            "--user-session-retention-days",
            type=int,
            default=getattr(settings, "USER_SESSION_RETENTION_DAYS", 30),
        )
        parser.add_argument(
            "--audit-log-retention-days",
            type=int,
            default=getattr(settings, "AUDIT_LOG_RETENTION_DAYS", 180),
        )

    def handle(self, *args, **options):
        dry_run = bool(options["dry_run"])
        now = timezone.now()
        counts = {}

        token_cutoff = now - timedelta(days=options["verify_token_retention_days"])
        token_queryset = VerifyToken.objects.filter(expires_at__lt=token_cutoff) | VerifyToken.objects.filter(
            used=True,
            consumed_at__lt=token_cutoff,
        )
        counts["verify_tokens"] = token_queryset.count()

        session_cutoff = now - timedelta(days=options["user_session_retention_days"])
        session_queryset = UserSession.objects.filter(
            is_revoked=True,
            revoked_at__lt=session_cutoff,
        ) | UserSession.objects.filter(
            is_revoked=False,
            last_seen_at__lt=session_cutoff,
        )
        counts["user_sessions"] = session_queryset.count()

        audit_cutoff = now - timedelta(days=options["audit_log_retention_days"])
        audit_queryset = AuditLog.objects.filter(created_at__lt=audit_cutoff)
        counts["audit_logs"] = audit_queryset.count()

        if not dry_run:
            token_queryset.delete()
            session_queryset.delete()
            audit_queryset.delete()

        mode = "dry-run" if dry_run else "deleted"
        self.stdout.write(
            self.style.SUCCESS(
                f"Security cleanup {mode}: verify_tokens={counts['verify_tokens']} "
                f"user_sessions={counts['user_sessions']} audit_logs={counts['audit_logs']}"
            )
        )
