"""OpenAI HTTP на госте поверх C1: /health, /v1/models, chat stream и non-stream."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rdpconn import clipboard as cb
from rdpconn.coder import Link, serve
from rdpconn import model_listen

fails = []


def check(name, ok, detail=""):
    print(f"  {name}: {'OK' if ok else 'FAIL'}" + (f"  {detail}" if detail else ""))
    if not ok:
        fails.append(name)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def pair():
    cb.MemoryClipboard.reset()
    host = Link(cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="A", auto_pause=False),
                cells=4, reply_wait=5)
    guest = Link(cb.ClipboardTransport(cb.MemoryClipboard(), peer_id="B", auto_pause=False),
                 cells=4, reply_wait=5)
    return host, guest


def http_json(method: str, url: str, body: dict | None = None, timeout: float = 10):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return resp.status, raw, resp.headers.get("Content-Type", "")


print("=== 1. openai_to_c1 собирает system и messages ===")
obj = model_listen.openai_to_c1({
    "model": "demo",
    "messages": [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": [{"type": "text", "text": "hi"}]},
    ],
    "tools": [{"type": "function", "function": {"name": "powershell", "parameters": {}}}],
})
check("system", obj["system"] == "sys")
check("user text", obj["messages"] == [{"role": "user", "content": "hi"}])
check("model", obj.get("model") == "demo")
check("tools", bool(obj.get("tools")) and obj["tools"][0]["function"]["name"] == "powershell")
effort_obj = model_listen.openai_to_c1({
    "model": "demo",
    "messages": [{"role": "user", "content": "hi"}],
    "reasoning_effort": "high",
    "max_tokens": 8192,
    "stream_options": {"include_usage": True},
    "temperature": 0.7,
})
check("reasoning_effort", effort_obj.get("reasoning_effort") == "high")
check("max_tokens", effort_obj.get("max_tokens") == 8192)
check("stream_options", bool(effort_obj.get("stream_options")))
check("temperature", effort_obj.get("temperature") == 0.7)
tool_hist = model_listen.openai_to_c1({
    "messages": [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "powershell", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ],
})
check("assistant tool_calls", bool(tool_hist["messages"][0].get("tool_calls")))
check("tool result", tool_hist["messages"][1]["role"] == "tool" and tool_hist["messages"][1]["content"] == "ok")

print("=== 2. /health, /v1/models, non-stream и stream ===")
host, guest = pair()
port = free_port()
seen = {}


def complete(messages):
    seen["n"] = len(messages)
    seen["last"] = messages[-1]["content"]
    yield "reasoning", "думаю"
    yield "text", "pong"


def run_host():
    try:
        serve(host, complete, once=True)
        # второй запрос для stream
        serve(host, complete, once=True)
    except Exception as exc:
        seen["host_err"] = str(exc)


ht = threading.Thread(target=run_host, name="host", daemon=True)
ht.start()
time.sleep(0.05)

gt_stop = {}


def run_guest():
    try:
        code = model_listen.serve(guest, "127.0.0.1", port, model_name="demo-model")
        gt_stop["code"] = code
    except Exception as exc:
        gt_stop["err"] = str(exc)


gt = threading.Thread(target=run_guest, name="guest", daemon=True)
gt.start()

base = f"http://127.0.0.1:{port}"
ready = False
for _ in range(50):
    try:
        status, raw, _ = http_json("GET", base + "/health")
        if status == 200 and json.loads(raw).get("status") == "ok":
            ready = True
            break
    except Exception:
        time.sleep(0.05)
check("health up", ready)

status, raw, _ = http_json("GET", base + "/v1/models")
models = json.loads(raw)
check("models 200", status == 200)
check("model id", models["data"][0]["id"] == "demo-model")

status, raw, ctype = http_json("POST", base + "/v1/chat/completions", {
    "model": "demo-model",
    "stream": False,
    "messages": [{"role": "user", "content": "ping"}],
})
body = json.loads(raw)
check("non-stream 200", status == 200, ctype)
check("non-stream content", body["choices"][0]["message"]["content"] == "pong",
      repr(body["choices"][0]["message"]))
check("non-stream reasoning", body["choices"][0]["message"].get("reasoning_content") == "думаю")
check("host got user", seen.get("last") == "ping", repr(seen))

# stream
req = urllib.request.Request(
    base + "/v1/chat/completions",
    data=json.dumps({
        "model": "demo-model",
        "stream": True,
        "messages": [{"role": "user", "content": "again"}],
    }).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
chunks = []
with urllib.request.urlopen(req, timeout=10) as resp:
    check("stream content-type", "text/event-stream" in (resp.headers.get("Content-Type") or ""))
    for line in resp:
        text = line.decode("utf-8", "replace").strip()
        if text.startswith("data:"):
            chunks.append(text[5:].strip())
check("stream has DONE", "[DONE]" in chunks, repr(chunks[-3:]))
deltas = []
for item in chunks:
    if item == "[DONE]":
        continue
    obj = json.loads(item)
    delta = obj["choices"][0]["delta"]
    if delta:
        deltas.append(delta)
joined_text = "".join(d.get("content") or "" for d in deltas)
joined_reason = "".join(d.get("reasoning_content") or "" for d in deltas)
check("stream text", joined_text == "pong", repr(deltas))
check("stream reasoning", joined_reason == "думаю", repr(deltas))

print("=== 2b. stream tool_calls ===")
host_t, guest_t = pair()
port_t = free_port()


def tool_complete(messages):
    yield "tool", json.dumps({
        "index": 0,
        "id": "call_1",
        "type": "function",
        "function": {"name": "powershell", "arguments": "{\"command\":\"echo hi\"}"},
    }, ensure_ascii=False)


def run_host_t():
    serve(host_t, tool_complete, once=True)


threading.Thread(target=run_host_t, daemon=True).start()
threading.Thread(target=lambda: model_listen.serve(guest_t, "127.0.0.1", port_t, "demo-model"),
                 daemon=True).start()
for _ in range(50):
    try:
        http_json("GET", f"http://127.0.0.1:{port_t}/health")
        break
    except Exception:
        time.sleep(0.05)
req_t = urllib.request.Request(
    f"http://127.0.0.1:{port_t}/v1/chat/completions",
    data=json.dumps({
        "model": "demo-model",
        "stream": True,
        "messages": [{"role": "user", "content": "run"}],
        "tools": [{"type": "function", "function": {"name": "powershell", "parameters": {}}}],
    }).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
tool_chunks = []
with urllib.request.urlopen(req_t, timeout=10) as resp:
    for line in resp:
        text = line.decode("utf-8", "replace").strip()
        if text.startswith("data:"):
            tool_chunks.append(text[5:].strip())
finish = None
names = []
for item in tool_chunks:
    if item == "[DONE]":
        continue
    obj = json.loads(item)
    ch = obj["choices"][0]
    if ch.get("finish_reason"):
        finish = ch["finish_reason"]
    for tc in (ch.get("delta") or {}).get("tool_calls") or []:
        names.append((tc.get("function") or {}).get("name"))
check("tool stream name", names == ["powershell"], repr(names))
check("tool finish_reason", finish == "tool_calls", repr(finish))
glued = model_listen._parse_tool_pieces(
    '{"index":0,"id":"a","type":"function","function":{"name":"powershell","arguments":"{}"}}'
    '{"index":1,"id":"b","type":"function","function":{"name":"reset","arguments":"{}"}}'
)
check("glued tools", [t["function"]["name"] for t in glued] == ["powershell", "reset"], repr(glued))

print("=== 3. второй запрос при занятом канале -> 429 ===")
host2, guest2 = pair()
port2 = free_port()
gate = threading.Event()


def slow_complete(messages):
    gate.wait(2)
    yield "text", "late"


def run_host2():
    serve(host2, slow_complete, once=True)


threading.Thread(target=run_host2, daemon=True).start()


def run_guest2():
    model_listen.serve(guest2, "127.0.0.1", port2, model_name="x")


threading.Thread(target=run_guest2, daemon=True).start()
for _ in range(50):
    try:
        http_json("GET", f"http://127.0.0.1:{port2}/health")
        break
    except Exception:
        time.sleep(0.05)

def post_slow():
    try:
        http_json("POST", f"http://127.0.0.1:{port2}/v1/chat/completions", {
            "stream": False,
            "messages": [{"role": "user", "content": "a"}],
        }, timeout=5)
    except Exception as exc:
        seen["slow"] = str(exc)


t_slow = threading.Thread(target=post_slow, daemon=True)
t_slow.start()
time.sleep(0.2)
try:
    urllib.request.urlopen(urllib.request.Request(
        f"http://127.0.0.1:{port2}/v1/chat/completions",
        data=json.dumps({"stream": False, "messages": [{"role": "user", "content": "b"}]}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    ), timeout=2)
    check("429 when busy", False, "ожидал ошибку")
except urllib.error.HTTPError as exc:
    check("429 when busy", exc.code == 429, f"code={exc.code}")
except Exception as exc:
    check("429 when busy", False, str(exc))
gate.set()
t_slow.join(5)

print("=== 4. не-loopback -> код 2 ===")
host3, guest3 = pair()
code = model_listen.serve(guest3, "0.0.0.0", free_port(), model_name="x")
check("reject non-loopback", code == 2)

print()
if fails:
    print("FAIL:", ", ".join(fails))
    raise SystemExit(1)
print("OK")
