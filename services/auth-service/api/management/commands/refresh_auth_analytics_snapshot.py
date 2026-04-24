from django.core.management.base import BaseCommand

from api.monitoring import refresh_auth_analytics_snapshot


class Command(BaseCommand):
    help = "Refresh the persisted auth analytics snapshot used by admin dashboard summary endpoints."

    def handle(self, *args, **options):
        snapshot = refresh_auth_analytics_snapshot()
        self.stdout.write(
            self.style.SUCCESS(
                f"Auth analytics snapshot refreshed: {snapshot.snapshot_key}/{snapshot.window_label} at {snapshot.generated_at.isoformat()}"
            )
        )
