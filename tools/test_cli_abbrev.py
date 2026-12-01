"""Сокращения флагов отключены: --peer не должен молча становиться --peer-id.

Случай со стенда 02.12.2026: `gate dial --peer B` argparse принял за `--peer-id B`,
обе стороны получили метку B и пропускали кадры друг друга (канал «глухой»).
"""
from __future__ import annotations

import contextlib
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from rdpconn import coder, ends, fileshake, gate, monitor, rx, tx  # noqa: E402

_failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global _failed
    if ok:
        print(f"  {name}: OK  {detail}".rstrip())
    else:
        _failed += 1
        print(f"  {name}: FAIL  {detail}".rstrip())


def _parse(parser, argv):
    """(args, код): код 2, если argparse отказал."""
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            return parser.parse_args(argv), 0
    except SystemExit as exc:
        return None, int(exc.code or 0)


CASES = [
    # (имя, parser, префикс аргументов до флага)
    ("gate dial", gate.build_parser(), ["dial"]),
    ("gate listen", gate.build_parser(), ["listen"]),
    ("rx", rx.build_parser(), []),
    ("tx", tx.build_parser(), ["echo"]),
    ("host/guest", ends.build_parser(), ["--feed", "net"]),
    ("coder", coder.build_parser(), ["host"]),
    ("fileshake send", fileshake.build_parser(), ["send", "a.bin"]),
    ("fileshake recv", fileshake.build_parser(), ["recv", "out"]),
]


def main() -> int:
    for name, parser, prefix in CASES:
        print(f"=== {name} ===")
        args, code = _parse(parser, prefix + ["--peer-id", "A"])
        check("полное имя --peer-id принято", code == 0 and args.peer_id == "A",
              f"код={code}")
        for short in ("--peer", "--pee", "--peer-"):
            args, code = _parse(parser, prefix + [short, "B"])
            check(f"{short} отклонён", code == 2, f"код={code}")

    print("=== monitor ===")
    # monitor разбирает argv внутри main(); проверяем сам конструктор по исходнику.
    src = open(os.path.join(ROOT, "rdpconn", "monitor.py"), encoding="utf-8").read()
    check("monitor: allow_abbrev=False в конструкторе", "allow_abbrev=False" in src)

    if _failed:
        print(f"FAIL {_failed}")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
