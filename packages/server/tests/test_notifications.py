"""user-profile follow-up: notification mail for approvals and failed runs.

The sweep runs as `tamtree_app` (the role the API runs as); seeding goes
through the owner. Mail goes to a swapped transport, never a real server.
"""

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel.registry import PluginRegistry
from tamtree_server.auth.profile import Preferences
from tamtree_server.platform import mailer
from tamtree_server.platform.mailer import MailError, SmtpConfig
from tamtree_server.platform.notifications import LOOKBACK, Notification, compose, sweep_workspace

INSTANCE = SmtpConfig(
    "smtp.example.com", 587, "starttls", "", "", "Tamtree", "no-reply@example.com"
)


class Outbox:
    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []
        self.fail: str | None = None

    async def __call__(self, config: SmtpConfig, message: EmailMessage) -> None:
        if self.fail:
            raise MailError(self.fail)
        self.sent.append(message)

    def to(self) -> list[str]:
        return sorted(str(m["To"]) for m in self.sent)


@pytest.fixture
def outbox() -> Iterator[Outbox]:
    box = Outbox()
    mailer.set_transport(box)
    mailer.set_instance_mail(INSTANCE)
    yield box
    mailer.set_transport(None)
    mailer.set_instance_mail(None)


@pytest.fixture
def registry() -> PluginRegistry:
    return PluginRegistry()


class World:
    def __init__(self, admin: AsyncEngine) -> None:
        self.admin = admin
        self.ws = str(uuid.uuid4())
        self.flow_id = str(uuid.uuid4())
        self.emails: dict[str, str] = {}

    async def setup(self) -> None:
        async with self.admin.begin() as conn:
            await conn.execute(
                text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'Acme', :slug)"),
                {"id": self.ws, "slug": f"nt-{self.ws[:8]}"},
            )
            await conn.execute(
                text(
                    "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue)"
                    " VALUES (:id, :ws, 'Invoice triage', 'pipeline', 'tq-default')"
                ),
                {"id": self.flow_id, "ws": self.ws},
            )

    async def member(
        self, label: str, role: str, prefs: dict[str, Any] | None = None, tz: str | None = None
    ) -> str:
        user_id = str(uuid.uuid4())
        email = f"{label}-{user_id[:6]}@example.com"
        self.emails[label] = email
        async with self.admin.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, display_name, timezone, preferences)"
                    " VALUES (:id, :email, :name, :tz, CAST(:prefs AS jsonb))"
                ),
                {
                    "id": user_id,
                    "email": email,
                    "name": label.title(),
                    "tz": tz,
                    "prefs": json.dumps(prefs or {}),
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                    " VALUES (:ws, :user, CAST(:role AS membership_role))"
                ),
                {"ws": self.ws, "user": user_id, "role": role},
            )
        return user_id

    async def run(
        self,
        status: str,
        *,
        version: int = 1,
        completed_at: datetime | None = None,
        error: dict[str, str] | None = None,
    ) -> str:
        run_id = str(uuid.uuid4())
        async with self.admin.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                    " trigger_type, completed_at, error)"
                    " VALUES (:id, :ws, :fid, :v, CAST(:status AS run_status), 'schedule',"
                    " :done, CAST(:error AS jsonb))"
                ),
                {
                    "id": run_id,
                    "ws": self.ws,
                    "fid": self.flow_id,
                    "v": version,
                    "status": status,
                    "done": completed_at,
                    "error": json.dumps(error) if error else None,
                },
            )
        return run_id

    async def park(self, run_id: str, prompt: str, seq: int = 1) -> None:
        async with self.admin.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO run_events (workspace_id, run_id, seq, event, payload)"
                    " VALUES (:ws, :run, :seq, 'awaiting_human', CAST(:payload AS jsonb))"
                ),
                {
                    "ws": self.ws,
                    "run": run_id,
                    "seq": seq,
                    "payload": json.dumps({"kind": "approval", "prompt": prompt}),
                },
            )

    async def deliveries(self) -> list[tuple[str, str]]:
        async with self.admin.begin() as conn:
            rows = await conn.execute(
                text(
                    "SELECT kind, status FROM notification_deliveries WHERE workspace_id = :ws"
                    " ORDER BY kind, status"
                ),
                {"ws": self.ws},
            )
            return [(r.kind, r.status) for r in rows]


@pytest.fixture
async def world(admin_engine: AsyncEngine) -> World:
    w = World(admin_engine)
    await w.setup()
    return w


async def _sweep(app_engine: AsyncEngine, world: World, registry: PluginRegistry) -> int:
    return await sweep_workspace(
        app_engine,
        world.ws,
        deps=SimpleNamespace(db=app_engine),
        provider=None,
        registry=registry,
        public_url="https://studio.example.com/",
    )


# -- preferences (pure) ----------------------------------------------------------


def test_each_kind_has_its_own_switch_under_the_master() -> None:
    assert mailer.wants_notification(Preferences(), "approval")
    assert mailer.wants_notification(Preferences(), "run_failed")
    assert not mailer.wants_notification(Preferences(notify_approvals=False), "approval")
    assert mailer.wants_notification(Preferences(notify_approvals=False), "run_failed")
    assert not mailer.wants_notification(Preferences(notify_run_failures=False), "run_failed")
    off = Preferences(notifications_enabled=False)
    assert not mailer.wants_notification(off, "approval")
    assert not mailer.wants_notification(off, "run_failed")


