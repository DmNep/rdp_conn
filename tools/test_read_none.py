"""Номер слота сменился, а текста нет (read-none): тот же номер перечитывается.

Живой замер 30.11.2026: примерно каждое девятое чтение у гостя возвращало None,
после чего гость до 12 с не видел записей хоста. Раньше номер сразу помечался
прочитанным, и повторного чтения не было.
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from rdpconn import clipboard as cb
from rdpconn import framing

failed = 0


def check(name, ok, extra=""):
    global failed
    print(("ok   " if ok else "FAIL ") + name + (" " + extra if extra else ""))
    if not ok:
        failed += 1


class NoneThenText:
    """Слот в памяти, который `nones` чтений подряд отдаёт без текста."""

    def __init__(self):
        self.inner = cb.MemoryClipboard()
        self.nones = 0
        self.reads = 0
        self.last_none = None

    def seq(self):
        return self.inner.seq()

    def read(self):
        self.reads += 1
        if self.nones:
            self.nones -= 1
            self.last_none = "nodata:test"
            return None
        return self.inner.read()

    def write(self, text):
        self.inner.write(text)


frame = framing.ack(7)


def pair():
    """Читатель на капризном слоте и писатель. Сбой включается после создания:
    конструктор читателя сам читает слот."""
    cb.MemoryClipboard.reset()
    writer = cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="B")
    store = NoneThenText()
    reader = cb.ClipboardTransport(store, peer_id="A")
    return writer, reader, store


# 1. Два пустых чтения, потом текст: кадр доходит.
writer, reader, store = pair()
writer.send(frame)
store.nones, store.reads = 2, 0
t0 = time.monotonic()
got = reader.receive(timeout=3.0)
dt = time.monotonic() - t0
check("кадр дошёл после двух пустых чтений", got == frame, f"got={got!r}")
check("прочитано 3 раза", store.reads == 3, f"reads={store.reads}")
check("ждали паузы повторов, а не секунды", 0.25 <= dt < 1.0, f"{dt:.2f} с")
reader.close(); writer.close()

# 2. Номер в паузе повторов не помечен прочитанным.
writer, reader, store = pair()
writer.send(frame)
store.nones, store.reads = 1, 0
seen_before = reader._seen_seq
reader.receive(timeout=0.05)  # одно чтение, потом пауза повтора
check("после первого None номер ещё не принят", reader._seen_seq == seen_before,
      f"seen={reader._seen_seq} before={seen_before}")
check("читали один раз", store.reads == 1, f"reads={store.reads}")
reader.close(); writer.close()

# 3. Слот постоянно пуст: после READ_NONE_TRIES повторов сдаёмся, как раньше.
writer, reader, store = pair()
writer.send(frame)
check("первый кадр прочитан", reader.receive(timeout=1.0) == frame)
writer.send(framing.ack(8))
store.nones, store.reads = 10_000, 0
old_retry = cb.READ_NONE_RETRY_S
cb.READ_NONE_RETRY_S = 0.02
try:
    got = reader.receive(timeout=1.0)
finally:
    cb.READ_NONE_RETRY_S = old_retry
check("кадра нет, пока слот пуст", got is None)
check("повторов не больше предела + первое чтение", store.reads == cb.READ_NONE_TRIES + 1,
      f"reads={store.reads} limit={cb.READ_NONE_TRIES}")
check("после предела номер принят", reader._seen_seq == store.seq(),
      f"seen={reader._seen_seq} seq={store.seq()}")
reader.close(); writer.close()

# 4. Обычный путь без пустых чтений не замедлился.
writer, reader, store = pair()
writer.send(frame)
store.nones, store.reads = 0, 0
t0 = time.monotonic()
got = reader.receive(timeout=2.0)
dt = time.monotonic() - t0
check("без пустых чтений сразу", got == frame and dt < 0.2 and store.reads == 1,
      f"{dt:.3f} с reads={store.reads}")
reader.close(); writer.close()

print("ALL GREEN" if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
