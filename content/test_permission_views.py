from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from .models import ContentRequest, PermissionEvent
from .test_requests import inventory_sample


GUIDE = "https://github.com/taller/fichas/blob/main/guide.pdf"
UNCERTAIN = "https://archive.example/guide"
PASSWORD = "Fictional-owner-pass-55"


def route(name, *args):
    return reverse("companies:" + name, args=args)


class PermissionViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user("test-owner", password=PASSWORD)
        cls.bruma = inventory_sample("Bruma Nácar", [GUIDE, UNCERTAIN])
        cls.orla = inventory_sample("Orla Junco", [GUIDE])
        observation = cls.bruma[2][0].observation
        observation.size_bytes = 0
        observation.save(update_fields=["size_bytes"])

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)

    def post(self, url, data=None, **kwargs):
        return self.client.post(url, {
            **(data or {}), "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
        }, **kwargs)

    def request_from_detail(self, sample, index=0):
        company, resource, provenances = sample
        detail = route("inventory_detail", company.pk, resource.pk)
        path = route("provenance_requests", company.pk, resource.pk, provenances[index].pk)
        self.assertContains(self.client.get(detail), f'href="{path}"')
        self.assertContains(self.client.get(path), provenances[index].url)
        reason = "Review the selected guide."
        response = self.post(path, {"reason": reason}, follow=True)
        self.assertContains(response, reason)
        item = response.context["item"]
        self.assertEqual(item.provenance, provenances[index])
        self.assertEqual(item.company, company)
        self.assertContains(self.client.get(path), route("permission", company.pk, item.pk))
        return item, response

    def decide(self, item, response, action):
        data = {"action": action, "decision_id": response.context["decision_form"]["decision_id"].value()}
        path = route("permission_decide", item.company_id, item.pk)
        first = self.post(path, data, follow=True)
        self.assertEqual(first.status_code, 200)
        self.assertRedirects(self.post(path, data), route("permission", item.company_id, item.pk))
        self.assertEqual(item.permission_events.filter(action=action).count(), 1)
        return first

    def test_login_detail_and_decisions_for_both_companies(self):
        for sample, action, result in (
            (self.bruma, "once", "One-time permission available"),
            (self.orla, "reject", "Request rejected."),
        ):
            company, resource, _ = sample
            detail = route("inventory_detail", company.pk, resource.pk)
            login = self.client.get(detail, follow=True)
            self.assertTemplateUsed(login, "registration/login.html")
            self.assertRedirects(self.post(reverse("login"), {
                "username": "test-owner", "password": PASSWORD, "next": detail,
            }), detail)
            item, response = self.request_from_detail(sample)
            self.assertContains(response, "Repository: taller/fichas")
            self.assertContains(response, "<dd>0</dd>" if action == "once" else "<dd>Unknown</dd>")
            self.assertContains(self.decide(item, response, action), result)
            self.client.logout()

    def test_company_and_request_boundaries_on_every_route(self):
        self.client.force_login(self.owner)
        item, page = self.request_from_detail(self.bruma)
        self.decide(item, page, "standing")
        grant = item.permission_events.get()
        other, _ = self.request_from_detail(self.orla)
        bruma, resource, provenances = self.bruma
        orla, other_resource, other_provenances = self.orla
        payload = {"action": "reject", "decision_id": uuid4(), "reason": "Crossed IDs."}
        for path in (
            route("provenance_requests", orla.pk, resource.pk, provenances[0].pk),
            route("provenance_requests", bruma.pk, resource.pk, other_provenances[0].pk),
            route("provenance_requests", bruma.pk, other_resource.pk, provenances[0].pk),
            route("permission_decide", orla.pk, item.pk),
            route("permission_revoke", orla.pk, item.pk, grant.pk),
            route("permission_revoke", orla.pk, other.pk, grant.pk),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.post(path, payload).status_code, 404)
        self.assertEqual(self.client.get(route("permission", orla.pk, item.pk)).status_code, 404)
        self.assertEqual(ContentRequest.objects.count(), 2)
        self.assertEqual(PermissionEvent.objects.count(), 1)
        self.assertFalse(ContentRequest.objects.filter(status="rejected").exists())

    def test_standing_permission_can_be_found_again_and_revoked_idempotently(self):
        self.client.force_login(self.owner)
        item, page = self.request_from_detail(self.bruma)
        page = self.decide(item, page, "standing")
        grant = item.permission_events.get()
        revoke = route("permission_revoke", item.company_id, item.pk, grant.pk)
        self.assertContains(page, f'action="{revoke}"')
        other, inherited = self.request_from_detail(self.bruma)
        self.assertContains(inherited, f'href="{route("permission", item.company_id, item.pk)}"')
        for _ in range(2):
            page = self.post(revoke, follow=True)
            self.assertContains(page, "Awaiting an owner decision")
            self.assertNotContains(page, "Revoke standing permission</button>")
        self.assertEqual(grant.effects.count(), 1)
        self.assertContains(self.client.get(route("permission", other.company_id, other.pk)), "Awaiting an owner decision")

    def test_uncertain_origin_suppresses_standing_and_rejects_forged_decision(self):
        self.client.force_login(self.owner)
        item, page = self.request_from_detail(self.bruma, 1)
        self.assertContains(page, "Exact URL only")
        self.assertNotContains(page, 'value="standing"')
        path = route("permission_decide", item.company_id, item.pk)
        self.assertEqual(self.post(path, {
            "action": "standing", "url": GUIDE, "decision_id": uuid4(),
        }).status_code, 400)
        self.assertFalse(PermissionEvent.objects.exists())

    def test_csrf_authentication_and_post_only_mutations(self):
        self.client.force_login(self.owner)
        item, page = self.request_from_detail(self.bruma)
        self.decide(item, page, "standing")
        grant = item.permission_events.get()
        create = route("provenance_requests", item.company_id, item.resource_id, item.provenance_id)
        decide = route("permission_decide", item.company_id, item.pk)
        revoke = route("permission_revoke", item.company_id, item.pk, grant.pk)
        self.assertEqual(self.client.get(decide).status_code, 405)
        self.assertEqual(self.client.get(revoke).status_code, 405)
        for path in (create, decide, revoke):
            self.assertEqual(self.client.post(path, {"reason": "Review."}).status_code, 403)
        self.client.logout()
        self.client.get(reverse("login"))
        for path in (create, decide, revoke):
            self.assertEqual(self.post(path).url, f"{reverse('login')}?next={path}")
        for path in (create, route("permission", item.company_id, item.pk)):
            self.assertEqual(self.client.get(path).url, f"{reverse('login')}?next={path}")
        self.assertEqual(ContentRequest.objects.count(), 1)
        self.assertEqual(PermissionEvent.objects.count(), 1)
