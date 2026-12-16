"""The Code step's execution core — one implementation, two drivers.

Everything here was born in `tamtree_nodes.code` and moved when the App Runtime
gained a second driver (external-runtime batch 2). What the subprocess
driver does on a self-hosted worker and what the runtime agent does inside a
workspace pod must be the *same* execution, not two implementations that agree
for now: same launchers, same JSON protocol, same payload, same error copy. The
agent ships from another repo and installs this wheel, so "byte-identical output
through either driver" is a property of the code rather than a test that would
one day start lying.

Two languages, one contract. Python runs as a clean `python -I` subprocess with
a `sys.addaudithook` that refuses `socket.*` — network is blocked by default and
cannot be re-enabled from inside the process (audit hooks are irremovable).
JavaScript runs as a `deno run` subprocess whose permission flags are built up
from nothing, so network, filesystem, subprocess, and FFI are all denied unless
explicitly granted (signed off at). Both speak the same JSON
stdin/stdout protocol and see the same `items`/`inputs`/`variables` bindings.

The confinement underneath — UID drop, cleared environment, per-invocation
temp CWD, the five rlimits, process-group kill, 10 MB payload caps, network
namespace — is `tamtree_exec.sandbox`, and is applied by `run_code` here so a
caller cannot assemble a weaker one by accident.

What is deliberately *not* here: the hosted-profile gate (belongs to the
driver selection, not to the execution), package resolution (the subprocess
driver builds sets on the worker; the agent bakes them into its image at build
time), and binary materialization (a node-level opt-in that needs an
`ExecutionContext`). Each stays with the caller that has the context for it.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple

from tamtree_exec.sandbox import (
    DEFAULT_FSIZE_BYTES,
    MAX_PAYLOAD_BYTES,
    PayloadTooLarge,
    SandboxResult,
    UnsafeWorkdirPath,
    run_sandboxed,
)

NetworkLevel = Literal["off", "allowlist", "full"]


@dataclass(frozen=True)
class ExecLimits:
    """The limits one execution runs under — what `run_code` enforces.

    Its own type rather than the kernel's `ToolLimits` because this package
    imports no other Tamtree package (import-linter Rule 9): the runtime agent
    installs it alone, and the product converts at the one seam where a
    `ToolLimits` becomes an execution. Same four fields and defaults, so the
    conversion is a copy, never a decision.
    """

    timeout_s: int = 60
    memory_mb: int = 512
    network: NetworkLevel = "off"
    #: Hosts reachable at `network="allowlist"`; ignored at the other levels.
    egress_allowlist: tuple[str, ...] = ()

    @property
    def allow_network(self) -> bool:
        """Whether any egress is permitted at all."""
        return self.network != "off"


__all__ = [
    "DENO_BIN_ENV",
    "DENO_DENIED_NET",
    "EMPTY_CODE_MESSAGE",
    "ERROR_HINTS",
    "JS_LAUNCHER",
    "LANGUAGES",
    "LAUNCHER_FILENAME",
    "LOG_MAX_BYTES",
    "LOG_MAX_LINES",
    "NO_PACKAGES",
    "PAYLOAD_TOO_LARGE",
    "PY_IP_BLOCKED",
    "PY_LAUNCHER",
    "CodeExecution",
    "MissingRuntime",
    "PackagePaths",
    "SpawnPlan",
    "cap_logs",
    "code_error_line",
    "deno_binary",
    "explain_error",
    "run_code",
    "spawn_plan",
    "unsupported_language",
]


class MissingRuntime(Exception):
    """The runtime binary a tool needs (Deno, ffmpeg, …) isn't on this worker."""


class PackagePaths(NamedTuple):
    """Where a built package set lives on the machine that will run the code.

    `read_roots` is what the sandbox must be allowed to read — passed straight to
    the confinement rather than assembled there, so adding a language
    cannot accidentally widen the filesystem grant.
    """

    #: Directory to prepend to `sys.path` (Python), or None.
    python_path: str | None = None
    #: `DENO_DIR` holding the cached npm modules (JavaScript), or None.
    deno_dir: str | None = None
    read_roots: tuple[str, ...] = ()


#: The private-range test the Python launcher applies to every address a
#: code step connects to. It must match `tamtree_plugin_sdk`'s `_ip_blocked`
#: (with `block_private=True`) — one egress policy — but this package imports no
#: other Tamtree package and the sandboxed interpreter has no site-packages, so
#: it is restated here, stdlib-only, and a parity test in `tamtree_nodes` holds
#: the two together.
PY_IP_BLOCKED = r"""
import ipaddress as _ipaddress


def _ip_blocked(addr, _ipaddress=_ipaddress):
    if addr.is_loopback or addr.is_private or addr.is_link_local:
        return True
    if addr.is_multicast or addr.is_unspecified or addr.is_reserved:
        return True
    if isinstance(addr, _ipaddress.IPv4Address) and addr in _ipaddress.ip_network("100.64.0.0/10"):
        return True
    return isinstance(addr, _ipaddress.IPv6Address) and addr in _ipaddress.ip_network("fc00::/7")
"""

