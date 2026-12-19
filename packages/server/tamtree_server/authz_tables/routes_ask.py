"""Ask's routes and the permission each needs (`authz.ROUTE_TABLE`).

Each acts only on the caller's own assistant and topics (joined on
`assistants.user_id`). Talking to it starts runs, so every route needs
`run:flow`, as a Try-it chat does. The roster leaves out flows the caller may
not run, so a project member gets their projects' flow tools only: every route
is also `partial="shared"` (`SHARED_ROUTES`).
"""

from __future__ import annotations

ASK_ROUTES: dict[tuple[str, str], str] = {
    ("GET", "/api/assistant"): "run:flow",
    ("PATCH", "/api/assistant"): "run:flow",
    # Back to the defaults, members' memory erased; acts on the caller's own.
    ("POST", "/api/assistant/reset"): "run:flow",
    ("GET", "/api/assistant/readiness"): "run:flow",
    ("GET", "/api/assistant/sessions"): "run:flow",
    ("POST", "/api/assistant/sessions"): "run:flow",
    ("PATCH", "/api/assistant/sessions/{session_id}"): "run:flow",
    ("POST", "/api/assistant/sessions/{session_id}/message"): "run:flow",
    # Runs a suite against the caller's own assistant; eval runs spend tokens
    # the same way, so it needs what `POST /api/eval-suites/{id}/run` does.
    ("POST", "/api/assistant/evals/run"): "run:flow",
}
