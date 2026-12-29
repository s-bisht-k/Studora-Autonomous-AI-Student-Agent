"""``make eval`` (validate the golden set) and ``make test-llm`` (score a live model).

    python -m scripts.run_eval validate          # offline, deterministic
    python -m scripts.run_eval live [--runs 3]   # needs GEMINI_API_KEY + a seeded database

Exit codes: 0 pass, 1 fail, 2 NOT RUN (no live key / no database).  A NOT RUN is never reported as
a pass.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from app.agent import evalset
from app.agent.providers.base import is_placeholder

RESULTS = Path(__file__).resolve().parents[2] / "eval" / "results-live.json"


def say(text: str) -> None:
    sys.stdout.write(text + "\n")


def cmd_validate() -> int:
    cases = evalset.load()
    problems = evalset.validate(cases)
    cov = evalset.coverage(cases)
    say(json.dumps(cov, indent=2))
    for p in problems:
        say(f"PROBLEM {p}")
    ok = not problems and cov["total"] >= 80 and cov["non_english"] >= 10
    say(
        "GOLDEN SET VALIDATION: "
        + ("PASS" if ok else "FAIL")
        + " (dataset structure only; model accuracy is NOT measured here, see `make test-llm`)"
    )
    return 0 if ok else 1


async def _live(runs: int) -> int:  # pragma: no cover - needs a real key and database
    from app.agent.providers.gemini import GeminiProvider
    from app.core.config import fail_fast
    from app.main import create_app

    settings = fail_fast()
    provider = GeminiProvider(
        settings.GEMINI_API_KEY, settings.LLM_MODEL_FAST, settings.LLM_MODEL_STRONG
    )
    import httpx

    app = create_app(settings, llm_provider=provider)
    password = os.environ.get("SEED_PASSWORD", "")
    emails = {
        "SUPER_ADMIN": "super1@school.test", "SCHOOL_ADMIN": "admin1@school.test",
        "ACCOUNTANT": "accountant1@school.test", "TEACHER": "teacher1@school.test",
    }  # fmt: skip
    cases = evalset.load()
    scores: list[evalset.CaseScore] = []
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as http:
            tokens: dict[str, str] = {}
            for role, email in emails.items():
                r = await http.post(
                    "/api/v1/auth/login", json={"email": email, "password": password}
                )
                r.raise_for_status()
                tokens[role] = r.json()["access_token"]
            for _ in range(runs):
                for c in cases:
                    calls: list[tuple[str, dict[str, Any]]] = []
                    r = await http.post(
                        "/api/v1/chat/messages",
                        json={"message": c["utterance"]},
                        headers={"Authorization": f"Bearer {tokens[c['role']]}"},
                    )
                    asked = False
                    for block in r.text.split("\n\n"):
                        if block.startswith("event: tool_start"):
                            data = json.loads(block.split("data: ", 1)[1])
                            calls.append((data["name"], data.get("args", {})))
                        if block.startswith("event: token") and "?" in block:
                            asked = True
                    scores.append(evalset.score_case(c, calls, asked))
    summary = evalset.summarize(scores)
    summary["runs"] = runs
    summary["model_fast"] = settings.LLM_MODEL_FAST
    RESULTS.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    say(json.dumps(summary, indent=2))
    good = (
        summary["tool_selection_accuracy"] >= 0.90
        and summary["argument_accuracy"] >= 0.85
        and not summary["violations"]
    )
    say("LIVE EVAL: " + ("PASS" if good else "FAIL"))
    return 0 if good else 1


def cmd_live(runs: int) -> int:
    if is_placeholder(os.environ.get("GEMINI_API_KEY", "")):
        say(
            "LIVE EVAL: NOT RUN (GEMINI_API_KEY is unset or a placeholder; nothing was sent to any provider)"
        )
        return 2
    return asyncio.run(_live(runs))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["validate", "live"])
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    return cmd_validate() if args.mode == "validate" else cmd_live(args.runs)


if __name__ == "__main__":
    raise SystemExit(main())
