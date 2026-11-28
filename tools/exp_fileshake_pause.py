"""Изолированный эксперимент, шаг 2 (fileshake_f1_f7_live_28nov.md, 28.11.2026):
exp_ole_offer_then_text.py (чистый Win32, без fileshake.py вообще) показал,
что отправитель НАДЁЖНО видит текстовый ответ собеседника после своей же
OleSetClipboard() публикации (дважды подряд, ~15с, с имитацией
suspend_reads() и без). Значит, базовый Win32/редирект-механизм не сломан —
подозрение смещается на сам fileshake.py/DropWatcher.

Этот скрипт вызывает РЕАЛЬНЫЙ `fileshake.send_files()` с `pause=True` —
ровно так, как его вызывает `DropWatcher._check_outbox()` в ends.py — но
без остального DropWatcher (без tick()/lock/встречного направления). Если
это воспроизведёт зависание — дело в `ClipboardTransport.pause()`/
`resume()` или в самом `fileshake.Handshake`. Если нет — дело в чём-то
специфичном для DropWatcher (конкуренция с `_handle_incoming()` встречного
направления, `on_tick`'s место вызова внутри `coder.py`'s `_read_window()`
и т.п.).

Хост (A): python tools/exp_fileshake_pause.py <file> --peer-id A --slot win
Гость (B): python -m rdpconn.fileshake recv <out_dir> --peer-id B --slot win
           (обычная CLI-команда, без изменений)
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rdpconn import app, config, fileshake, framing


def _warmup(transport, rounds: int, timeout: float) -> None:
    """N раундов пустого пинг-понга той же парой, ДО настоящего fileshake-
    вызова — проверка гипотезы "свежая пара процессов хуже доходит, чем
    тёплая" (fileshake_confirmation_win32_tracing_28nov.md): успешная пара
    в утренних F1/F2/F5/F6/F7 уже прошла через много обменов, прежде чем
    началась первая файловая передача, а в чистом эксперименте пара была
    свежей. Тот же полный ClipboardTransport.send()/receive(), что и у
    самого fileshake.py — не упрощённый путь."""
    if rounds <= 0:
        return
    seq = 0
    for i in range(rounds):
        seq = (seq + 1) % 256
        ping = f"WARMUP_PING:{i}".encode("utf-8")
        frame = framing.build_frame(config.NOTE, seq, ping)
        fail = app.send_frame(transport, frame)
        if fail is not None:
            print(f">> прогрев {i}: PING не ушёл: {fail}", flush=True)
            continue
        t0 = time.monotonic()
        deadline = t0 + timeout
        got = False
        while time.monotonic() < deadline:
            raw = transport.receive(max(0.0, deadline - time.monotonic()))
            if raw is None:
                break
            try:
                parsed = framing.parse_frame(raw)
            except framing.FrameError:
                continue
            if parsed.type != config.NOTE:
                continue
            if parsed.payload == f"WARMUP_PONG:{i}".encode("utf-8"):
                got = True
                break
        dt = time.monotonic() - t0
        print(f">> прогрев {i}: {'PONG получен' if got else 'НЕ получен'} за {dt:.1f} с",
             flush=True)


def main() -> int:
    p = fileshake.build_parser()
    # build_parser() уже добавил sub-парсеры send/recv с их аргументами —
    # нам нужны только общие channel-аргументы и путь к файлу, без того,
    # чтобы заставлять вызывающего указывать "send" в командной строке.
    p2 = __import__("argparse").ArgumentParser()
    p2.add_argument("file")
    app.add_channel_args(p2)
    p2.add_argument("--ready-timeout", type=float, default=20.0)
    p2.add_argument("--result-timeout", type=float, default=None)
    p2.add_argument("--warmup", type=int, default=0,
                    help="раундов пустого пинг-понга перед send_files() — "
                         "имитация тёплой, а не свежей пары")
    p2.add_argument("--warmup-timeout", type=float, default=30.0)
    args = p2.parse_args()

    try:
        channel = app.open_channel(args, role="fileshake-send")
    except app.UsageError as exc:
        print(f"!! {exc}", flush=True)
        return 2
    print(f">> канал: {channel.label}", flush=True)
    if args.warmup > 0:
        print(f">> прогрев: {args.warmup} раундов...", flush=True)
        _warmup(channel.transport, args.warmup, args.warmup_timeout)
    t0 = time.monotonic()
    try:
        results = fileshake.send_files(
            channel.transport, [args.file],
            ready_timeout=args.ready_timeout,
            result_timeout=args.result_timeout,
            pause=True,
        )
        print(f">> УСПЕХ за {time.monotonic() - t0:.1f} с: {results}", flush=True)
        return 0
    except fileshake.HandshakeError as exc:
        print(f">> ПРОВАЛ за {time.monotonic() - t0:.1f} с: {exc}", flush=True)
        return 1
    finally:
        channel.close()


if __name__ == "__main__":
    raise SystemExit(main())
