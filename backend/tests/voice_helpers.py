"""Build tiny synthetic WAV recordings for voice tests (a sine tone: no real speech, no PII)."""

from __future__ import annotations

import io
import math
import struct
import wave


def make_wav(seconds: float = 1.0, rate: int = 16000, *, silent: bool = False) -> bytes:
    frames = int(seconds * rate)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        amp = 0 if silent else 8000
        w.writeframes(
            b"".join(
                struct.pack("<h", int(amp * math.sin(2 * math.pi * 440 * i / rate)))
                for i in range(frames)
            )
        )
    return buf.getvalue()
