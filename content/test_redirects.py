import asyncio
from ipaddress import ip_address
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from asgiref.sync import async_to_sync, sync_to_async
from django.test import TestCase
from django.utils import timezone

from . import transport
from .downloads import MAX_REDIRECTS, State, create_attempt, decide_redirect, run_attempt
from .models import ServerReview
from .permissions import revoke_permission
from .test_permissions import GUIDE, OTHER_REPO, decide, request_for
from .test_requests import inventory_sample


START = "https://documents.example/start"
END = "https://guides.example/file?sig=fictional"
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"


def redirect(location):
    return (
        f"HTTP/1.1 302 Found\r\nLocation: {location}\r\nSet-Cookie: token=fictional\r\n"
        "Content-Length: 0\r\n\r\n"
    ).encode()


class RedirectTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.sample = inventory_sample("Bruma", [START, GUIDE])
        ServerReview.objects.create(
            company=cls.sample[0], hostname="documents.example", classification="confirmed_own",
            evidence="Fictional review.", reviewed_at=timezone.now(),
        )

    def start(self, index=0):
        self.request = request_for(self.sample, index)
        self.attempt = create_attempt(company_id=self.request.company_id, request_id=self.request.pk)
        self.args = dict(company_id=self.request.company_id, attempt_id=self.attempt.pk)
        self.wire = []
        self.resolver = AsyncMock(return_value=ip_address("93.184.216.34"))

    def drive(self, *replies):
        responses = iter(replies)

        async def connect(target, address):
            reader = asyncio.StreamReader()
            reader.feed_data(next(responses))
            reader.feed_eof()
            writer = Mock()
            writer.drain = AsyncMock()
            writer.write.side_effect = lambda data: self.wire.append((target.host, data))
            return reader, writer, address

        with patch.object(transport, "_resolve", self.resolver), patch.object(transport, "_connect", connect):
            return async_to_sync(run_attempt)(**self.args, consume=AsyncMock())

    def decision(self, action):
        hop = self.attempt.hops.get(access__isnull=True)
        return decide_redirect(**self.args, hop_id=hop.pk, action=action, decision_id=uuid4())

    def test_wait_then_resume_only_destination(self):
        self.start()
        self.assertEqual(self.drive(redirect(END)), State.WAITING)
        self.assertEqual([host for host, _ in self.wire], ["documents.example"])
        self.assertEqual(self.resolver.await_count, 1)
        self.attempt.refresh_from_db()
        self.assertNotIn(b"fictional", bytes(self.attempt.checkpoint))
        grant = self.decision("once")
        self.assertEqual(self.drive(OK), State.COMPLETE)
        self.assertEqual([host for host, _ in self.wire], ["documents.example", "guides.example"])
        self.assertNotIn(b"cookie:", self.wire[-1][1].lower())
        self.assertEqual(list(self.attempt.hops.order_by("pk").values_list(
            "status_code", "access__action", "access__grant_id"
        )), [(302, "own", None), (200, "use", grant.pk)])
        self.assertEqual(self.request.provenance.url, START)

    def test_reject_terminates_without_destination_contact(self):
        self.start()
        self.assertEqual(self.drive(redirect(END)), State.WAITING)
        rejection = self.decision("reject")
        self.assertEqual(self.attempt.hops.get(access__isnull=True).rejection, rejection)
        self.attempt.refresh_from_db()
        self.assertEqual(self.attempt.state, State.REJECTED)
        with self.assertRaises(transport.DownloadError):
            self.drive()
        self.assertEqual(len(self.wire), 1)

    def test_repository_change_on_same_host_waits(self):
        self.start(1)
        decide(self.request, "standing")
        self.assertEqual(self.drive(redirect(OTHER_REPO)), State.WAITING)
        self.assertEqual(len(self.wire), 1)
        self.assertEqual(self.attempt.hops.get(access__isnull=True).origin["unit"], "taller/other")

    def test_revocation_after_second_preflight_blocks_second_get(self):
        self.start(1)
        grant = decide(self.request, "standing")
        resolutions = 0

        async def resolve(host, port):
            nonlocal resolutions
            resolutions += 1
            if resolutions == 2:
                await sync_to_async(revoke_permission)(company_id=self.request.company_id, grant_id=grant.pk)
            return ip_address("93.184.216.34")

        self.resolver.side_effect = resolve
        self.assertEqual(self.drive(redirect("other.pdf")), State.WAITING)
        self.assertEqual(resolutions, 2)
        self.assertEqual(len(self.wire), 1)

    def test_relative_loop_stops_before_repeated_get(self):
        self.start()
        with self.assertRaisesRegex(transport.DownloadError, "loop"):
            self.drive(redirect("sub/file"), redirect("../start"))
        self.assertEqual(len(self.wire), 2)
        self.assertIn(b"GET /sub/file ", self.wire[1][1])

    def test_distinct_locations_stop_at_limit(self):
        self.start()
        with self.assertRaisesRegex(transport.DownloadError, "limit"):
            self.drive(*(redirect(f"/hop{i}") for i in range(MAX_REDIRECTS + 1)))
        self.assertEqual(len(self.wire), MAX_REDIRECTS + 1)
