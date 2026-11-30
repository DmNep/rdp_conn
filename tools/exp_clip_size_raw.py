"""Замер: как буфер обмена Windows доставляет текст разного размера, без протокола.

Вопрос: режет ли редирект буфера RDP один большой текст на записи, и на каком
размере это начинается. Инструмент пишет в буфер голый CF_UNICODETEXT
(`WindowsClipboard.write()`, без `_publish_many()`, истории, nudge и busy),
а гость фиксирует каждое новое содержимое: пришло ли оно целиком и через
сколько секунд после записи.

Текст похож на наш: символы из base64-алфавита, случайные, поэтому сжатие
RDP (MPPC) работает на нём как на наших ячейках, а не как на повторе.

Роли:
  host   пишет тексты размером SIZES (в символах), по REPS раз каждый, в
         случайном порядке, с паузой GAP_S между записями.
  guest  поллит буфер и на каждое новое содержимое пишет задержку и целостность.
  local  обе роли в одном процессе на этой машине: проверка инструмента,
         без RDP. Задержки около нуля, все записи целы.

Запуск:
  python tools/exp_clip_size_raw.py local
  Гость (B):  python tools/exp_clip_size_raw.py guest --duration 600
  Хост (A):   python tools/exp_clip_size_raw.py host

Часы: каждая сторона берёт time.time(). Между машинами есть постоянное
смещение часов. Оно одинаково для всех размеров, поэтому сравнивать размеры
можно, а абсолютные задержки без калибровки смещения нельзя.

Результат: JSON в TEMP (rdpconn-clip-size-<role>.json) и таблица в консоли.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import statistics
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rdpconn import clipboard as cb

HEAD = "CLIPSZ"
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"

# Символы текста, не байты. UTF-16 даёт 2 байта на символ плюс нулевой терминатор.
SIZES = (1024, 4096, 8000, 8192, 12000, 13394, 16000, 16384, 20000, 24000, 32768, 40000)
REPS = 3
GAP_S = 12.0
POLL_S = 0.05


def _filler(n: int, rng: random.Random) -> str:
    return "".join(rng.choice(ALPHABET) for _ in range(n))


def build(chars: int, k: int, rep: int, t_host: float, rng: random.Random) -> str:
    """Текст ровно из `chars` символов: заголовок, затем случайный хвост.

    В заголовке хеш хвоста. Гость сверяет и длину, и хеш, поэтому обрезанная
    или склеенная запись не пройдёт проверку.
    """
    probe = f"{HEAD}|{k}|{rep}|{chars}|{t_host:.6f}|{'0' * 16}|"
    filler_len = chars - len(probe)
    filler = _filler(filler_len, rng)
    digest = hashlib.sha256(filler.encode("ascii")).hexdigest()[:16]
    text = f"{HEAD}|{k}|{rep}|{chars}|{t_host:.6f}|{digest}|{filler}"
    assert len(text) == chars, (len(text), chars)
    return text


def judge(text: str, t_seen: float) -> dict | None:
    parts = text.split("|", 6)
    if len(parts) != 7 or parts[0] != HEAD:
        return None
    _, k, rep, chars, t_host, digest, filler = parts
    intact = (
        len(text) == int(chars)
        and hashlib.sha256(filler.encode("ascii", errors="replace")).hexdigest()[:16] == digest
    )
    return {
        "k": int(k),
        "rep": int(rep),
        "chars": int(chars),
        "utf16_bytes": 2 * len(text) + 2,
        "got_chars": len(text),
        "t_host": float(t_host),
        "t_seen": t_seen,
        "delay_s": round(t_seen - float(t_host), 3),
        "intact": intact,
    }


def host(sizes, reps, gap, seed) -> list[dict]:
    store = cb.WindowsClipboard()
    rng = random.Random(seed)
    plan = [(c, r) for c in sizes for r in range(reps)]
    random.Random(seed + 1).shuffle(plan)
    log = []
    for k, (chars, rep) in enumerate(plan):
        t_host = time.time()
        store.write(build(chars, k, rep, t_host, rng))
        print(f">> запись {k}: {chars} симв. ({2 * chars + 2} байт UTF-16), повтор {rep}, "
              f"t_host={t_host:.3f}", flush=True)
        log.append({"k": k, "chars": chars, "rep": rep, "t_host": t_host})
        time.sleep(gap)
    return log


def guest(duration: float, poll: float, stop: threading.Event | None = None) -> list[dict]:
    store = cb.WindowsClipboard()
    results: list[dict] = []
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
                time.sleep(poll)
                continue
            if text:
                rec = judge(text, time.time())
                if rec is not None:
                    results.append(rec)
                    print(f"<< k={rec['k']} {rec['chars']} симв. повтор {rec['rep']}: "
                          f"задержка {rec['delay_s']:.2f} с, "
                          f"{'цело' if rec['intact'] else 'НЕ ЦЕЛО ('+str(rec['got_chars'])+')'}",
                          flush=True)
        time.sleep(poll)
    return results


def summary(results: list[dict], log: list[dict] | None = None) -> None:
    by_size: dict[int, list[dict]] = {}
    for rec in results:
        by_size.setdefault(rec["chars"], []).append(rec)
    print("\nсимволы | байт UTF-16 | получено | целых | задержка, медиана | задержка, все")
    for chars in sorted(by_size):
        recs = by_size[chars]
        delays = [r["delay_s"] for r in recs]
        intact = sum(1 for r in recs if r["intact"])
        expected = sum(1 for e in (log or []) if e["chars"] == chars) or len(recs)
        print(f"{chars:>7} | {2 * chars + 2:>11} | {len(recs):>3} из {expected:<3} | "
              f"{intact:>5} | {statistics.median(delays):>6.2f} с | "
              f"{', '.join(f'{d:.2f}' for d in delays)}")


def save(role: str, payload) -> str:
    path = os.path.join(os.environ.get("TEMP", "."), f"rdpconn-clip-size-{role}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    return path


def cmd_local(args) -> int:
    sizes = tuple(int(s) for s in args.sizes.split(",")) if args.sizes else SIZES
    results: list[dict] = []
    stop = threading.Event()
    reader = threading.Thread(target=lambda: results.extend(
        guest(duration=args.duration, poll=POLL_S, stop=stop)), daemon=True)
    reader.start()
    log = host(sizes, args.reps, args.gap, args.seed)
    time.sleep(args.tail)
    stop.set()
    reader.join(timeout=5)
    summary(results, log)
    print(f"\nJSON: {save('local', {'log': log, 'results': results})}")
    return 0 if results and all(r["intact"] for r in results) else 1


def cmd_host(args) -> int:
    sizes = tuple(int(s) for s in args.sizes.split(",")) if args.sizes else SIZES
    log = host(sizes, args.reps, args.gap, args.seed)
    print(f"\nJSON: {save('host', {'log': log})}")
    print("Гость должен работать с --duration не меньше этой длины плюс хвост.")
    return 0


def cmd_guest(args) -> int:
    print(f">> гость слушает буфер {args.duration:g} с", flush=True)
    results = guest(args.duration, POLL_S)
    summary(results)
    print(f"\nJSON: {save('guest', {'results': results})}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="role", required=True)

    def common(q):
        q.add_argument("--sizes", default="", help="через запятую, символы; по умолчанию SIZES")
        q.add_argument("--reps", type=int, default=REPS)
        q.add_argument("--gap", type=float, default=GAP_S)
        q.add_argument("--seed", type=int, default=20261130)

    q = sub.add_parser("local")
    common(q)
    q.add_argument("--duration", type=float, default=600.0)
    q.add_argument("--tail", type=float, default=5.0)

    q = sub.add_parser("host")
    common(q)

    q = sub.add_parser("guest")
    q.add_argument("--duration", type=float, default=600.0)

    args = p.parse_args()
    if args.role == "local":
        return cmd_local(args)
    if args.role == "host":
        return cmd_host(args)
    return cmd_guest(args)


if __name__ == "__main__":
    raise SystemExit(main())
