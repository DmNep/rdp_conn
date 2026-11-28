"""Изолированный эксперимент (fileshake_f1_f7_live_28nov.md, 28.11.2026):
проверить гипотезу «сторона, опубликовавшая файл через OleSetClipboard(),
перестаёт видеть смену буфера собеседником (её IsClipboardFormatAvailable/
GetClipboardOwner продолжают показывать её же собственный файловый офер)».

Чистый fileclip + классический Win32, без fileshake.py/DropWatcher вообще —
та же логика, что у exp_burst_then_file.py/exp_burst_then_watch.py: убрать
всё, что не относится к самому вопросу (таймауты, локи, ретраи протокола),
и смотреть на голый Win32-факт.

Хост (A, offer): publish файл, затем поллить СВОЙ буфер (seq/avail/owner/
форматы) до --duration секунд, ждать появления CF_UNICODETEXT.
Гость (B, reply): подождать --delay секунд (чтобы offer успел опубликовать
файл и сам встать в цикл опроса), затем положить обычный текст — ровно то,
что делает report_done() в fileshake.py, но без остального протокола.
"""
import argparse
import ctypes
import hashlib
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rdpconn import clipboard as cb
from rdpconn import fileclip

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
CF_UNICODETEXT = 13

user32.GetClipboardOwner.restype = ctypes.c_void_p
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
user32.OpenClipboard.argtypes = [ctypes.c_void_p]
user32.OpenClipboard.restype = ctypes.c_int
user32.CloseClipboard.restype = ctypes.c_int
user32.GetClipboardData.argtypes = [ctypes.c_uint]
user32.GetClipboardData.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
kernel32.GlobalUnlock.restype = ctypes.c_int


def _owner_snapshot() -> str:
    hwnd = user32.GetClipboardOwner()
    if not hwnd:
        return "owner=none"
    pid = ctypes.c_uint32(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return f"owner_hwnd={hwnd:#x} owner_pid={pid.value}"


def _read_text() -> str | None:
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


def cmd_offer(args: argparse.Namespace) -> int:
    print(f">> мой PID: {os.getpid()}", flush=True)
    if args.file:
        path = args.file
        digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
    else:
        fd, path = tempfile.mkstemp(prefix="rdpconn-exp-ole-")
        data = os.urandom(args.size)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        digest = hashlib.sha256(data).hexdigest()
    print(f">> файл: {path} ({os.path.getsize(path)} байт, sha256={digest})", flush=True)

    print(f">> до OleSetClipboard: seq={fileclip.sequence_number()} {_owner_snapshot()}", flush=True)
    t0 = time.monotonic()
    fileclip.send_files([path])
    print(f">> файл записан за {time.monotonic() - t0:.3f} с", flush=True)
    print(f">> сразу после: seq={fileclip.sequence_number()} {_owner_snapshot()}", flush=True)
    formats = fileclip._list_current_formats()
    print(f">> форматы сразу после: {formats}", flush=True)

    if args.blind > 0:
        print(f">> слепое окно {args.blind:g} с (имитация suspend_reads) — "
             f"буфер вообще не проверяю", flush=True)
        time.sleep(args.blind)

    deadline = time.monotonic() + args.duration
    last_seq = None
    while time.monotonic() < deadline:
        seq = fileclip.sequence_number()
        avail = bool(user32.IsClipboardFormatAvailable(CF_UNICODETEXT))
        owner = _owner_snapshot()
        t = time.monotonic() - t0
        if avail:
            text = _read_text()
            print(f">> t={t:6.1f}с seq={seq} avail_text=True {owner} "
                 f"— ТЕКСТ ПОЯВИЛСЯ: {text!r}", flush=True)
            print(">> УСПЕХ: CF_UNICODETEXT стал виден отправителю", flush=True)
            return 0
        if seq != last_seq:
            formats = fileclip._list_current_formats()
            print(f">> t={t:6.1f}с seq={seq} avail_text=False {owner} formats={formats}",
                 flush=True)
            last_seq = seq
        time.sleep(args.poll)
    print(f">> ПРОВАЛ: CF_UNICODETEXT не появился за {args.duration:g} с", flush=True)
    print(f">> финальный снимок: seq={fileclip.sequence_number()} {_owner_snapshot()} "
         f"formats={fileclip._list_current_formats()}", flush=True)
    return 1


def cmd_reply(args: argparse.Namespace) -> int:
    print(f">> жду {args.delay:g} с, затем пишу текст...", flush=True)
    time.sleep(args.delay)
    store = cb.WindowsClipboard()
    text = args.text or f"FILE_DONE_TEST_{time.time():.3f}"
    t0 = time.monotonic()
    store.write(text)
    print(f">> записал за {time.monotonic() - t0:.3f} с: {text!r}", flush=True)
    print(f">> мой seq() сразу после записи: {fileclip.sequence_number()}", flush=True)
    return 0


def main() -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="role", required=True)

    p_offer = sub.add_parser("offer", help="хост: опубликовать файл, ждать текстовый ответ")
    p_offer.add_argument("--file", default=None, help="путь к файлу; пусто — сгенерировать временный")
    p_offer.add_argument("--size", type=int, default=20000)
    p_offer.add_argument("--duration", type=float, default=120.0)
    p_offer.add_argument("--poll", type=float, default=1.0)
    p_offer.add_argument("--blind", type=float, default=0.0,
                         help="пауза после публикации файла, в течение которой "
                              "буфер вообще не проверяется (имитация "
                              "ClipboardTransport.suspend_reads() в fileshake.py)")

    p_reply = sub.add_parser("reply", help="гость: подождать и положить текст")
    p_reply.add_argument("--delay", type=float, default=10.0)
    p_reply.add_argument("--text", default=None)

    args = p.parse_args()
    if args.role == "offer":
        return cmd_offer(args)
    return cmd_reply(args)


if __name__ == "__main__":
    raise SystemExit(main())
