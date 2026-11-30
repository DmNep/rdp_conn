"""Изолированный эксперимент, шаг 4 (fileshake_confirmation_win32_tracing_28nov.md,
28.11.2026): сравнить byte-в-byte запись ТОЙ ЖЕ строки формата
`RC|A:N:base64|...`, которую реально публикует `ClipboardTransport.send()`,
но через САМЫЙ ПРОСТОЙ путь записи (`WindowsClipboard().write()` напрямую,
без `_publish_many()`/истории/nudge/busy-детекции). Если раздобытая этим
путём строка долетает так же надёжно, как произвольный ASCII в прошлых
прогонах (8-16с) — дело не в формате `RC|...` самом по себе, а в
сопутствующей логике `_publish_many()`. Если НЕ долетает — дело в самой
строке (длина/base64/символ `|`).

Три роли, один процесс за раз:

  capture   (хост): один раз вызывает transport.send() на РЕАЛЬНОМ канале,
            тут же читает получившуюся строку сырым Win32-чтением и
            сохраняет её в файл — не выдумывая формат, а взяв настоящий.
  raw-send  (хост): читает сохранённую строку, ждёт --delay секунд, потом
            кладёт её в буфер ОДНИМ сырым WindowsClipboard.write() — без
            транспорта, без фоновых потоков, без истории.
  wait      (гость): поллит СВОЙ буфер (как offer-роль в
            exp_ole_offer_then_text.py, но ждёт текст, не ждёт отсутствия
            текста) — печатает, когда и что именно появилось.

Хост (A): python tools/exp_rdp1_raw_compare.py capture --peer-id A --slot win
          python tools/exp_rdp1_raw_compare.py raw-send --delay 5
Гость (B): python tools/exp_rdp1_raw_compare.py wait --duration 90
"""
import argparse
import ctypes
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rdpconn import app, clipboard as cb, config, framing

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
CF_UNICODETEXT = 13
user32.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
user32.IsClipboardFormatAvailable.restype = ctypes.c_int
user32.OpenClipboard.argtypes = [ctypes.c_void_p]
user32.OpenClipboard.restype = ctypes.c_int
user32.CloseClipboard.restype = ctypes.c_int
user32.GetClipboardData.argtypes = [ctypes.c_uint]
user32.GetClipboardData.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
kernel32.GlobalUnlock.restype = ctypes.c_int

CAPTURE_FILE = os.path.join(
    os.environ.get("TEMP", "."), "rdpconn-exp-rdp1-captured.txt")


def _read_text_raw() -> str | None:
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return None
    if not user32.OpenClipboard(None):
        return "<OpenClipboard failed>"
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return "<GlobalLock failed>"
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def cmd_capture(args: argparse.Namespace) -> int:
    try:
        channel = app.open_channel(args, role="exp-rdp1-capture")
    except app.UsageError as exc:
        print(f"!! {exc}", flush=True)
        return 2
    print(f">> канал: {channel.label}", flush=True)
    frame = framing.build_frame(config.NOTE, 1, b"RDP1_RAW_COMPARE_CAPTURE")
    channel.transport.send(frame)
    captured = _read_text_raw()
    channel.close()
    if not captured:
        print(">> ПРОВАЛ: после send() в буфере нет текста — нечего захватывать", flush=True)
        return 1
    with open(CAPTURE_FILE, "w", encoding="utf-8") as f:
        f.write(captured)
    print(f">> захвачено {len(captured)} символов, сохранено в {CAPTURE_FILE}", flush=True)
    print(f">> содержимое: {captured!r}", flush=True)
    return 0


def cmd_channel_raw(args: argparse.Namespace) -> int:
    """Открыть НАСТОЯЩИЙ ClipboardTransport (его __init__ сам читает буфер
    через _remember_slot() — ДО этой функции и ДО какой-либо _publish_many())
    — затем положить захваченную строку САМЫМ ПРОСТЫМ write(), в обход
    _publish_many()/send() целиком. Проверяет: дело не в read/write-паттерне
    вокруг самой записи (уже исключено отдельно), а в том, что КАНАЛ ВООБЩЕ
    был открыт (с его стартовым чтением) до записи."""
    if not os.path.exists(CAPTURE_FILE):
        print(f"!! нет файла {CAPTURE_FILE} — сначала запустите 'capture'", flush=True)
        return 2
    with open(CAPTURE_FILE, encoding="utf-8") as f:
        text = f.read()
    try:
        channel = app.open_channel(args, role="exp-rdp1-channel-raw")
    except app.UsageError as exc:
        print(f"!! {exc}", flush=True)
        return 2
    print(f">> канал открыт (с его _remember_slot()): {channel.label}", flush=True)
    print(f">> прочитано {len(text)} символов: {text!r}", flush=True)
    print(f">> жду {args.delay:g} с...", flush=True)
    time.sleep(args.delay)
    t0 = time.monotonic()
    channel.transport._store.write(text)
    print(f">> запись через transport._store.write() (в обход _publish_many()) "
         f"за {time.monotonic() - t0:.3f} с", flush=True)
    channel.close()
    return 0


