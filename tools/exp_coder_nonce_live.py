"""Живая проверка nonce-защиты C1 (coder.py) без модели — только механика
протокола через настоящий RDP-канал. Две роли:

  host  (хост):  serve() с заглушкой complete() вместо реальной модели —
                 отвечает "ECHO:<что получил>" на каждый запрос.
  guest (гость): ask() один раз, печатает ответ.

Цель — проверить, что новый формат кадра (с nonce, _HEAD=12) одинаково
понимается обеими сторонами через настоящий RDP-редирект, не только в
офлайн-тестах на симулированном слоте.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rdpconn import app
from rdpconn.coder import Link, ask, serve


def _complete(messages):
    text = (messages[-1].get("content") or "") if messages else ""
    yield "text", f"ECHO:{text}"


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("role", choices=["host", "guest"])
    app.add_channel_args(p)
    args = p.parse_args()
    channel = app.open_channel(args, role=f"exp-coder-nonce-{args.role}")
    print(f">> канал: {channel.label}", flush=True)
    link = Link(channel.transport, reply_wait=30.0)
    try:
        if args.role == "host":
            print(">> жду запрос...", flush=True)
            serve(link, _complete, once=True)
            print(">> ответил, выхожу", flush=True)
        else:
            got = []
            for kind, text in ask(link, {"messages": [{"role": "user", "content": "ping-nonce"}]}):
                got.append((kind, text))
            joined = "".join(t for _, t in got)
            print(f">> получено: {joined!r}", flush=True)
            if joined == "ECHO:ping-nonce":
                print(">> УСПЕХ", flush=True)
                return 0
            print(">> ПРОВАЛ: неожиданный ответ", flush=True)
            return 1
    finally:
        channel.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
