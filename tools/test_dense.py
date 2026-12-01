"""Плотная кодировка ячеек (RDPCONN_DENSE=1) без второй машины и без буфера Windows.

Проверяется: кодек dense.py, свойства алфавита, обмен кадрами через слот в
памяти, чтение base64 и плотных ячеек одним приёмником, константы gate.
Реальный буфер обмена не трогается: только MemoryClipboard.

Флаг ставится до импорта пакета: config.DENSE читается один раз при импорте.
Скрипт, не pytest.
"""
import os
import random
import sys
import unicodedata

os.environ["RDPCONN_DENSE"] = "1"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import base64  # noqa: E402

from rdpconn import clipboard as cb  # noqa: E402
from rdpconn import config, dense, framing, gate, monitor  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print(f"  {name}: {'OK' if ok else 'FAIL'}" + (f"  {detail}" if detail else ""))
    if not ok:
        fails.append(name)


def rejects(text):
    try:
        dense.decode(text)
    except ValueError:
        return True
    return False


print("=== 1. кодек ===")
check("флаг включён", config.DENSE is True)
check("алфавит 32768 символов", len(dense.ALPHABET) == 32768 and len(set(dense.ALPHABET)) == 32768)
rng = random.Random(7)
bad = []
for size in list(range(0, 80)) + [127, 128, 239, 240, 247, 248, 600, 4096]:
    for raw in (bytes(size), b"\xff" * size, rng.randbytes(size)):
        text = dense.encode(raw)
        if dense.decode(text) != raw or len(text) != dense.chars_for(size):
            bad.append((size, raw[:4]))
check("круг туда-обратно, длины 0..80 и крупные", not bad, str(bad[:3]))
full = bytes(range(247))
check("полный кадр 247 байт даёт 132 символа", len(dense.encode(full)) == 132,
      str(len(dense.encode(full))))
check("пустые байты — один символ", len(dense.encode(b"")) == 1 and dense.decode(dense.encode(b"")) == b"")
check("плотнее base64 в 2.4+ раза на полном кадре",
      len(base64.b64encode(full)) / len(dense.encode(full)) > 2.4)

print("=== 2. отказ на плохом тексте ===")
good = dense.encode(b"hello")
check("пустая строка", rejects(""))
check("ASCII внутри", rejects(good + "A"))
check("чужой символ", rejects(good[:-1] + "\u0416"))
check("группа нулей после маркера", rejects(good + dense.ALPHABET[0]))
check("только нули", rejects(dense.ALPHABET[0] * 3))
check("суррогатная пара", rejects(good + "\U0001F600"))

print("=== 3. свойства алфавита ===")
ranges_ok = all(ord(ch) <= 0xFFFF for ch in dense.ALPHABET)
check("только BMP: одна единица UTF-16", ranges_ok)
check("2 байта на символ в UTF-16",
      all(len(ch.encode("utf-16-le")) == 2 for ch in dense.ALPHABET))
check("нет суррогатов", not any(0xD800 <= ord(ch) <= 0xDFFF for ch in dense.ALPHABET))
check("нет ASCII и разделителей", not any(ord(ch) < 0x80 for ch in dense.ALPHABET))
check("все печатные, не пробельные",
      all(ch.isprintable() and not ch.isspace() for ch in dense.ALPHABET))
check("нет управляющих и комбинирующих",
      not any(unicodedata.category(ch)[0] in "CZM" for ch in dense.ALPHABET))
check("NFC и NFKC не меняют алфавит",
      unicodedata.normalize("NFC", dense.ALPHABET) == dense.ALPHABET
      and unicodedata.normalize("NFKC", dense.ALPHABET) == dense.ALPHABET)
check("кодирование UTF-16 и обратно без потерь",
      dense.ALPHABET.encode("utf-16-le").decode("utf-16-le") == dense.ALPHABET)

print("=== 4. поле ячейки: общие функции ===")
frame = framing.build_frame(config.NOTE, 5, bytes(range(240)))
check("cell_encode в плотном режиме не ASCII", not cb.cell_encode(frame).isascii())
check("cell_decode принимает плотное", cb.cell_decode(cb.cell_encode(frame)) == frame)
check("cell_decode принимает base64", cb.cell_decode(base64.b64encode(frame).decode()) == frame)
config.DENSE = False
try:
    old = cb.cell_encode(frame)
    check("с выключенным флагом cell_encode даёт base64", old.isascii() and cb.cell_decode(old) == frame)
    check("cell_chars как прежде 12+4*ceil(n/3)", cb.cell_chars(frame) == 12 + 4 * ((len(frame) + 2) // 3))
finally:
    config.DENSE = True
check("cell_chars в плотном режиме", cb.cell_chars(frame) == 12 + dense.chars_for(len(frame)))
try:
    cb.cell_decode("!!!!")
    check("плохой base64 — ValueError", False)
except ValueError:
    check("плохой base64 — ValueError", True)

print("=== 5. кадры через слот ===")


def pair():
    cb.MemoryClipboard.reset()
    return (cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="A"),
            cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="B"))


