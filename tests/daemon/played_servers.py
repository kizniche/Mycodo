"""An ntfy server and a mail server that the tests play: they keep what's sent to them."""

import base64
import contextlib
import json
import socketserver
import ssl
import threading
import time
from email import message_from_bytes, policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class PlayedNtfy:
    """``got`` is what was sent, ``headers`` what came with each. ``answer`` can be another one: a status, a dict,
    and headers."""

    def __init__(self):
        self.got, self.headers, self.paths = [], [], []
        self.answer = None
        # Seconds until it answers
        self.thinks_for = 0.0
        played = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                sent = self.rfile.read(int(self.headers["Content-Length"]))
                played.paths.append(self.path)
                played.headers.append(dict(self.headers))
                status, body, headers = played.answer or (200, {"id": "x1", "event": "message"}, {})
                if status == 200:
                    played.got.append(json.loads(sent))
                body = body if isinstance(body, bytes) else json.dumps(body).encode()
                time.sleep(played.thinks_for)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                with contextlib.suppress(OSError):
                    self.end_headers()
                    self.wfile.write(body)

            do_GET = do_POST

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class PlayedMail:
    """``got`` is each mail that was sent, with ``to`` whom. ``refuses`` are addresses it doesn't take.

    :param login: the user and the password it wants
    :param tls: a context, for "tls" from the beginning, or "starttls"
    """

    def __init__(self, login=None, tls=None, how="none", refuses=(), says_no=None):
        self.got, self.to, self.logins, self.encrypted = [], [], [], []
        # Seconds it looks through a text, and what it says of it and at the end
        self.looks_for, self.taken, self.goodbye = 0.0, "250 taken", "221 bye"
        played = self

        class Handler(socketserver.StreamRequestHandler):
            def say(self, line):
                self.wfile.write(line.encode() + b"\r\n")

            def handle(self):
                over_tls = how == "tls"
                self.say("220 played ESMTP")
                to = []
                while line := self.rfile.readline():
                    word, _, rest = line.decode().strip().partition(" ")
                    word = word.upper()
                    if word in ("EHLO", "HELO"):
                        offers = ["played"]
                        if how == "starttls" and not over_tls:
                            offers.append("STARTTLS")
                        if login:
                            offers.append("AUTH PLAIN")
                        for one in offers[:-1]:
                            self.say(f"250-{one}")
                        self.say(f"250 {offers[-1]}")
                    elif word == "STARTTLS":
                        self.say("220 go on")
                        self.connection = tls.wrap_socket(self.connection, server_side=True)
                        self.rfile, self.wfile = self.connection.makefile("rb"), self.connection.makefile("wb", 0)
                        over_tls = True
                    elif word == "AUTH":
                        _, user, password = base64.b64decode(rest.split()[1]).decode().split("\0")
                        played.logins.append((user, password))
                        self.say("235 welcome" if (user, password) == login else "535 5.7.8 Bad credentials")
                    elif word == "MAIL":
                        self.say(says_no or "250 ok")
                    elif word == "RCPT":
                        address = rest[rest.index("<") + 1 : rest.index(">")]
                        if address in refuses:
                            self.say("550 no such user")
                        else:
                            to.append(address)
                            self.say("250 ok")
                    elif word == "DATA":
                        self.say("354 go on")
                        lines = []
                        while (line := self.rfile.readline()) != b".\r\n":
                            lines.append(line)
                        played.got.append(message_from_bytes(b"".join(lines), policy=policy.default))
                        played.to.append(to)
                        played.encrypted.append(over_tls)
                        # Its spam filter takes a while
                        time.sleep(played.looks_for)
                        with contextlib.suppress(OSError):
                            self.say(played.taken)
                    elif word == "QUIT":
                        self.say(played.goodbye)
                        return
                    else:
                        self.say("250 ok")

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = allow_reuse_address = True

            def get_request(self):
                connection, address = super().get_request()
                if how == "tls":
                    connection = tls.wrap_socket(connection, server_side=True)
                return connection, address

            def handle_error(self, request, client_address):
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def certificate(folder):
    """A certificate for 127.0.0.1 that signs itself, and the server's context with it."""
    from datetime import UTC, datetime, timedelta
    from ipaddress import ip_address

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    path = folder / "played.pem"
    path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        + made.public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(path)
    return path, context
