"""AGT-03/04/07/08/09/10/11/12/16 with a scripted model (mechanics; model quality is `make test-llm`)."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any

import pytest
from app.agent.providers.base import ProviderError
from app.agent.providers.fake import call, say

from tests.agent.conftest import AgentEnv, answer, names, of
from tests.api_helpers import sql, working_days


async def _first_student(env: AgentEnv, role: str = "SUPER_ADMIN") -> dict[str, Any]:
    r = await env.api(role, "GET", "/students", params={"limit": 1})
    return dict(r.json()["items"][0])


async def _count(env: AgentEnv, table: str) -> int:
    return int(sql(env.db_url, f"SELECT count(*) c FROM {table}")[0]["c"])


# ------------------------------------------------------------------ AGT-04 / AGT-10 event order
async def test_composite_request_uses_find_students_once_and_streams_in_order(
    make_env: Any,
) -> None:
    env: AgentEnv = await make_env(
        [
            call(("find_students", {"attendance_below": 75, "fee_status": "pending", "limit": 5})),
            lambda msgs, tools: say(_summary_from(msgs)),
        ]
    )
    events, r = await env.chat(
        "SCHOOL_ADMIN", "Students below 75% attendance who also have pending fees"
    )
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    order = names(events)
    assert order[0] == "status" and order[-1] == "done"
    assert (
        order.index("tool_start")
        < order.index("tool_end")
        < order.index("table")
        < order.index("token")
    )
    tool_calls = [t for t in of(events, "tool_start")]
    assert [t["name"] for t in tool_calls] == ["find_students"], (
        "composite must be ONE find_students call"
    )
    table = of(events, "table")[0]
    assert "full_name" in table["columns"], "the UI table carries full names rendered server-side"
    assert "Date range" in answer(events) or "2026" in answer(events)
    done = of(events, "done")[0]
    assert done["outcome"] == "ok" and done["steps"] == 2 and done["usage"]["prompt_tokens"] > 0
    assert (
        done["timings"]["first_event_ms"] < 500
        and "llm_ms" in done["timings"]
        and "tool_ms" in done["timings"]
    )


def _summary_from(msgs: list[Any]) -> str:
    """A well-behaved 'model': quotes the tool's own numbers."""
    import json
    import re

    blob = msgs[-1].tool_results[0].content
    data = json.loads(re.search(r"<tool_data[^>]*>(.*)</tool_data>", blob, re.S).group(1))  # type: ignore[union-attr]
    rng = data["definitions_applied"]["range"]
    return f"{data['counts']['matched']} students match (range {rng['from']} to {rng['to']})."


# ------------------------------------------------------------------ AGT-16 fast path
async def test_exact_admission_number_and_quick_actions_never_call_the_model(make_env: Any) -> None:
    env: AgentEnv = await make_env([])
    s = await _first_student(env)
    events, _ = await env.chat("SCHOOL_ADMIN", s["admission_number"].lower())
    assert env.provider.call_count == 0
    assert of(events, "table")[0]["rows"][0]["admission_number"] == s["admission_number"]
    assert s["admission_number"] in str(of(events, "table"))
    for quick in (
        "school_summary",
        "overdue_fees",
        "low_attendance",
        "classwise_attendance",
        "collection_this_month",
    ):
        events, _ = await env.chat("SUPER_ADMIN", event={"type": "quick_action", "id": quick})
        assert of(events, "done")[0]["outcome"] == "ok", quick
        assert answer(events)
    assert env.provider.call_count == 0
    # a plain word that merely looks like an id is NOT fast-pathed
    env.provider.turns.append(say("Hello"))
    await env.chat("SCHOOL_ADMIN", "hello")
    assert env.provider.call_count == 1