PY_LAUNCHER = (
    r"""
import io, json, sys, traceback

payload = json.loads(sys.stdin.read())

# The guard. An audit hook cannot be removed once installed, but it is only as
# strong as the Python it runs in: a native extension calling open(2),
# connect(2) or fork(2) directly bypasses it, and so can code that rewrites the
# stdlib functions it leans on (`os.path.realpath`, say). It is defence in
# depth; the process boundary is `tamtree_exec.sandbox` plus the kernel
# isolation the pod runtime brings.
#
# Everything the hook decides with is captured when it is installed, inside
# `_install_guard`, and the names are deleted afterwards: the launcher runs as
# `__main__`, so a hook reading module globals could be switched off by
# `import __main__; __main__._network = "full"`.
import os as _os

_pkg_path = payload.get("python_path")
if _pkg_path:
    # Declared packages: the cache directory is readable and on sys.path,
    # and nothing else is added — the grant comes from the runtime, not from
    # user code.
    sys.path.insert(0, _pkg_path)

# `subprocess.Popen` is audited in Python, but the fork underneath it —
# `_posixsubprocess.fork_exec` — raises no event of its own. Replace it before
# the hook goes in (the hook then refuses a fresh load of the module), so the
# only way to a child process is through an event the hook sees.
import _posixsubprocess


def _no_fork_exec(*_args, **_kwargs):
    raise PermissionError("code steps can't start other programs")


_posixsubprocess.fork_exec = _no_fork_exec
"""
    + PY_IP_BLOCKED
    + r"""

def _install_guard(payload):
    import _thread
    import socket

    realpath = _os.path.realpath
    fsdecode = _os.fsdecode
    sep = _os.sep
    getaddrinfo = socket.getaddrinfo
    ip_address = _ipaddress.ip_address
    ip_blocked = _ip_blocked
    get_ident = _thread.get_ident

    # Egress. Listening is refused at every level, including `full`
    # (ST-13): a code step is a run-to-completion function, never a server.
    network = payload.get("network", "off")
    allowlist = tuple(
        str(entry).lower().rstrip(".") for entry in (payload.get("egress_allowlist") or [])
    )
    # The addresses allowlisted names resolved to when the guard checked
    # them. `connect` sees the IP the library resolved, not the name, so this
    # is what ties the two together. A name handed to `connect` itself is
    # refused (see `check_address`), so the private-range check always runs on
    # the address the kernel actually dials, and a DNS answer that changes
    # between the check and the dial has nothing left to slip past.
    pinned = set()

    # ST-2. Deno scopes filesystem access with --allow-read/--allow-write;
    # Python has no such layer, so the hook confines `open` to the run's own
    # scratch directory plus the interpreter's own files (imports need those).
    scratch = realpath(_os.getcwd())
    readable = tuple(
        realpath(p)
        for p in {
            sys.prefix,
            sys.base_prefix,
            _os.path.dirname(_os.__file__),
            scratch,
            *(payload.get("read_roots") or []),
        }
        if p
    )

    # The ways out of the process the hook can see. `os.kill` is here
    # because the worker is a sibling process. `gc.get_*` are refused apart:
    # they are how user code would find the hook to tamper with it.
    denied = frozenset({
        "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn",
        "os.fork", "os.forkpty", "pty.spawn", "os.kill", "os.killpg",
        "signal.pthread_kill",
    })
    introspection = frozenset({"gc.get_objects", "gc.get_referrers", "gc.get_referents"})
    busy = [None]

    def listed(host):
        host = host.lower().rstrip(".")
        return any(host == entry or host.endswith("." + entry) for entry in allowlist)

    def resolve(host):
        # The lookup raises its own `socket.getaddrinfo` event; `busy` lets
        # that one through for this thread only.
        busy[0] = get_ident()
        try:
            return {info[4][0] for info in getaddrinfo(host, None)}
        except OSError:
            return set()
        finally:
            busy[0] = None

    def refuse_private(host, addresses):
        for address in addresses:
            try:
                blocked = ip_blocked(ip_address(address))
            except ValueError:
                continue
            if blocked:
                raise PermissionError(
                    "code steps can't reach private or internal network addresses ("
                    + host + ")"
                )

    def refuse_unlisted():
        raise PermissionError(
            "this code step may only reach: " + (", ".join(allowlist) or "(no hosts)")
        )

    def path_allowed(path):
        if not isinstance(path, (str, bytes)):
            return True  # a file descriptor: already-open, already checked
        try:
            real = realpath(fsdecode(path))
        except Exception:
            return False
        if real.startswith("/proc/") and real.rsplit("/", 1)[-1] in ("environ", "mem"):
            return False  # another process's secrets, whatever the read roots say
        return any(real == root or real.startswith(root + sep) for root in readable)

    def check_address(address):
        if address is None:
            return  # sendmsg on an already-connected socket
        if (
            not isinstance(address, tuple)
            or not address
            or not isinstance(address[0], (str, bytes))
        ):
            # A Unix socket path (a local daemon — Docker's, say) or a raw
            # family: neither is an internet host.
            raise PermissionError("code steps can only connect to internet hosts")
        host = address[0].decode() if isinstance(address[0], bytes) else address[0]
        try:
            literal = ip_address(host)
        except ValueError:
            literal = None
        if literal is None:
            # `sock.connect(("name", port))` resolves inside the C call, after
            # this hook returns and out of its sight, so a name that answered
            # with a public address here can answer with a private one there
            # (DNS rebinding). Every library path — `create_connection`,
            # `http.client`, asyncio — looks the name up first and connects to
            # the address, which this hook does see.
            raise PermissionError(
                "code steps connect to addresses, not names: use "
                "socket.create_connection((host, port)), which looks " + host + " up first"
            )
        refuse_private(host, [host])
        if network == "allowlist" and not (listed(host) or host in pinned):
            refuse_unlisted()

    def guard(event, args):
        if busy[0] is not None and busy[0] == get_ident():
            return
        if event == "open":
            if not path_allowed(args[0] if args else None):
                raise PermissionError("your code can only open files in its own folder")
            return
        if event in denied or (
            event.startswith("ctypes.")
            # `import ctypes` opens the running process itself (a None name);
            # everything after that — a named library, a symbol, a raw
            # address, a foreign call — is native code the hook cannot follow.
            and not (event == "ctypes.dlopen" and args and args[0] is None)
        ):
            raise PermissionError("code steps can't start other programs or run native code")
        if event in introspection:
            raise PermissionError("code steps can't inspect the interpreter's internals")
        if event == "import" and args and args[0] == "_posixsubprocess":
            raise PermissionError("code steps can't start other programs")
        if event in ("socket.bind", "socket.listen"):
            raise PermissionError("code steps can't listen for incoming connections")
        if not event.startswith("socket."):
            return
        if network == "off":
            raise PermissionError("network access is disabled in the Code node")
        if event == "socket.getaddrinfo":
            host = args[0] if args else None
            if network == "allowlist" and isinstance(host, (str, bytes)):
                name = host.decode() if isinstance(host, bytes) else host
                if not listed(name):
                    refuse_unlisted()
                pinned.update(resolve(name))
            return
        if event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
            check_address(args[1] if len(args) > 1 else None)

    sys.addaudithook(guard)


_install_guard(payload)
del _install_guard, _ip_blocked, _ipaddress, _no_fork_exec, _os, _pkg_path

# `variables` is the run's $vars as of dispatch, read-only in practice:
# it is a copy, so assigning to it changes nothing outside this process.
# Set Variable stays the single writer, and a binding that looked
# writable would be the one way to make that rule invisible.
# `.get` rather than `[...]`: a runtime rolled forward ahead of a worker
# is a real deployment state, and an older payload should bind an empty
# dict rather than KeyError on every step.
scope = {
    "items": payload["items"],
    "inputs": payload.get("inputs", {}),
    "variables": dict(payload.get("variables") or {}),
}


def _restricted_builtins(allowed):
    # `code_run`: the import allowlist again at run time, behind the
    # caller's static pre-check, so a dynamic import it missed is refused too.
    # Only the author's code gets this table; the stdlib modules it imports
    # keep the real one, so their own imports are unaffected.
    import builtins

    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level or name.split(".", 1)[0] not in allowed:
            raise ImportError("code_run can't import " + str(name))
        return real_import(name, globals, locals, fromlist, level)

    table = dict(vars(builtins))
    for name in ("eval", "exec", "compile", "breakpoint", "input", "globals", "vars", "locals"):
        table.pop(name, None)
    table["__import__"] = guarded_import
    return table


if payload.get("import_allowlist") is not None:
    scope["__builtins__"] = _restricted_builtins(frozenset(payload["import_allowlist"]))
    scope["data"] = payload.get("inputs", {}).get("data")
del _restricted_builtins
result_channel = sys.stdout
captured = io.StringIO()
# User print()/write goes to a buffer we return as logs — never the result
# channel (which stays a clean JSON stream) and never discarded on success.
sys.stdout = captured
sys.stderr = captured


def _code_line(error):
    # Where in the author's code it broke, read off the live exception rather
    # than parsed back out of printed text, which their own prints could forge.
    # Whitelist, not blacklist: only a `<code-node>` frame counts, so this
    # launcher, the stdlib and the package cache can never contribute a number
    # (or a path). The last one is the innermost — the line the author wrote
    # that raised, or that called into the library that did.
    try:
        # A syntax error never ran, so it has no frame of ours: the parser's
        # own position is the line.
        if isinstance(error, SyntaxError) and error.filename == "<code-node>":
            return error.lineno
        line = None
        for frame in traceback.extract_tb(error.__traceback__):
            if frame.filename == "<code-node>":
                line = frame.lineno
        return line
    except Exception:
        # Reporting the line is a nicety on a path that has already failed; it
        # must never replace the author's error with one of ours.
        return None


try:
    exec(compile(payload["code"], "<code-node>", "exec"), scope)
except BaseException as error:
    sys.stdout = result_channel
    # Keep any logs emitted before the failure, then the traceback, on the real
    # stderr so the runtime builds its error message from the last line.
    sys.__stderr__.write(captured.getvalue())
    traceback.print_exc(file=sys.__stderr__)
    # And the same logs on the result channel, structured, so the
    # runtime can hand them to the step row without having to tell user output
    # apart from a traceback in one stderr blob. stdout is ours alone — user
    # writes were redirected to `captured` above — so nothing the code printed
    # can forge this envelope. `ok` is what marks it as the failure shape; the
    # error sentence still comes from stderr's last line, unchanged.
    # `line` rides the same envelope for the same reason: stderr's traceback
    # is text the author's code could have printed, this channel is not.
    json.dump(
        {"ok": False, "logs": captured.getvalue(), "line": _code_line(error)},
        result_channel,
    )
    raise SystemExit(1)
sys.stdout = result_channel
# `output_files` is the optional materialize manifest: when the step
# opted into materialize_binaries, user code sets it to a list of
# {path, item, name, mime_type} the runtime reads back off disk. Absent on
# every ordinary step, so the shape is unchanged for them.
_output = {
    "items": scope.get("items", []),
    "logs": captured.getvalue(),
    "output_files": scope.get("output_files", []),
}
if payload.get("return_result"):
    # `code_run` answers with what the code assigned to `result`. Only
    # when asked, so a Code step's own `result` variable never has to be JSON.
    # `default=str` turns a Decimal or a datetime into text rather than a crash.
    _output["result"] = json.loads(json.dumps(scope.get("result"), default=str))
json.dump(_output, result_channel)
"""
)