a, b = pair()
a.send(frame)
text = cb.MemoryClipboard().read()
check("кадр прошёл байт-в-байт", b.receive(timeout=0.2) == frame)
field = text.split("|")[1].split(":")[2]
check("в слоте плотная ячейка", not field.isascii() and text.startswith(cb.PREFIX + "|"))
check("слот короче, чем был бы в base64", len(text) < len(base64.b64encode(frame)) / 2.3,
      f"{len(text)} символов")
a.close()
b.close()

print("=== 6. пачка на ступень 96 ячеек ===")
a, b = pair()
frames = [framing.build_frame(config.NOTE, i % 256, bytes((i + j) % 256 for j in range(240)))
          for i in range(96)]
a.send_many(frames, limit=96)
text = cb.MemoryClipboard().read()
check("текст слота не больше ступени", len(text) <= gate.text_limit(96), f"{len(text)} / {gate.text_limit(96)}")
got = []
while True:
    item = b.receive(timeout=0.1)
    if item is None:
        break
    got.append(item)
check("все 96 кадров дошли по порядку", got == frames, f"получено {len(got)}")
a.close()
b.close()

print("=== 7. приёмник читает base64 и плотные ячейки ===")
cb.MemoryClipboard.reset()
b = cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="B")
cb.MemoryClipboard().write(
    cb.PREFIX + "|X:1:" + base64.b64encode(frame).decode("ascii")
    + "|X:2:" + dense.encode(frame))
first = b.receive(timeout=0.2)
second = b.receive(timeout=0.2)
check("смешанная цепочка принята целиком", first == frame and second == frame)
b.close()

print("=== 8. монитор разбирает плотный слот ===")
text = cb.PREFIX + "|X:1:" + dense.encode(frame) + "|X:2:" + dense.encode(b"\x01\x02")
cells = list(monitor._cells(text))
check("две ячейки", len(cells) == 2 and cells[0][3] == frame and cells[1][3] == b"\x01\x02",
      f"{len(cells)}")
check("битая плотная ячейка пропущена", len(list(monitor._cells(
    cb.PREFIX + "|X:1:" + dense.encode(frame)[:-1] + "A|X:2:" + dense.encode(b"ok")))) == 1)

print("=== 9. gate: константы плотного режима ===")
check("ступени 96..544 шаг 14",
      (gate.GATE_CELLS_MIN, gate.GATE_CELLS_STEP, gate.GATE_CELLS_MAX) == (96, 14, 544))
check("приёмник читает не меньше потолка", gate.GATE_RECV_CELLS >= gate.GATE_CELLS_MAX)
check("лестница сходится в максимум",
      (gate.GATE_CELLS_MAX - gate.GATE_CELLS_MIN) % gate.GATE_CELLS_STEP == 0)
check("текст на минимальной ступени 14000", gate.text_limit(gate.GATE_CELLS_MIN) == 14000)
check("текст на максимальной ступени 79333 символа",
      gate.text_limit(gate.GATE_CELLS_MAX) == 79333, str(gate.text_limit(gate.GATE_CELLS_MAX)))
check("текст на максимальной ступени не больше 80000 (граница подтверждения ~85 тыс.)",
      gate.text_limit(gate.GATE_CELLS_MAX) <= 80000)
cost = gate._cell_chars(b"\0" * 247)
check("полная ячейка 144 символа", cost == 144, str(cost))
for cells in range(gate.GATE_CELLS_MIN, gate.GATE_CELLS_MAX + 1, gate.GATE_CELLS_STEP):
    check(f"{cells} полных ячеек влезают в текст ступени",
          cells * cost <= gate.text_limit(cells), f"{cells * cost} / {gate.text_limit(cells)}")
check("порог 96 КиБ, окно 128 КиБ (окно 320 КиБ давало 4 МиБ за 214-354 с)",
      gate.BULK_THRESHOLD == 96 * 1024 and gate._WINDOW == 128 * 1024)
check("порог ниже окна", gate.BULK_THRESHOLD < gate._WINDOW)
check("в плотном режиме файл выключен", gate.BULK_ENABLED is False)
data = gate.DATA_MAX * gate.GATE_CELLS_MAX
check("данных на полный снимок около 125 КБ", 125000 < data < 126000, f"{data} байт")

print()
if fails:
    print("RESULT FAIL:", ", ".join(fails))
    sys.exit(1)
print("RESULT ALL GREEN")
