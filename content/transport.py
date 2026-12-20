"""One direct, permission-gated HTTP/1.1 GET. Redirects are returned to the caller."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
import re
import socket
import ssl
from urllib.parse import quote, urlsplit

import certifi
import h11
import httpx


CONNECT_SECONDS = 10
DOWNLOAD_SECONDS = 60
# A timed-out libc lookup must not keep an attempt's event loop open at shutdown.
_DNS_WORKERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="download-dns")
_PORTS = {"http": 80, "https": 443}
_GLOBAL_V6 = ip_network("2000::/3")
_AZURE_PLATFORM = IPv4Address("168.63.129.16")


class DownloadError(Exception):
    """Fixed messages only. The destination and remote diagnostics can contain secrets."""


@contextmanager
def _network_errors():
    try:
        yield
    except TimeoutError:
        message = "Download timed out."
    except (OSError, h11.ProtocolError, ValueError):
        message = "Download transport failed."
    else:
        return
    raise DownloadError(message) from None


def _public_ip(value):
    address = ip_address(value)
    if not address.is_global or address.is_multicast or address.is_reserved or address == _AZURE_PLATFORM:
        raise DownloadError("Destination address is prohibited.")
    if isinstance(address, IPv6Address) and (
        address not in _GLOBAL_V6 or address.sixtofour or address.teredo or address.scope_id
    ):
        raise DownloadError("Destination address is prohibited.")
    return address


@dataclass(frozen=True)
class _Target:
    host: str
    port: int
    tls: bool
    authority: bytes
    path: bytes


def _target(url):
    if not isinstance(url, str) or not url or "\\" in url or any(
        c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url
    ):
        raise DownloadError("Invalid download URL.")
    try:
        parts = urlsplit(url)
        port = _PORTS.get(parts.scheme)
        if port is None or parts.port not in (None, port) or not re.fullmatch(
            r"(?:\[[0-9a-fA-F:._]+\]|[^\[\]:%@]+)(?::[0-9]+)?", parts.netloc
        ):
            raise ValueError
        host = httpx.URL(host=parts.hostname).raw_host.decode("ascii").removesuffix(".")
        if not host or host == "localhost" or host.endswith((".localhost", ".local")):
            raise ValueError
        if ":" in host:
            host_header = f"[{IPv6Address(host)}]"
        else:
            if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                       for label in host.split(".")):
                raise ValueError
            host_header = host
        path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
        if "?" in url.partition("#")[0]:
            path += "?" + quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
        return _Target(host, port, parts.scheme == "https", host_header.encode(), path.encode())
    except (ValueError, UnicodeError, httpx.InvalidURL):
        pass
    raise DownloadError("Invalid download URL.")


async def _resolve(host, port):
    try:
        literal = ip_address(host)
    except ValueError:
        # Absolute DNS names cannot be expanded using a machine's search suffix.
        answers = await asyncio.get_running_loop().run_in_executor(
            _DNS_WORKERS, socket.getaddrinfo, host + ".", port, socket.AF_UNSPEC,
            socket.SOCK_STREAM, socket.IPPROTO_TCP,
        )
        addresses = []
        for family, _, _, _, endpoint in answers:
            address = _public_ip(endpoint[0])
            expected = socket.AF_INET if address.version == 4 else socket.AF_INET6
            if family != expected or endpoint[1] != port or (family == socket.AF_INET6 and endpoint[3]):
                raise DownloadError("Invalid destination resolution.")
            addresses.append(address)
        if not addresses:
            raise DownloadError("Destination has no address.")
        return addresses[0]
    return _public_ip(literal)


async def _connect(target, address):
    family = socket.AF_INET if address.version == 4 else socket.AF_INET6
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setblocking(False)
        endpoint = (str(address), target.port)
        await asyncio.get_running_loop().sock_connect(sock, endpoint)
        peer = sock.getpeername()
        if (_public_ip(peer[0]) != address or peer[1] != target.port
                or (family == socket.AF_INET6 and peer[3])):
            raise DownloadError("Connected peer differs from the selected destination.")
        context = None
        if target.tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_verify_locations(cafile=certifi.where())
        reader, writer = await asyncio.open_connection(
            sock=sock, ssl=context, server_hostname=target.host if target.tls else None
        )
        return reader, writer, peer[0]
    except BaseException:
        sock.close()
        raise


class DownloadResponse:
    def __init__(self, reader, protocol, peer_ip, deadline):
        self._reader = reader
        self._protocol = protocol
        self._deadline = deadline
        self.peer_ip = str(peer_ip)

    async def _next_event(self):
        with _network_errors():
            async with asyncio.timeout_at(self._deadline):
                while asyncio.get_running_loop().time() < self._deadline:
                    event = self._protocol.next_event()
                    if event is not h11.NEED_DATA:
                        return event
                    self._protocol.receive_data(await self._reader.read(64 * 1024))
                raise TimeoutError

    async def _read_headers(self):
        event = await self._next_event()
        while isinstance(event, h11.InformationalResponse) and event.status_code != 101:
            event = await self._next_event()
        if not isinstance(event, h11.Response):
            raise DownloadError("Invalid download response.")
        self.status_code = event.status_code
        self.headers = httpx.Headers(event.headers)

    async def aiter_bytes(self):
        """Yield body chunks without decompressing or retaining the document."""
        while True:
            event = await self._next_event()
            if isinstance(event, h11.EndOfMessage):
                return
            if not isinstance(event, h11.Data):
                raise DownloadError("Invalid download body.")
            yield bytes(event.data)


@asynccontextmanager
async def open_download(url, *, authorize_contact, deadline=None):
    """Open one hop. Await authorize_contact(url) after preflight and before TCP.

    Pass the same absolute event-loop deadline across hops. Leaving the context
    closes the connection, including when the body has only been partly read.
    """
    loop = asyncio.get_running_loop()
    started = loop.time()
    end = started + DOWNLOAD_SECONDS
    if deadline is not None:
        end = min(end, deadline)
    connect_end = min(end, started + CONNECT_SECONDS)
    target = _target(url)
    writer = None
    try:
        with _network_errors():
            async with asyncio.timeout_at(connect_end):
                if loop.time() >= connect_end:
                    raise TimeoutError
                address = await _resolve(target.host, target.port)
                if loop.time() >= connect_end:
                    raise TimeoutError
                if not await authorize_contact(url):
                    raise DownloadError("Destination contact is not authorized.")
                if loop.time() >= connect_end:
                    raise TimeoutError
                reader, writer, peer_ip = await _connect(target, address)

            async with asyncio.timeout_at(end):
                if loop.time() >= end:
                    raise TimeoutError
                protocol = h11.Connection(h11.CLIENT)
                request = h11.Request(method=b"GET", target=target.path, headers=[
                    (b"Host", target.authority), (b"Connection", b"close"), (b"Accept-Encoding", b"identity")
                ])
                writer.write(protocol.send(request) + protocol.send(h11.EndOfMessage()))
                await writer.drain()
        response = DownloadResponse(reader, protocol, peer_ip, end)
        await response._read_headers()
        # The transfer budget still runs while the consumer is between reads.
        budget = asyncio.timeout_at(end)
        try:
            async with budget:
                yield response
        except TimeoutError:
            if not budget.expired():
                raise
            raise DownloadError("Download timed out.") from None
    finally:
        if writer is not None:
            writer.transport.abort()