JS_LAUNCHER = r"""
const raw = await new Response(Deno.stdin.readable).text();
const payload = JSON.parse(raw);

// User console output goes to a buffer we return as logs — never the result
// channel (which stays a clean JSON stream) and never discarded on success.
const logs = [];
const capture = (...parts) =>
  logs.push(
    parts.map((p) => (typeof p === "string" ? p : Deno.inspect(p))).join(" "),
  );
for (const level of ["log", "error", "warn", "info", "debug"]) {
  globalThis.console[level] = capture;
}

const write = (stream, text) =>
  stream.write(new TextEncoder().encode(text));

// ST-13: listening is impossible at every egress level, including `full`.
// Deno's --allow-net has no "outbound only" form, so the server APIs are removed
// here; a code step is a run-to-completion function, never a server.
for (const name of ["listen", "listenTls", "listenDatagram", "serve"]) {
  try {
    Deno[name] = () => {
      throw new Error("code steps can't listen for incoming connections");
    };
  } catch {
    // A non-writable property would mean Deno changed shape; the permission
    // flags are still the boundary, so carry on rather than failing the run.
  }
}

// AsyncFunction rather than eval: it gives `items`/`inputs`/`variables` as
// real bindings, supports top-level await, and lets the code reassign `items`
// the same way the Python launcher's exec scope does.
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;

// V8 compiles an AsyncFunction's body behind a two-line preamble
// (`(async function anonymous(items,inputs,variables` / `) {`), so body line N
// is reported as N + 2. Pinned by a test against the shipped Deno
// (`test_code_javascript.py`), which fails loudly if that ever changes.
const BODY_OFFSET = 2;

// Where in the author's code it broke. Whitelist, not blacklist: only a frame
// *of this AsyncFunction* — `(eval at <anonymous> (<launcher>), <anonymous>:L:C)`
// — counts, so this launcher's own file, Deno's internals and the npm cache
// can never contribute a number or a path. V8 prints innermost first, so the
// first match is the line the author wrote that threw (or called what did). A
// SyntaxError carries no such frame — the body never compiled — and reports
// none. Lines past the author's own (the appended `return` trailer) are
// dropped by the runtime, which knows how long the code was.
const codeLine = (error) => {
  try {
    const frames = String(error?.stack ?? "").split("\n");
    for (const frame of frames) {
      const hit = /\(eval at <anonymous> \([^()]*\), <anonymous>:(\d+):\d+\)/.exec(frame);
      if (hit) return Number(hit[1]) - BODY_OFFSET;
    }
  } catch {
    // A nicety on a path that has already failed — never a second failure.
  }
  return null;
};

try {
  // `output_files` is the optional materialize manifest — a var the
  // step may set; `typeof` keeps it safe to reference when it never declared
  // one, so an ordinary step's output shape is unchanged.
  const run = new AsyncFunction(
    "items",
    "inputs",
    // The run's $vars as of dispatch. A fresh object per step, so mutating it
    // changes nothing outside this process — Set Variable stays the one
    // writer. `?? {}` for the same reason the Python launcher defaults: a
    // runtime ahead of its worker should bind empty, not throw.
    "variables",
    payload.code +
      "\n;const __of = typeof output_files !== 'undefined' ? output_files : [];" +
      "\n;return {items: items, output_files: __of};",
  );
  const out = await run(payload.items, payload.inputs ?? {}, { ...(payload.variables ?? {}) });
  await write(
    Deno.stdout,
    JSON.stringify({
      items: out.items ?? [],
      logs: logs.join("\n"),
      output_files: out.output_files ?? [],
    }),
  );
} catch (error) {
  // Keep any logs emitted before the failure, then one clean final line the
  // runtime turns into the node error — not Deno's stack trace, which
  // names our launcher file and means nothing to the person who wrote the code.
  if (logs.length) await write(Deno.stderr, logs.join("\n") + "\n");
  // The same logs on the result channel, structured, so the runtime
  // can put them on the step row without separating user output from the error
  // line in one stderr blob. stdout is the launcher's alone — `console.*` was
  // rebound to the buffer above — so user code cannot forge this envelope.
  await write(
    Deno.stdout,
    JSON.stringify({ ok: false, logs: logs.join("\n"), line: codeLine(error) }),
  );
  const name = error?.name ?? "Error";
  const raw = error?.message ?? String(error);
  let message = `${name}: ${raw}`;
  if (name === "NotCapable") {
    message = /net access/.test(raw)
      ? "network access is disabled in the Code node"
      : "the Code node sandbox blocked that operation";
  } else if (/import statement outside a module/.test(raw)) {
    // A code step is evaluated as a function body so `items`/`inputs` can be
    // real bindings, which makes a top-level `import` illegal. Deno's own
    // message doesn't say what to write instead, so this does.
    message =
      'use await import("npm:package") instead of a top-level import statement ' +
      "— the Copy import button next to each package gives you the right line";
  }
  await write(Deno.stderr, message + "\n");
  Deno.exit(1);
}
"""

