import secrets

from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError

from sensor.models import Device


class Command(BaseCommand):
    help = "Generate and print a one-time API key for a device."

    def add_arguments(self, parser):
        parser.add_argument("device_id")

    def handle(self, *args, **options):
        try:
            device = Device.objects.get(device_id=options["device_id"])
        except Device.DoesNotExist as exc:
            raise CommandError("No device exists with that device_id.") from exc

        key = secrets.token_urlsafe(32)
        device.api_key_hash = make_password(key)
        device.save(update_fields=["api_key_hash"])
        self.stdout.write(
            self.style.SUCCESS(
                f"Device key for {device.device_id} (shown once): {key}"
            )
        )
