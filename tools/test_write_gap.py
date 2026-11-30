"""Охранный интервал между своими записями в живой буфер (WRITE_GAP_S).

Редирект не объявляет запись, сделанную скоро после предыдущей своей, поэтому
транспорт на настоящем буфере выжидает WRITE_GAP_S. В памяти и в файле не ждёт.
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from rdpconn import clipboard as cb

failed = 0


def check(name, ok, extra=""):
    global failed
    print(("ok   " if ok else "FAIL ") + name + (" " + extra if extra else ""))
    if not ok:
        failed += 1


def waited(transport) -> float:
    t0 = time.monotonic()
    transport._respect_write_gap()
    return time.monotonic() - t0


# Память: ждать нечего, даже если «писали только что».
mem = cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="A")
mem._last_write_at = time.monotonic()
check("память не ждёт", waited(mem) < 0.05)

# Подмена класса живого буфера: isinstance принимает хранилище в памяти.
real = cb.WindowsClipboard
cb.WindowsClipboard = cb.MemoryClipboard
try:
    cb.WRITE_GAP_S = 0.3
    t = cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="A")
    check("первая запись без ожидания", waited(t) < 0.05)

    t._last_write_at = time.monotonic()
    w = waited(t)
    check("сразу после записи ждёт почти весь интервал", 0.2 <= w <= 0.5, f"{w:.3f}")

    t._last_write_at = time.monotonic() - 0.1
    w = waited(t)
    check("ждёт только остаток", 0.1 <= w <= 0.35, f"{w:.3f}")

    t._last_write_at = time.monotonic() - 1.0
    check("интервал уже прошёл", waited(t) < 0.05)

    # Две записи подряд через публикацию: вторая отстоит не меньше интервала.
    cb.WRITE_GAP_S = 0.3
    a = cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="A")
    stamps = []
    orig = a._store.write

    def spy(text):
        stamps.append(time.monotonic())
        orig(text)

    a._store.write = spy
    a.send(b"one")
    a.send(b"two")
    check("записи сделаны", len(stamps) >= 2, str(len(stamps)))
    if len(stamps) >= 2:
        gap = min(b - a_ for a_, b in zip(stamps, stamps[1:]))
        check("пауза между записями не меньше интервала", gap >= 0.27, f"{gap:.3f}")
finally:
    cb.WindowsClipboard = real
    cb.WRITE_GAP_S = 0.85

check("по умолчанию 0.85 с", cb.WRITE_GAP_S == 0.85)

# Повтор не раньше типичного ACK собеседника: он сам ждёт WRITE_GAP_S.
check("повтор позже ACK с запасом", cb.nudge_delay() >= cb.WRITE_GAP_S + cb.NUDGE_ACK_MARGIN_S - 1e-9,
      f"{cb.nudge_delay():.2f}")
check("повтор не раньше 1.4 с", cb.nudge_delay() >= 1.4, f"{cb.nudge_delay():.2f}")
saved = cb.NUDGE_AFTER_S
cb.NUDGE_AFTER_S = 3.0
try:
    check("длинный подобранный повтор не сокращается", cb.nudge_delay() == 3.0)
finally:
    cb.NUDGE_AFTER_S = saved
print("ALL GREEN" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
