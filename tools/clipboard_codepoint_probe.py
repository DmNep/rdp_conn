"""Какие код-юниты CF_UNICODETEXT переживают запись/чтение на этой машине.

Нижняя граница для любого плотного алфавита (base65536 и т.п.), которым можно
было бы заменить base64 в clipboard.py ("Отсюда base64 в маркере" — комментарий
у WindowsClipboard). Если код-юнит не переживает голый Win32 API на одной
машине, через RDP-редирект он тем более не доедет — значит проверять его там
не нужно.

Это НЕ проверка через редирект: пишем и читаем своим же процессом, без второй
машины. Реальный редирект может оказаться строже (нормализация, промежуточные
приложения) — это отдельный шаг по образцу clipboard_alphabet_probe.py, только
над алфавитом, который здесь признан безопасным локально.

Слот один, как и у clipboard_alphabet_probe.py: tx/rx/gate/coder в это время
не запускают.
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rdpconn.clipboard import ClipboardError, WindowsClipboard  # noqa: E402

SURROGATE_LOW = 0xD800
SURROGATE_HIGH = 0xDFFF
CHUNK = 512  # код-юнитов за одну запись — реже дёргать SetClipboardData
SETTLE_S = 0.02


def candidate_code_points():
    for code in range(0x0000, 0x10000):
        if SURROGATE_LOW <= code <= SURROGATE_HIGH:
            continue  # одиночный суррогат — не валидный скаляр UTF-16, не тестируем
        yield code


def chunked(codes, size):
    block: list[int] = []
    for code in codes:
        block.append(code)
        if len(block) == size:
            yield block
            block = []
    if block:
        yield block


def round_trip(store: WindowsClipboard, text: str) -> tuple[bool, str]:
    try:
        store.write(text)
    except (ValueError, UnicodeEncodeError) as exc:
        return False, f"encode: {exc}"
    time.sleep(SETTLE_S)
    try:
        got = store.read()
    except ClipboardError as exc:
        return False, f"read: {exc}"
    if got == text:
        return True, ""
    shown = got if got is None else repr(got[:40])
    return False, f"пришло {shown}"


def probe_block(store: WindowsClipboard, codes: list[int]) -> dict[int, str]:
    text = "".join(chr(code) for code in codes)
    ok, reason = round_trip(store, text)
    if ok:
        return {}
    # Чанк разошёлся целиком — разбираем по одному коду, чтобы понять, какие именно.
    bad: dict[int, str] = {}
    for code in codes:
        ok_one, reason_one = round_trip(store, chr(code))
        if not ok_one:
            bad[code] = reason_one
    return bad


def main() -> int:
    store = WindowsClipboard()
    bad: dict[int, str] = {}
    total = 0
    for block in chunked(candidate_code_points(), CHUNK):
        total += len(block)
        bad.update(probe_block(store, block))
        print(f"проверено {total} код-юнитов, сломано {len(bad)}", flush=True)

    safe = total - len(bad)
    print()
    print(f"ВСЕГО проверено (без суррогат): {total}")
    print(f"ЦЕЛЫ: {safe}")
    print(f"СЛОМАНО: {len(bad)}")
    if bad:
        print("\nсломанные код-юниты:")
        for code, reason in sorted(bad.items()):
            print(f"  U+{code:04X}  {reason}")
    if safe:
        bits = math.log2(safe)
        print(f"\nтеоретическая плотность безопасного алфавита: "
              f"log2({safe}) = {bits:.2f} бит/код-юнит "
              f"(base64 даёт 6.00 бит/символ, но на вдвое дороже хранимый код-юнит)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
