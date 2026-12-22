"""An HTTP server for a test, which binds without asking for its own host name.

The standard one asks, to fill `server_name`, which nothing here reads. On GitHub's macOS
runners that question takes about 35 seconds each time.
"""

from __future__ import annotations

from http.server import HTTPServer
from socketserver import TCPServer, ThreadingMixIn


class LoopbackServer(HTTPServer):
    def server_bind(self) -> None:
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class ThreadingLoopbackServer(ThreadingMixIn, LoopbackServer):
    daemon_threads = True
