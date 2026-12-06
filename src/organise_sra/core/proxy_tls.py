"""TLS to an HTTPS proxy, with a second TLS session inside CONNECT for HTTPS origins."""

import http.client
import io
import ssl


class _ResponseStream(io.RawIOBase):
    def __init__(self, socket):
        super().__init__()
        self.socket = socket

    def readable(self):
        return True

    def readinto(self, buffer):
        return self.socket.readinto(buffer)

    def close(self):
        if not self.closed:
            self.socket.close_reader()
        super().close()


class _TLSStream:
    """Socket interface used by http.client over an already encrypted connection."""

    def __init__(self, outer, context, hostname):
        self.outer = outer
        self.incoming = ssl.MemoryBIO()
        self.outgoing = ssl.MemoryBIO()
        self.tls = context.wrap_bio(self.incoming, self.outgoing, server_hostname=hostname)
        self.readers = 0
        self.closed = False
        self._call(self.tls.do_handshake)

    def _flush(self):
        while self.outgoing.pending:
            self.outer.sendall(self.outgoing.read())

    def _call(self, operation, *args):
        while True:
            try:
                result = operation(*args)
            except ssl.SSLWantReadError:
                self._flush()
                chunk = self.outer.recv(65536)
                if chunk:
                    self.incoming.write(chunk)
                else:
                    self.incoming.write_eof()
            else:
                self._flush()
                return result

    def sendall(self, data):
        view = memoryview(data)
        while view:
            written = self._call(self.tls.write, view)
            view = view[written:]

    def readinto(self, buffer):
        try:
            return self._call(self.tls.read, len(buffer), buffer)
        except (ssl.SSLZeroReturnError, ssl.SSLEOFError):
            return 0

    def makefile(self, mode):
        if mode != "rb":
            raise ValueError(f"unsupported mode: {mode}")
        self.readers += 1
        return io.BufferedReader(_ResponseStream(self))

    def close_reader(self):
        self.readers -= 1
        if self.closed and not self.readers:
            self.outer.close()

    def close(self):
        self.closed = True
        if not self.readers:
            self.outer.close()


class HTTPSProxyConnection(http.client.HTTPSConnection):
    def connect(self):
        raw = self._create_connection((self.host, self.port), self.timeout, self.source_address)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
            if self._tunnel_host:
                self._tunnel()
                self.sock = _TLSStream(self.sock, self._context, self._tunnel_host)
        except BaseException:
            if self.sock:
                self.sock.close()
            raw.close()
            raise