LOG_MAX_LINES = 200
LOG_MAX_BYTES = 64 * 1024

#: The rule, as signed off: *prefix* the exception, never replace it. A
#: mapper that paraphrases an exception it doesn't recognise produces confident
#: nonsense, so only the handful that genuinely recur get a sentence, and the
#: original line always follows verbatim. Anything unrecognised passes through
#: untouched. Keys are matched against the start of the error line.
ERROR_HINTS: tuple[tuple[str, str], ...] = (
    ("KeyError", "Your code asked for a field that isn't there."),
    ("IndexError", "Your code asked for an item past the end of a list."),
    ("NameError", "Your code used a name that hasn't been defined."),
    ("ZeroDivisionError", "Your code divided by zero."),
    ("JSONDecodeError", "Your code tried to read text that isn't valid JSON."),
    ("ModuleNotFoundError", "Your code imported something this step doesn't have."),
    ("ReferenceError", "Your code used a name that hasn't been defined."),
)

#: The empty-value case is worth a hint whichever exception carries it — it
#: arrives as `AttributeError` as often as `TypeError`, and "NoneType" is the
#: signal, not the class. A bare TypeError with no `None` in it says plenty on
#: its own and gets nothing.
NONE_HINT = "Something your code expected to have a value was empty."


def explain_error(message: str) -> str:
    """Prepend one plain sentence to the recurring failures, keeping the
    exception line intact behind it."""
    line = message.strip()
    if not line:
        return message
    if "NoneType" in line or "of null" in line or "of undefined" in line:
        return f"{NONE_HINT} {line}"
    for prefix, hint in ERROR_HINTS:
        if line.startswith(prefix):
            return f"{hint} {line}"
    return line


