"""Прокси через слот в памяти: обычный GET и CONNECT, как у Коды.

Сервер локальный. Интернет и Windows-буфер не нужны.
"""
import os
import socket
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from rdpconn import clipboard as cb
from rdpconn import gate

_failed = 0


def check(name, ok, detail="") -> None:
    global _failed
    if ok:
        print(f"  {name}: OK  {detail}".rstrip())
    else:
        _failed += 1
        print(f"  {name}: FAIL  {detail}".rstrip())


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def start_server() -> int:
    port = free_port()
    ready = threading.Event()

    def run() -> None:
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(1)
        srv.settimeout(8)
        ready.set()
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            srv.close()
            return
        conn.settimeout(5)
        data = b""
        try:
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(1024)
                if not chunk:
                    break
                data += chunk
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello"
            )
        except OSError:
            pass
        finally:
            conn.close()
            srv.close()

    threading.Thread(target=run, daemon=True).start()
    ready.wait(2)
    return port


def start_big_server(body: bytes) -> int:
    port = free_port()
    ready = threading.Event()

    def run() -> None:
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(1)
        srv.settimeout(8)
        ready.set()
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            srv.close()
            return
        conn.settimeout(60)
        data = b""
        try:
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(1024)
                if not chunk:
                    break
                data += chunk
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body)
                + body
            )
        except OSError:
            pass
        finally:
            conn.close()
            srv.close()

    threading.Thread(target=run, daemon=True).start()
    ready.wait(2)
    return port


def start_gate(wait: float = 2.0):
    cb.MemoryClipboard.reset()
    dial = cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="A")
    listen = cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="B")
    stop = threading.Event()
    proxy = free_port()
    threads = [
        threading.Thread(target=gate.dial_loop, args=(dial, stop, wait), daemon=True),
        threading.Thread(
            target=gate.listen_loop,
            args=(listen, "127.0.0.1", proxy, stop, wait),
            daemon=True,
        ),
    ]
    for thread in threads:
        thread.start()
    time.sleep(0.15)
    return stop, proxy, dial, listen, threads


def stop_gate(stop, dial, listen, threads) -> None:
    stop.set()
    for thread in threads:
        thread.join(3)
    dial.close()
    listen.close()


def read_until(sock: socket.socket, needle: bytes) -> bytes:
    sock.settimeout(8)
    buf = b""
    while needle not in buf:
        chunk = sock.recv(1024)
        if not chunk:
            break
        buf += chunk
        if len(buf) > 65536:
            break
    return buf


def _read_http(client: socket.socket, deadline: float) -> bytes:
    client.setblocking(False)
    got = b""
    while time.monotonic() < deadline and b"\r\n\r\n" not in got:
        try:
            chunk = client.recv(4096)
        except BlockingIOError:
            time.sleep(0.01)
            continue
        if not chunk:
            break
        got += chunk
    return got


def _offer(request: bytes, allow=()) -> tuple[bytes, dict]:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv.setblocking(False)
    pipes: dict = {}
    client = socket.create_connection(srv.getsockname(), timeout=2)
    try:
        client.sendall(request)
        time.sleep(0.05)
        gate._accept(srv, pipes, 1, allow)
        body = b"" if pipes else _read_http(client, time.monotonic() + 1)
        return body, pipes
    finally:
        client.close()
        srv.close()
        for pipe in pipes.values():
            if pipe.sock is not None:
                pipe.sock.close()


def allow_hosts() -> None:
    print("=== 0. belyi spisok i 403 ===")
    built = gate.listen_allow([], enabled=True)
    check("koda bez flaga", gate._tunnel_host("api.kodacode.ru", built))
    check("github bez flaga net", not gate._tunnel_host("github.com", built))
    extra = gate.listen_allow(
        [".citydrive.tech", "*.apps.example", "one.example"], enabled=True)
    check("apex citydrive", gate._tunnel_host("citydrive.tech", extra))
    check("poddomen citydrive", gate._tunnel_host("litellm.apps.citydrive.tech", extra))
    check("chuzhoi suffix net", not gate._tunnel_host("notcitydrive.tech", extra))
    check("tochnyi one.example", gate._tunnel_host("one.example", extra))
    check("sosed two.example net", not gate._tunnel_host("two.example", extra))
    check("*.apps.example", gate._tunnel_host("a.apps.example", extra))
    try:
        gate.listen_allow(["*"], enabled=True)
        check("zvezda otklonena", False)
    except ValueError:
        check("zvezda otklonena", True)
    try:
        gate.listen_allow([".citydrive.tech"], enabled=False)
        check("flag ne na listen", False)
    except ValueError:
        check("flag ne na listen", True)

    denied, pipes = _offer(b"CONNECT github.com:443 HTTP/1.1\r\nHost: github.com:443\r\n\r\n")
    check("403 s prichinoi",
          denied.startswith(b"HTTP/1.1 403") and b"host not allowed" in denied and not pipes,
          denied.split(b"\r\n")[0].decode("ascii", "replace"))
    opened, pipes = _offer(
        b"CONNECT litellm.apps.citydrive.tech:443 HTTP/1.1\r\nHost: litellm.apps.citydrive.tech:443\r\n\r\n",
        extra,
    )
    host = pipes[1].target[0] if pipes else ""
    check("citydrive prinyat", host == "litellm.apps.citydrive.tech" and not opened.startswith(b"HTTP/1.1 403"),
          host or opened[:40])


