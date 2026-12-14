"""The post-exec shim: apply the controls, then *become* the command.

`run_sandboxed` used to apply these controls in a `preexec_fn`, and CPython can
only honour one by `fork()`ing and running Python in the child before `exec`.
Two things are wrong with that. A `fork()` in a process with threads runs every
`pthread_atfork` handler the process has registered, in a child holding a copy
of locks nobody will ever unlock: gRPC registers such handlers, and in the App
Runtime agent — which holds gRPC channels — that race aborted the child
outright, a ~4 % SIGSEGV rate on Code steps measured on a cluster and invisible
for five sessions. And `preexec_fn`
is what forces CPython off its `vfork()` path in the first place, so the fork it
needs is the fork that breaks it.

So the controls moved here. The parent spawns *this* module with no
`preexec_fn`, which lets CPython `vfork()` — no atfork handler runs anywhere,
measured rather than assumed — and the shim then applies the controls in a
fresh process image with no inherited state at all before `execvp()`ing the
real command. Every control lands in the same order it did inside the old
`preexec_fn`, on the process the command ends up being: `exec` replaces the
image but keeps the pid, the session, the rlimits, the credentials and the
network namespace. `setsid()` is the one that left, because the parent's
`start_new_session=True` does it in the kernel at spawn — earlier than any code
here could, and with no window in which the child shares the worker's group.

Run by *path* (`python -I -S <this file>`), never imported by the child: it has
`PYTHONPATH` cleared and no site-packages, so it must work whether or not
`tamtree_exec` is importable from wherever the parent installed it. Stdlib-only
and deliberately small — everything that can log, probe, or decide is resolved
in the parent and arrives as already-decided values.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from typing import Any

#: Exit codes, on the shell's convention. The status pipe below is the
#: authoritative signal; these are for a human reading a log or `ps`.
EXIT_SETUP_FAILED = 126
EXIT_NOT_FOUND = 127

#: `argv[1]` when the parent is probing whether this host can unshare a netns
#: (`netns_isolation_available`) rather than running a command.
PROBE_NETNS = "--probe-netns"
#: ... and whether `lo` can then be brought up inside it
#: (`loopback_in_netns_available`) — a separate capability, `CAP_NET_ADMIN`.
PROBE_LOOPBACK = "--probe-loopback"
#: ... and whether this host can give a run its own PID namespace with a private
#: `/proc` (`pidns_isolation_available`) — `CAP_SYS_ADMIN`, plus a mount policy
#: (AppArmor, seccomp) that lets `mount` through.
PROBE_PIDNS = "--probe-pidns"

#: Status-pipe message kinds. The pipe exists so the parent can tell a sandbox
#: that never started from user code that ran and failed — an exit code and a
#: stderr line cannot, because user code writes both.
STATUS_SETUP = "setup"
STATUS_NOT_FOUND = "not-found"
STATUS_DENIED = "denied"
STATUS_EXEC = "exec"

#: One `os.write` under `PIPE_BUF`, so the parent never reads half a message.
_MAX_STATUS_BYTES = 1024

_CLONE_NEWNET = 0x40000000
_CLONE_NEWNS = 0x00020000
_CLONE_NEWPID = 0x20000000

_MS_NOSUID = 0x2
_MS_NODEV = 0x4
_MS_NOEXEC = 0x8
_MS_REC = 0x4000
_MS_PRIVATE = 0x40000

_PR_SET_PDEATHSIG = 1

#: Signals the shim parent turns into a SIGKILL of the run. Forwarding the
#: signal itself would do nothing: the run is PID 1 of its namespace, and PID 1
#: ignores every signal from outside it that it has no handler for, bar SIGKILL.
_FORWARDED = ("SIGTERM", "SIGINT", "SIGHUP")


class _SetupFailure(Exception):
    """A control could not be applied. The command must not run."""

    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(detail)
        self.kind = kind
        self.detail = detail


_LIBC: Any = None


def _libc() -> Any:
    """The process's own libc, loaded once.

    `CDLL(None)` rather than `ctypes.util.find_library("c")`: the latter spawns
    `ldconfig` to search, and a child spawned after `unshare(CLONE_NEWPID)`
    becomes PID 1 of the new namespace. When that helper exits the namespace is
    dead, and the run's own `fork` fails with ENOMEM.
    """
    global _LIBC
    if _LIBC is None:
        import ctypes

        _LIBC = ctypes.CDLL(None, use_errno=True)
    return _LIBC


def _unshare(flags: int, what: str) -> None:
    import ctypes

    libc = _libc()
    try:
        unshare = libc.unshare
    except AttributeError as error:  # no such syscall (macOS)
        raise OSError("unshare is not available on this platform") from error
    if unshare(flags) != 0:
        errno_ = ctypes.get_errno()
        raise OSError(errno_, f"unshare({what}) failed: {os.strerror(errno_)}")


def _mount(source: str | None, target: str, fstype: str | None, flags: int) -> None:
    import ctypes

    def arg(value: str | None) -> bytes | None:
        return value.encode() if value is not None else None

    if _libc().mount(arg(source), arg(target), arg(fstype), flags, None) != 0:
        errno_ = ctypes.get_errno()
        raise OSError(errno_, f"mount {target} failed: {os.strerror(errno_)}")


def unshare_netns() -> None:
    """Move this process into an empty network namespace (network off).

    The only copy: the parent cannot call it (it would take its own networking
    with it) and probes by running this module with `--probe-netns`, so there
    is one implementation of the syscall rather than one per caller.
    """
    _unshare(_CLONE_NEWNET, "CLONE_NEWNET")


def unshare_pidns() -> None:
    """Give this process's *next child* its own PID namespace, and this process
    a mount namespace of its own to mount that child's `/proc` in.

    `CLONE_NEWPID` does not move the caller — only its children land in the new
    namespace, the first as its PID 1 — which is why the run forks after this.
    The mount namespace is made private before anything is mounted in it, so
    the `/proc` the child mounts never propagates back to the host's.
    """
    _unshare(_CLONE_NEWPID | _CLONE_NEWNS, "CLONE_NEWPID|CLONE_NEWNS")
    _mount(None, "/", None, _MS_REC | _MS_PRIVATE)


def mount_private_proc() -> None:
    """Mount a `/proc` that shows this PID namespace and nothing else.

    Must run *in the child*: a proc mount reflects the PID namespace of the
    process that mounts it, and the forking parent is still in the old one.
    Without this, the run would have its own PIDs and still read every other
    run's command line out of the inherited `/proc`.
    """
    _mount("proc", "/proc", "proc", _MS_NOSUID | _MS_NODEV | _MS_NOEXEC)


def _die_with_parent() -> None:
    """`PR_SET_PDEATHSIG`: if the shim parent is SIGKILLed, so is this run.

    Set *after* the credential drop because changing credentials clears it.
    """
    import signal

    _libc().prctl(_PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0)


def bring_up_loopback() -> None:
    """Bring `lo` up inside the *new* network namespace.

    A fresh netns arrives with a loopback interface that exists and is **down**,
    so a process in it cannot even talk to itself. That is more isolation than
     asks for, and it breaks a whole class of legitimate tool: anything
    that serves its own content to its own child over `127.0.0.1` — a browser
    renderer serving a bundle, a language server, a local test harness — dies
    with `ENETUNREACH` rather than being contained.

    Bringing it up weakens nothing. The namespace still has no route, no address
    and no interface to the outside world; `lo` reaches this process tree and
    nothing else — not the host, not another tenant, not another sandboxed step.

    Runs here, after `unshare` and while still privileged. `SIOCSIFFLAGS` needs
    `CAP_NET_ADMIN` over the namespace, and because no user namespace is created
    the new netns is owned by the *initial* one — so `CAP_NET_ADMIN` on the
    worker itself. Creating the netns does **not** confer it: a container granted
    only `SYS_ADMIN` gets EPERM here and a namespace with `lo` down. The caller
    suppresses that so the step still runs isolated, and the parent's
    `loopback_in_netns_available` probe (`--probe-loopback`) turns it into a
    warning naming the missing capability (acceptance, short-video
    renderer; ported into the shim when the `preexec_fn` path went away).
    """
    import fcntl
    import socket
    import struct

    siocgifflags, siocsifflags, iff_up = 0x8913, 0x8914, 0x1
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        request = struct.pack("16sh", b"lo", 0)
        flags = struct.unpack("16sh", fcntl.ioctl(sock.fileno(), siocgifflags, request))[1]
        fcntl.ioctl(sock.fileno(), siocsifflags, struct.pack("16sh", b"lo", flags | iff_up))
    finally:
        sock.close()


def _apply_namespaces(spec: dict[str, Any]) -> None:
    """The controls that act on namespaces, applied before any fork."""
    if spec.get("netns"):
        # The parent already probed that this host can. A refusal here is the
        # same non-fatal downgrade it was inside the `preexec_fn`: the
        # in-process defenses (audit hook, runtime permission flags) still hold
        # and the operator has been warned once.
        with contextlib.suppress(OSError):
            unshare_netns()
            # Only inside a namespace we actually created: if `unshare` failed,
            # this line is never reached, and `lo` is the *host's* — which this
            # must never touch.
            bring_up_loopback()
    if spec.get("pidns"):
        # Unlike the netns, no downgrade: the parent probed that this host can,
        # and a run that was promised its own process view and silently got the
        # shared one is the failure this control exists to prevent.
        try:
            unshare_pidns()
        except OSError as error:
            raise _SetupFailure(STATUS_SETUP, f"could not isolate processes: {error}") from error


def _apply_in_run(spec: dict[str, Any]) -> None:
    """The controls applied by the process that becomes the command."""
    if spec.get("pidns"):
        try:
            mount_private_proc()
        except OSError as error:
            raise _SetupFailure(STATUS_SETUP, f"could not isolate processes: {error}") from error

    import resource

    for name, soft, hard in spec.get("rlimits", []):
        limit = getattr(resource, name, None)
        if limit is None:  # pragma: no cover - platform without this rlimit
            continue
        # Platforms differ on which rlimits they honour (macOS refuses
        # RLIMIT_AS); a refused limit must not abort the whole run.
        try:
            resource.setrlimit(limit, (soft, hard))
        except (ValueError, OSError):
            continue

    # Files the run creates are its own, not group- or world-readable: under a
    # pooled uid that is what keeps a file dropped in a shared `/tmp` from the
    # run that leases the next uid.
    os.umask(0o077)

    credentials = spec.get("credentials")
    if credentials is not None:
        uid, gid = credentials
        try:
            # Order matters: drop supplementary groups and the GID while still
            # privileged, then the UID last — the reverse cannot be undone.
            os.setgroups([])
            os.setgid(gid)
            os.setuid(uid)
        except OSError as error:
            # Fail closed. Running the command as the process's own user is the
            # one outcome the sandbox does not allow.
            raise _SetupFailure(
                STATUS_SETUP, f"could not drop to uid {uid}/gid {gid}: {error}"
            ) from error
    if spec.get("pidns"):
        _die_with_parent()


def _report(status_fd: int, kind: str, detail: str) -> None:
    """Tell the parent, on the pipe and on stderr, why there is no command."""
    if status_fd >= 0:
        message = f"{kind}\t{detail}".encode(errors="replace")[:_MAX_STATUS_BYTES]
        with contextlib.suppress(OSError):  # the parent may already be gone
            os.write(status_fd, message)
    sys.stderr.write(f"tamtree-sandbox: {detail}\n")
    sys.stderr.flush()


def _probe_pidns() -> int:
    """Unshare, fork, mount `/proc` in the child: the run's path, minus the run."""
    try:
        unshare_pidns()
    except OSError:
        return 1
    pid = os.fork()
    if pid == 0:  # pragma: no cover - runs in the forked child
        try:
            mount_private_proc()
            os._exit(0 if os.getpid() == 1 else 1)
        except OSError:
            os._exit(1)
    _, status = os.waitpid(pid, 0)
    return 0 if os.waitstatus_to_exitcode(status) == 0 else 1