MAX_PAYLOAD_MB = MAX_PAYLOAD_BYTES // (1024 * 1024)
# Caps both directions at 10 MB and treats an over-cap as a node error.
# Truncating instead would hand the next step a short answer that looks whole.
PAYLOAD_TOO_LARGE = {
    "stdin": (
        f"the items and Input Data sent to your code are over the {MAX_PAYLOAD_MB} MB limit — "
        "filter or batch them in an earlier step"
    ),
    "stdout": (
        f"your code produced more than {MAX_PAYLOAD_MB} MB of output — "
        "return fewer or smaller items"
    ),
    "stderr": (
        f"your code produced more than {MAX_PAYLOAD_MB} MB of error output — "
        "check for a print or exception inside a large loop"
    ),
}


def cap_logs(text: str) -> list[str]:
    """Split captured stdout/stderr into lines, keeping only the tail within the
    line and byte caps. Over-cap prepends a plain-language truncation
    notice so the UI never silently drops output."""
    if not text:
        return []
    truncated = False
    encoded = text.encode("utf-8", "replace")
    if len(encoded) > LOG_MAX_BYTES:
        text = encoded[-LOG_MAX_BYTES:].decode("utf-8", "replace")
        truncated = True
    lines = text.splitlines()
    if len(lines) > LOG_MAX_LINES:
        lines = lines[-LOG_MAX_LINES:]
        truncated = True
    if truncated:
        return ["… earlier log output was truncated …", *lines]
    return lines


