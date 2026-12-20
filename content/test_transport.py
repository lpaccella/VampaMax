import asyncio
from contextlib import ExitStack
from ipaddress import ip_address
import os
import socket
import ssl
from threading import Event
from unittest.mock import AsyncMock, Mock, patch

from asgiref.sync import async_to_sync, sync_to_async
from django.test import SimpleTestCase, TestCase

from . import transport
from .permissions import authorize_access
from .test_permissions import decide, request_for
from .test_requests import inventory_sample


PUBLIC = "93.184.216.34"
PUBLIC_V6 = "2606:4700:4700::1111"
URL = "https://files.example/guide"
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nguide"


class FakeNetwork:
    """Intercept DNS, numeric TCP connect and stream setup independently."""

    def __init__(self, stack, addresses=(PUBLIC,), *, reply=OK, port=443):
        loop = asyncio.get_running_loop()
        answers = []
        for ip in addresses:
            if ip_address(ip).version == 4:
                family, endpoint = socket.AF_INET, (ip, port)
            else:
                family, endpoint = socket.AF_INET6, (ip, port, 0, 0)
            answers.append((family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", endpoint))
        self.resolve = stack.enter_context(patch.object(socket, "getaddrinfo", return_value=answers))
        self.socket = stack.enter_context(patch.object(socket, "socket"))
        self.sock = self.socket.return_value
        self.sock.getpeername.return_value = answers[0][-1] if answers else None
        self.connect = stack.enter_context(patch.object(loop, "sock_connect", new=AsyncMock()))
        self.reader = asyncio.StreamReader()
        self.reader.feed_data(reply)
        self.writer = Mock()
        self.writer.drain = AsyncMock()
        self.stream = stack.enter_context(patch.object(
            asyncio, "open_connection", new=AsyncMock(return_value=(self.reader, self.writer))
        ))
        self.authorize = AsyncMock(return_value=True)

    def download(self, url=URL, **kwargs):
        return transport.open_download(url, authorize_contact=self.authorize, **kwargs)


class DownloadTransportTests(SimpleTestCase):
    async def test_pins_address_and_checks_peer_before_tls_and_get(self):
        with ExitStack() as stack:
            net = FakeNetwork(stack)
            order = []
            net.authorize.side_effect = lambda _: order.append("permission") or True
            net.connect.side_effect = lambda *args: order.append("connect")
            net.sock.getpeername.side_effect = lambda: (order.append("peer") or (PUBLIC, 443))
            stack.enter_context(patch.dict(os.environ, {"HTTPS_PROXY": "http://proxy.example:1234"}))
            async with net.download(URL + "?page=2#local") as response:
                self.assertEqual(response.peer_ip, PUBLIC)
                self.assertEqual(response.status_code, 200)
                self.assertEqual([chunk async for chunk in response.aiter_bytes()], [b"guide"])
            self.assertEqual(order, ["permission", "connect", "peer"])
            net.resolve.assert_called_once_with("files.example.", 443, socket.AF_UNSPEC, socket.SOCK_STREAM, socket.IPPROTO_TCP)
            net.connect.assert_awaited_once_with(net.sock, (PUBLIC, 443))
            args = net.stream.await_args.kwargs
            self.assertIs(args["sock"], net.sock)
            self.assertEqual(args["server_hostname"], "files.example")
            self.assertTrue(args["ssl"].check_hostname)
            self.assertEqual(args["ssl"].verify_mode, ssl.CERT_REQUIRED)
            wire = net.writer.write.call_args.args[0]
            self.assertIn(b"GET /guide?page=2 HTTP/1.1\r\n", wire)
            self.assertIn(b"Host: files.example\r\n", wire)
            self.assertNotIn(b"#local", wire)
            net.writer.transport.abort.assert_called_once()

    async def test_public_ipv6_literal_skips_dns_and_returns_redirect_without_following(self):
        reply = b"HTTP/1.1 302 Found\r\nLocation: /next\r\nContent-Length: 0\r\n\r\n"
        with ExitStack() as stack:
            net = FakeNetwork(stack, [PUBLIC_V6], reply=reply, port=80)
            async with net.download(f"http://[{PUBLIC_V6}]:80/") as response:
                self.assertEqual(response.peer_ip, PUBLIC_V6)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.headers["location"], "/next")
            net.resolve.assert_not_called()
            net.connect.assert_awaited_once_with(net.sock, (PUBLIC_V6, 80))
            self.assertIsNone(net.stream.await_args.kwargs["ssl"])
            self.assertIn(f"Host: [{PUBLIC_V6}]".encode(), net.writer.write.call_args.args[0])

    async def test_prohibited_literal_addresses_never_reach_permission_or_socket(self):
        for ip in (
            "127.0.0.1", "10.1.2.3", "169.254.169.254", "168.63.129.16", "100.100.100.200",
            "0.0.0.0", "224.0.0.1", "::", "::1", "fd00:ec2::254", "fe80::1", "ff02::1",
            "::ffff:127.0.0.1", "64:ff9b::a00:1", "2002:a00:1::1",
        ):
            with self.subTest(ip=ip), ExitStack() as stack:
                net = FakeNetwork(stack)
                authority = f"[{ip}]" if ":" in ip else ip
                with self.assertRaises(transport.DownloadError):
                    async with net.download(f"https://{authority}/"):
                        self.fail("Prohibited destination admitted")
                net.authorize.assert_not_called()
                net.resolve.assert_not_called()
                net.socket.assert_not_called()
                net.connect.assert_not_called()

    async def test_empty_private_and_mixed_answers_fail_before_connect(self):
        for answers in ([], ["::1"], [PUBLIC, "10.0.0.8"], ["fd00::8", PUBLIC_V6]):
            with self.subTest(answers=answers), ExitStack() as stack:
                net = FakeNetwork(stack, answers)
                with self.assertRaises(transport.DownloadError):
                    async with net.download():
                        self.fail("Unsafe DNS answer admitted")
                net.authorize.assert_not_called()
                net.connect.assert_not_called()
                net.socket.assert_not_called()

    async def test_authority_scheme_and_port_are_checked_before_dns(self):
        for url in ("file:///guide", "ftp://files.example/guide", "https://files.example:80/",
                    "http://files.example:443/", "https://files.example:8443/", "https://localhost/",
                    "https://user:pass@files.example/", "https://[::1]other/", "https://[fe80::2%25eth0]/",
                    "https://files.example/\r\nheader"):
            with self.subTest(url=url), ExitStack() as stack:
                net = FakeNetwork(stack)
                with self.assertRaises(transport.DownloadError):
                    async with net.download(url):
                        self.fail("Invalid URL admitted")
                net.resolve.assert_not_called()
                net.connect.assert_not_called()

    async def test_dns_change_does_not_trigger_a_second_lookup(self):
        with ExitStack() as stack:
            net = FakeNetwork(stack)
            def change_dns(_):
                net.resolve.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
                return True
            net.authorize.side_effect = change_dns
            async with net.download() as response:
                self.assertEqual(response.peer_ip, PUBLIC)
            net.resolve.assert_called_once()
            net.connect.assert_awaited_once_with(net.sock, (PUBLIC, 443))

    async def test_changed_peer_or_port_closes_before_tls_or_http(self):
        for peer in (("127.0.0.1", 443), ("8.8.8.8", 443), (PUBLIC, 80)):
            with self.subTest(peer=peer), ExitStack() as stack:
                net = FakeNetwork(stack)
                net.sock.getpeername.return_value = peer
                with self.assertRaises(transport.DownloadError):
                    async with net.download():
                        self.fail("Changed peer admitted")
                net.connect.assert_awaited_once_with(net.sock, (PUBLIC, 443))
                net.stream.assert_not_called()
                net.writer.write.assert_not_called()
                net.sock.close.assert_called_once()

    async def test_denial_and_failed_tls_never_send_http(self):
        with ExitStack() as stack:
            net = FakeNetwork(stack)
            net.authorize.return_value = False
            with self.assertRaises(transport.DownloadError):
                async with net.download():
                    self.fail("Missing permission")
            net.connect.assert_not_called()
            net.authorize.return_value = True
            net.stream.side_effect = ssl.SSLCertVerificationError("fictional-private-marker")
            with self.assertRaisesRegex(transport.DownloadError, "^Download transport failed") as caught:
                async with net.download(URL + "?token=fictional-private-marker"):
                    self.fail("Invalid TLS admitted")
            self.assertTrue(caught.exception.__suppress_context__)
            net.sock.close.assert_called_once()
            net.writer.write.assert_not_called()

    async def test_connect_budget_includes_dns(self):
        with ExitStack() as stack:
            net = FakeNetwork(stack)
            stack.enter_context(patch.object(transport, "CONNECT_SECONDS", .02))
            release = Event()
            stack.callback(release.set)
            net.resolve.side_effect = lambda *args: release.wait(timeout=2)
            with self.assertRaisesRegex(transport.DownloadError, "timed out"):
                async with net.download():
                    self.fail("Resolution exceeded deadline")
            net.socket.assert_not_called()
            net.authorize.assert_not_called()

    async def test_total_budget_closes_idle_response_between_reads(self):
        with ExitStack() as stack:
            net = FakeNetwork(stack)
            deadline = asyncio.get_running_loop().time() + .1
            with self.assertRaisesRegex(transport.DownloadError, "timed out"):
                async with net.download(deadline=deadline):
                    await asyncio.Event().wait()
            net.writer.transport.abort.assert_called_once()

    async def test_shared_deadline_bounds_body_and_prevents_another_hop(self):
        with ExitStack() as stack:
            net = FakeNetwork(stack, reply=b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n")
            deadline = asyncio.get_running_loop().time() + .1
            with self.assertRaisesRegex(transport.DownloadError, "timed out"):
                async with net.download(deadline=deadline) as response:
                    async for _ in response.aiter_bytes():
                        self.fail("Unexpected response body")
            net.writer.transport.abort.assert_called_once()
            with self.assertRaisesRegex(transport.DownloadError, "timed out"):
                async with net.download(deadline=deadline):
                    self.fail("Expired deadline admitted")
            net.connect.assert_awaited_once()


class GrantedDownloadTests(TestCase):
    def test_existing_grant_does_not_override_prohibited_dns(self):
        item = request_for(inventory_sample("Bruma Nácar", [URL]))
        grant = decide(item, "once")

        async def check(url):
            return await sync_to_async(authorize_access)(company_id=item.company_id, request_id=item.pk, url=url)

        async def run():
            with ExitStack() as stack:
                net = FakeNetwork(stack, ["169.254.169.254"])
                net.authorize.side_effect = check
                with self.assertRaises(transport.DownloadError):
                    async with net.download(URL):
                        self.fail("Grant overrode destination controls")
                net.authorize.assert_not_called()
                net.connect.assert_not_called()

            with ExitStack() as stack:
                net = FakeNetwork(stack)
                net.authorize.side_effect = check
                async with net.download(URL) as response:
                    self.assertEqual(response.status_code, 200)
                net.connect.assert_awaited_once_with(net.sock, (PUBLIC, 443))

        async_to_sync(run)()
        self.assertEqual(grant.effects.get().action, "use")
