"""OpenAI-совместимый HTTP на госте поверх C1.

Клиенты (Cline, OpenCode, Qwen Code, Volya) указывают base_url на
http://127.0.0.1:PORT/v1. Патч IDE не нужен. Stdin-режим guest_loop
остаётся отдельным запасным путём без --listen.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from . import app
from .coder import CoderError, Link, ask

DEFAULT_LISTEN = "127.0.0.1:8081"
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# Поля /v1/chat/completions, которые C1 тащит на host → Strata (кроме
# system/messages/model/tools). Без этого Volya/Qwen теряют размышления.
_PASSTHROUGH_KEYS = (
    "reasoning_effort",
    "chat_template_kwargs",
    "reasoning",
    "enable_thinking",
    "max_tokens",
    "max_completion_tokens",
    "stream_options",
    "temperature",
)


def parse_listen(spec: str) -> tuple[str, int]:
    """HOST:PORT → пара; пустой host → 127.0.0.1."""
    host, _, port_s = (spec or DEFAULT_LISTEN).rpartition(":")
    host = host or "127.0.0.1"
    port = int(port_s or "8081")
    return host, port


def text_of(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and "text" in part:
                parts.append(str(part.get("text") or ""))
        return "".join(parts)
    if isinstance(content, dict) and "text" in content:
        return str(content.get("text") or "")
    return str(content)


def openai_to_c1(body: dict, default_model: str = "") -> dict:
    """Тело /v1/chat/completions → объект write_request (system + messages [+ tools/extras])."""
    system_parts: list[str] = []
    messages: list[dict] = []
    for item in body.get("messages") or []:
        if not isinstance(item, dict):
            continue
        role = item.get("role") or "user"
        raw_content = item.get("content")
        text = "" if raw_content is None else text_of(raw_content)
        if role == "system":
            if text:
                system_parts.append(text)
            continue
        if role == "tool":
            messages.append({
                "role": "tool",
                "tool_call_id": item.get("tool_call_id") or "",
                "content": text,
            })
            continue
        if role == "assistant" and item.get("tool_calls"):
            msg: dict[str, Any] = {
                "role": "assistant",
                "content": text if text else None,
                "tool_calls": item["tool_calls"],
            }
            messages.append(msg)
            continue
        messages.append({"role": role, "content": text})
    out: dict[str, Any] = {
        "system": "\n\n".join(system_parts),
        "messages": messages,
    }
    model = (body.get("model") or "").strip() or (default_model or "").strip()
    if model:
        out["model"] = model
    tools = body.get("tools")
    if tools:
        out["tools"] = tools
    for key in _PASSTHROUGH_KEYS:
        if key in body and body[key] is not None:
            out[key] = body[key]
    return out


def _completion_id() -> str:
    return "chatcmpl-" + uuid.uuid4().hex[:24]


def _sse(delta: dict, completion_id: str, model: str,
         finish_reason: str | None = None) -> bytes:
    payload = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def _sse_done(completion_id: str, model: str, finish_reason: str = "stop") -> bytes:
    return (
        _sse({}, completion_id, model, finish_reason=finish_reason)
        + b"data: [DONE]\n\n"
    )


def _json_completion(text: str, reasoning: str, completion_id: str, model: str,
                     tool_calls: list[dict] | None = None) -> bytes:
    message: dict[str, Any] = {
        "role": "assistant",
        "content": text if text else (None if tool_calls else ""),
    }
    if reasoning:
        message["reasoning_content"] = reasoning
    if tool_calls:
        message["tool_calls"] = tool_calls
    payload = {
        "id": completion_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": message,
            "finish_reason": "tool_calls" if tool_calls else "stop",
        }],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _parse_tool_pieces(text: str) -> list[dict]:
    """Один или несколько JSON tool_call подряд (склейка flush на host)."""
    out: list[dict] = []
    decoder = json.JSONDecoder()
    idx = 0
    n = len(text)
    while idx < n:
        while idx < n and text[idx].isspace():
            idx += 1
        if idx >= n:
            break
        try:
            obj, end = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            break
        if isinstance(obj, dict):
            out.append(obj)
        idx = end
    return out


def serve(link: Link, host: str, port: int, model_name: str = "") -> int:
    """Блокирующий HTTP до Ctrl-C. Только loopback."""
    if host not in _LOOPBACK:
        app.warn(f"!! --listen только на localhost, не на {host}")
        return 2
    model_id = (model_name or "").strip() or "rdpconn"
    busy = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _path(self) -> str:
            return urlparse(self.path).path.rstrip("/") or "/"

        def _write(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json_error(self, code: int, message: str) -> None:
            body = json.dumps({"error": {"message": message, "type": "rdpconn"}}, ensure_ascii=False).encode("utf-8")
            self._write(code, body, "application/json; charset=utf-8")

        def do_GET(self) -> None:  # noqa: N802
            path = self._path()
            if path == "/health":
                self._write(200, b'{"status":"ok"}', "application/json; charset=utf-8")
                return
            if path in ("/v1/models", "/models"):
                body = json.dumps({
                    "object": "list",
                    "data": [{
                        "id": model_id,
                        "object": "model",
                        "created": 0,
                        "owned_by": "rdpconn",
                    }],
                }).encode("utf-8")
                self._write(200, body, "application/json; charset=utf-8")
                return
            self._json_error(404, "not found")

        def do_POST(self) -> None:  # noqa: N802
            path = self._path()
            if path not in ("/v1/chat/completions", "/chat/completions"):
                self._json_error(404, "not found")
                return
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._json_error(400, f"не json: {exc}")
                return
            if not isinstance(body, dict):
                self._json_error(400, "тело запроса — объект")
                return
            if not busy.acquire(blocking=False):
                self._json_error(429, "занято: предыдущий запрос ещё идёт")
                return
            try:
                self._chat(body)
            finally:
                busy.release()

        def _chat(self, body: dict) -> None:
            stream = bool(body.get("stream", False))
            c1 = openai_to_c1(body, model_id)
            reply_model = (c1.get("model") or model_id)
            completion_id = _completion_id()
            if stream:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                # close: urllib и прочие читатели без разбора SSE ждут EOF.
                self.send_header("Connection", "close")
                self.end_headers()
                saw_tool = False
                try:
                    for kind, text in ask(link, c1):
                        if not text:
                            continue
                        if kind == "reasoning":
                            self.wfile.write(_sse(
                                {"reasoning_content": text}, completion_id, reply_model))
                            self.wfile.flush()
                            continue
                        if kind == "tool":
                            for tc in _parse_tool_pieces(text):
                                saw_tool = True
                                self.wfile.write(_sse(
                                    {"tool_calls": [tc]}, completion_id, reply_model))
                                self.wfile.flush()
                            continue
                        self.wfile.write(_sse(
                            {"content": text}, completion_id, reply_model))
                        self.wfile.flush()
                    finish = "tool_calls" if saw_tool else "stop"
                    self.wfile.write(_sse_done(completion_id, reply_model, finish))
                    self.wfile.flush()
                except CoderError as exc:
                    # Уже отдали заголовки SSE — сообщаем ошибку куском и DONE.
                    err = {"content": f"[rdpconn] {exc}"}
                    try:
                        self.wfile.write(_sse(err, completion_id, reply_model))
                        self.wfile.write(_sse_done(completion_id, reply_model))
                        self.wfile.flush()
                    except OSError:
                        return
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
                return

            texts: list[str] = []
            reasons: list[str] = []
            tool_calls: list[dict] = []
            try:
                for kind, text in ask(link, c1):
                    if not text:
                        continue
                    if kind == "reasoning":
                        reasons.append(text)
                    elif kind == "tool":
                        tool_calls.extend(_parse_tool_pieces(text))
                    else:
                        texts.append(text)
            except CoderError as exc:
                self._json_error(502, str(exc))
                return
            body_out = _json_completion(
                "".join(texts), "".join(reasons), completion_id, reply_model,
                tool_calls=tool_calls or None,
            )
            self._write(200, body_out, "application/json; charset=utf-8")

    try:
        httpd = ThreadingHTTPServer((host, port), Handler)
    except OSError as exc:
        app.warn(f"!! --listen {host}:{port} не поднялся: {exc}")
        return 2
    app.warn(f"кодер в сессии: OpenAI http://{host}:{port}/v1")
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
    return 0
