"""Argon2id runs off the event loop, a few at a
time, and login has a per-IP limit that does not depend on the email."""

import asyncio
import time

from tamtree_server.auth import session as auth


async def test_verifying_a_password_does_not_stop_the_loop() -> None:
    stored = auth._HASHER.hash("correct horse battery")
    ticks = 0
    stop = asyncio.Event()

    async def ticker() -> None:
        nonlocal ticks
        while not stop.is_set():
            ticks += 1
            await asyncio.sleep(0.005)

    task = asyncio.create_task(ticker())
    started = time.monotonic()
    assert await auth._verify_password(stored, "correct horse battery")
    elapsed = time.monotonic() - started
    stop.set()
    await task
    # Argon2id at 64 MiB takes tens of milliseconds; the loop kept ticking
    # through it instead of freezing for the whole hash.
    assert ticks >= max(2, int(elapsed / 0.005) // 4)


async def test_at_most_a_few_hashes_run_at_once(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    running = peak = 0

    def slow_verify(_hash: str, _password: str) -> bool:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        time.sleep(0.02)
        running -= 1
        return True

    monkeypatch.setattr(auth, "_verify_password_sync", slow_verify)
    await asyncio.gather(*(auth._verify_password("h", "p") for _ in range(12)))
    assert peak <= auth._HASH_CONCURRENCY


async def test_the_per_ip_login_limit_counts_every_email() -> None:
    throttle = auth.LoginThrottle()  # no Redis: the local window applies
    admitted = [await throttle.login_admitted("10.0.0.9", per_minute=3) for _ in range(5)]
    assert admitted == [True, True, True, False, False]
    assert await throttle.login_admitted("10.0.0.10", per_minute=3)  # another client
    assert await throttle.login_admitted("10.0.0.9", per_minute=0)  # 0 turns it off