def _supervise(child: int, alive_write: int) -> int:
    """The shim parent's whole job once the run has forked: wait for it.

    It stays the process `run_sandboxed` holds, so the worker's pid, process
    group and exit status all keep meaning what they meant before the fork. A
    termination signal becomes a SIGKILL of the run — and PID 1 dying takes
    every other process in its namespace with it, which is what makes the run's
    uid safe to lease out again.
    """
    import signal

    received: list[int] = []

    def forward(signum: int, _frame: Any) -> None:
        received.append(signum)
        with contextlib.suppress(ProcessLookupError):
            os.kill(child, signal.SIGKILL)

    for name in _FORWARDED:
        signal.signal(getattr(signal, name), forward)
    while True:
        try:
            _, status = os.waitpid(child, 0)
            break
        except InterruptedError:  # pragma: no cover - PEP 475 retries for us
            continue
    os.close(alive_write)
    if received:
        _reraise(received[0])
    if os.WIFSIGNALED(status):
        _reraise(os.WTERMSIG(status))
    return os.waitstatus_to_exitcode(status)


def _reraise(signum: int) -> None:
    """Die of the run's signal, so the worker reads the same negative exit
    status it read before the run had a parent of its own."""
    import signal

    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)
    os._exit(128 + signum)  # pragma: no cover - SIGSTOP-style signals only


