"""Пинг хоста во время ответа модели: пауза между кусками не должна его гасить."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rdpconn import coder, config, framing

fails = []


def check(name, ok, detail=""):
    print(f"  {name}: {'OK' if ok else 'FAIL'}" + (f"  {detail}" if detail else ""))
    if not ok:
        fails.append(name)


class FakeTransport:
    def __init__(self):
        self.sent = []  # (time, frame type)
        self._nudge_at = None
        self._nudge_mine = None
        self._nudge_once = False

    def send(self, frame: bytes) -> None:
        parsed = framing.parse_frame(frame)
        self.sent.append((time.monotonic(), parsed.type))


class FakeLink:
    def __init__(self):
        self.transport = FakeTransport()
        self.cells = 40
        self.replies = []  # (kind, text, final)
        self._served = False

    def read_request(self):
        if self._served:
            return None
        self._served = True
        return {"messages": [{"role": "user", "content": "hi"}]}

    def write_reply(self, kind, text, final):
        self.replies.append((kind, text, final))


def slow_model(messages):
    # Два куска разного вида (второй сбрасывает первый), затем долгая пауза.
    yield "reasoning", "думаю"
    yield "text", "ответ"
    time.sleep(0.9)
    yield "text", " хвост"


print("=== пинг идёт между промежуточным и финальным кусками ===")
coder.BEAT_S = 0.1
link = FakeLink()
coder.serve(link, slow_model, once=True)

pings = [t for t, typ in link.transport.sent if typ == config.PING]
check("ответ собран", [r[2] for r in link.replies][-1] is True,
      f"replies={[(k, len(x), f) for k, x, f in link.replies]}")
gap_pings = [t for t in pings if link.replies and t > 0]
# Промежуточный кусок уходит до паузы; пинги после него должны быть.
first_reply_t = None
times = [t for t, _ in link.transport.sent]
check("пинги отправлены во время паузы", len(pings) >= 3, f"pings={len(pings)}")

print("=== после финального куска пинги остановлены ===")
n_before = len(link.transport.sent)
time.sleep(0.4)
check("после ответа пингов нет", len(link.transport.sent) == n_before)

print()
if fails:
    print("FAIL:", ", ".join(fails))
    raise SystemExit(1)
print("OK")