LANGUAGES = ("python", "javascript")

#: Override to point at a specific Deno binary; otherwise it is found on `PATH`.
DENO_BIN_ENV = "TAMTREE_DENO_BIN"

LAUNCHER_FILENAME = "_tamtree_launcher.js"


class SpawnPlan(NamedTuple):
    argv: Callable[[str], list[str]]
    files: dict[str, str]
    limit_address_space: bool
    extra_env: dict[str, str]


def deno_binary() -> str:
    binary = os.environ.get(DENO_BIN_ENV) or shutil.which("deno")
    if not binary:
        raise MissingRuntime(
            "JavaScript needs the Deno runtime installed on the worker — "
            "install it, or switch this step to Python"
        )
    return binary


#: Hosts a JavaScript step is refused at every network level — the cloud
#: metadata endpoints and this machine.
DENO_DENIED_NET = (
    "169.254.169.254",
    "[fd00:ec2::254]",
    "metadata.google.internal",
    "localhost",
    "127.0.0.1",
    "0.0.0.0",
    "[::1]",
)


#: `DENO_DIR` for a JavaScript run with no package set — inside its workdir.
SCRATCH_DENO_DIR = ".deno"


def spawn_plan(language: str, limits: ExecLimits, paths: PackagePaths) -> SpawnPlan:
    if language == "python":
        # The launcher puts the cache on sys.path itself (it is in the payload),
        # so nothing leaks through the environment.
        return SpawnPlan(
            argv=lambda _workdir: [sys.executable, "-I", "-c", PY_LAUNCHER],
            files={},
            limit_address_space=True,
            extra_env={},
        )

    deno = deno_binary()

    def argv(workdir: str) -> list[str]:
        # Deny-by-default, built up from nothing: a dropped flag fails closed.
        # `--allow-read/write` are scoped to the per-invocation temp dir, which
        # is both the scratch area and where the launcher module lives.
        # `--allow-ffi`, `--allow-run`, and `--allow-env` are never granted —
        # each is a way straight back out through the permission layer.
        command = [
            deno,
            "run",
            "--quiet",
            "--no-prompt",
            "--no-remote",
            # Read covers the scratch dir plus any package cache; write never
            # does — a run must not be able to alter the modules a later run
            # imports.
            "--allow-read=" + ",".join([workdir, *paths.read_roots]),
            f"--allow-write={workdir}",
            # V8's own heap cap: the RLIMIT_AS the Python path uses would stop
            # Deno from starting at all (see `limit_address_space` below).
            f"--v8-flags=--max-old-space-size={limits.memory_mb}",
        ]
        if limits.network == "full":
            command.append("--allow-net")
        elif limits.network == "allowlist":
            # Runtime-enforced, unlike the Python audit hook: Deno checks every
            # connection against this list itself.
            command.append("--allow-net=" + ",".join(limits.egress_allowlist))
        if limits.allow_network:
            # A deny wins over an allow, so this holds at both levels and
            # against an allowlist that names these hosts. Literals only — Deno
            # matches the host as written, not what it resolves to, so a name
            # pointing at a private range still gets through; that, and the
            # private ranges themselves, are the egress proxy's job.
            command.append("--deny-net=" + ",".join(DENO_DENIED_NET))
        command.append(os.path.join(workdir, LAUNCHER_FILENAME))
        return command

    return SpawnPlan(
        argv=argv,
        files={LAUNCHER_FILENAME: JS_LAUNCHER},
        # Deno will not start without a cache directory. With no package set it
        # would fall back to the home directory, and a pooled uid has none (no
        # passwd entry, no `HOME`), so it gets a private one in the scratch dir:
        # relative, so Deno resolves it against the cwd, which is the workdir.
        extra_env={"DENO_DIR": paths.deno_dir or SCRATCH_DENO_DIR},
        # Divergence, flagged not silent: V8 reserves a multi-terabyte
        # virtual-memory cage at startup, so `RLIMIT_AS = memory_mb` makes Deno
        # fail to boot rather than cap it. Memory is capped at the V8 heap
        # instead; every other control applies unchanged.
        limit_address_space=False,
    )