def test_mail_shows_the_time_in_the_recipients_zone_and_links_the_run() -> None:
    note = Notification(
        kind="run_failed",
        subject_key="k",
        run_id="r-1",
        flow_id="f",
        flow_name="Invoice triage",
        project_id=None,
        at=datetime(2026, 11, 21, 9, 30, tzinfo=UTC),
        detail="The model timed out",
    )
    subject, body = compose(
        note,
        public_url="https://studio.example.com/",
        workspace_name="Acme",
        recipient_name="Ana",
        timezone="Asia/Tokyo",
    )
    assert subject == "Run failed: Invoice triage"
    assert "21 Nov 2026, 18:30 (Asia/Tokyo)" in body
    assert "https://studio.example.com/runs/r-1" in body
    assert "Error: The model timed out" in body
    assert "https://studio.example.com/account" in body
    _, utc_body = compose(
        note, public_url="https://x", workspace_name="Acme", recipient_name=None, timezone=None
    )
    assert "09:30 (UTC)" in utc_body


def test_instance_mail_is_read_from_settings() -> None:
    try:
        settings = SimpleNamespace(
            smtp_host="mail.example.com",
            smtp_port=465,
            smtp_security="ssl",
            smtp_username="u",
            smtp_password="p",
            smtp_from_address="ops@example.com",
            smtp_from_name="Ops",
        )
        config = mailer.configure_instance_mail(settings)
        assert config is not None and config.port == 465 and config.security == "ssl"
        assert mailer.instance_mail() == config
        assert mailer.configure_instance_mail(SimpleNamespace(smtp_host="")) is None
        no_sender = SimpleNamespace(smtp_host="mail.example.com", smtp_from_address="")
        assert mailer.configure_instance_mail(no_sender) is None
    finally:
        mailer.set_instance_mail(None)


# -- the sweep -------------------------------------------------------------------


async def test_approval_mails_members_who_can_answer_it_once(
    app_engine: AsyncEngine, world: World, outbox: Outbox, registry: PluginRegistry
) -> None:
    await world.member("owner", "owner")
    await world.member("editor", "editor")
    await world.member("viewer", "viewer")
    await world.member("quiet", "editor", {"notify_approvals": False})
    await world.member("muted", "admin", {"notifications_enabled": False})
    run_id = await world.run("awaiting_human")
    await world.park(run_id, "Send the refund?")

    assert await _sweep(app_engine, world, registry) == 2
    assert outbox.to() == sorted([world.emails["owner"], world.emails["editor"]])
    message = outbox.sent[0]
    assert message["Subject"] == "Approval needed: Invoice triage"
    body = message.get_content()
    assert "It asks: Send the refund?" in body
    assert f"https://studio.example.com/runs/{run_id}" in body

    # A second sweep, or a second replica, sends nothing more.
    assert await _sweep(app_engine, world, registry) == 0
    assert len(outbox.sent) == 2
    assert await world.deliveries() == [("approval", "sent"), ("approval", "sent")]

    # The same run parking again asks again.
    await world.park(run_id, "And the second one?", seq=2)
    assert await _sweep(app_engine, world, registry) == 2


async def test_failures_are_mailed_at_most_once_per_flow_per_hour(
    app_engine: AsyncEngine, world: World, outbox: Outbox, registry: PluginRegistry
) -> None:
    await world.member("editor", "editor", tz="Europe/London")
    await world.member("optout", "editor", {"notify_run_failures": False})
    now = datetime.now(UTC)
    await world.run("failed", completed_at=now, error={"code": "x", "message": "Boom"})
    await world.run("failed", completed_at=now, error={"code": "x", "message": "Boom again"})
    # Too old to mail, and a draft test run: neither counts.
    await world.run("failed", completed_at=now - LOOKBACK - timedelta(minutes=5))
    await world.run("failed", version=0, completed_at=now)

    assert await _sweep(app_engine, world, registry) == 1
    assert outbox.to() == [world.emails["editor"]]
    assert outbox.sent[0]["Subject"] == "Run failed: Invoice triage"
    assert "(Europe/London)" in outbox.sent[0].get_content()
    assert await _sweep(app_engine, world, registry) == 0


async def test_nothing_is_sent_or_claimed_without_a_mail_server(
    app_engine: AsyncEngine, world: World, outbox: Outbox, registry: PluginRegistry
) -> None:
    mailer.set_instance_mail(None)
    await world.member("editor", "editor")
    run_id = await world.run("awaiting_human")
    await world.park(run_id, "Ok?")
    assert await _sweep(app_engine, world, registry) == 0
    assert outbox.sent == []
    assert await world.deliveries() == []


async def test_a_failed_send_is_recorded_and_not_retried(
    app_engine: AsyncEngine, world: World, outbox: Outbox, registry: PluginRegistry
) -> None:
    await world.member("editor", "editor")
    await world.run("failed", completed_at=datetime.now(UTC))
    outbox.fail = "The mail server replied 550"
    assert await _sweep(app_engine, world, registry) == 0
    assert await world.deliveries() == [("run_failed", "failed")]
    outbox.fail = None
    assert await _sweep(app_engine, world, registry) == 0
    assert outbox.sent == []
