import sys
import warnings
from getpass import GetPassWarning, getpass

from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction


class Command(BaseCommand):
    help = (
        "Create the installation's owner account after applying migrations. "
        "Run in an interactive terminal to enter a username and confirm a hidden "
        "password. If an account already exists, its credentials are preserved."
    )

    def handle(self, *args, **options):
        if User.objects.exists():
            self.stdout.write("An owner account already exists.")
            return

        if not sys.stdin.isatty():
            raise CommandError("Run bootstrap_owner in an interactive terminal.")

        try:
            username = input("Owner username: ")
            with warnings.catch_warnings():
                warnings.simplefilter("error", GetPassWarning)
                password = getpass("Password: ")
                confirmation = getpass("Password (again): ")
        except GetPassWarning:
            raise CommandError(
                "Password input requires a terminal with echo disabled."
            ) from None
        except (EOFError, KeyboardInterrupt):
            raise CommandError("Owner setup cancelled.") from None

        with transaction.atomic():
            # Serialize the check and insert, including while the table is empty.
            with connection.cursor() as cursor:
                table = connection.ops.quote_name(User._meta.db_table)
                cursor.execute(f"LOCK TABLE {table} IN SHARE ROW EXCLUSIVE MODE")
            if User.objects.exists():
                self.stdout.write("An owner account already exists.")
                return

            form = UserCreationForm(
                {"username": username, "password1": password, "password2": confirmation}
            )
            if not form.is_valid():
                raise CommandError(form.errors.as_text())
            form.save()

        self.stdout.write(self.style.SUCCESS("Owner account created."))
