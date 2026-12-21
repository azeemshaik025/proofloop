from django.core.management.base import BaseCommand

from accounts.models import User


class Command(BaseCommand):
    help = "Create the accounts used in development. Every password is `password123`."

    def handle(self, *args, **options) -> None:
        for name in ("alice", "bob", "carol", "erin"):
            User.objects.create_user(f"{name}@example.com", "password123", username=name, is_editor=name == "erin")