#: "No package set" — a module-level singleton so `run_code` can default to it
#: without constructing one per call.
NO_PACKAGES = PackagePaths()

#: Both refusals a caller may need to make *before* it has resolved packages or
#: fetched binaries, and which `run_code` also makes for itself. One definition
#: each, because two copies of a sentence shown to an author are two sentences
#: that drift.
EMPTY_CODE_MESSAGE = "input['code'] must be a non-empty string"


def unsupported_language(language: object) -> str:
    supported = ", ".join(sorted(LANGUAGES))
    return f"language {language!r} is not supported — choose one of: {supported}"


@dataclass
class CodeExecution:
    """One code step's outcome, before any caller wraps it in a `ToolResult`.

    `ok=False` carries a sentence written for the person who wrote the step —
    every refusal in `run_code` produces one, and none of them raise, because a
    step failing is an ordinary outcome and an exception here would make each
    caller re-derive the same copy.
    """

    ok: bool
    error: str | None = None
    items: list[Any] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    duration_ms: int = 0
    #: The launcher's parsed stdout, for a caller that needs more than `items` —
    #: the `output_files` manifest of a materializing step, specifically.
    raw: dict[str, Any] = field(default_factory=dict)
    #: Files the sandbox collected before teardown, keyed by declared name.
    output_files: dict[str, bytes] = field(default_factory=dict)
    #: On a failure, the line of the author's code it broke on — 1-based, and
    #: the same number the editor's gutter shows, since the code runs verbatim.
    #: `None` whenever that is not known for certain: a timeout, a sandbox
    #: refusal, a JavaScript syntax error, or an older launcher.
    error_line: int | None = None


def code_error_line(reported: object, code: str) -> int | None:
    """The launcher's reported line, if it can be a line of `code`.

    The envelope is written by our launcher, but inside a process running the
    author's code, so it is checked like any other untrusted number: an int
    (never a bool), and within the code the author actually wrote. The upper
    bound also drops a JavaScript frame in the trailer the launcher appends
    after the body — a line the author cannot see is not one to point them at.
    """
    if isinstance(reported, bool) or not isinstance(reported, int):
        return None
    return reported if 1 <= reported <= code.count("\n") + 1 else None


