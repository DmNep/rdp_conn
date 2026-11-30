"""Плотный алфавит ячейки: 15 бит на символ вместо 6 у base64.

Опытный вариант. Включается RDPCONN_DENSE=1 (config.DENSE), по умолчанию
выключен. Это смена кодировки третьего поля ячейки `id:номер:<поле>`, а не
сжатие: префикс `RC`, разделители `|` и `:` и сам кадр не меняются.

Алфавит — 32768 символов из BMP, каждый в UTF-16 это одна единица (2 байта),
без суррогатных пар. Взяты ранние, давно закреплённые диапазоны, которые не
сворачиваются при нормализации: унифицированные иероглифы CJK, слоги хангыля
и расширение A. Управляющих, пробельных и комбинирующих символов нет. Это
не настоящая base65536: та берёт 16 бит и часть символов из астральных
плоскостей (4 байта в UTF-16), здесь 15 бит и только BMP.

Выигрыш по данным: 15 бит на 2 байта провода против 6 бит у base64, то есть
в 2.5 раза больше полезных байт на тот же объём текста слота. Какие из этих
символов редирект довозит без подмены, проверяется на живом стенде
(tools/clipboard_alphabet_probe.py, docs/protocol.md 14).

Длина. Данные кладутся в поток бит, за ними один бит 1 и нули до кратного 15.
Приёмник отбрасывает хвост нулей и этот бит, поэтому длина не пишется в
ячейку, а лишняя ячейка не получает хвостового байта.
"""

from __future__ import annotations

BITS = 15

# Порядок диапазонов значим: он часть формата. Первые 32768 символов в этом
# порядке и есть алфавит. Расширение A берётся не целиком, а только недостающей
# частью, поэтому в нём используется лишь начало.
_RANGES = (
    (0x4E00, 0x9FA5),
    (0xAC00, 0xD7A3),
    (0x3400, 0x4DB5),
)


def _alphabet() -> str:
    chars: list[str] = []
    for low, high in _RANGES:
        chars.extend(chr(code) for code in range(low, high + 1))
    return "".join(chars[:1 << BITS])


ALPHABET = _alphabet()
_INDEX = {char: index for index, char in enumerate(ALPHABET)}
_MASK = (1 << BITS) - 1

assert len(ALPHABET) == 1 << BITS, "алфавит обязан вмещать ровно 15 бит"
assert len(_INDEX) == 1 << BITS, "в алфавите нет повторов"


def chars_for(size: int) -> int:
    """Сколько символов займут size байт. Совпадает с len(encode(raw))."""
    return (8 * size + 1 + BITS - 1) // BITS


def encode(raw: bytes) -> str:
    """Байты -> строка из алфавита. Пустые байты дают один символ."""
    nbits = 8 * len(raw) + 1
    pad = (-nbits) % BITS
    value = ((int.from_bytes(raw, "big") << 1) | 1) << pad
    groups = (nbits + pad) // BITS
    return "".join(
        ALPHABET[(value >> (BITS * i)) & _MASK]
        for i in range(groups - 1, -1, -1)
    )


def decode(text: str) -> bytes:
    """Строка из алфавита -> байты. Любое отклонение даёт ValueError.

    Принимается только то, что выдаёт encode(): чужой символ, пустая строка,
    нет бита-маркера или хвост длиннее допустимого — отказ, а не угадывание.
    Так побитая в редиректе ячейка не превратится в другой, но правдоподобный
    кадр: дальше всё равно стоит CRC кадра, но цепочку не стоит кормить мусором.
    """
    if not text:
        raise ValueError("пустая плотная ячейка")
    value = 0
    for char in text:
        index = _INDEX.get(char)
        if index is None:
            raise ValueError(f"символ U+{ord(char):04X} вне плотного алфавита")
        value = (value << BITS) | index
    if value == 0:
        raise ValueError("в плотной ячейке нет бита-маркера")
    tail = (value & -value).bit_length() - 1
    if tail >= BITS:
        raise ValueError("лишняя группа нулей после маркера")
    nbits = len(text) * BITS - tail - 1
    if nbits % 8:
        raise ValueError("число бит не кратно байту")
    return (value >> (tail + 1)).to_bytes(nbits // 8, "big")
