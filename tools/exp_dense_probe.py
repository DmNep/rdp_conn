"""Проба плотного алфавита ячейки на живом RDP-буфере (host -> guest).

Вопрос: довозит ли редирект все 32768 символов алфавита dense.py без подмены
и доходят ли целыми реальные плотные снимки. Пишет голый CF_UNICODETEXT
(WindowsClipboard.write()), без протокола, истории и nudge.

Самодостаточна: алфавит и кодек встроены, на госте нужен только старый
rdpconn.clipboard.WindowsClipboard. На хосте сверяется с rdpconn.dense.

Записи (host):
  alphaN    кусок алфавита, 4096 символов подряд, N = 0..7 (весь алфавит)
  dense96   снимок из 96 плотных ячеек по 247 байт (ступень gate MIN)
  dense138  то же на 138 (ступень MAX)
  dense280  то же на 280 (около 40000 символов)
  b64x58    снимок из 58 ячеек base64 (прежняя ступень MAX) для сравнения

Гость сверяет хеш и, для алфавита, находит каждый изменённый символ.

Запуск:
  Гость:  python tools/exp_dense_probe.py guest --duration 600
  Хост:   python tools/exp_dense_probe.py host
  Здесь:  python tools/exp_dense_probe.py local   (оба в одном процессе)

Часы двух машин смещены на постоянную величину: сравнивать виды можно,
абсолютные задержки без калибровки нельзя.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import random
import re
import statistics
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rdpconn import clipboard as cb  # noqa: E402

HEAD = "DNSPRB"
BITS = 15
RANGES = ((0x4E00, 0x9FA5), (0xAC00, 0xD7A3), (0x3400, 0x4DB5))
CHUNK = 4096
FRAME = 247
POLL_S = 0.05


def _alphabet() -> str:
    chars: list[str] = []
    for low, high in RANGES:
        chars.extend(chr(c) for c in range(low, high + 1))
    return "".join(chars[:1 << BITS])


ALPHA = _alphabet()
INDEX = {ch: i for i, ch in enumerate(ALPHA)}


def enc(raw: bytes) -> str:
    nbits = 8 * len(raw) + 1
    pad = (-nbits) % BITS
    value = ((int.from_bytes(raw, "big") << 1) | 1) << pad
    groups = (nbits + pad) // BITS
    return "".join(ALPHA[(value >> (BITS * i)) & 0x7FFF] for i in range(groups - 1, -1, -1))


def dec(text: str) -> bytes:
    value = 0
    for ch in text:
        value = (value << BITS) | INDEX[ch]
    tail = (value & -value).bit_length() - 1
    nbits = len(text) * BITS - tail - 1
    if value == 0 or tail >= BITS or nbits % 8:
        raise ValueError("плохая плотная ячейка")
    return (value >> (tail + 1)).to_bytes(nbits // 8, "big")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def u16(text: str) -> bytes:
    return text.encode("utf-16-le", "surrogatepass")


def snapshot(n_cells: int, dense: bool, rng: random.Random) -> tuple[str, str]:
    """Текст слота из n_cells ячеек и хеш их сырых байт."""
    raws = [b"\x7e" + rng.randbytes(FRAME - 1) for _ in range(n_cells)]
    fields = [enc(r) if dense else base64.b64encode(r).decode("ascii") for r in raws]
    text = "RC" + "".join(f"|A:{i + 1}:{f}" for i, f in enumerate(fields))
    return text, sha(b"".join(raws))


def build(kind: str, k: int, rep: int, t_host: float, rng: random.Random) -> str:
    if kind.startswith("alpha"):
        idx = int(kind[5:])
        body = ALPHA[idx * CHUNK:(idx + 1) * CHUNK]
        digest = sha(u16(body))
    else:
        n = int(re.search(r"(\d+)$", kind).group(1))
        body, digest = snapshot(n, dense=kind.startswith("dense"), rng=rng)
    return f"{HEAD}|{kind}|{k}|{rep}|{t_host:.6f}|{digest}|{body}"


def judge(text: str, t_seen: float) -> dict | None:
    parts = text.split("|", 6)
    if len(parts) != 7 or parts[0] != HEAD:
        return None
    _, kind, k, rep, t_host, digest, body = parts
    rec = {"kind": kind, "k": int(k), "rep": int(rep), "t_host": float(t_host),
           "t_seen": t_seen, "delay_s": round(t_seen - float(t_host), 3),
           "chars": len(body), "bad": []}
    if kind.startswith("alpha"):
        idx = int(kind[5:])
        want = ALPHA[idx * CHUNK:(idx + 1) * CHUNK]
        rec["intact"] = sha(u16(body)) == digest
        if not rec["intact"]:
            if len(body) == len(want):
                rec["bad"] = [(f"U+{ord(w):04X}", f"U+{ord(g):04X}")
                              for w, g in zip(want, body) if w != g][:40]
            else:
                rec["bad"] = [f"длина {len(body)} вместо {len(want)}"]
        return rec
    raws = []
    try:
        for cell in body.split("|")[1:]:
            _who, _num, field = cell.split(":")
            raws.append(base64.b64decode(field, validate=True) if field.isascii() else dec(field))
        rec["intact"] = body.startswith("RC|") and sha(b"".join(raws)) == digest
    except (ValueError, KeyError):
        rec["intact"] = False
    rec["cells"] = len(raws)
    return rec


def host(kinds, reps, gap, seed) -> list[dict]:
    store = cb.WindowsClipboard()
    rng = random.Random(seed)
    plan = [(kind, r) for kind in kinds for r in range(reps)]
    random.Random(seed + 1).shuffle(plan)
    log = []
    for k, (kind, rep) in enumerate(plan):
        t_host = time.time()
        text = build(kind, k, rep, t_host, rng)
        store.write(text)
        print(f">> запись {k}: {kind} повтор {rep}, {len(text)} симв., t_host={t_host:.3f}",
              flush=True)
        log.append({"k": k, "kind": kind, "rep": rep, "t_host": t_host, "chars": len(text)})
        time.sleep(gap)
    return log


def guest(duration, stop=None) -> list[dict]:
    store = cb.WindowsClipboard()
    results: list[dict] = []
    seen: dict[tuple, int] = {}
    last_seq = store.seq()
    deadline = time.time() + duration
    while time.time() < deadline and not (stop and stop.is_set()):
        seq = store.seq()
        if seq != last_seq:
            last_seq = seq
            try:
                text = store.read()
            except cb.ClipboardError as exc:
                print(f"!! буфер занят: {exc}", flush=True)
                time.sleep(POLL_S)
                continue
            rec = judge(text, time.time()) if text else None
            if rec is not None:
                key = (rec["kind"], rec["k"], rec["rep"])
                seen[key] = seen.get(key, 0) + 1
                if seen[key] == 1:
                    results.append(rec)
                    print(f"<< {rec['kind']} k={rec['k']} повтор {rec['rep']}: "
                          f"{rec['delay_s']:.2f} с, {rec['chars']} симв., "
                          f"{'цело' if rec['intact'] else 'НЕ ЦЕЛО ' + str(rec['bad'][:6])}",
                          flush=True)
                else:
                    print(f"<< повторное чтение {key}", flush=True)
        time.sleep(POLL_S)
    return results


def summary(results, log=None) -> None:
    kinds: dict[str, list[dict]] = {}
    for rec in results:
        kinds.setdefault(rec["kind"], []).append(rec)
    print("\nвид       | получено | целых | символов | задержка, медиана | замены (первые)")
    for kind in sorted(kinds):
        recs = kinds[kind]
        expected = sum(1 for e in (log or []) if e["kind"] == kind) or len(recs)
        intact = sum(1 for r in recs if r["intact"])
        bad = [b for r in recs for b in r["bad"]][:6]
        print(f"{kind:<9} | {len(recs):>3} из {expected:<3} | {intact:>5} | "
              f"{recs[0]['chars']:>8} | {statistics.median(r['delay_s'] for r in recs):>6.2f} с "
              f"| {bad}")
    if log:
        missing = [e for e in log
                   if not any(r["k"] == e["k"] for r in results)]
        print(f"не получено записей: {len(missing)}", [(e["kind"], e["rep"]) for e in missing][:10])


def save(role, payload) -> str:
    path = os.path.join(os.environ.get("TEMP", "."), f"rdpconn-dense-probe-{role}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    return path


def kinds_for(args) -> list[str]:
    if args.kinds:
        return args.kinds.split(",")
    return [f"alpha{i}" for i in range(len(ALPHA) // CHUNK)] + ["dense96", "dense138", "dense280", "b64x58"]


def selfcheck() -> None:
    try:
        from rdpconn import dense
    except ImportError:
        return
    assert dense.ALPHABET == ALPHA, "алфавит пробы расходится с rdpconn.dense"
    sample = random.Random(1).randbytes(FRAME)
    assert dense.encode(sample) == enc(sample) and dec(enc(sample)) == sample
    print(">> алфавит пробы совпадает с rdpconn.dense", flush=True)


def main() -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="role", required=True)
    for name in ("local", "host", "guest"):
        q = sub.add_parser(name)
        if name != "guest":
            q.add_argument("--kinds", default="")
            q.add_argument("--reps", type=int, default=2)
            q.add_argument("--gap", type=float, default=8.0)
            q.add_argument("--seed", type=int, default=20261130)
        if name != "host":
            q.add_argument("--duration", type=float, default=600.0)
        if name == "local":
            q.add_argument("--tail", type=float, default=3.0)
    args = p.parse_args()
    selfcheck()
    if args.role == "guest":
        print(f">> гость слушает буфер {args.duration:g} с", flush=True)
        results = guest(args.duration)
        summary(results)
        print(f"\nJSON: {save('guest', {'results': results})}")
        return 0
    if args.role == "host":
        log = host(kinds_for(args), args.reps, args.gap, args.seed)
        print(f"\nJSON: {save('host', {'log': log})}")
        return 0
    results: list[dict] = []
    stop = threading.Event()
    reader = threading.Thread(target=lambda: results.extend(guest(args.duration, stop)), daemon=True)
    reader.start()
    log = host(kinds_for(args), args.reps, args.gap, args.seed)
    time.sleep(args.tail)
    stop.set()
    reader.join(timeout=5)
    summary(results, log)
    print(f"\nJSON: {save('local', {'log': log, 'results': results})}")
    return 0 if results and all(r["intact"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
