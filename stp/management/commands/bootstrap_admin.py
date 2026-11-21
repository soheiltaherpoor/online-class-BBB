import os
import secrets

from django.core.management.base import BaseCommand

from stp.models import SiteSettings, User


class Command(BaseCommand):
    help = "Create the first administrator from ADMIN_USERNAME / ADMIN_PASSWORD when no users exist."

    def handle(self, *args, **opts):
        SiteSettings.load()
        if User.objects.exists():
            return
        username = os.environ.get("ADMIN_USERNAME", "admin")
        password = os.environ.get("ADMIN_PASSWORD") or secrets.token_urlsafe(14)
        generated = not os.environ.get("ADMIN_PASSWORD")
        User.objects.create_user(
            username=username, password=password, email=os.environ.get("ADMIN_EMAIL", ""),
            role=User.Role.ADMIN, is_staff=True, is_superuser=True,
        )
        self.stdout.write(self.style.SUCCESS(f"Created administrator '{username}'."))
        if generated:
            self.stdout.write(self.style.WARNING(f"Generated password (shown once): {password}"))
