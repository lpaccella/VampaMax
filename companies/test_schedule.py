from datetime import datetime, time, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from .models import Company


INTERVALS = [
    ("1h", "1 hour"),
    ("6h", "6 hours"),
    ("12h", "12 hours"),
    ("24h", "24 hours"),
    ("48h", "48 hours"),
    ("1w", "1 week"),
    ("15d", "15 days"),
    ("1mo", "1 calendar month"),
]
BRUMA_SCHEDULE = {"monitoring_interval": "1mo", "time_zone": "Europe/Paris"}


class ScheduleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="test-owner")
        cls.bruma = Company.objects.create(name="Bruma Nácar")
        cls.bruma.domains.create(hostname="bruma-nacar.example")
        cls.orla = Company.objects.create(name="Orla Junco")
        cls.orla.domains.create(hostname="orla-junco.example")

    def setUp(self):
        self.client.force_login(self.owner)
        self.bruma_detail = reverse("companies:detail", args=[self.bruma.pk])
        self.bruma_edit = reverse("companies:schedule", args=[self.bruma.pk])

    def assert_schedule(self, company, monitoring_interval, time_zone):
        company.refresh_from_db()
        self.assertEqual(company.monitoring_interval, monitoring_interval)
        self.assertEqual(company.time_zone, time_zone)

    def test_unconfigured_company_has_no_preselected_interval_or_time_zone(self):
        detail = self.client.get(self.bruma_detail)
        self.assertContains(detail, f'<a href="{self.bruma_edit}">Edit schedule</a>', html=True)
        self.assertContains(detail, "No schedule configured.")

        form = self.client.get(self.bruma_edit).context["form"]
        self.assertEqual(form["monitoring_interval"].value(), "")
        self.assertEqual(form["time_zone"].value(), "")
        self.assertEqual(list(form.fields["monitoring_interval"].choices)[1:], INTERVALS)

    def test_all_eight_intervals_can_be_saved(self):
        for interval, label in INTERVALS:
            with self.subTest(interval=interval):
                data = BRUMA_SCHEDULE | {"monitoring_interval": interval}
                response = self.client.post(self.bruma_edit, data, follow=True)
                self.assertRedirects(response, self.bruma_detail)
                self.assertContains(response, f"<dd>{label}</dd>", html=True)
                self.assert_schedule(self.bruma, interval, BRUMA_SCHEDULE["time_zone"])

    def test_form_shows_saved_values_on_reopening(self):
        self.client.post(self.bruma_edit, BRUMA_SCHEDULE)
        form = self.client.get(self.bruma_edit).context["form"]

        self.assertEqual(form["monitoring_interval"].value(), "1mo")
        self.assertEqual(form["time_zone"].value(), "Europe/Paris")

    def test_invalid_interval_or_time_zone_leaves_previous_values_intact(self):
        self.client.post(self.bruma_edit, BRUMA_SCHEDULE)
        for field, invalid in (
            ("monitoring_interval", "30d"),
            ("time_zone", "Europe/Unknown"),
            ("time_zone", "UTC+01:00"),
            ("time_zone", "localtime"),
            ("time_zone", "posix/Europe/Paris"),
        ):
            with self.subTest(field=field, invalid=invalid):
                form = self.client.post(
                    self.bruma_edit, BRUMA_SCHEDULE | {field: invalid}
                ).context["form"]
                self.assertEqual(form.errors.as_data()[field][0].code, "invalid_choice")
                self.assert_schedule(self.bruma, "1mo", "Europe/Paris")

    def test_both_values_are_required_to_save(self):
        for field in BRUMA_SCHEDULE:
            with self.subTest(field=field):
                data = BRUMA_SCHEDULE.copy()
                del data[field]
                form = self.client.post(self.bruma_edit, data).context["form"]
                self.assertFormError(form, field, "This field is required.")
                self.assert_schedule(self.bruma, "", "")

    def test_companies_keep_separate_schedules(self):
        orla_edit = reverse("companies:schedule", args=[self.orla.pk])
        self.client.post(self.bruma_edit, BRUMA_SCHEDULE)
        self.client.post(
            orla_edit,
            {"monitoring_interval": "24h", "time_zone": "America/Argentina/Buenos_Aires"},
        )

        self.assert_schedule(self.bruma, "1mo", "Europe/Paris")
        self.assert_schedule(self.orla, "24h", "America/Argentina/Buenos_Aires")

    def test_editing_requires_authentication(self):
        anonymous = Client()
        target = f"{reverse('login')}?next={self.bruma_edit}"

        self.assertRedirects(anonymous.get(self.bruma_edit), target)
        self.assertRedirects(anonymous.post(self.bruma_edit, BRUMA_SCHEDULE), target)
        self.assert_schedule(self.bruma, "", "")

    def test_saving_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)

        self.assertEqual(client.post(self.bruma_edit, BRUMA_SCHEDULE).status_code, 403)
        self.assert_schedule(self.bruma, "", "")

    def activate_monitor(self):
        with patch("companies.forms.now", return_value=datetime(2027, 1, 1, tzinfo=timezone.utc)):
            response = self.client.post(self.bruma_edit, BRUMA_SCHEDULE | {
                "action": "activate", "first_due_at": "2027-01-31T09:00",
            })
            self.assertEqual(response.status_code, 302, response.context["form"].errors if response.context else "")
            return response

    def test_activation_persists_local_anchor_and_utc_due_date(self):
        self.assertRedirects(self.activate_monitor(), self.bruma_detail)
        self.bruma.refresh_from_db()
        self.assertTrue(self.bruma.monitor_active)
        self.assertEqual(self.bruma.monitor_next_due_at, datetime(2027, 1, 31, 8, tzinfo=timezone.utc))
        self.assertEqual(self.bruma.monitor_anchor_day, 31)
        self.assertEqual(self.bruma.monitor_anchor_time, time(9))
        response = self.client.get(self.bruma_edit)
        self.assertContains(response, "Monitor active")
        self.assertContains(response, "2027-01-31 09:00:00 +0100")
        self.orla.refresh_from_db()
        self.assertFalse(self.orla.monitor_active)
        self.assertIsNone(self.orla.monitor_next_due_at)

    def test_get_and_repeated_pause_resume_preserve_calendar(self):
        self.activate_monitor()
        self.bruma.refresh_from_db()
        original = (self.bruma.monitor_next_due_at, self.bruma.monitor_anchor_day,
                    self.bruma.monitor_anchor_time)
        self.client.get(self.bruma_edit, {"action": "pause"})
        self.bruma.refresh_from_db()
        self.assertTrue(self.bruma.monitor_active)
        for action, active in (("pause", False), ("pause", False), ("resume", True), ("resume", True)):
            with self.subTest(action=action):
                self.client.post(self.bruma_edit, {"action": action})
                self.bruma.refresh_from_db()
                self.assertEqual(self.bruma.monitor_active, active)
                self.assertEqual((self.bruma.monitor_next_due_at, self.bruma.monitor_anchor_day,
                                  self.bruma.monitor_anchor_time), original)
                self.assertContains(self.client.get(self.bruma_edit),
                                    "Monitor active" if active else "Monitor paused")

    def test_activation_requires_valid_future_date_and_preserves_old_values(self):
        for value in ("", "invalid", "2026-01-01T09:00", "2027-01-31T09:00+01:00"):
            with self.subTest(value=value), patch("companies.forms.now", return_value=datetime(2027, 1, 1, tzinfo=timezone.utc)):
                response = self.client.post(self.bruma_edit, BRUMA_SCHEDULE | {
                    "action": "activate", "first_due_at": value,
                })
                self.assertIn("first_due_at", response.context["form"].errors)
                self.assert_schedule(self.bruma, "", "")
                self.assertFalse(self.bruma.monitor_active)

    def test_zone_edit_requires_new_first_date_and_is_atomic(self):
        self.activate_monitor()
        changed = BRUMA_SCHEDULE | {"time_zone": "America/Argentina/Buenos_Aires"}
        response = self.client.post(self.bruma_edit, changed)
        self.assertIn("first_due_at", response.context["form"].errors)
        self.assert_schedule(self.bruma, "1mo", "Europe/Paris")
        with patch("companies.forms.now", return_value=datetime(2027, 1, 1, tzinfo=timezone.utc)):
            self.client.post(self.bruma_edit, changed | {"first_due_at": "2027-02-15T10:00"})
        self.assert_schedule(self.bruma, "1mo", changed["time_zone"])
        self.assertEqual(self.bruma.monitor_next_due_at, datetime(2027, 2, 15, 13, tzinfo=timezone.utc))
        self.assertEqual(self.bruma.monitor_anchor_day, 15)

    def test_pause_resume_require_authentication_and_csrf(self):
        self.activate_monitor()
        anonymous = Client()
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.owner)
        for action in ("pause", "resume"):
            self.assertEqual(anonymous.post(self.bruma_edit, {"action": action}).status_code, 302)
            self.assertEqual(protected.post(self.bruma_edit, {"action": action}).status_code, 403)
        self.bruma.refresh_from_db()
        self.assertTrue(self.bruma.monitor_active)

    def test_resume_without_calendar_shows_error(self):
        response = self.client.post(self.bruma_edit, {"action": "resume"})
        self.assertContains(response, "Set a first due date and activate the monitor.")
        self.bruma.refresh_from_db()
        self.assertFalse(self.bruma.monitor_active)

    def test_initial_dates_follow_daylight_saving_policy(self):
        for local, expected in (
            ("2027-03-28T02:30", datetime(2027, 3, 28, 1, 30, tzinfo=timezone.utc)),
            ("2027-10-31T02:30", datetime(2027, 10, 31, 0, 30, tzinfo=timezone.utc)),
        ):
            with self.subTest(local=local), patch("companies.forms.now", return_value=datetime(2027, 1, 1, tzinfo=timezone.utc)):
                self.client.post(self.bruma_edit, BRUMA_SCHEDULE | {
                    "action": "activate", "first_due_at": local,
                })
                self.bruma.refresh_from_db()
                self.assertEqual(self.bruma.monitor_next_due_at, expected)
                self.assertEqual(self.bruma.monitor_anchor_time, time(2, 30))

    def test_authenticated_post_with_csrf_token_can_activate(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        client.get(self.bruma_edit)
        token = client.cookies["csrftoken"].value
        with patch("companies.forms.now", return_value=datetime(2027, 1, 1, tzinfo=timezone.utc)):
            response = client.post(self.bruma_edit, BRUMA_SCHEDULE | {
                "action": "activate", "first_due_at": "2027-01-31T09:00",
                "csrfmiddlewaretoken": token,
            })
        self.assertRedirects(response, self.bruma_detail)
        self.bruma.refresh_from_db()
        self.assertTrue(self.bruma.monitor_active)

    def test_editing_paused_schedule_keeps_it_paused(self):
        self.activate_monitor()
        self.client.post(self.bruma_edit, {"action": "pause"})
        with patch("companies.forms.now", return_value=datetime(2027, 1, 1, tzinfo=timezone.utc)):
            self.client.post(self.bruma_edit, BRUMA_SCHEDULE | {
                "monitoring_interval": "24h", "first_due_at": "2027-02-01T10:00",
            })
        self.bruma.refresh_from_db()
        self.assertFalse(self.bruma.monitor_active)
        self.assertEqual(self.bruma.monitoring_interval, "24h")
        self.assertEqual(self.bruma.monitor_next_due_at, datetime(2027, 2, 1, 9, tzinfo=timezone.utc))