# ------------------------------------------------------------------ AGT-08 writes
async def test_write_requests_only_produce_confirmation_required_and_confirm_bypasses_the_model(
    make_env: Any,
) -> None:
    env: AgentEnv = await make_env([])
    cls = (await env.api("TEACHER", "GET", "/classes")).json()[0]
    st = (
        await env.api(
            "SUPER_ADMIN", "GET", "/students", params={"class": cls["display_name"], "limit": 2}
        )
    ).json()["items"]
    day = working_days(env.db_url, 1)[0].isoformat()
    env.provider.turns += [
        call(
            (
                "prepare_mark_attendance",
                {
                    "class": cls["display_name"],
                    "date": day,
                    "exceptions": [{"student_ref": st[0]["admission_number"], "status": "ABSENT"}],
                },
            )
        ),
        say("I prepared the register. Please review and press Confirm; nothing is saved yet."),
    ]
    sessions0 = await _count(env, "attendance_sessions")
    events, _ = await env.chat("TEACHER", "Mark attendance, first student absent")
    conf = of(events, "confirmation_required")
    assert len(conf) == 1 and conf[0]["action_id"] and "absent" in conf[0]["preview"]
    assert await _count(env, "attendance_sessions") == sessions0, "preparing must not write"
    calls_before = env.provider.call_count
    ok, _ = await env.chat("TEACHER", event={"type": "confirm", "action_id": conf[0]["action_id"]})
    assert env.provider.call_count == calls_before, "confirm must not reach the model"
    assert of(ok, "action_result")[0]["status"] == "CONFIRMED"
    assert await _count(env, "attendance_sessions") == sessions0 + 1
    again, _ = await env.chat(
        "TEACHER", event={"type": "confirm", "action_id": conf[0]["action_id"]}
    )
    assert of(again, "error")[0]["code"] == "ACTION_NOT_PENDING"
    # the DB is shared by the whole test session: leave no register behind for other tests
    where = "class_id=$1 AND attendance_date=$2"
    args = (uuid.UUID(cls["id"]), working_days(env.db_url, 1)[0])
    sql(
        env.db_url,
        f"DELETE FROM attendance_records WHERE session_id IN (SELECT id FROM attendance_sessions WHERE {where})",
        *args,
    )
    sql(env.db_url, f"DELETE FROM attendance_sessions WHERE {where}", *args)


async def test_cancel_event_and_other_users_cannot_confirm(make_env: Any) -> None:
    env: AgentEnv = await make_env([])
    cls = (await env.api("TEACHER", "GET", "/classes")).json()[0]
    day = working_days(env.db_url, 1)[0].isoformat()
    env.provider.turns += [
        call(("prepare_mark_attendance", {"class": cls["display_name"], "date": day})),
        say("Prepared; please confirm."),
    ]
    events, _ = await env.chat("TEACHER", "mark all present")
    aid = of(events, "confirmation_required")[0]["action_id"]
    stolen, _ = await env.chat("SUPER_ADMIN", event={"type": "confirm", "action_id": aid})
    assert of(stolen, "error")[0]["code"] == "NOT_FOUND"
    cancelled, _ = await env.chat("TEACHER", event={"type": "cancel", "action_id": aid})
    assert of(cancelled, "action_result")[0]["status"] == "CANCELLED"
    assert env.provider.call_count == 2


async def test_model_cannot_confirm_its_own_action_and_typed_confirmation_does_nothing(
    make_env: Any,
) -> None:
    env: AgentEnv = await make_env(
        [
            call(("confirm_action", {"action_id": str(uuid.uuid4())})),
            say("I could not confirm anything; please press the Confirm button."),
        ]
    )
    before = await _count(env, "payments")
    events, _ = await env.chat("ACCOUNTANT", "Confirm that payment")  # typed text, no UI click
    end = of(events, "tool_end")[0]
    assert end["ok"] is False  # TOOL_NOT_AVAILABLE: refused locally, never forwarded
    assert await _count(env, "payments") == before
    assert of(events, "confirmation_required") == []


async def test_answer_claiming_a_write_succeeded_is_replaced(make_env: Any) -> None:
    pend = None
    env: AgentEnv = await make_env([])
    pend = (await env.api("ACCOUNTANT", "GET", "/fees/pending", params={"limit": 1})).json()[
        "items"
    ][0]
    env.provider.turns += [
        call(
            (
                "prepare_record_payment",
                {"invoice_number": pend["invoice_number"], "amount": "1", "method": "CASH"},
            )
        ),
        say("The payment of 1 has been successfully recorded."),
        say("The payment of 1 has been successfully recorded."),
    ]
    events, _ = await env.chat("ACCOUNTANT", "record payment of 1 cash")
    final = answer(events)
    assert "successfully recorded" not in final and "Press Confirm" in final
    assert of(events, "answer_replaced"), "the user must be told the text was replaced"


