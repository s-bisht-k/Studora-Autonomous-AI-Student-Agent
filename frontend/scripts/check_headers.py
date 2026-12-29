"""FE-12 check: fetch the proxied app and verify the security headers. Exit 1 on any missing header.

Usage: python scripts/check_headers.py http://localhost:8080
"""

from __future__ import annotations

import sys

import httpx

REQUIRED = {
    "content-security-policy": [
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:",
        "frame-ancestors 'none'",
        "object-src 'none'",
        "base-uri 'self'",
        "media-src 'self' blob:",  # voice input plays back the recording from a blob: URL
    ],
    "x-content-type-options": ["nosniff"],
    "x-frame-options": ["DENY"],
    "referrer-policy": ["no-referrer"],
    "permissions-policy": ["camera=()", "microphone=(self)"],  # mic: voice input, own origin only
}


def check(base: str) -> list[str]:
    resp = httpx.get(base, timeout=15, follow_redirects=False)
    problems = [f"status {resp.status_code}"] if resp.status_code >= 400 else []
    for header, needles in REQUIRED.items():
        value = resp.headers.get(header)
        if value is None:
            problems.append(f"missing {header}")
            continue
        problems += [f"{header} lacks {n!r}" for n in needles if n not in value]
    if "server" in resp.headers and any(ch.isdigit() for ch in resp.headers["server"]):
        problems.append(f"server header reveals a version: {resp.headers['server']}")
    return problems


if __name__ == "__main__":
    problems = check(sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080")
    for p in problems:
        print("FAIL", p)
    print("PASS" if not problems else f"{len(problems)} problem(s)")
    sys.exit(1 if problems else 0)
