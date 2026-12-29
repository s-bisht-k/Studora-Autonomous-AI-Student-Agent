"""Tiny in-process metrics registry with Prometheus text exposition (no extra dependency, OPS-02).

Labels are always low-cardinality (route templates, tool names, outcomes). Never put user ids,
emails, student data, prompts or SQL text in a label or a value.
"""

from __future__ import annotations

import threading
from collections import defaultdict

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0)

# name -> (type, help)
DEFS: dict[str, tuple[str, str]] = {
    "http_requests_total": ("counter", "HTTP requests by method, route template and status."),
    "http_request_duration_seconds": ("histogram", "HTTP request duration by route template."),
    "chat_turns_total": ("counter", "Chat turns by outcome."),
    "chat_stage_seconds": ("histogram", "Chat turn time by stage (llm, tool, serialize, total)."),
    "llm_units_total": (
        "counter",
        "Model usage units (prompt, output) as reported by the provider.",
    ),
    "tool_calls_total": ("counter", "MCP tool calls by tool and ok."),
    "tool_duration_seconds": ("histogram", "MCP tool call duration by tool."),
    "db_queries_total": ("counter", "Database statements executed."),
    "db_query_duration_seconds": ("histogram", "Database statement duration."),
    "report_builds_total": ("counter", "Report file builds by template and outcome."),
    "report_build_seconds": ("histogram", "Report build duration by template."),
    "report_rows_total": ("counter", "Rows written to report files by template."),
    "retention_removed_total": ("counter", "Rows removed by retention jobs by kind."),
}


def _key(labels: dict[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((k, str(v)) for k, v in labels.items()))


class Registry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(
                float
            )
            self._hist: dict[tuple[str, tuple[tuple[str, str], ...]], list[float]] = {}

    def inc(self, name: str, value: float = 1.0, **labels: str) -> None:
        with self._lock:
            self._counters[(name, _key(labels))] += value

    def observe(self, name: str, seconds: float, **labels: str) -> None:
        with self._lock:
            h = self._hist.setdefault((name, _key(labels)), [0.0] * (len(BUCKETS) + 2))
            for i, b in enumerate(BUCKETS):
                if seconds <= b:
                    h[i] += 1
            h[-2] += 1  # +Inf bucket / count
            h[-1] += seconds  # sum

    def render(self) -> str:
        with self._lock:
            lines: list[str] = []
            for name, (kind, help_) in DEFS.items():
                if kind == "counter":
                    rows = [(k, v) for (n, k), v in self._counters.items() if n == name]
                    if not rows:
                        continue
                    lines += [f"# HELP {name} {help_}", f"# TYPE {name} counter"]
                    lines += [f"{name}{_fmt(k)} {v:g}" for k, v in sorted(rows)]
                else:
                    rows_h = [(k, v) for (n, k), v in self._hist.items() if n == name]
                    if not rows_h:
                        continue
                    lines += [f"# HELP {name} {help_}", f"# TYPE {name} histogram"]
                    for k, h in sorted(rows_h):
                        for i, b in enumerate(BUCKETS):
                            lines.append(f"{name}_bucket{_fmt(k, le=f'{b:g}')} {h[i]:g}")
                        lines.append(f"{name}_bucket{_fmt(k, le='+Inf')} {h[-2]:g}")
                        lines.append(f"{name}_sum{_fmt(k)} {h[-1]:.6f}")
                        lines.append(f"{name}_count{_fmt(k)} {h[-2]:g}")
            return "\n".join(lines) + "\n"


def _fmt(key: tuple[tuple[str, str], ...], **extra: str) -> str:
    pairs = [*key, *extra.items()]
    if not pairs:
        return ""
    return "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in pairs) + "}"


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


METRICS = Registry()
