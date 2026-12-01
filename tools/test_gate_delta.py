"""Дельта-снимок шлюза: без дублей, с откатом к base, когда ACK стоит."""
from __future__ import annotations

import hashlib
import os
import random
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from rdpconn import app, framing, gate
from rdpconn.gate import Pipe


_failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global _failed
    if ok:
        print(f"  {name}: OK  {detail}".rstrip())
    else:
        _failed += 1
        print(f"  {name}: FAIL  {detail}".rstrip())


def _data_items(frames: list[bytes]) -> list[tuple]:
    out = []
    for raw in frames:
        item = gate.unpack(framing.parse_frame(raw).payload)
        assert item is not None
        if item[0] in (gate.OP_DATA, gate.OP_ZDATA):
            out.append(item)
    return out


def _noise(n: int, salt: int = 0) -> bytes:
    out = bytearray()
    i = 0
    while len(out) < n:
        out.extend(hashlib.sha256(f"{salt}:{i}".encode()).digest())
        i += 1
    return bytes(out[:n])


def _fresh_pair(sid: int = 1) -> tuple[Pipe, Pipe]:
    src = Pipe(sid)
    dst = Pipe(sid)
    dst.opened = True
    dst.mode = "connect"
    dst.greeted = True
    return src, dst


def _plain_covered(item: tuple) -> int:
    """Сколько plain-байт несёт кадр (ZDATA считаем по распаковке)."""
    import zlib
    op, _sid, _off, body = item
    return len(zlib.decompress(body)) if op == gate.OP_ZDATA else len(body)


def _simulate(total: int, drop_every: int, ack_lag: int, window: int,
              rewind_s: float, delta: bool) -> tuple[bool, int, int]:
    """Отправитель -> приёмник через «слот» с потерей части записей.

    ack_lag — на сколько раундов ACK опаздывает. Возвращает (данные целы,
    отправлено plain-байт в кадрах, раундов).
    """
    old = (gate.GATE_DELTA, gate._REWIND_S, gate._WINDOW)
    gate.GATE_DELTA, gate._REWIND_S, gate._WINDOW = delta, rewind_s, window
    try:
        payload = _noise(total, salt=total)
        src, dst = _fresh_pair()
        seq = app.SeqCounter(1)
        rseq = app.SeqCounter(1)
        fed = 0
        sent_plain = 0
        acks: list[list[bytes]] = []
        rounds = 0
        while len(dst.to_sock) < total and rounds < 4000:
            rounds += 1
            # pump: подкачка сокета до окна
            while fed < total and len(src.to_peer) < window:
                n = min(8192, total - fed, window - len(src.to_peer))
                src.to_peer.extend(payload[fed:fed + n])
                fed += n
            frames = gate.build_frames({1: src}, seq, drive=False, cells=544,
                                       text_max=10 ** 9)
            for item in _data_items(frames):
                sent_plain += _plain_covered(item)
            # доставка: каждая drop_every-я запись пропадает
            if not (drop_every and rounds % drop_every == 0):
                parsed = [framing.parse_frame(raw) for raw in frames]
                gate.apply_frames({1: dst}, parsed, dial=False, transport=None)
            # ACK приёмника
            back = gate.build_frames({1: dst}, rseq, drive=False, cells=544)
            acks.append(back)
            if len(acks) > ack_lag:
                late = acks.pop(0)
                parsed = [framing.parse_frame(raw) for raw in late]
                gate.apply_frames({1: src}, parsed, dial=True, transport=None)
            if rewind_s and rewind_s < 1.0:
                time.sleep(rewind_s / 4)
        ok = bytes(dst.to_sock) == payload
        return ok, sent_plain, rounds
    finally:
        gate.GATE_DELTA, gate._REWIND_S, gate._WINDOW = old


