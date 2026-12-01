"""RDPCONN_HUMAN_CAP_S / RDPCONN_HUMAN_QUIET_S управляют паузой на ручную копию."""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from rdpconn import clipboard  # noqa: E402

_failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global _failed
    if not ok:
        _failed += 1
    print(f"  {name}: {'OK' if ok else 'FAIL'}  {detail}".rstrip())


def make() -> clipboard.ClipboardTransport:
    return clipboard.ClipboardTransport(store=clipboard.MemoryClipboard(), peer_id="A")


def main() -> int:
    for k in ("RDPCONN_HUMAN_CAP_S", "RDPCONN_HUMAN_QUIET_S"):
        os.environ.pop(k, None)
    t = make()
    check("дефолты 15 / 2", t.human_cap_s == 15.0 and t.human_quiet_s == 2.0,
          f"{t.human_cap_s} {t.human_quiet_s}")

    os.environ["RDPCONN_HUMAN_CAP_S"] = "5"
    os.environ["RDPCONN_HUMAN_QUIET_S"] = "0.5"
    t = make()
    check("env задаёт 5 / 0.5", t.human_cap_s == 5.0 and t.human_quiet_s == 0.5,
          f"{t.human_cap_s} {t.human_quiet_s}")

    os.environ["RDPCONN_HUMAN_CAP_S"] = "abc"
    os.environ["RDPCONN_HUMAN_QUIET_S"] = "-1"
    t = make()
    check("мусор и минус -> дефолт", t.human_cap_s == 15.0 and t.human_quiet_s == 2.0,
          f"{t.human_cap_s} {t.human_quiet_s}")

    os.environ.pop("RDPCONN_HUMAN_CAP_S")
    os.environ.pop("RDPCONN_HUMAN_QUIET_S")
    print("FAIL" if _failed else "OK")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
