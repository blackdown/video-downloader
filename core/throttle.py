"""
A steady speed limit for downloads.

yt-dlp's own limit only holds on average: it fetches each piece of a video at
full speed and then waits, and those bursts are enough to hold up every other
device on the line. Sending its traffic through this relay evens it out. The
relay keeps a small receive buffer, so the server is only asked for data at the
rate it is wanted.

HTTPS passes through still encrypted.
"""

import re
import select
import socket
import threading
import time
from typing import Optional
from urllib.parse import urlsplit
from urllib.request import getproxies

CHUNK = 8192
BUFFER_SECONDS = 0.15  # Data in flight, so the most that can arrive at once
CATCH_UP_SECONDS = 0.15  # Computers often sleep for longer than they are asked to


def can_throttle() -> bool:
    """Not if this computer already needs a proxy to reach the internet."""
    return not any(getproxies().get(scheme) for scheme in ("http", "https", "all"))


class SpeedLimiter:
    """Use as a context manager, and give yt-dlp the proxy address in .url"""

    def __init__(self, megabits: float):
        self._lock = threading.Lock()
        self._due = 0.0
        self.set_limit(megabits)
        self._server = socket.create_server(("127.0.0.1", 0), backlog=64)
        self._open = set()
        self._closed = False
        self.url = f"http://127.0.0.1:{self._server.getsockname()[1]}"

    def set_limit(self, megabits: float) -> None:
        """Can be changed during a download."""
        self._rate = max(megabits, 0.1) * 1_000_000 / 8

    def __enter__(self) -> "SpeedLimiter":
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def __exit__(self, *args) -> None:
        with self._lock:
            self._closed = True
            connections = list(self._open)
        for connection in [self._server, *connections]:
            self._shut(connection)

    @staticmethod
    def _shut(connection: socket.socket) -> None:
        try:
            connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        connection.close()

    def _track(self, connection: socket.socket) -> socket.socket:
        with self._lock:
            if self._closed:
                connection.close()
                raise OSError("The download has finished")
            self._open.add(connection)
        return connection

    def _accept(self) -> None:
        while not self._closed:
            try:
                client, _ = self._server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _wait_turn(self, size: int) -> None:
        """Hold back until these bytes are due, counting every connection together."""
        with self._lock:
            now = time.monotonic()
            # Longer pauses aren't made up for later, as that would be a burst
            self._due = max(self._due, now - CATCH_UP_SECONDS) + size / self._rate
            delay = self._due - now
        if delay > 0:
            time.sleep(delay)

    def _connect(self, host: str, port: int) -> socket.socket:
        error: Optional[OSError] = None
        for family, kind, protocol, _, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
            server = socket.socket(family, kind, protocol)
            try:
                # Only counts if it's set before connecting
                size = min(max(int(self._rate * BUFFER_SECONDS), 32768), 2 ** 21)
                server.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, size)
                server.settimeout(20)
                server.connect(address)
                server.settimeout(None)
                return server
            except OSError as e:
                error = e
                server.close()
        raise error or OSError(f"No address for {host}")

    def _serve(self, client: socket.socket) -> None:
        server = None
        try:
            self._track(client)
            client.settimeout(30)
            request = b""
            while b"\r\n\r\n" not in request:
                data = client.recv(CHUNK)
                if not data or len(request) > 2 ** 18:
                    return
                request += data
            client.settimeout(None)
            head, _, body = request.partition(b"\r\n\r\n")
            line, _, headers = head.partition(b"\r\n")
            method, target, version = line.decode("latin-1").split(" ", 2)

            tunnel = method == "CONNECT"
            address = urlsplit(f"//{target}" if tunnel else target)
            try:
                server = self._track(self._connect(address.hostname, address.port or (443 if tunnel else 80)))
            except OSError:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            if tunnel:
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                server.sendall(body)
            else:
                # One request per connection, as the next could be for another server
                path = (address.path or "/") + (f"?{address.query}" if address.query else "")
                headers = re.sub(rb"(?im)^(?:proxy-)?connection:.*(?:\r\n|\Z)", b"", headers).rstrip(b"\r\n")
                server.sendall(f"{method} {path} {version}\r\n".encode("latin-1") + headers
                               + b"\r\nConnection: close\r\n\r\n" + body)
            self._relay(client, server)
        except (OSError, ValueError):
            pass  # Either side can hang up at any time, and yt-dlp tries again
        finally:
            for connection in (client, server):
                if connection:
                    self._shut(connection)
                    with self._lock:
                        self._open.discard(connection)

    def _relay(self, client: socket.socket, server: socket.socket) -> None:
        while True:
            ready, _, _ = select.select([client, server], [], [], 120)
            if not ready:
                return
            for source in ready:
                data = source.recv(CHUNK)
                if not data:
                    return
                if source is server:
                    self._wait_turn(len(data))
                    client.sendall(data)
                else:
                    server.sendall(data)