def main() -> int:
    allow_hosts()
    print("=== 1. GET cherez proksi ===")
    origin = start_server()
    stop, proxy, dial, listen, threads = start_gate()
    try:
        client = socket.create_connection(("127.0.0.1", proxy), timeout=5)
        client.sendall(
            f"GET http://127.0.0.1:{origin}/ HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"Connection: close\r\n\r\n".encode()
        )
        body = read_until(client, b"hello")
        client.close()
        check("otvet hello", b"hello" in body, repr(body[:120]))
    finally:
        stop_gate(stop, dial, listen, threads)

    print("=== 2. CONNECT, kak u Kody na HTTPS ===")
    origin = start_server()
    stop, proxy, dial, listen, threads = start_gate()
    try:
        client = socket.create_connection(("127.0.0.1", proxy), timeout=5)
        client.sendall(
            f"CONNECT 127.0.0.1:{origin} HTTP/1.1\r\nHost: 127.0.0.1:{origin}\r\n\r\n".encode()
        )
        client.settimeout(8)
        opened = b""
        while b"\r\n\r\n" not in opened:
            chunk = client.recv(1024)
            if not chunk:
                break
            opened += chunk
        check("tunnel 200", b"200" in opened.split(b"\r\n", 1)[0], repr(opened[:80]))
        client.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        body = read_until(client, b"hello")
        client.close()
        check("skvoz' tunnel hello", b"hello" in body, repr(body[:120]))
    finally:
        stop_gate(stop, dial, listen, threads)

    print("=== 3. pauza klavishei derzhit slot s obeikh storon ===")
    origin = start_server()
    stop, proxy, dial, listen, threads = start_gate()
    try:
        client = socket.create_connection(("127.0.0.1", proxy), timeout=5)
        client.sendall(
            f"GET http://127.0.0.1:{origin}/ HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"Connection: close\r\n\r\n".encode()
        )
        time.sleep(0.4)
        dial.pause()
        deadline = time.time() + 2
        while time.time() < deadline and not listen.paused:
            time.sleep(0.05)
        check("slushatel tozhe vstal", dial.paused and listen.paused)
        held = cb.MemoryClipboard().read()
        time.sleep(1.3)
        check("cherez sekundu slot tot zhe", cb.MemoryClipboard().read() == held)
        dial.resume()
        deadline = time.time() + 2
        while time.time() < deadline and listen.paused:
            time.sleep(0.05)
        check("povtornaya klavisha prodolzhaet", not dial.paused and not listen.paused)
        body = read_until(client, b"hello")
        client.close()
        check("otvet doshel posle prodolzheniya", b"hello" in body, repr(body[:80]))
    finally:
        stop_gate(stop, dial, listen, threads)

    print("=== 4. tekst cheloveka ne zatiraetsya, vstavka vozvrashchaet kanal ===")
    origin = start_server()
    stop, proxy, dial, listen, threads = start_gate(0.3)
    try:
        for side in (dial, listen):
            side.human_cap_s = 3.0
            side.human_quiet_s = 0.4
        client = socket.create_connection(("127.0.0.1", proxy), timeout=5)
        client.sendall(
            f"GET http://127.0.0.1:{origin}/ HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"Connection: close\r\n\r\n".encode()
        )
        marker = "tekst cheloveka"
        cb.MemoryClipboard().write(marker)
        deadline = time.time() + 2
        while time.time() < deadline and not (dial.yielding and listen.yielding):
            time.sleep(0.05)
        check("obe storony zamolchali", dial.yielding and listen.yielding)
        time.sleep(0.25)
        dial.note_paste()
        listen.note_paste()
        time.sleep(0.25)
        check("posle vstavki eshche molchat", dial.yielding and listen.yielding)
        check("tekst na meste", cb.MemoryClipboard().read() == marker)
        deadline = time.time() + 2
        while time.time() < deadline and (dial.yielding or listen.yielding):
            time.sleep(0.05)
        check("po sroku obmen vernulsya", not dial.yielding and not listen.yielding)
        body = read_until(client, b"hello")
        client.close()
        check("otvet doshel", b"hello" in body, repr(body[:80]))
        check("slott uzhe ne tekst cheloveka", cb.MemoryClipboard().read() != marker)
    finally:
        stop_gate(stop, dial, listen, threads)

    print("=== 5. khvost ne zhdet polnuyu tishinu ===")
    cb.MemoryClipboard.reset()
    transport = cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="B", auto_pause=False)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv.setblocking(False)
    try:
        pipe = gate.Pipe(1)
        pipe.mode = "http"
        pipe.opened = True
        pipe.to_peer.extend(b"x" * 8000)
        started = time.monotonic()
        _nxt, frames, fresh = gate._wait_reply(transport, srv, {1: pipe}, 1, 3.0)
        elapsed = time.monotonic() - started
        check(
            "khvost ranshe tishiny",
            fresh and not frames and elapsed < 1.0,
            f"{elapsed:.2f}s fresh={fresh} frames={len(frames)}",
        )
        pipe.to_peer.clear()
        started = time.monotonic()
        _nxt, frames, fresh = gate._wait_reply(transport, srv, {1: pipe}, 1, 0.35)
        elapsed = time.monotonic() - started
        check(
            "bez khvosta zhdet byudzhet",
            (not fresh) and not frames and elapsed >= 0.3,
            f"{elapsed:.2f}s fresh={fresh}",
        )
    finally:
        srv.close()
        transport.close()

    print("=== 6. polnyi snimok bez ACK ne povtoryaetsya ===")
    # Шум, не 'y'*N: иначе OP_ZDATA ужимает всё в несколько кадров и
    # capped/хвост не воспроизводятся (см. tools/test_gate_zlib.py).
    cells = gate.GATE_CELLS_MIN
    seq = gate.app.SeqCounter(1)
    pipe = gate.Pipe(1)
    pipe.to_peer.extend(os.urandom(gate.DATA_MAX * (cells + 10)))
    pipes = {1: pipe}
    frames = gate.build_frames(pipes, seq, drive=False, cells=cells)
    check("snimok upersya v potolok", pipe.capped and gate._has_tail(pipes),
          f"frames={len(frames)} offered={pipe.offered}")
    check("khvost ne svezhii", not gate._fresh_tail(pipes))
    pipe.to_peer.extend(os.urandom(100))
    check("novye bajty tozhe zhdut ACK", not gate._fresh_tail(pipes))
    ack = gate.pack(gate.OP_ACK, 1, offset=pipe.offered)
    gate.apply_frames(pipes, [gate.framing.Frame(gate.config.NOTE, 0, ack)], dial=True)
    gate.build_frames(pipes, seq, drive=False, cells=cells)
    check("posle ACK ostatok vlez", not pipe.capped and not gate._has_tail(pipes),
          f"left={len(pipe.to_peer)} offered={pipe.offered} base={pipe.base}")
    pipe.to_peer.extend(os.urandom(100))
    check("khvost posle nepolnogo snimka svezhii", gate._fresh_tail(pipes))
    pipe.to_peer.extend(os.urandom(gate.DATA_MAX * (cells + 10)))
    gate.build_frames(pipes, seq, drive=False, yield_turn=True, cells=cells)
    check("ustupka khoda ne derzhit khvost", not pipe.capped and gate._fresh_tail(pipes))

    cb.MemoryClipboard.reset()
    transport = cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="B", auto_pause=False)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv.setblocking(False)
    try:
        pipe = gate.Pipe(1)
        pipe.mode = "http"
        pipe.opened = True
        pipe.to_peer.extend(os.urandom(gate.DATA_MAX * (cells + 10)))
        gate.build_frames({1: pipe}, seq, drive=False, cells=cells)
        started = time.monotonic()
        _nxt, frames, fresh = gate._wait_reply(transport, srv, {1: pipe}, 1, 0.6)
        elapsed = time.monotonic() - started
        check(
            "polnyi snimok zhdet otvet",
            (not fresh) and not frames and elapsed >= 0.55,
            f"{elapsed:.2f}s fresh={fresh}",
        )
    finally:
        srv.close()
        transport.close()

    print("=== 7. bol'shoi otvet neskol'kimi polnymi snimkami ===")
    body = os.urandom(gate.DATA_MAX * gate.GATE_CELLS_MAX * 4 + 777)
    origin = start_big_server(body)
    stop, proxy, dial, listen, threads = start_gate()
    try:
        client = socket.create_connection(("127.0.0.1", proxy), timeout=5)
        client.sendall(
            f"GET http://127.0.0.1:{origin}/ HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"Connection: close\r\n\r\n".encode()
        )
        client.settimeout(60)
        got = b""
        started = time.monotonic()
        while time.monotonic() - started < 60:
            chunk = client.recv(65536)
            if not chunk:
                break
            got += chunk
        client.close()
        head, _, rest = got.partition(b"\r\n\r\n")
        check("telo tseloe", rest == body,
              f"{len(rest)}/{len(body)} za {time.monotonic() - started:.1f}s")
    finally:
        stop_gate(stop, dial, listen, threads)

    print("RESULT:", "ALL GREEN" if _failed == 0 else f"{_failed} FAILED")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