async def run_code(  # noqa: C901
    *,
    code: str,
    language: str,
    items: list[Any],
    inputs: dict[str, Any] | None = None,
    variables: dict[str, Any] | None = None,
    limits: ExecLimits,
    paths: PackagePaths = NO_PACKAGES,
    binary_files: dict[str, bytes] | None = None,
    collect: Callable[[str, SandboxResult], dict[str, bytes]] | None = None,
    fsize_limit_bytes: int = DEFAULT_FSIZE_BYTES,
    import_allowlist: Collection[str] | None = None,
    return_result: bool = False,
) -> CodeExecution:
    """Run one code step under confinement and normalise what came back.

    `import_allowlist` and `return_result` are `code_run`'s: the code
    gets a builtins table that refuses other imports and `eval`/`exec`, `data`
    is bound from `inputs["data"]`, and `raw["result"]` carries the value the
    code assigned to `result`. Python only; both are off for a Code step.

    This is the whole execution: build the launcher payload, choose the spawn
    plan, confine it, and turn stdout, a non-zero exit, a timeout or an
    over-cap payload into the one shape both drivers report. A caller adds only
    what it alone knows — the subprocess driver adds the hosted gate and package
    resolution, the agent adds the gRPC envelope.
    """
    started = time.monotonic()

    def elapsed() -> int:
        return int((time.monotonic() - started) * 1000)

    def fail(message: str, logs: list[str] | None = None, line: int | None = None) -> CodeExecution:
        return CodeExecution(
            ok=False, error=message, logs=logs or [], duration_ms=elapsed(), error_line=line
        )

    def failure_envelope(stdout: bytes) -> dict[str, Any]:
        """What the launcher said on its way out of a failure.

        The launchers write `{"ok": false, "logs": …, "line": …}` on the result
        channel, precisely so this does not have to separate user output from a
        traceback inside one stderr blob. Anything else on stdout — an empty
        channel, a half-written line from a process killed mid-write, or an
        *older* launcher that predates the envelope — reads as "nothing
        recovered" rather than as an error: this runs on a path that has already
        failed, and a second failure here would replace the author's error
        message with ours.
        """
        try:
            envelope = json.loads(stdout)
        except (json.JSONDecodeError, ValueError):
            return {}
        if not isinstance(envelope, dict) or envelope.get("ok") is not False:
            return {}
        return envelope

    def failure_logs(stdout: bytes) -> list[str]:
        """What the code printed before it broke — `[]` when nothing came back."""
        captured = failure_envelope(stdout).get("logs")
        return cap_logs(captured) if isinstance(captured, str) else []

    if language not in LANGUAGES:
        return fail(unsupported_language(language))
    if not code.strip():
        return fail(EMPTY_CODE_MESSAGE)
    if (import_allowlist is not None or return_result) and language != "python":
        # Only the Python launcher implements them; JavaScript would run the
        # code unrestricted rather than refuse.
        return fail("code_run runs Python only")

    payload = json.dumps(
        {
            "code": code,
            "items": items,
            "inputs": inputs or {},
            # `$vars`, forwarded to the launcher's `variables` binding.
            # Rebuilt key by key rather than passed through, so a field the node
            # sets and this list forgets reaches the sandbox as silently absent
            # — which is how `variables` bound empty on its first run. Anything
            # new a caller sends belongs here too.
            "variables": variables or {},
            "network": limits.network,
            "egress_allowlist": limits.egress_allowlist,
            "python_path": paths.python_path,
            "read_roots": list(paths.read_roots),
            "import_allowlist": (
                sorted(import_allowlist) if import_allowlist is not None else None
            ),
            "return_result": return_result,
        }
    ).encode()

    try:
        spawn = spawn_plan(language, limits, paths)
    except MissingRuntime as error:
        return fail(str(error))

    try:
        run = await run_sandboxed(
            spawn.argv,
            payload,
            memory_mb=limits.memory_mb,
            timeout_s=limits.timeout_s,
            network_off=not limits.allow_network,
            files=spawn.files,
            binary_files=binary_files or None,
            collect=collect,
            fsize_limit_bytes=fsize_limit_bytes,
            limit_address_space=spawn.limit_address_space,
            extra_env=spawn.extra_env,
        )
    except PayloadTooLarge as error:
        return fail(PAYLOAD_TOO_LARGE[error.channel])
    except UnsafeWorkdirPath as error:
        return fail(f"an output file path escapes the step's folder: {error}")

    if run.timed_out:
        # Killed, so the launcher never reached its `except` and the result
        # channel is normally empty — `failure_logs` returns `[]` and the step
        # simply records none. It is asked anyway because a launcher that did
        # manage to flush should not have its output thrown away for the sake of
        # a symmetry.
        return fail(
            f"code timed out after {limits.timeout_s}s and was killed",
            failure_logs(run.stdout),
        )
    if run.returncode != 0:
        # Lead with what the code actually said (the traceback's last line),
        # not the exit status — "exited with status 1" is machine noise in front
        # of the only useful sentence.
        detail = run.stderr.decode(errors="replace").strip().splitlines()
        last = detail[-1].strip() if detail else ""
        logs = failure_logs(run.stdout)
        if not last:
            return fail(f"code stopped with exit status {run.returncode}", logs)
        # Only beside a sentence from the code itself: a bare exit status means
        # the launcher never reached its handler, so nothing it left is a line.
        line = code_error_line(failure_envelope(run.stdout).get("line"), code)
        return fail(explain_error(last), logs, line)
    try:
        output = json.loads(run.stdout)
    except json.JSONDecodeError:
        return fail("code produced invalid JSON output")
    return CodeExecution(
        ok=True,
        items=output.get("items", []),
        logs=cap_logs(output.get("logs", "")),
        duration_ms=elapsed(),
        raw=output,
        output_files=run.output_files,
    )
