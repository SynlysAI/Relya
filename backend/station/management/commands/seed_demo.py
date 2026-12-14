"""Provision a synthetic station for local evaluation."""

import os

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from station.models import Membership
from station.services import seed_demo


class Command(BaseCommand):
    help = "Seed synthetic station data and optionally provision a local account."

    def add_arguments(self, parser):
        parser.add_argument("--username")
        parser.add_argument(
            "--role", choices=("viewer", "operator", "reviewer", "admin"), default="admin"
        )

    @transaction.atomic
    def handle(self, *args, **options):
        station = seed_demo()
        username = options["username"]
        if username:
            model = get_user_model()
            user = model.objects.filter(username=username).first()
            if user is None:
                user = model(username=username)
                password = os.environ.get("RELYA_DEMO_PASSWORD")
                if not password:
                    raise CommandError("Set RELYA_DEMO_PASSWORD before creating a demo account.")
                try:
                    validate_password(password, user)
                    user.full_clean(exclude=["password"])
                except ValidationError as error:
                    raise CommandError(" ".join(error.messages)) from error
                user.set_password(password)
                user.save()
            Membership.objects.get_or_create(
                station=station, user=user, defaults={"role": options["role"]}
            )
        self.stdout.write(self.style.SUCCESS(f"Demo station ready: {station.slug}"))