def cmd_raw_send(args: argparse.Namespace) -> int:
    if not os.path.exists(CAPTURE_FILE):
        print(f"!! нет файла {CAPTURE_FILE} — сначала запустите 'capture'", flush=True)
        return 2
    with open(CAPTURE_FILE, encoding="utf-8") as f:
        text = f.read()
    print(f">> прочитано {len(text)} символов из {CAPTURE_FILE}: {text!r}", flush=True)
    print(f">> жду {args.delay:g} с...", flush=True)
    time.sleep(args.delay)
    store = cb.WindowsClipboard()
    if args.preread:
        # _publish_many() читает буфер (store.read()) НЕПОСРЕДСТВЕННО перед
        # записью (чтобы не затереть чужую ячейку) — ровно этого шага нет в
        # обычном "сыром" write(). Проверяем впрямую: сам факт чтения прямо
        # перед записью (не что-то другое вокруг) мешает редиректу?
        before = store.read()
        print(f">> преди-чтение (как в _publish_many()): {before!r}", flush=True)
    if args.double_preread:
        # Настоящий _publish_many() читает буфер ДВАЖДЫ до записи: один раз
        # "peek" в самом начале функции (_refuse_human(peek)), второй раз —
        # внутри цикла попыток (mark/text_in). Один read() уже исключён
        # отдельно (--preread) — проверяем именно ДВА подряд.
        p1 = store.read()
        p2 = store.read()
        print(f">> двойное преди-чтение (как в _publish_many(): peek + "
             f"цикл): {p1!r} / {p2!r}", flush=True)
    t0 = time.monotonic()
    store.write(text)
    print(f">> сырая запись за {time.monotonic() - t0:.3f} с", flush=True)
    if args.postread:
        # _cell_visible() делает ИМЕННО ЭТО — читает буфер сразу ПОСЛЕ
        # записи, чтобы убедиться, что своя ячейка видна. Проверяем: не
        # этот ли пост-чтение (не преди-чтение, уже исключённое) мешает
        # редиректу забрать запись?
        after = store.read()
        print(f">> пост-чтение (как у _cell_visible()): {after!r}", flush=True)
    return 0


def cmd_wait(args: argparse.Namespace) -> int:
    print(f">> PID: {os.getpid()}", flush=True)
    if args.clear:
        # fileshake_confirmation_win32_tracing_28nov.md, шаг 10: если
        # буфер уже содержит ТУ ЖЕ строку, что доставит тестируемая
        # сторона (переиспользованный сохранённый файл между прогонами),
        # text != last ниже никогда не станет True — повторная доставка
        # неотличима от "ничего не изменилось", тест ложно репортит
        # провал. Явная sentinel-запись перед стартом гарантирует, что
        # before всегда отличается от того, что придёт дальше.
        cb.WindowsClipboard().write("WAIT_SENTINEL_" + str(time.monotonic_ns()))
        print(">> буфер очищен sentinel-значением перед ожиданием", flush=True)
    before = _read_text_raw()
    print(f">> в буфере сейчас: {before!r}", flush=True)
    deadline = time.monotonic() + args.duration
    t0 = time.monotonic()
    last = before
    while time.monotonic() < deadline:
        text = _read_text_raw()
        if text != last:
            t = time.monotonic() - t0
            print(f">> t={t:6.1f}с новый текст: {text!r}", flush=True)
            if text and text.startswith(cb.PREFIX + "|"):
                print(">> УСПЕХ: дошла строка слота", flush=True)
                return 0
            last = text
        time.sleep(args.poll)
    print(f">> ПРОВАЛ: строка слота не появилась за {args.duration:g} с", flush=True)
    return 1


def main() -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="role", required=True)

    p_cap = sub.add_parser("capture")
    app.add_channel_args(p_cap)

    p_chraw = sub.add_parser("channel-raw")
    app.add_channel_args(p_chraw)
    p_chraw.add_argument("--delay", type=float, default=5.0)

    p_raw = sub.add_parser("raw-send")
    p_raw.add_argument("--delay", type=float, default=5.0)
    p_raw.add_argument("--preread", action="store_true",
                       help="прочитать буфер (store.read()) прямо перед "
                            "записью — имитация _publish_many()'s шага")
    p_raw.add_argument("--postread", action="store_true",
                       help="прочитать буфер (store.read()) сразу ПОСЛЕ "
                            "записи — имитация _cell_visible()'s шага")
    p_raw.add_argument("--double-preread", action="store_true",
                       help="прочитать буфер ДВАЖДЫ подряд перед записью — "
                            "точная имитация _publish_many()'s peek+цикл")

    p_wait = sub.add_parser("wait")
    p_wait.add_argument("--duration", type=float, default=90.0)
    p_wait.add_argument("--poll", type=float, default=1.0)
    p_wait.add_argument("--clear", action="store_true",
        help="записать sentinel-значение перед ожиданием (см. шаг 10 в "
             "fileshake_confirmation_win32_tracing_28nov.md) — без этого "
             "повторная доставка той же строки, что уже лежит в буфере "
             "(переиспользованный captured-файл), ложно репортится как "
             "провал")

    args = p.parse_args()
    if args.role == "capture":
        return cmd_capture(args)
    if args.role == "channel-raw":
        return cmd_channel_raw(args)
    if args.role == "raw-send":
        return cmd_raw_send(args)
    return cmd_wait(args)


if __name__ == "__main__":
    raise SystemExit(main())