def main(argv: list[str]) -> int:  # noqa: C901
    if argv and argv[0] == PROBE_PIDNS:
        return _probe_pidns()
    if argv and argv[0] in (PROBE_NETNS, PROBE_LOOPBACK):
        try:
            unshare_netns()
            if argv[0] == PROBE_LOOPBACK:
                bring_up_loopback()
        except OSError:
            return 1
        return 0

    spec: dict[str, Any] = json.loads(argv[0])
    command = argv[1:]
    status_fd = int(spec.get("status_fd", -1))

    try:
        _apply_namespaces(spec)
    except _SetupFailure as failure:
        _report(status_fd, failure.kind, failure.detail)
        return EXIT_SETUP_FAILED

    if spec.get("pidns"):
        # A pipe only the parent writes to: the child reads EOF on it the moment
        # the parent is gone, which closes the window before `PDEATHSIG` is set.
        alive_read, alive_write = os.pipe()
        child = os.fork()
        if child != 0:
            os.close(alive_read)
            if status_fd >= 0:
                # The run reports its own setup failures; the parent's copy
                # would only keep the worker's read end from seeing EOF.
                os.close(status_fd)
            return _supervise(child, alive_write)
        os.close(alive_write)
        try:
            _apply_in_run(spec)
        except _SetupFailure as failure:
            _report(status_fd, failure.kind, failure.detail)
            return EXIT_SETUP_FAILED
        os.set_blocking(alive_read, False)
        try:
            if os.read(alive_read, 1) == b"":
                return EXIT_SETUP_FAILED  # the parent died before PDEATHSIG was armed
        except BlockingIOError:
            pass
        os.close(alive_read)
    else:
        try:
            _apply_in_run(spec)
        except _SetupFailure as failure:
            _report(status_fd, failure.kind, failure.detail)
            return EXIT_SETUP_FAILED

    # Past this line the process is the command. Close the status pipe on exec
    # so user code never inherits a handle back to the worker; a failing exec
    # still holds it, which is how the parent hears about one.
    if status_fd >= 0:
        os.set_inheritable(status_fd, False)
    try:
        os.execvp(command[0], command)
    except FileNotFoundError:
        _report(status_fd, STATUS_NOT_FOUND, command[0])
        return EXIT_NOT_FOUND
    except PermissionError:
        _report(status_fd, STATUS_DENIED, command[0])
        return EXIT_SETUP_FAILED
    except OSError as error:
        _report(status_fd, STATUS_EXEC, f"{command[0]}: {error}")
        return EXIT_SETUP_FAILED
    return EXIT_SETUP_FAILED  # pragma: no cover - execvp either replaces us or raises


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
