# -*- coding: utf-8 -*-
"""mimo-claw 纯协议通道（WS RPC）——供 /v1/chat/completions 的 `/c` 后缀模型用。
协议来源：/opt/qv8/probe/mimo_proto.py（E2E 已验证）。
同步实现：async 侧用 asyncio.to_thread 调用 claw_chat(account, messages)。
流程：ensure instance -> ticket -> wss /ws/proxy -> challenge -> connect(禁带nonce)
      -> sessions.create -> messages.subscribe{key} -> send{key,message}
      -> 收 session.message 的 assistant content[] -> (text, thinking)
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request

from .mimo_protocol import (
    DEFAULT_UA,
    ORIGIN,
    REFERER,
    STUDIO_BASE,
    build_cookie_header,
    build_cookies_from_account,
    build_claw_connect_request,
    build_claw_sessions_create,
    build_claw_sessions_send,
    build_claw_sessions_subscribe,
    build_claw_transcript,
    extract_claw_assistant_parts,
    parse_claw_frame,
)

BASE = STUDIO_BASE
UA = DEFAULT_UA


class ClawError(Exception):
    def __init__(self, code, msg):
        super().__init__("[%s] %s" % (code, msg))
        self.code = code


def _cookie(account):
    return build_cookie_header(build_cookies_from_account(account))


def _req(account, method, path, body=None, timeout=45, expect0=True):
    url = (
        BASE
        + path
        + "?"
        + urllib.parse.urlencode({"mimo-mi-st_ph": account.xiaomichatbot_ph})
    )
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method)
    r.add_header("Cookie", _cookie(account))
    r.add_header("User-Agent", UA)
    r.add_header("Origin", ORIGIN)
    r.add_header("Referer", REFERER)
    if data is not None:
        r.add_header("Content-Type", "application/json")
    try:
        resp = urllib.request.urlopen(r, timeout=timeout)
        raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise ClawError(e.code, e.read().decode("utf-8", "replace")[:200])
    j = json.loads(raw)
    if expect0 and isinstance(j, dict) and j.get("code") not in (0, None):
        raise ClawError(j.get("code"), str(j.get("msg"))[:180])
    return j


def ensure_instance(account, wait=90):
    s = _req(account, "GET", "/open-apis/user/mimo-claw/status")["data"]["status"]
    if s == "AVAILABLE":
        return s
    if s in ("NOT_CREATED", "DESTROYED", "EXPIRED"):
        _req(account, "POST", "/open-apis/user/mimo-claw/create", {})
        deadline = time.time() + wait
        while time.time() < deadline:
            time.sleep(6)
            s = _req(account, "GET", "/open-apis/user/mimo-claw/status")["data"][
                "status"
            ]
            if s == "AVAILABLE":
                return s
            if s in ("FAILED", "ERROR"):
                raise ClawError("state", "create failed: " + s)
        raise ClawError("timeout", "instance not AVAILABLE (last=%s)" % s)
    raise ClawError("state", "unexpected instance state: " + s)


def _transcript(messages, max_chars=8000):
    return build_claw_transcript(messages, max_chars=max_chars)


def claw_chat(account, messages, timeout=120):
    """-> (text, thinking)；失败抛 ClawError。"""
    import websocket  # venv: websocket-client

    prompt = _transcript(messages)
    if not prompt:
        raise ClawError(400, "empty prompt")
    ensure_instance(account)
    ticket = _req(account, "GET", "/open-apis/user/ws/ticket")["data"]["ticket"]
    ws = websocket.create_connection(
        "wss://mimo.mi.com/studio/ws/proxy?ticket=" + urllib.parse.quote(ticket),
        timeout=25,
        header=["Cookie: " + _cookie(account), "User-Agent: " + UA, "Origin: " + ORIGIN, "Referer: " + REFERER],
    )
    try:
        ws.settimeout(5)
        deadline = time.time() + 15
        while time.time() < deadline:  # connect.challenge
            j = parse_claw_frame(ws.recv())
            if j is None:
                continue
            if j.get("event") == "connect.challenge":
                break
        ws.send(json.dumps(build_claw_connect_request("1", UA)))
        connected = False
        deadline = time.time() + 15
        while time.time() < deadline:
            j = parse_claw_frame(ws.recv())
            if j is None:
                continue
            if j.get("type") == "res" and j.get("id") == "1":
                connected = bool(j.get("ok"))
                break
        if not connected:
            raise ClawError("ws", "connect rejected")
        ws.send(json.dumps(build_claw_sessions_create("sc")))
        key = None
        deadline = time.time() + 20
        while time.time() < deadline:
            j = parse_claw_frame(ws.recv())
            if j is None:
                continue
            if j.get("id") == "sc":
                if not j.get("ok"):
                    err = j.get("error") or {}
                    raise ClawError(err.get("code", "create"), err.get("message", ""))
                key = (j.get("payload") or {}).get("key")
                break
        if not key:
            raise ClawError("ws", "no session key")
        ws.send(json.dumps(build_claw_sessions_subscribe(key, "sub")))
        ws.send(json.dumps(build_claw_sessions_send(key, prompt, "s1")))
        thinking, texts = [], []
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                m = ws.recv()
            except Exception:
                continue
            j = parse_claw_frame(m)
            if j is None:
                continue
            if j.get("id") == "s1" and j.get("type") == "res" and not j.get("ok"):
                err = j.get("error") or {}
                raise ClawError(err.get("code", "send"), err.get("message", ""))
            if j.get("event") != "session.message":
                continue
            msg = (j.get("payload") or {}).get("message") or {}
            if msg.get("role") != "assistant":
                continue
            t_parts, th_parts = extract_claw_assistant_parts(msg)
            texts.extend(t_parts)
            thinking.extend(th_parts)
            if texts:
                break
        text = "\n".join(t for t in texts if t).strip()
        think = "\n".join(t for t in thinking if t).strip()
        if not text:
            raise ClawError("timeout", "no assistant text within %ss" % timeout)
        return text, think
    finally:
        try:
            ws.close()
        except Exception:
            pass
