"""Гостевая половина эксперимента с прогревом (fileshake_confirmation_win32_
tracing_28nov.md, 28.11.2026, шаг 3): отвечает на WARMUP_PING от
exp_fileshake_pause.py --warmup N, затем переходит на обычный
fileshake.recv_files() (ровно та же логика, что у `python -m
rdpconn.fileshake recv`, просто в одном процессе с прогревом, чтобы не
полагаться на то, что второй, отдельный `recv`-процесс стартует как
"тёплый" сам по себе).

Хост (A): tools/exp_fileshake_pause.py <file> --peer-id A --warmup N ...
Гость (B): tools/exp_fileshake_pause_recv.py <out_dir> --peer-id B --warmup N
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rdpconn import app, config, fileshake, framing


def _warmup_reply(transport, rounds: int, timeout: float) -> None:
    if rounds <= 0:
        return
    seq = 0
    got_rounds = 0
    deadline = time.monotonic() + timeout
    while got_rounds < rounds and time.monotonic() < deadline:
        raw = transport.receive(max(0.0, deadline - time.monotonic()))
        if raw is None:
            continue
        try:
            parsed = framing.parse_frame(raw)
        except framing.FrameError:
            continue
        if parsed.type != config.NOTE:
            continue
        payload = parsed.payload
        if not payload.startswith(b"WARMUP_PING:"):
            continue
        idx = payload.split(b":", 1)[1].decode("utf-8", "replace")
        seq = (seq + 1) % 256
        pong = f"WARMUP_PONG:{idx}".encode("utf-8")
        frame = framing.build_frame(config.NOTE, seq, pong)
        app.send_frame(transport, frame)
        got_rounds += 1
        print(f">> прогрев: ответил на PING {idx} ({got_rounds}/{rounds})", flush=True)
    if got_rounds < rounds:
        print(f">> прогрев: получено только {got_rounds}/{rounds} PING за {timeout:g} с",
             flush=True)


def main() -> int:
    p = __import__("argparse").ArgumentParser()
    p.add_argument("out_dir")
    app.add_channel_args(p)
    p.add_argument("--offer-timeout", type=float, default=None)
    p.add_argument("--warmup", type=int, default=0)
    p.add_argument("--warmup-timeout", type=float, default=30.0)
    args = p.parse_args()

    try:
        channel = app.open_channel(args, role="fileshake-recv")
    except app.UsageError as exc:
        print(f"!! {exc}", flush=True)
        return 2
    print(f">> канал: {channel.label}", flush=True)
    if args.warmup > 0:
        print(f">> прогрев: жду {args.warmup} PING...", flush=True)
        _warmup_reply(channel.transport, args.warmup, args.warmup_timeout)

    t0 = time.monotonic()
    try:
        results = fileshake.recv_files(channel.transport, args.out_dir,
                                       offer_timeout=args.offer_timeout)
        if results is None:
            print(f">> ПРОВАЛ за {time.monotonic() - t0:.1f} с: предложения не дождались",
                 flush=True)
            return 1
        print(f">> УСПЕХ за {time.monotonic() - t0:.1f} с: {results}", flush=True)
        return 0
    except fileshake.HandshakeError as exc:
        print(f">> ПРОВАЛ за {time.monotonic() - t0:.1f} с: {exc}", flush=True)
        return 1
    finally:
        channel.close()


if __name__ == "__main__":
    raise SystemExit(main())
