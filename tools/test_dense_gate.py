"""Крупный ответ через gate целиком текстом, слот в памяти.

Запуск: RDPCONN_DENSE=1 python tools/test_dense_gate.py (плотный режим)
        python tools/test_dense_gate.py (base64, для сравнения)

Размер ответа — порог файла минус 16 КиБ, поэтому файловый режим не
включается и реальный буфер Windows не трогается: только MemoryClipboard.
Печатает число записей слота. Время слота в памяти нулевое, поэтому число
записей, а не секунды, показывает, сколько обменов потребовалось бы на живом
буфере (около 2.25 с на обмен, замер 30.11.2026).
"""
import hashlib
import os
import socket
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from rdpconn import clipboard as cb  # noqa: E402
from rdpconn import config, gate  # noqa: E402

SIZE = gate.BULK_THRESHOLD - 16 * 1024
BODY = (bytes(range(256)) * (SIZE // 256 + 1))[:SIZE]
BODY = bytes((b * 31 + i) % 256 for i, b in enumerate(BODY))
EXPECT = hashlib.sha256(BODY).hexdigest()

writes = {"A": 0, "B": 0}
_orig_write = cb.MemoryClipboard.write


def counted_write(self, text):
    who = getattr(threading.current_thread(), "who", "?")
    writes[who] = writes.get(who, 0) + 1
    return _orig_write(self, text)


cb.MemoryClipboard.write = counted_write


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def start_origin():
    port = free_port()
    ready = threading.Event()

    def run():
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(1)
        srv.settimeout(30)
        ready.set()
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            srv.close()
            return
        conn.settimeout(30)
        data = b""
        try:
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(1024)
                if not chunk:
                    break
                data += chunk
            conn.sendall(
                f"HTTP/1.1 200 OK\r\nContent-Length: {len(BODY)}\r\n"
                f"Connection: close\r\n\r\n".encode() + BODY)
        except OSError:
            pass
        finally:
            conn.close()
            srv.close()

    threading.Thread(target=run, daemon=True).start()
    ready.wait(2)
    return port


def tagged(target, who, *args):
    def run():
        threading.current_thread().who = who
        target(*args)
    return threading.Thread(target=run, daemon=True)


def main():
    mode = "плотный" if config.DENSE else "base64"
    print(f"режим {mode}, ответ {SIZE} байт, порог файла {gate.BULK_THRESHOLD}, "
          f"ячеек {gate.GATE_CELLS_MIN}..{gate.GATE_CELLS_MAX}")
    cb.MemoryClipboard.reset()
    dial = cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="A")
    listen = cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="B")
    stop = threading.Event()
    proxy = free_port()
    origin = start_origin()
    threads = [
        tagged(gate.dial_loop, "A", dial, stop, 2.0),
        tagged(gate.listen_loop, "B", listen, "127.0.0.1", proxy, stop, 2.0),
    ]
    for thread in threads:
        thread.start()
    time.sleep(0.2)
    started = time.monotonic()
    ok = False
    got = b""
    try:
        client = socket.create_connection(("127.0.0.1", proxy), timeout=10)
        client.sendall(f"GET http://127.0.0.1:{origin}/ HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                       f"Connection: close\r\n\r\n".encode())
        client.settimeout(60)
        while True:
            chunk = client.recv(65536)
            if not chunk:
                break
            got += chunk
            if time.monotonic() - started > 90:
                break
        client.close()
        head, _, body = got.partition(b"\r\n\r\n")
        ok = hashlib.sha256(body).hexdigest() == EXPECT and len(body) == SIZE
        print(f"получено {len(body)} из {SIZE}, sha256 {'совпал' if ok else 'НЕ совпал'}, "
              f"{time.monotonic() - started:.1f} с")
    finally:
        stop.set()
        for thread in threads:
            thread.join(3)
        dial.close()
        listen.close()
    print(f"записей слота: {writes}")
    print("RESULT ALL GREEN" if ok else "RESULT FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
