"""The one *live* test: a real git talking to a real authenticating remote.

The gate for the private-repo work is the seam assertions in
`test_skills_source.py` and `packages/kernel/tests/test_git_auth.py` — they pin the
scoped config key, the absence of the secret from argv, and the inherited-count
handling, and they are fast and deterministic. What they cannot prove is that
**git accepts** what we hand it: every one of them stops at the environment
`git clone` would have received.

So this file stands a `git http-backend` up behind https, refuses any request
without the right `Authorization: Basic`, and drives `GitSkillSource.fetch`
against it three ways — right credential, wrong credential, none. It is the only
test here that would notice `GIT_CONFIG_COUNT` being off by one, or the header
being scoped to an origin git does not match against this URL.

**Skipped rather than failed when unavailable** (`cryptography` missing, or a git
built without `git-http-backend`), per the decision: the seam assertions are
the gate, this is the corroboration. If it ever turns flaky, delete it — do not
weaken it into a mock, which tests a mock's opinion of git.

Self-signed TLS because the header is scoped to `https://host:port/` and
`git_config_origin` refuses to build a key for anything but https — an http
fixture would exercise a path production cannot reach. git is pointed at the
fixture CA with `GIT_SSL_CAINFO`, never `GIT_SSL_NO_VERIFY`.
"""

from __future__ import annotations

import base64
import datetime
import os
import shutil
import ssl
import subprocess
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from tamtree_nodes.skills import GitSkillSource, SkillSourceError

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
except ImportError:  # pragma: no cover - the skip path
    pytest.skip("cryptography is not installed", allow_module_level=True)

SKILL_MD = """---
name: greeter
description: A skill in a private repository.
---

# greeter

Say hello.
"""

#: The credential the fixture remote accepts. Shaped like the real thing: a
#: GitHub PAT goes in the password field, the username is ignored by the host.
USERNAME = "tamtree"
PASSWORD = "ghp_live_fixture_token_9f3c"