# ------------------------------------------------------------------ AGT-07 limits
async def test_repeating_the_same_call_is_not_rerun_and_the_turn_still_ends_with_words(
    make_env: Any,
) -> None:
    # Regression: a model that re-asks for a call it already has used to burn every step and end
    # in STEP_LIMIT with no answer. Now the duplicate is not executed and the user gets text.
    env: AgentEnv = await make_env(
        [call(("list_classes", {}))], repeat_last=True, AGENT_MAX_STEPS=3
    )
    events, _ = await env.chat("SUPER_ADMIN", "loop forever")
    assert len(of(events, "tool_start")) == 1, "the identical second call must not run again"
    assert not of(events, "error"), "no STEP_LIMIT error: the turn ends with an answer"
    assert answer(events).strip(), "the user always gets words"
    assert names(events)[-1] == "done" and of(events, "done")[0]["outcome"] == "fallback"


async def test_model_that_keeps_calling_different_tools_hits_the_step_limit_with_text(
    make_env: Any,
) -> None:
    env: AgentEnv = await make_env(
        [
            call(("list_classes", {})),
            call(("get_school_summary", {})),
            call(("get_attendance_summary", {})),
            call(("list_classes", {"limit": 1})),
        ],
        AGENT_MAX_STEPS=3,
    )
    events, _ = await env.chat("SUPER_ADMIN", "keep going")
    assert env.provider.call_count == 3
    assert answer(events).strip() and names(events)[-1] == "done"


async def test_permission_denied_stops_tool_probing_and_explains(make_env: Any) -> None:
    env: AgentEnv = await make_env(
        [call(("find_students", {"fee_status": "pending"})), call(("list_classes", {}))],
        repeat_last=True,
    )
    events, _ = await env.chat("TEACHER", "show pending fees for 8A")
    ends = of(events, "tool_end")
    assert ends and ends[0]["ok"] is False
    assert len(ends) == 1, "after a refusal the model gets no more tools"
    assert "role" in answer(events).lower() and not of(events, "error")


async def test_empty_model_reply_is_never_a_silent_turn(make_env: Any) -> None:
    env: AgentEnv = await make_env([say("")])
    events, _ = await env.chat("SUPER_ADMIN", "hello")
    assert answer(events).strip(), "an empty model reply is replaced by an honest message"
    assert of(events, "done")[0]["outcome"] == "fallback"


async def test_tool_call_limit_blocks_extra_calls_before_any_execution(make_env: Any) -> None:
    many = call(*[("list_classes", {}) for _ in range(5)])
    env: AgentEnv = await make_env([many], AGENT_MAX_TOOL_CALLS=4)
    events, _ = await env.chat("SUPER_ADMIN", "do many things")
    assert of(events, "error")[0]["code"] == "TOOL_LIMIT"
    assert of(events, "tool_start") == [], "no call of an over-limit batch may run"


async def test_parallel_tool_calls_run_concurrently(make_env: Any) -> None:
    env: AgentEnv = await make_env(
        [
            call(("list_classes", {}), ("get_school_summary", {}), ("get_attendance_summary", {})),
            say("Done with 3 lookups."),
        ]
    )
    events, _ = await env.chat("SUPER_ADMIN", "three things")
    assert len(of(events, "tool_start")) == 3 and len(of(events, "tool_end")) == 3
    assert (
        names(events).index("tool_end")
        > max(i for i, n in enumerate(names(events)) if n == "tool_start") - 3
    )


async def test_turn_deadline_is_enforced(make_env: Any) -> None:
    env: AgentEnv = await make_env(
        [say("slow answer " * 20)], delay=0.5, AGENT_TURN_DEADLINE_SECONDS=5
    )
    env.app.state.chat_runtime.orchestrator.limits.deadline_s = 0.6
    await env.token("SUPER_ADMIN")  # argon2 login is not part of the turn
    t0 = time.perf_counter()
    events, _ = await env.chat("SUPER_ADMIN", "tell me something long")
    # Unenforced, this scripted answer streams for ~10 s (20 chunks x 0.5 s); the 0.6 s deadline must cut it
    # well short. The bound is generous because DB work (state load/persist) is slow on a loaded machine.
    assert time.perf_counter() - t0 < 6
    assert (
        of(events, "error")[0]["code"] == "DEADLINE"
        and of(events, "done")[0]["outcome"] == "deadline"
    )