def main() -> int:
    old_delta = gate.GATE_DELTA
    gate.GATE_DELTA = True
    try:
        print("=== снимок несёт только новое ===")
        seq = app.SeqCounter(1)
        pipe = Pipe(1)
        pipe.to_peer = bytearray(_noise(3000))
        f1 = gate.build_frames({1: pipe}, seq, drive=True, cells=40)
        d1 = _data_items(f1)
        check("первый снимок с offset 0", bool(d1) and d1[0][2] == 0)
        first_end = pipe.offered
        check("offered сдвинут", first_end == 3000, f"offered={first_end}")
        f2 = gate.build_frames({1: pipe}, seq, drive=True, cells=40)
        check("повтор без новых байт: нет DATA", not _data_items(f2))
        pipe.to_peer.extend(_noise(500, salt=1))
        f3 = gate.build_frames({1: pipe}, seq, drive=True, cells=40)
        d3 = _data_items(f3)
        check("новые байты с offset = offered", bool(d3) and d3[0][2] == 3000,
              f"offset={d3[0][2] if d3 else None}")
        check("offered после дописывания", pipe.offered == 3500, f"offered={pipe.offered}")

        print("=== ACK сдвигает base, снимок идёт дальше ===")
        ack_raw = gate._frame(seq, gate.OP_ACK, 1, offset=3000)
        gate.apply_frames({1: pipe}, [framing.parse_frame(ack_raw)], dial=True, transport=None)
        check("ACK сдвинул base", pipe.base == 3000, f"base={pipe.base}")
        check("to_peer сжался", len(pipe.to_peer) == 500, f"len={len(pipe.to_peer)}")
        pipe.to_peer.extend(_noise(200, salt=2))
        f4 = gate.build_frames({1: pipe}, seq, drive=True, cells=40)
        d4 = _data_items(f4)
        check("после ACK продолжает с offered", bool(d4) and d4[0][2] == 3500,
              f"offset={d4[0][2] if d4 else None}")

        print("=== таймер отката ===")
        seq = app.SeqCounter(1)
        pipe = Pipe(2)
        pipe.to_peer = bytearray(_noise(2000, salt=3))
        gate.build_frames({2: pipe}, seq, drive=True, cells=40)
        check("отправлено", pipe.offered == 2000)
        pipe.to_peer.extend(_noise(100, salt=4))
        pipe.advance_at = time.monotonic() - (gate._REWIND_S + 1.0)
        f = gate.build_frames({2: pipe}, seq, drive=True, cells=40)
        d = _data_items(f)
        check("откат: снова с base", bool(d) and d[0][2] == 0,
              f"offset={d[0][2] if d else None}")
        check("откат: offered = конец окна", pipe.offered == 2100, f"offered={pipe.offered}")

        print("=== GATE_DELTA=0: как раньше, всегда от base ===")
        gate.GATE_DELTA = False
        seq = app.SeqCounter(1)
        pipe = Pipe(3)
        pipe.to_peer = bytearray(_noise(1000, salt=5))
        gate.build_frames({3: pipe}, seq, drive=True, cells=40)
        f = gate.build_frames({3: pipe}, seq, drive=True, cells=40)
        d = _data_items(f)
        check("выкл: повтор от base", bool(d) and d[0][2] == 0)
        gate.GATE_DELTA = True

        print("=== сквозной обмен без потерь, ACK опаздывает на 2 раунда ===")
        total = 600_000
        ok_d, sent_d, rounds_d = _simulate(total, 0, 2, 128 * 1024, 3.0, True)
        ok_o, sent_o, rounds_o = _simulate(total, 0, 2, 128 * 1024, 3.0, False)
        check("дельта: данные целы", ok_d, f"rounds={rounds_d}")
        check("раньше: данные целы", ok_o, f"rounds={rounds_o}")
        check("дельта шлёт не больше 1.15x от размера", sent_d <= total * 1.15,
              f"sent={sent_d} total={total} ratio={sent_d / total:.2f}")
        check("дельта шлёт заметно меньше прежнего", sent_d < sent_o * 0.8,
              f"delta={sent_d} old={sent_o}")

        print("=== сквозной обмен с потерей каждой 4-й записи (откат по таймеру) ===")
        ok_l, sent_l, rounds_l = _simulate(300_000, 4, 1, 64 * 1024, 0.05, True)
        check("с потерями: данные целы", ok_l, f"rounds={rounds_l} sent={sent_l}")
    finally:
        gate.GATE_DELTA = old_delta

    if _failed:
        print(f"FAIL {_failed}")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