def _git_http_backend() -> str | None:
    """The `git-http-backend` CGI, or None if this git was built without it."""
    try:
        exec_path = subprocess.run(
            ["git", "--exec-path"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):  # pragma: no cover - the skip path
        return None
    backend = Path(exec_path) / "git-http-backend"
    return str(backend) if backend.exists() else None


_BACKEND = _git_http_backend()
if _BACKEND is None:  # pragma: no cover - the skip path
    pytest.skip("this git has no git-http-backend", allow_module_level=True)


def _git(*args: str, cwd: Path | None = None) -> None:
    subprocess.run(
        ["git", "-c", "user.email=test@test", "-c", "user.name=test", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def _self_signed_cert(directory: Path) -> tuple[Path, Path]:
    """A one-day certificate for `localhost`, and its key."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / "ca.pem"
    key_path = directory / "ca.key"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


@dataclass
class _Remote:
    """A live https git remote that answers 401 without the right credential."""

    url: str
    ca_path: Path
    #: Every `Authorization` header the remote was sent, `None` for a request
    #: that carried none. Read by the tests to prove git sent ours, and sent it
    #: preemptively rather than only after being challenged.
    authorizations: list[str | None] = field(default_factory=list)

    @property
    def expected_header(self) -> str:
        raw = f"{USERNAME}:{PASSWORD}".encode()
        return "Basic " + base64.b64encode(raw).decode()


def _make_handler(project_root: Path, remote: _Remote) -> type[BaseHTTPRequestHandler]:  # noqa: C901
    assert _BACKEND is not None  # module-level skip guarantees this
    backend: str = _BACKEND

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            """Silence: the suite's output is not a web-server log."""

        def _authorised(self) -> bool:
            header = self.headers.get("Authorization")
            remote.authorizations.append(header)
            if header == remote.expected_header:
                return True
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="tamtree fixture"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False

        def _read_body(self) -> bytes:
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                chunks: list[bytes] = []
                while True:
                    size = int(self.rfile.readline().strip() or b"0", 16)
                    if size == 0:
                        self.rfile.readline()
                        break
                    chunks.append(self.rfile.read(size))
                    self.rfile.readline()
                return b"".join(chunks)
            return self.rfile.read(int(self.headers.get("Content-Length") or 0))

        def _serve_cgi(self, body: bytes) -> None:
            path, _, query = self.path.partition("?")
            env = {
                "PATH": os.environ.get("PATH", ""),
                "GIT_PROJECT_ROOT": str(project_root),
                "GIT_HTTP_EXPORT_ALL": "1",
                "REQUEST_METHOD": self.command,
                "PATH_INFO": path,
                "QUERY_STRING": query,
                "REMOTE_USER": USERNAME,
                "REMOTE_ADDR": "127.0.0.1",
                "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                "CONTENT_LENGTH": str(len(body)),
            }
            # Without this git falls back to protocol v0, which works but is not
            # what a modern client negotiated — pass what it asked for.
            if protocol := self.headers.get("Git-Protocol"):
                env["GIT_PROTOCOL"] = protocol
            if encoding := self.headers.get("Content-Encoding"):
                env["HTTP_CONTENT_ENCODING"] = encoding
            completed = subprocess.run([backend], input=body, capture_output=True, env=env)
            head, _, payload = completed.stdout.partition(b"\r\n\r\n")
            status = 200
            headers: list[tuple[str, str]] = []
            for line in head.decode("latin-1").splitlines():
                key, _, value = line.partition(":")
                if key.lower() == "status":
                    status = int(value.strip().split()[0])
                else:
                    headers.append((key, value.strip()))
            self.send_response(status)
            for key, value in headers:
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            if self._authorised():
                self._serve_cgi(b"")

        def do_POST(self) -> None:
            # Read the body before answering: a 401 that leaves an unread body
            # on the socket makes the connection unusable for git's retry.
            body = self._read_body()
            if self._authorised():
                self._serve_cgi(body)

    return Handler


@pytest.fixture
def remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Remote]:
    """A private one-skill repository, served over https, behind basic auth."""
    work = tmp_path / "remote"
    source_repo = work / "src"
    (source_repo / "greeter").mkdir(parents=True)
    (source_repo / "greeter" / "SKILL.md").write_text(SKILL_MD)
    _git("init", "-q", "-b", "main", ".", cwd=source_repo)
    _git("add", "-A", cwd=source_repo)
    _git("commit", "-qm", "init", cwd=source_repo)

    project_root = work / "srv"
    project_root.mkdir()
    _git("clone", "--bare", "-q", str(source_repo), str(project_root / "private.git"))

    cert_path, key_path = _self_signed_cert(work)
    remote = _Remote(url="", ca_path=cert_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(project_root, remote))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    remote.url = f"https://localhost:{server.server_address[1]}/private.git"

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    # `GitSkillSource` builds its subprocess environment from `os.environ`, so
    # this is how the fixture CA reaches git — the same channel the credential
    # itself travels on.
    monkeypatch.setenv("GIT_SSL_CAINFO", str(cert_path))
    try:
        yield remote
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        shutil.rmtree(work, ignore_errors=True)


async def test_a_live_remote_accepts_the_credential_git_never_saw_in_argv(
    remote: _Remote,
) -> None:
    """The whole path, for real: a private repository that 401s an anonymous
    clone hands us its skill when the bound credential is in play."""
    source = GitSkillSource(timeout_s=60.0)

    documents = await source.fetch(
        {
            "url": remote.url,
            "credential": {"username": USERNAME, "password": PASSWORD},
        }
    )

    assert [document.name for document in documents] == ["greeter"]
    assert "Say hello." in documents[0].content_md
    # git sent our header, and sent it on every request rather than waiting to
    # be challenged — the config key matched the URL, which is the half the seam
    # assertions can only assert about a string.
    assert remote.authorizations
    assert set(remote.authorizations) == {remote.expected_header}
    # And nothing about the credential came back out in what we store.
    assert PASSWORD not in str(documents[0].source_ref)


async def test_the_same_repository_is_refused_without_a_credential(remote: _Remote) -> None:
    """No credential against a private remote reads as "nobody bound one", not
    as a network failure — that message is the difference between a user fixing
    it and a user filing a ticket about connectivity."""
    source = GitSkillSource(timeout_s=60.0)

    with pytest.raises(SkillSourceError) as caught:
        await source.fetch({"url": remote.url})

    message = str(caught.value)
    assert "requires authentication and no credential is bound" in message
    assert "could not clone" not in message
    # git retries the challenged request; with `GIT_ASKPASS=true` it has nothing
    # to answer with, so every attempt goes out bare rather than hanging.
    assert remote.authorizations and set(remote.authorizations) == {None}


async def test_a_credential_the_remote_rejects_says_so(remote: _Remote) -> None:
    """A rotated or revoked token: the remote refuses the header we did send,
    and the message points at the credential rather than at the network."""
    source = GitSkillSource(timeout_s=60.0)

    with pytest.raises(SkillSourceError) as caught:
        await source.fetch(
            {
                "url": remote.url,
                "credential": {"username": USERNAME, "password": "ghp_rotated_away"},
            }
        )

    message = str(caught.value)
    assert "rejected the stored credential" in message
    assert "ghp_rotated_away" not in message
    assert remote.authorizations and set(remote.authorizations) != {None}
