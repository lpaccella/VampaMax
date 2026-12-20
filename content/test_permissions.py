from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from .models import ContentRequest, PermissionEvent, ServerReview, create_content_request
from .permissions import authorize_access, record_decision, revoke_permission
from .test_requests import inventory_sample


GUIDE = "https://github.com/taller/fichas/blob/main/guide.pdf"
OTHER_FILE = GUIDE.replace("guide.pdf", "other.pdf")
OTHER_REPO = GUIDE.replace("/fichas/", "/other/")
UNCERTAIN = "https://publisher.example/guide?token=fictional-marker"


def request_for(sample, index=0):
    company, resource, provenances = sample
    return create_content_request(
        company=company, resource=resource, provenance=provenances[index], reason="Review the guide."
    )


def decide(request, action, **kwargs):
    kwargs.setdefault("decision_id", uuid4())
    return record_decision(company_id=request.company_id, request_id=request.pk, action=action, **kwargs)


def access(request, **kwargs):
    return authorize_access(company_id=request.company_id, request_id=request.pk, **kwargs)


class PermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.bruma = inventory_sample("Bruma Nácar", [GUIDE, OTHER_FILE, OTHER_REPO, UNCERTAIN])
        cls.orla = inventory_sample("Orla Junco", [GUIDE])
        cls.request = request_for(cls.bruma)

    def test_waits_without_permission_for_third_party_and_uncertain_origin(self):
        for req in (self.request, request_for(self.bruma, 3)):
            self.assertIsNone(access(req))
            req.refresh_from_db()
            self.assertEqual(req.status, ContentRequest.Status.PENDING)
            self.assertFalse(req.permission_events.exists())

    def test_once_binds_request_and_exact_url_and_replay_cannot_rearm_it(self):
        token = uuid4()
        grant = decide(self.request, "once", decision_id=token)
        second = request_for(self.bruma)
        self.assertIsNone(access(second))
        self.assertIsNone(access(self.request, url=OTHER_FILE))
        use = access(self.request)
        self.assertEqual(use.grant, grant)
        self.assertEqual(use.request, self.request)
        self.assertEqual(decide(self.request, "once", decision_id=token), grant)
        self.assertIsNone(access(self.request))
        self.assertIsNone(access(second))
        self.assertEqual(self.request.permission_events.count(), 2)
        with self.assertRaises(ValidationError):
            decide(self.request, "standing", decision_id=token)

    def test_standing_scope_and_revocation_apply_to_subsequent_requests(self):
        grant = decide(self.request, "standing")
        second = request_for(self.bruma, 1)
        for req in (self.request, second):
            use = access(req)
            self.assertEqual(use.grant, grant)
            self.assertEqual(use.origin["company_id"], self.bruma[0].pk)
            self.assertEqual(use.origin["unit"], "taller/fichas")
        for req in (request_for(self.bruma, 2), request_for(self.orla)):
            self.assertIsNone(access(req))
        self.assertIsNone(access(second, url=OTHER_FILE.replace("https:", "http:")))
        args = {"company_id": self.bruma[0].pk, "grant_id": grant.pk}
        revoked = revoke_permission(**args)
        self.assertIsNone(access(second))
        self.assertIsNone(access(request_for(self.bruma)))
        replacement = decide(second, "standing")
        self.assertEqual(revoke_permission(**args), revoked)
        self.assertEqual(access(second).grant, replacement)
        self.assertEqual(grant.effects.filter(action="use").count(), 2)

    def test_uncertain_url_supports_only_exact_single_use_and_redacts_query(self):
        req = request_for(self.bruma, 3)
        with self.assertRaises(ValidationError):
            decide(req, "standing")
        grant = decide(req, "once")
        self.assertIsNone(access(req, url=UNCERTAIN + "2"))
        use = access(req)
        for event in (grant, use):
            self.assertNotIn("fictional-marker", str(event.origin))
            self.assertEqual(len(event.url_digest), 64)
        self.assertEqual(use.grant, grant)

    def test_rejection_ends_only_this_request_and_keeps_indexed_evidence(self):
        grant = decide(self.request, "standing")
        req = request_for(self.bruma, 1)
        provenance = req.provenance
        token = uuid4()
        rejection = decide(req, "reject", decision_id=token)
        self.assertEqual(decide(req, "reject", decision_id=token), rejection)
        self.assertIsNone(access(req))
        with self.assertRaises(ValidationError):
            decide(req, "once")
        req.refresh_from_db()
        provenance.refresh_from_db()
        self.assertEqual(req.permission_events.count(), 1)
        self.assertEqual(req.status, ContentRequest.Status.REJECTED)
        self.assertEqual(req.provenance, provenance)
        self.assertEqual(provenance.url, OTHER_FILE)
        self.assertEqual(req.resource, provenance.observation.resource)
        self.assertEqual(req.reason, "Review the guide.")
        self.assertEqual(access(self.request).grant, grant)

    def test_failed_history_insert_rolls_back_rejection_and_preserves_unused_grant(self):
        grant = decide(self.request, "once")
        with patch.object(PermissionEvent, "save", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                decide(self.request, "reject")
            with self.assertRaises(RuntimeError):
                access(self.request)
        self.request.refresh_from_db()
        self.assertEqual(self.request.status, ContentRequest.Status.PENDING)
        self.assertEqual(access(self.request).grant, grant)

    def test_confirmed_server_uses_current_review_and_needs_no_grant(self):
        req = request_for(self.bruma, 3)
        review = ServerReview.objects.create(
            company=req.company, hostname="publisher.example", classification="confirmed_own",
            evidence="Fictional owner record", reviewed_at=timezone.now()
        )
        self.assertEqual(access(req).action, "own")
        review.classification = "uncertain"
        review.save()
        self.assertIsNone(access(req))


class ConcurrentPermissionTests(TransactionTestCase):
    def setUp(self):
        self.request = request_for(inventory_sample("Bruma Nácar", [GUIDE]))

    def test_only_one_connection_consumes_permission(self):
        grant = decide(self.request, "once")
        barrier = Barrier(2)

        def consume():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    backend_id = cursor.fetchone()[0]
                barrier.wait(timeout=10)
                return backend_id, access(self.request) is not None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(consume) for _ in range(2)]
            results = [future.result(timeout=20) for future in futures]
        self.assertNotEqual(results[0][0], results[1][0])
        self.assertCountEqual([allowed for _, allowed in results], [True, False])
        self.assertEqual(grant.effects.get().action, "use")

    def test_authorization_cannot_escape_an_uncommitted_transaction(self):
        grant = decide(self.request, "once")
        with transaction.atomic(), self.assertRaises(RuntimeError):
            access(self.request)
        self.assertFalse(grant.effects.exists())
        self.assertEqual(access(self.request).grant, grant)
