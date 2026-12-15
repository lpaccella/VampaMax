from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase


User = get_user_model()
USERNAME = "test-owner"
PASSWORD = "Forest-piano-74-harbor"
BOOTSTRAP = "accounts.management.commands.bootstrap_owner"
LOGIN_URL = "/accounts/login/"
LOGOUT_URL = "/accounts/logout/"
ANONYMOUS_REDIRECT = f"{LOGIN_URL}?next=/"


class BootstrapOwnerTests(TestCase):
    def run_interactive_bootstrap(self, password, confirmation):
        with (
            patch(f"{BOOTSTRAP}.sys.stdin.isatty", return_value=True),
            patch("builtins.input", return_value=USERNAME),
            patch(f"{BOOTSTRAP}.getpass", side_effect=[password, confirmation]),
        ):
            call_command("bootstrap_owner", stdout=StringIO())

    def test_repeated_bootstrap_keeps_the_only_account_and_password(self):
        self.run_interactive_bootstrap(PASSWORD, PASSWORD)
        owner = User.objects.get()
        password_hash = owner.password
        self.assertEqual(owner.get_username(), USERNAME)
        self.assertTrue(owner.check_password(PASSWORD))

        output = StringIO()
        with (
            patch("builtins.input") as username_prompt,
            patch(f"{BOOTSTRAP}.getpass") as password_prompt,
        ):
            call_command("bootstrap_owner", stdout=output)
        username_prompt.assert_not_called()
        password_prompt.assert_not_called()

        self.assertIn("already exists", output.getvalue())
        self.assertEqual(User.objects.count(), 1)
        owner.refresh_from_db()
        self.assertEqual(owner.password, password_hash)

    def test_rejects_password_that_fails_django_validation(self):
        with self.assertRaisesMessage(CommandError, "This password is too short"):
            self.run_interactive_bootstrap("tiny", "tiny")
        self.assertFalse(User.objects.exists())

    def test_rejects_password_confirmation_that_does_not_match(self):
        with self.assertRaisesMessage(CommandError, "The two password fields didn’t match"):
            self.run_interactive_bootstrap(PASSWORD, "A different password")
        self.assertFalse(User.objects.exists())

    def test_requires_an_interactive_terminal_for_creation(self):
        with patch(f"{BOOTSTRAP}.sys.stdin.isatty", return_value=False):
            with self.assertRaisesMessage(CommandError, "interactive terminal"):
                call_command("bootstrap_owner", stdout=StringIO())
        self.assertFalse(User.objects.exists())


class PrivateSessionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username=USERNAME, password=PASSWORD)

    def test_home_redirects_anonymous_visitors_to_login(self):
        self.assertRedirects(self.client.get("/"), ANONYMOUS_REDIRECT)

    def test_valid_credentials_open_the_private_page(self):
        response = self.client.post(LOGIN_URL, {"username": USERNAME, "password": PASSWORD})
        self.assertRedirects(response, "/")
        self.assertTemplateUsed(self.client.get("/"), "accounts/home.html")

    def test_invalid_credentials_leave_the_private_page_protected(self):
        response = self.client.post(LOGIN_URL, {"username": USERNAME, "password": "wrong"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].non_field_errors())
        self.assertRedirects(self.client.get("/"), ANONYMOUS_REDIRECT)

    def test_logout_requires_post_and_csrf_and_ends_the_session(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)

        for method in ("GET", "OPTIONS"):
            with self.subTest(method=method):
                self.assertEqual(client.generic(method, LOGOUT_URL).status_code, 405)
        self.assertEqual(client.post(LOGOUT_URL).status_code, 403)
        self.assertEqual(
            client.post(LOGOUT_URL, {"csrfmiddlewaretoken": "invalid"}).status_code, 403
        )

        self.assertEqual(client.get("/").status_code, 200)
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.post(LOGOUT_URL, {"csrfmiddlewaretoken": token})
        self.assertRedirects(response, LOGIN_URL)
        self.assertRedirects(client.get("/"), ANONYMOUS_REDIRECT)
