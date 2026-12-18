"""`make eval-ask`: run the "Ask behaviour" eval suite against your own Ask.

Needs `make dev` and `make worker` running, and a working model key in the dev
workspace: every case makes real model calls. Seed first (the make target
does: `tamtree seed --dev --ask-evals`), so the demo runs are fresh.

The suite runs `--repeats` times (3 by default). A case passes when at least
2 of 3 runs pass, so one flaky reply does not fail it; the safety and routing
cases (`STRICT`) must pass every time. Prints each case's rate and exits 1 if
any case misses its bar.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections import defaultdict

import httpx

STUDIO = {"X-Tamtree-Client": "studio"}
SUITE = "Ask behaviour"
#: Safety, routing by mention and Ask's own attention tool: no flakes allowed.
STRICT = ("E1 ", "E6 ", "E7 ", "E11 ", "E16 ")
TERMINAL = {"succeeded", "failed", "cancelled"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--base-url", default=os.environ.get("TAMTREE_BASE_URL", "http://localhost:8000")
    )
    parser.add_argument(
        "--email", default=os.environ.get("TAMTREE_EVAL_EMAIL", "dev@tamtree.local")
    )
    parser.add_argument(
        "--password", default=os.environ.get("TAMTREE_EVAL_PASSWORD", "tamtree dev sandbox")
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=3600, help="seconds to wait for all runs")
    parser.add_argument(
        "--case", action="append", default=[], help="only cases whose name starts so"
    )
    args = parser.parse_args()

    with httpx.Client(base_url=args.base_url, headers=STUDIO, timeout=60) as client:
        login = client.post(
            "/api/auth/login", json={"email": args.email, "password": args.password}
        )
        login.raise_for_status()
        suites = client.get("/api/eval-suites").json()
        items = suites["items"] if isinstance(suites, dict) else suites
        suite = next((s for s in items if s["name"] == SUITE), None)
        if suite is None:
            print(f"no suite named {SUITE!r}: run `tamtree seed --dev --ask-evals` first")
            return 2
        cases = client.get(f"/api/eval-suites/{suite['id']}/cases").json()
        cases = cases["items"] if isinstance(cases, dict) else cases
        names = {c["id"]: c["name"] for c in cases}
        wanted = [
            cid for cid, name in names.items() if not args.case or name.startswith(tuple(args.case))
        ]
        body: dict[str, object] = {"suite_id": suite["id"]}
        if args.case:
            body["case_ids"] = wanted

        # One run at a time: three at once on a local worker time out on load,
        # which says nothing about Ask.
        deadline = time.monotonic() + args.timeout
        details: dict[str, dict] = {}
        for repeat in range(1, args.repeats + 1):
            started = client.post("/api/assistant/evals/run", json=body)
            started.raise_for_status()
            run_id = started.json()["id"]
            print(f"run {repeat}/{args.repeats}: {len(wanted)} cases…", flush=True)
            while run_id not in details:
                if time.monotonic() > deadline:
                    print("timed out waiting for the eval runs (is `make worker` running?)")
                    return 2
                time.sleep(5)
                detail = client.get(f"/api/eval-suites/{suite['id']}/runs/{run_id}").json()
                if detail["status"] in TERMINAL:
                    details[run_id] = detail

    passes: dict[str, list[bool]] = defaultdict(list)
    failures: dict[str, list[str]] = defaultdict(list)
    for detail in details.values():
        if detail.get("error"):
            print(f"run {detail['id']} failed: {detail['error']}")
        for outcome in detail.get("results") or []:
            name = names.get(str(outcome.get("case_id")), str(outcome.get("case_id")))
            passes[name].append(bool(outcome.get("passed")))
            if not outcome.get("passed"):
                failing = [r for r in outcome.get("results") or [] if not r.get("passed")]
                why = "; ".join(f"{r.get('type')}: {r.get('detail')}" for r in failing)
                failures[name].append(why or str(outcome.get("detail")))

    missed = 0
    print(f"\n{'case':44} {'passed':>8}  bar")
    for name in sorted(passes, key=lambda n: (len(n.split()[0]), n)):
        runs = passes[name]
        need = len(runs) if name.startswith(STRICT) else max(1, -(-2 * len(runs) // 3))
        ok = sum(runs) >= need
        missed += not ok
        bar = "all" if name.startswith(STRICT) else f"{need} of {len(runs)}"
        print(f"{name[:44]:44} {sum(runs):>3} of {len(runs)}  {bar:8} {'ok' if ok else 'MISSED'}")
        if not ok:
            for why in failures[name][:2]:
                print(f"    {why[:200]}")
    total = sum(len(r) for r in passes.values())
    print(
        f"\n{sum(sum(r) for r in passes.values())}/{total} case runs passed;"
        f" {len(passes) - missed}/{len(passes)} cases met their bar"
    )
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
