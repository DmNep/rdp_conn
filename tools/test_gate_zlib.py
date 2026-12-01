"""Сжатие шлюза: OP_ZDATA на сжимаемом, сырой OP_DATA на шуме."""
from __future__ import annotations

import os
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from rdpconn import app, framing, gate
from rdpconn.gate import Pipe


_failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global _failed
    if ok:
        print(f"  {name}: OK  {detail}".rstrip())
    else:
        _failed += 1
        print(f"  {name}: FAIL  {detail}".rstrip())


def _ops_from_frames(frames: list[bytes]) -> list[tuple]:
    out = []
    for raw in frames:
        item = gate.unpack(framing.parse_frame(raw).payload)
        assert item is not None
        out.append(item)
    return out


def main() -> int:
    print("=== pack/unpack OP_ZDATA ===")
    plain = b"hello " * 200
    blob = zlib.compress(plain, 1)
    check("zlib меньше plain", len(blob) < len(plain), f"{len(blob)} < {len(plain)}")
    check("zlib влезает в DATA_MAX", len(blob) <= gate.DATA_MAX, f"{len(blob)} <= {gate.DATA_MAX}")
    packed = gate.pack(gate.OP_ZDATA, 7, blob, offset=100)
    item = gate.unpack(packed)
    check("unpack ZDATA", item == (gate.OP_ZDATA, 7, 100, blob), repr(item[:3] if item else None))

    print("=== build_frames: текст -> ZDATA ===")
    seq = app.SeqCounter(1)
    pipe = Pipe(1)
    pipe.to_peer = bytearray(b"GET /index HTTP/1.1\r\nHost: x\r\n\r\n" * 80)
    frames = gate.build_frames({1: pipe}, seq, drive=True, cells=40)
    ops = _ops_from_frames(frames)
    zdata = [o for o in ops if o[0] == gate.OP_ZDATA]
    data = [o for o in ops if o[0] == gate.OP_DATA]
    check("есть OP_ZDATA", bool(zdata), f"zdata={len(zdata)} data={len(data)}")
    if zdata:
        op, sid, offset, body = zdata[0]
        got = zlib.decompress(body)
        check("ZDATA offset 0", offset == 0)
        check("ZDATA sid", sid == 1)
        check("ZDATA decompress", got == bytes(pipe.to_peer[:len(got)]), f"n={len(got)}")

    print("=== build_frames: шум -> только DATA ===")
    seq = app.SeqCounter(1)
    pipe = Pipe(2)
    # как bench_ceiling_live: sha256-блоки почти не сжатся
    import hashlib
    noise = bytearray()
    while len(noise) < 4096:
        noise.extend(hashlib.sha256(len(noise).to_bytes(4, "little")).digest())
    pipe.to_peer = noise[:4096]
    frames = gate.build_frames({2: pipe}, seq, drive=True, cells=40)
    ops = _ops_from_frames(frames)
    zdata = [o for o in ops if o[0] == gate.OP_ZDATA]
    data = [o for o in ops if o[0] == gate.OP_DATA]
    check("шум без ZDATA", not zdata, f"zdata={len(zdata)} data={len(data)}")
    check("шум с DATA", bool(data), f"data={len(data)}")

    print("=== apply_frames ZDATA ===")
    seq = app.SeqCounter(1)
    src = Pipe(3)
    src.to_peer = bytearray(b'{"messages":[{"role":"user","content":"' + (b"privet " * 100) + b'"}]}')
    frames = [framing.parse_frame(raw)
              for raw in gate.build_frames({3: src}, seq, drive=True, cells=20)]
    dst: dict[int, Pipe] = {}
    # нужен открытый поток с тем же sid
    peer = Pipe(3)
    peer.opened = True
    peer.mode = "connect"
    peer.greeted = True
    dst[3] = peer
    gate.apply_frames(dst, frames, dial=False, transport=None)
    check("local_got после ZDATA", peer.local_got == len(src.to_peer) or peer.local_got > 0,
          f"got={peer.local_got} want~{len(src.to_peer)}")
    check("байты совпали", bytes(peer.to_sock) == bytes(src.to_peer[:peer.local_got]),
          f"n={len(peer.to_sock)}")

    print("=== GATE_ZLIB=0 отключает ===")
    old = gate.GATE_ZLIB
    try:
        gate.GATE_ZLIB = False
        seq = app.SeqCounter(1)
        pipe = Pipe(4)
        pipe.to_peer = bytearray(b"AAAA" * 1000)
        frames = gate.build_frames({4: pipe}, seq, drive=True, cells=40)
        ops = _ops_from_frames(frames)
        check("выкл: нет ZDATA", not any(o[0] == gate.OP_ZDATA for o in ops))
        check("выкл: есть DATA", any(o[0] == gate.OP_DATA for o in ops))
    finally:
        gate.GATE_ZLIB = old

    if _failed:
        print(f"FAIL {_failed}")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
