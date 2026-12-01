"""Потолок снимка без буфера: ступени, потеря, вторая потеря, пауза.

Ступени берутся из GATE_CELLS_* — тот же тест работает в обычном и плотном
режиме (RDPCONN_DENSE=1).

Ceiling() здесь без peer_id (как и было до кэша потолка, docs/roadmap.md
пункт 4) — а значит, без изоляции он читал бы и писал бы общий файл
%TEMP%\\rdpconn-ceiling\\no-peer-id.json: собственный прошлый прогон этого
же скрипта («выше MAX не поднимается» поднимает потолок до MAX и сохраняет
его) иначе ломал бы следующий запуск, стартуя не с MIN, а с MAX — ровно так
один раз и сломалось при живой проверке 27.11.2026. Подменяем каталог
кэша на временный на время теста.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rdpconn import gate  # noqa: E402
from rdpconn.gate import (  # noqa: E402
    GATE_CELLS_MAX,
    GATE_CELLS_MIN,
    GATE_CELLS_STEP,
    GATE_TEXT_MIN,
    Ceiling,
    text_limit,
)

gate._CEILING_DIR = tempfile.mkdtemp(prefix="rdpconn_test_ceiling_cache_")

MIN = GATE_CELLS_MIN
STEP = GATE_CELLS_STEP
MAX = GATE_CELLS_MAX


class Pipe:
    def __init__(self, sid: int, base: int, offered: int) -> None:
        self.sid = sid
        self.base = base
        self.offered = offered
        self.to_peer = b""


class Transport:
    def __init__(self) -> None:
        self.on_nudge = None


def main() -> int:
    failed = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal failed
        if not ok:
            failed += 1
        print(("OK  " if ok else "FAIL ") + name + (f"  {detail}" if detail and not ok else ""))

    check(f"{MIN} ячеек — базовый лимит", text_limit(MIN) == GATE_TEXT_MIN)
    check(f"{MIN + STEP} ячеек больше {MIN}", text_limit(MIN + STEP) > text_limit(MIN))
    check("символы растут ровно с ячейками",
          text_limit(MIN + STEP) == GATE_TEXT_MIN * (MIN + STEP) // MIN)

    ceiling = Ceiling()
    pipe = Pipe(1, 0, 100)
    pipes = {1: pipe}
    transport = Transport()
    ceiling.arm(pipes, transport)
    check("полный снимок ждёт подтверждения", ceiling.armed)
    ceiling.observe(pipes)
    check("без повтора потеря не считается", ceiling.armed and ceiling.cells == MIN)
    pipe.base = 100
    ceiling.observe(pipes)
    check(f"подтверждение поднимает на {STEP}", ceiling.cells == MIN + STEP, str(ceiling.cells))

    late = Pipe(1, 0, 50)
    ceiling.arm({1: late}, transport)
    transport.on_nudge()
    ceiling.observe({1: late})
    check("сам повтор потерей не считается", ceiling.armed and ceiling.cells == MIN + STEP,
          str(ceiling.cells))
    late.base = 50
    ceiling.observe({1: late})
    check("подтверждение после повтора поднимает", ceiling.cells == MIN + 2 * STEP,
          str(ceiling.cells))

    ceiling.cells = MIN + STEP
    ceiling.arm({1: Pipe(1, 0, 50)}, transport)
    ceiling.nudge_at = time.monotonic() - gate._NUDGE_GRACE_S
    ceiling.heard = 1  # после повтора собеседник ответил, а подтверждение стоит
    ceiling.observe({1: Pipe(1, 0, 50)})
    check(f"ответил после повтора, подтверждения нет — минус {STEP}",
          ceiling.cells == MIN, str(ceiling.cells))
    check("на минимуме подъём закрыт", ceiling.allow is False)

    # Три ступени над минимумом — как раньше 58 при MIN=40, STEP=6.
    high = MIN + 3 * STEP
    mid = MIN + 2 * STEP
    low = MIN + STEP

    ceiling.allow = True
    ceiling.cells = high
    ceiling.arm({1: Pipe(1, 0, 10)}, transport)
    ceiling.nudge_at = time.monotonic() - gate._NUDGE_GRACE_S
    ceiling.heard = 1
    ceiling.observe({1: Pipe(1, 0, 10)})
    check(f"первая потеря с {high} на {mid}", ceiling.cells == mid, str(ceiling.cells))
    ceiling.arm({1: Pipe(1, 0, 10)}, transport)
    ceiling.nudge_at = time.monotonic() - gate._NUDGE_GRACE_S
    ceiling.heard = 1
    ceiling.observe({1: Pipe(1, 0, 10)})
    check(f"вторая потеря подряд — ещё ступень {mid} на {low}, не минимум",
          ceiling.cells == low and ceiling.allow, str(ceiling.cells))
    ceiling.arm({1: Pipe(1, 0, 10)}, transport)
    ceiling.nudge_at = time.monotonic() - gate._NUDGE_GRACE_S
    ceiling.heard = 1
    ceiling.observe({1: Pipe(1, 0, 10)})
    check("потеря, доведшая до минимума, закрывает подъём",
          ceiling.cells == MIN and ceiling.allow is False, str(ceiling.cells))

    # --- медленно не равно потеряно ---
    ceiling.clear()
    ceiling.allow = True
    ceiling.cells = mid

    slow = Pipe(1, 0, 50)
    ceiling.arm({1: slow}, transport)
    transport.on_nudge()
    ceiling.nudge_at = time.monotonic() - gate._NUDGE_GRACE_S - 1
    ceiling.observe({1: slow})
    check("повтор был, ответа нет, тишина ещё короткая — не потеря",
          ceiling.cells == mid and ceiling.armed, str(ceiling.cells))

    ceiling.note_peer()
    slow.base = 20
    ceiling.observe({1: slow})
    check("подтверждение сдвинулось — собеседник данные видит, не потеря",
          ceiling.cells == mid and ceiling.armed, str(ceiling.cells))
    slow.base = 50
    ceiling.observe({1: slow})
    check("дошло до конца вовремя — поднимает", ceiling.cells == high, str(ceiling.cells))

    # --- медленное подтверждение между двумя потерями не сводит к минимуму ---
    ceiling.clear()
    ceiling.allow = True
    ceiling.cells = high
    ceiling.arm({1: Pipe(1, 0, 10)}, transport)
    ceiling.nudge_at = time.monotonic() - gate._NUDGE_GRACE_S
    ceiling.heard = 1
    ceiling.observe({1: Pipe(1, 0, 10)})
    check(f"потеря {high} -> {mid}", ceiling.cells == mid, str(ceiling.cells))
    held = Pipe(1, 0, 10)
    ceiling.arm({1: held}, transport)
    ceiling.armed_at = time.monotonic() - gate._SLOW_S - 1
    held.base = 10
    ceiling.observe({1: held})
    check(f"медленное подтверждение держит {mid}",
          ceiling.cells == mid)
    ceiling.arm({1: Pipe(1, 0, 10)}, transport)
    ceiling.nudge_at = time.monotonic() - gate._NUDGE_GRACE_S
    ceiling.heard = 1
    ceiling.observe({1: Pipe(1, 0, 10)})
    check("потеря после медленного подтверждения — ступень, не минимум",
          ceiling.cells == low and ceiling.allow, str(ceiling.cells))

    ceiling.clear()
    ceiling.cells = mid
    tardy = Pipe(1, 0, 50)
    ceiling.arm({1: tardy}, transport)
    ceiling.armed_at = time.monotonic() - gate._SLOW_S - 1
    tardy.base = 50
    ceiling.observe({1: tardy})
    check("подтверждение позже срока — потолок держим, не растёт и не падает",
          ceiling.cells == mid and not ceiling.armed, str(ceiling.cells))

    ceiling.clear()
    ceiling.cells = mid
    mute = Pipe(1, 0, 50)
    ceiling.arm({1: mute}, transport)
    ceiling.armed_at = time.monotonic() - gate._SILENCE_LOSS_S + 3
    ceiling.observe({1: mute})
    check("тишина короче порога — не потеря", ceiling.cells == mid and ceiling.armed)
    ceiling.armed_at = time.monotonic() - gate._SILENCE_LOSS_S - 1
    ceiling.observe({1: mute})
    check("ни кадра дольше порога — потеря", ceiling.cells == low,
          str(ceiling.cells))

    ceiling.clear()
    ceiling.cells = mid
    chatty = Pipe(1, 0, 50)
    ceiling.arm({1: chatty}, transport)
    ceiling.note_peer()  # собеседник жив: кадр пришёл до повтора
    ceiling.armed_at = time.monotonic() - gate._SILENCE_LOSS_S - 1
    ceiling.observe({1: chatty})
    check("собеседник жив, повтора ещё не было — тишиной не считается",
          ceiling.cells == mid, str(ceiling.cells))

    ceiling.clear()
    rep = Pipe(1, 0, 50)
    ceiling.arm({1: rep}, transport)
    first_at = ceiling.armed_at
    time.sleep(0.01)
    ceiling.arm({1: rep}, transport)
    check("тот же снимок снова — срок ожидания не обнуляется", ceiling.armed_at == first_at)
    rep.offered = 60
    time.sleep(0.01)
    ceiling.arm({1: rep}, transport)
    check("новые байты — срок отсчитывается заново", ceiling.armed_at > first_at)
    ceiling.clear()

    ceiling.allow = True
    ceiling.cells = MIN
    for _ in range((MAX - MIN) // STEP + 2):
        pending = Pipe(1, 0, 20)
        ceiling.arm({1: pending}, transport)
        pending.base = 20
        ceiling.observe({1: pending})
    check(f"выше {MAX} не поднимается", ceiling.cells == MAX, str(ceiling.cells))

    ceiling.allow = False
    ceiling.armed = False
    ceiling.quiet_since = time.monotonic() - 3
    ceiling.observe({})
    check("после паузы лестницу можно снова", ceiling.allow is True)

    print("RESULT", "FAIL" if failed else "ALL GREEN")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(gate._CEILING_DIR, ignore_errors=True)
    sys.exit(code)