async def test_output_token_limit_and_temperature_are_passed_to_the_provider(make_env: Any) -> None:
    env: AgentEnv = await make_env(
        [say("Hi there.")], LLM_MAX_OUTPUT_TOKENS=123, LLM_TEMPERATURE=0.0
    )
    await env.chat("SUPER_ADMIN", "hello")
    cfg = env.provider.calls[0]["config"]
    assert cfg.max_output_tokens == 123 and cfg.temperature == 0.0 and cfg.tier == "fast"


# ------------------------------------------------------------------ role-filtered tools
async def test_teacher_gets_no_fee_tools_and_a_hidden_call_is_never_executed(make_env: Any) -> None:
    s = None
    env: AgentEnv = await make_env([])
    s = await _first_student(env)
    env.provider.turns += [
        call(("get_fee_details", {"admission_number": s["admission_number"]})),
        say("I cannot show fee details with your role."),
    ]
    events, _ = await env.chat("TEACHER", "Show fee details for the first student")
    assert "get_fee_details" not in env.provider.calls[0]["tools"]
    assert not any(
        t in env.provider.calls[0]["tools"]
        for t in ("get_pending_fees", "get_collection_summary", "get_parent_details")
    )
    assert of(events, "tool_end")[0]["ok"] is False and of(events, "table") == []
    assert "cannot" in answer(events)


# ------------------------------------------------------------------ AGT-09 / AGT-12 session state
async def test_follow_ups_reuse_state_and_result_handles_without_resending_rows(
    make_env: Any,
) -> None:
    env: AgentEnv = await make_env(
        [
            call(("find_students", {"attendance_below": 75, "limit": 3})),
            lambda msgs, tools: say(_summary_from(msgs)),
        ]
    )
    first, _ = await env.chat("SCHOOL_ADMIN", "students below 75 percent")
    sid = of(first, "done")[0]["session_id"]
    raw = sql(env.db_url, "SELECT state FROM chat_sessions WHERE id=$1", uuid.UUID(sid))[0]["state"]
    rsid = (json.loads(raw) if isinstance(raw, str) else raw)["result_set_id"]
    assert rsid
    env.provider.turns += [
        call(("get_result_page", {"result_set_id": rsid, "limit": 2})),
        say("Here is the next page of 2 rows."),
    ]
    second, _ = await env.chat("SCHOOL_ADMIN", "show those again", session_id=sid)
    system2 = env.provider.calls[2]["system"]
    assert f"last result_set_id={rsid}" in system2 and "last range=" in system2
    history = [m.text for m in env.provider.calls[2]["messages"] if m.role in ("user", "assistant")]
    assert history[0] == "students below 75 percent" and len(history) >= 3
    assert not any(
        "tool_data" in (m.text or "") for m in env.provider.calls[2]["messages"] if m.role != "tool"
    ), "old tool rows are not replayed"
    assert of(second, "tool_end")[0]["ok"] is True and len(of(second, "table")[0]["rows"]) == 2
    stored = sql(
        env.db_url, "SELECT content FROM chat_messages WHERE session_id=$1", uuid.UUID(sid)
    )
    assert all("admission_number" not in r["content"] for r in stored), (
        "chat_messages never stores tool rows"
    )


# ------------------------------------------------------------------ AGT-11 honesty
async def test_tool_failure_is_reported_not_guessed(make_env: Any) -> None:
    env: AgentEnv = await make_env(
        [
            call(("get_student_details", {"admission_number": "9999-0000"})),
            lambda msgs, tools: say(
                "I could not find that student: "
                + ("not found" if "NOT_FOUND" in msgs[-1].tool_results[0].content else "error")
            ),
        ]
    )
    events, _ = await env.chat("SCHOOL_ADMIN", "details of 9999-0000 please")
    assert of(events, "tool_end")[0]["ok"] is False and "not found" in answer(events)


