"""`tamtree all`: every service in one supervised process tree."""

import argparse
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    import subprocess


@dataclass
class _Service:
    """One supervised child in `tamtree all` — a label for logs and the
    `tamtree` sub-command argv the child runs."""

    label: str
    args: list[str]


class _Proc(Protocol):
    """The subset of `subprocess.Popen` the supervisor drives, so tests can
    substitute a fake handle without spawning real processes."""

    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...


def _all_services() -> list[_Service]:
    """The six services mapped onto the roles this CLI implements. The
    three worker services (orchestrator, engine-workers, ai-workers) run as one
    runs-namespace worker — the current worker registers workflows and
    activities together per queue — and batch-workers run as the
    tamtree-system worker (KB ingest, eval fan-out, scans, the online-eval
    schedule). `api` + `webhook` are the two ingress services. Splitting into
    the finer six-way decomposition is the `scale` profile / Helm shape."""
    from tamtree_engine import ALL_TASK_QUEUES, NAMESPACE_SYSTEM

    queues = ",".join(ALL_TASK_QUEUES)
    return [
        _Service("api", ["api", "--host", "0.0.0.0", "--port", "8000"]),
        _Service("webhook", ["webhook", "--host", "0.0.0.0", "--port", "8001"]),
        _Service("worker-runs", ["worker", "--queues", queues]),
        _Service("worker-system", ["worker", "--queues", queues, "--namespace", NAMESPACE_SYSTEM]),
    ]


def _spawn_service(service: _Service) -> "subprocess.Popen[bytes]":
    """Spawn one service as `python -m tamtree_server.cli <args>` on the same
    interpreter — role-via-command, interpreter-consistent in the image."""
    import subprocess
    import sys

    return subprocess.Popen([sys.executable, "-m", "tamtree_server.cli", *service.args])


class _Supervisor:
    """`tamtree all`: run the service set as child processes, restart a
    crashed child with capped exponential backoff, and exit non-zero if any
    child *flaps* (more than `max_restarts` restarts inside `flap_window`).
    SIGTERM/SIGINT tears every child down and exits 0."""

    def __init__(
        self,
        services: list[_Service],
        *,
        spawn: "Callable[[_Service], _Proc]" = _spawn_service,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        install_signals: bool = True,
        poll_interval: float = 0.5,
        flap_window: float = 60.0,
        max_restarts: int = 5,
        backoff_cap: float = 30.0,
        stop_grace: float = 10.0,
    ) -> None:
        self._services = services
        self._spawn = spawn
        self._monotonic = monotonic
        self._sleep = sleep
        self._install_signals = install_signals
        self._poll_interval = poll_interval
        self._flap_window = flap_window
        self._max_restarts = max_restarts
        self._backoff_cap = backoff_cap
        self._stop_grace = stop_grace
        self._procs: dict[str, _Proc | None] = {}
        self._restarts: dict[str, deque[float]] = {s.label: deque() for s in services}
        self._backoff: dict[str, float] = {s.label: 0.0 for s in services}
        self._next_restart: dict[str, float] = {s.label: 0.0 for s in services}
        self._stop = False

    def _request_stop(self, *_: object) -> None:
        self._stop = True

    def run(self) -> int:
        import sys

        if self._install_signals:
            import signal

            signal.signal(signal.SIGTERM, self._request_stop)
            signal.signal(signal.SIGINT, self._request_stop)
        for service in self._services:
            self._procs[service.label] = self._spawn(service)
            print(f"[tamtree all] started {service.label}", flush=True)
        while not self._stop:
            for service in self._services:
                if self._stop:
                    break
                if self._supervise(service):
                    print(
                        f"[tamtree all] {service.label} flapped"
                        f" (>{self._max_restarts} restarts in {self._flap_window:.0f}s) — exiting",
                        file=sys.stderr,
                        flush=True,
                    )
                    return self._shutdown(1)
            self._sleep(self._poll_interval)
        return self._shutdown(0)

    def _supervise(self, service: _Service) -> bool:
        """Poll one child; respawn it once its backoff elapses if it exited.
        Returns True when the child has flapped past the threshold."""
        now = self._monotonic()
        proc = self._procs.get(service.label)
        if proc is None:  # exited earlier, waiting out its backoff
            if now >= self._next_restart[service.label]:
                self._procs[service.label] = self._spawn(service)
                print(f"[tamtree all] restarted {service.label}", flush=True)
            return False
        code = proc.poll()
        if code is None:  # still running
            return False
        self._procs[service.label] = None
        restarts = self._restarts[service.label]
        restarts.append(now)
        while restarts and restarts[0] < now - self._flap_window:
            restarts.popleft()
        if len(restarts) > self._max_restarts:
            return True
        self._backoff[service.label] = min(
            self._backoff_cap, max(1.0, self._backoff[service.label] * 2)
        )
        self._next_restart[service.label] = now + self._backoff[service.label]
        print(
            f"[tamtree all] {service.label} exited (code {code});"
            f" restart in {self._backoff[service.label]:.0f}s",
            flush=True,
        )
        return False

    def _shutdown(self, code: int) -> int:
        import contextlib
        import subprocess

        for service in self._services:  # signal every live child first
            proc = self._procs.get(service.label)
            if proc is not None:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
        for service in self._services:  # then reap, force-killing stragglers
            proc = self._procs.get(service.label)
            if proc is None:
                continue
            try:
                proc.wait(timeout=self._stop_grace)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
        return code


def _run_all() -> int:
    return _Supervisor(_all_services()).run()


def add_parsers(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree all`."""
    subparsers.add_parser(
        "all",
        help="supervisor: run api + webhook + runs/system workers as child processes",
    )
