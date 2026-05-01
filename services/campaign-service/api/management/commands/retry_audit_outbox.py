from django.core.management.base import BaseCommand

from api.audit import publish_audit_outbox_entry
from api.models import AuditOutbox


class Command(BaseCommand):
    help = "Retry pending or failed campaign audit outbox entries."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        limit = max(1, options["limit"])
        entries = AuditOutbox.objects.filter(
            status__in=[AuditOutbox.STATUS_PENDING, AuditOutbox.STATUS_FAILED],
        ).order_by("created_at")[:limit]

        sent_count = 0
        failed_count = 0
        for entry in entries:
            if publish_audit_outbox_entry(entry):
                sent_count += 1
            else:
                failed_count += 1

        self.stdout.write(
            self.style.SUCCESS(f"Retried audit outbox entries: sent={sent_count}, failed={failed_count}")
        )