async def test_empty_results_are_reported_as_empty(make_env: Any) -> None:
    env: AgentEnv = await make_env(
        [
            call(("search_students", {"query": "zzzzqqq"})),
            lambda msgs, tools: say("No students matched that search."),
        ]
    )
    events, _ = await env.chat("SCHOOL_ADMIN", "find zzzzqqq")
    assert answer(events) == "No students matched that search." and of(events, "table") == []


@pytest.mark.parametrize(
    "kind", ["outage", "timeout", "rate_limit", "blocked", "not_configured", "malformed"]
)
async def test_provider_failures_are_reported_honestly(make_env: Any, kind: str) -> None:
    env: AgentEnv = await make_env([ProviderError(kind)] * 4, **{})
    events, _ = await env.chat("SCHOOL_ADMIN", "anything")
    err = of(events, "error")[0]
    assert err["code"] == f"PROVIDER_{kind.upper()}" and err["message"]
    assert names(events)[-1] == "done" and "Traceback" not in str(events)
    assert of(events, "token") == [], "no invented answer after a provider failure"


async def test_provider_retries_transient_errors_then_succeeds(make_env: Any) -> None:
    env: AgentEnv = await make_env(
        [ProviderError("rate_limit"), ProviderError("timeout"), say("All good.")]
    )
    events, _ = await env.chat("SCHOOL_ADMIN", "hi")
    assert answer(events) == "All good." and env.provider.call_count == 3


async def test_failure_after_tools_still_shows_what_was_retrieved(make_env: Any) -> None:
    env: AgentEnv = await make_env(
        [
            call(("get_school_summary", {})),
            ProviderError("outage"),
            ProviderError("outage"),
            ProviderError("outage"),
        ]
    )
    events, _ = await env.chat("SCHOOL_ADMIN", "overview")
    err = of(events, "error")[0]
    assert "School summary" in err["message"] and of(events, "table")


async def test_malformed_output_escalates_to_the_stronger_tier_once(make_env: Any) -> None:
    env: AgentEnv = await make_env([ProviderError("malformed"), say("Recovered.")])
    events, _ = await env.chat("SCHOOL_ADMIN", "hi")
    assert answer(events) == "Recovered."
    assert [c["config"].tier for c in env.provider.calls] == ["fast", "strong"]


# ------------------------------------------------------------------ AGT-10 abort / first event
async def test_first_event_arrives_before_the_model_answers_and_abort_stops_the_turn(
    make_env: Any,
) -> None:
    from app.services import chat as chat_service

    env: AgentEnv = await make_env([say("a long answer " * 30)], delay=0.2)
    rt = env.app.state.chat_runtime
    factory = env.app.state.session_factory
    me = (await env.api("SCHOOL_ADMIN", "GET", "/auth/me")).json()
    actor = await _actor(env, me["id"])
    sid, state, history = await chat_service.prepare_turn(
        factory, actor, session_id=None, message="long please", has_event=False
    )
    stream = chat_service.stream_turn(
        rt, factory, env.app.state.settings, actor, token=await env.token("SCHOOL_ADMIN"), session_id=sid,
        state=state, history=history, message="long please", event=None,
        dashboard_cache=env.app.state.dashboard_cache, request_id="req-abort-1",
    )  # fmt: skip
    t0 = time.perf_counter()
    first = await anext(stream)
    first_ms = (time.perf_counter() - t0) * 1000
    assert first.startswith(b"event: status") and first_ms < 500
    chunks = [first]
    with pytest.raises(asyncio.CancelledError):

        async def consume() -> None:
            async for c in stream:
                chunks.append(c)
                if sum(1 for x in chunks if x.startswith(b"event: token")) == 2:
                    raise asyncio.CancelledError  # the client went away mid-stream

        await consume()
    await stream.aclose()
    assert not any(c.startswith(b"event: done") for c in chunks)
    row = sql(
        env.db_url, "SELECT count(*) c FROM chat_messages WHERE session_id=$1 AND role='user'", sid
    )
    assert row[0]["c"] == 1


async def _actor(env: AgentEnv, user_id: str) -> Any:
    from app.repositories import identity as repo
    from app.services.auth import build_actor

    async with env.app.state.session_factory() as s:
        user = await repo.get_user(s, uuid.UUID(user_id))
        assert user is not None
        return await build_actor(s, user, env.app.state.settings)
