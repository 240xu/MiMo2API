"""MiMo 新站协议纯离线解析/编码层。

仅使用 Python 标准库; 不 import httpx/requests, 不做网络与文件 I/O。"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

STUDIO_BASE = "https://mimo.mi.com/studio"
OPEN_API_BASE = STUDIO_BASE + "/open-apis"
FASTCHAT_API_BASE = STUDIO_BASE + "/fastchat/open-apis"
ORIGIN = "https://mimo.mi.com"
REFERER = "https://mimo.mi.com/studio/"
DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)
DEFAULT_TIMEZONE = "Asia/Shanghai"

PATHS = {
    "bot_config": "/open-apis/bot/config",
    "fastchat_bot_config": "/fastchat/open-apis/bot/config",
    "chat": "/open-apis/react/chat",
    "fastchat_chat": "/fastchat/open-apis/bot/chat",
    "conversation_save": "/open-apis/chat/conversation/save",
    "conversation_delete": "/open-apis/chat/conversation/delete",
    "resource_upload_info": "/open-apis/resource/genUploadInfo",
    "resource_parse": "/open-apis/resource/parse",
    "resource_gen_new_url": "/open-apis/resource/genNewUrl",
    "tts_generate": "/open-apis/tts/v2/generate",
    "tts_status": "/open-apis/tts/generateStatus",
    "asr_recognize": "/open-apis/asr/recognize",
    "asr_status": "/open-apis/asr/recognizeStatus",
    "user_mi_get": "/open-apis/user/mi/get",
    "user_sign_key": "/open-apis/user/sign-key",
    "user_logout": "/open-apis/user/mi/logout",
    "gen_login_url": "/open-apis/v1/genLoginUrl",
    "ws_ticket": "/open-apis/user/ws/ticket",
    "agreement_event": "/open-apis/agreement/event",
    "dialog": "/open-apis/chat/dialog",
    "react_dialog": "/open-apis/react/dialog",
    "host_files": "/open-apis/host-files",
}

EXTRA_ULTRA_MODELS = ["mimo-v2.6-pro-ultraspeed-studio"]
CLAW_MODELS = ["mimo-v2.6-pro/c"]
DUP_ERROR_MARKER = "do not submit repeatedly"
THINK_OPEN = chr(60) + "think" + chr(62)
THINK_CLOSE = chr(60) + "/think" + chr(62)

MIMO_SSE_PREFIXES = frozenset({
    "webSearch", "getTime", "getTimeInfo", "sessionSearch",
    "imageSearch", "fileSearch", "getLocation", "webExtract",
    "getWeather", "calculator",
})
CONTROL_EVENTS = frozenset({
    "doc", "sensitive_query", "sensitive_title", "tip_ratio", "tip_truncate", "quota_alert",
})
CONTROL_MESSAGE_TYPES = frozenset({
    "sensitive_query", "sensitive_title", "tip_ratio", "tip_truncate",
})


def parse_json_body(data: Any) -> Any:
    if data is None:
        return None
    if isinstance(data, (bytes, bytearray)):
        data = data.decode("utf-8", "replace")
    if isinstance(data, str):
        try:
            return json.loads(data)
        except Exception:
            return None
    return data


def normalize_usage(data: Any) -> Optional[dict]:
    if not isinstance(data, dict):
        data = parse_json_body(data)
    if not isinstance(data, dict):
        return None
    src = data.get("usage") if isinstance(data.get("usage"), dict) else data
    keys = (
        "promptTokens", "completionTokens", "totalTokens",
        "prompt_tokens", "completion_tokens", "total_tokens", "nativeUsage",
    )
    if not any(k in src for k in keys):
        return None
    pt = src.get("promptTokens", src.get("prompt_tokens", 0)) or 0
    ct = src.get("completionTokens", src.get("completion_tokens", 0)) or 0
    tt = src.get("totalTokens", src.get("total_tokens", 0)) or 0
    if not tt:
        tt = pt + ct
    return {
        "promptTokens": pt,
        "completionTokens": ct,
        "totalTokens": tt,
        "nativeUsage": src.get("nativeUsage") or {},
    }


def _pick_error_text(value: Any, depth: int = 0) -> str:
    if depth > 4:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("content", "message", "msg", "error", "detail", "reason"):
            if key in value:
                txt = _pick_error_text(value[key], depth + 1)
                if txt:
                    return txt
        for item in value.values():
            txt = _pick_error_text(item, depth + 1)
            if txt:
                return txt
    elif isinstance(value, list):
        for item in value:
            txt = _pick_error_text(item, depth + 1)
            if txt:
                return txt
    return ""


def extract_error_text(raw: str, parsed: Any = None) -> str:
    text = _pick_error_text(parsed) if parsed is not None else ""
    if not text:
        text = (raw or "").strip()
    return text or "MiMo upstream error"


@dataclass
class ErrorInfo:
    status_code: int
    message: str
    code: Optional[int] = None
    login_url: Optional[str] = None
    error_type: str = "upstream_error"
    duplicate: bool = False
    banned: bool = False
    verify_required: bool = False
    balance_insufficient: bool = False
    raw: str = ""


def parse_error_payload(status_code: int, body: Any) -> ErrorInfo:
    raw = body if isinstance(body, str) else (
        json.dumps(body, ensure_ascii=False) if body is not None else ""
    )
    parsed = parse_json_body(raw)
    if parsed is None and isinstance(body, (dict, list)):
        parsed = body
    message = extract_error_text(raw, parsed)
    code = None
    login_url = None
    error_type = "upstream_error"
    if isinstance(parsed, dict):
        for key in ("code", "status", "statusCode"):
            if parsed.get(key) is not None:
                try:
                    code = int(parsed.get(key))
                except Exception:
                    code = None
                break
        login_url = parsed.get("loginUrl") or parsed.get("login_url")
        err = parsed.get("error")
        if isinstance(err, dict):
            error_type = str(err.get("type") or err.get("code") or error_type)
        elif isinstance(err, str) and err:
            error_type = err
        if parsed.get("type") == "error":
            error_type = "error"
    status_int = 0
    try:
        status_int = int(status_code or 0)
    except Exception:
        status_int = 0
    lower = raw.lower()
    dup = DUP_ERROR_MARKER in lower
    banned = status_int in (451, 461) or code in (451, 461)
    verify = code in (87001, 20031)
    balance = code == 1113 or "余额不足" in raw
    if login_url or status_int == 401 or code == 401:
        if error_type == "upstream_error":
            error_type = "auth_required"
    if dup:
        error_type = "duplicate"
    elif banned:
        error_type = "banned"
    elif verify:
        error_type = "verify_required"
    elif balance:
        error_type = "balance_insufficient"
    return ErrorInfo(
        status_code=status_int or (code or 0),
        message=message,
        code=code,
        login_url=login_url,
        error_type=error_type,
        duplicate=dup,
        banned=banned,
        verify_required=verify,
        balance_insufficient=balance,
        raw=raw,
    )


class MimoApiError(Exception):
    """上游协议/HTTP 错误; 兼容旧构造 (status_code, response_body)。"""

    def __init__(self, status_code: int, response_body: Any = "", message: Optional[str] = None):
        if isinstance(response_body, str):
            body = response_body
        elif response_body is None:
            body = ""
        else:
            body = json.dumps(response_body, ensure_ascii=False)
        self.status_code = int(status_code or 0)
        self.response_body = body
        self.info = parse_error_payload(self.status_code, body)
        self.message = message or self.info.message
        self.code = self.info.code
        self.login_url = self.info.login_url
        self.category = self.info.error_type
        super().__init__("MiMo API error %s: %s" % (self.status_code, self.message[:200]))


@dataclass
class SSEEvent:
    event: Optional[str] = None
    data: str = ""
    id: Optional[str] = None
    retry: Optional[str] = None
    raw: str = ""


class SSEDecoder:
    def __init__(self):
        self._buf = ""
        self._event: Optional[str] = None
        self._data: List[str] = []
        self._id: Optional[str] = None
        self._retry: Optional[str] = None
        self._raw: List[str] = []
        self._bom_done = False

    def feed(self, chunk: Any) -> List[SSEEvent]:
        if isinstance(chunk, (bytes, bytearray)):
            chunk = chunk.decode("utf-8", "replace")
        chunk = str(chunk or "")
        if not chunk:
            return []
        if not self._bom_done:
            self._bom_done = True
            if chunk.startswith("\ufeff"):
                chunk = chunk[1:]
        self._buf += chunk
        out: List[SSEEvent] = []
        while True:
            idx = self._buf.find("\n")
            if idx < 0:
                break
            line = self._buf[:idx]
            self._buf = self._buf[idx + 1:]
            if line.endswith("\r"):
                line = line[:-1]
            out.extend(self._on_line(line))
        return out

    def flush(self) -> List[SSEEvent]:
        out: List[SSEEvent] = []
        if self._buf:
            line = self._buf
            self._buf = ""
            if line.endswith("\r"):
                line = line[:-1]
            out.extend(self._on_line(line))
        ev = self._dispatch()
        if ev is not None:
            out.append(ev)
        return out

    def _on_line(self, line: str) -> List[SSEEvent]:
        if line == "":
            ev = self._dispatch()
            return [ev] if ev is not None else []
        if line.startswith(":"):
            return []
        if ":" in line:
            field, value = line.split(":", 1)
            if value.startswith(" "):
                value = value[1:]
        else:
            field, value = line, ""
        self._raw.append(line)
        if field == "event":
            self._event = value
        elif field == "data":
            self._data.append(value)
        elif field == "id":
            self._id = value
        elif field == "retry":
            self._retry = value
        return []

    def _dispatch(self) -> Optional[SSEEvent]:
        if not self._data and self._event is None:
            self._raw = []
            return None
        ev = SSEEvent(
            event=self._event,
            data="\n".join(self._data),
            id=self._id,
            retry=self._retry,
            raw="\n".join(self._raw),
        )
        self._event = None
        self._data = []
        self._id = None
        self._retry = None
        self._raw = []
        return ev


@dataclass
class NormalizedEvent:
    kind: str
    value: Any = None



class MimoSSEParser:
    """把 MiMo 原始 SSE 字节流转换为语义事件。

    kind: dialogId / text / reasoning / usage / citations / control / finish
    错误事件抛 MimoApiError (重复提交 429, 其他 502)。
    """

    def __init__(self):
        self._dec = SSEDecoder()
        self._mode: Optional[str] = None
        self._probe = ""
        self._raw_chunks: List[str] = []
        self._done = False

    def feed(self, chunk: Any) -> List[NormalizedEvent]:
        if self._done:
            return []
        if isinstance(chunk, (bytes, bytearray)):
            chunk = chunk.decode("utf-8", "replace")
        chunk = str(chunk or "")
        if not chunk:
            return []
        if self._mode is None:
            self._probe += chunk
            probe = self._probe.lstrip()
            if not probe:
                return []
            if probe[0] in "{<[":
                self._mode = "raw"
                self._raw_chunks = [self._probe]
                self._probe = ""
                return []
            self._mode = "sse"
            chunk = self._probe
            self._probe = ""
        if self._mode == "raw":
            self._raw_chunks.append(chunk)
            return []
        out: List[NormalizedEvent] = []
        for ev in self._dec.feed(chunk):
            out.extend(self._convert(ev))
            if self._done:
                break
        return out

    def finish(self) -> List[NormalizedEvent]:
        if self._done:
            return []
        out: List[NormalizedEvent] = []
        if self._mode == "raw":
            self._mode = "done"
            self._done = True
            raw = "".join(self._raw_chunks).strip()
            parsed = parse_json_body(raw)
            if isinstance(parsed, dict):
                code = parsed.get("code")
                if (code not in (0, None)) or parsed.get("loginUrl"):
                    status = code if isinstance(code, int) else 502
                    raise MimoApiError(status, raw)
            return out
        if self._mode is None:
            self._mode = "done"
            self._done = True
            return out
        for ev in self._dec.flush():
            out.extend(self._convert(ev))
            if self._done:
                break
        self._mode = "done"
        self._done = True
        return out

    def _convert(self, ev: SSEEvent) -> List[NormalizedEvent]:
        evname = (ev.event or "").strip()
        data = (ev.data or "").strip()
        if data == "[DONE]":
            self._done = True
            return [NormalizedEvent("finish", {"content": "[DONE]"})]
        if not data and evname not in ("finish",):
            return []
        parsed = parse_json_body(data)
        if evname == "error":
            text = extract_error_text(data, parsed)
            raise MimoApiError(429 if DUP_ERROR_MARKER in text else 502, text)
        if evname == "finish":
            self._done = True
            return [NormalizedEvent("finish", parsed if parsed is not None else data)]
        if evname == "dialogId":
            return [NormalizedEvent("dialogId", parsed if parsed is not None else data)]
        if evname == "usage":
            u = normalize_usage(parsed if parsed is not None else data)
            return [NormalizedEvent("usage", u)] if u else []
        if evname == "web_search":
            return [NormalizedEvent("citations", parsed if parsed is not None else data)]
        if evname in CONTROL_EVENTS:
            return [NormalizedEvent("control", (evname, parsed if parsed is not None else data))]
        if evname == "message":
            if not isinstance(parsed, dict):
                return []
            return self._convert_dict(parsed, data, is_event=True)
        if evname:
            if isinstance(parsed, dict) and (
                parsed.get("messageType") == "error" or parsed.get("type") == "error"
            ):
                text = extract_error_text(data, parsed)
                raise MimoApiError(429 if DUP_ERROR_MARKER in text else 502, text)
            return []
        return self._convert_legacy(parsed, data)

    def _convert_dict(self, parsed: dict, raw: str, is_event: bool) -> List[NormalizedEvent]:
        mt = parsed.get("messageType") or ""
        if mt == "error" or (not is_event and parsed.get("type") == "error"):
            text = extract_error_text(raw, parsed)
            raise MimoApiError(429 if DUP_ERROR_MARKER in text else 502, text)
        if mt in CONTROL_MESSAGE_TYPES:
            return [NormalizedEvent("control", (mt, parsed))]
        out: List[NormalizedEvent] = []
        rc = parsed.get("reasoningContent")
        if rc:
            rc_text = str(rc).replace("\x00", "")
            if rc_text:
                out.append(NormalizedEvent("reasoning", rc_text))
        c = parsed.get("content")
        emit_content = False
        if isinstance(c, str) and c != "":
            if is_event:
                emit_content = True
            elif parsed.get("type") == "text" or mt:
                emit_content = True
        if emit_content:
            c = c.replace("\x00", "")
            if c:
                if DUP_ERROR_MARKER in c:
                    raise MimoApiError(429, c)
                if c.strip() not in MIMO_SSE_PREFIXES:
                    out.append(NormalizedEvent("text", c))
        u = normalize_usage(parsed)
        if u:
            out.append(NormalizedEvent("usage", u))
        return out

    def _convert_legacy(self, parsed: Any, raw: str) -> List[NormalizedEvent]:
        if isinstance(parsed, list):
            return [NormalizedEvent("citations", parsed)]
        if isinstance(parsed, str):
            text = parsed.replace("\x00", "")
            if text and text.strip() not in MIMO_SSE_PREFIXES:
                return [NormalizedEvent("text", text)]
            return []
        if not isinstance(parsed, dict):
            return []
        return self._convert_dict(parsed, raw, is_event=False)


def parse_chat_stream(data: Any) -> List[NormalizedEvent]:
    parser = MimoSSEParser()
    events = parser.feed(data)
    events.extend(parser.finish())
    return events


def split_think_tags(text: str) -> Tuple[str, str]:
    text = text or ""
    start = text.find(THINK_OPEN)
    if start == -1:
        return text, ""
    body_start = start + len(THINK_OPEN)
    end = text.find(THINK_CLOSE, body_start)
    if end == -1:
        return text, ""
    think_content = text[body_start:end]
    content = text[:start] + text[end + len(THINK_CLOSE):]
    return content, think_content


parse_think_tags = split_think_tags


def aggregate_chat_events(events: Iterable[NormalizedEvent]) -> dict:
    texts: List[str] = []
    thinks: List[str] = []
    citations: List[Any] = []
    controls: List[Any] = []
    dialog_id: Any = None
    usage = {"promptTokens": 0, "completionTokens": 0, "totalTokens": 0, "nativeUsage": {}}
    for ev in events:
        if ev.kind == "text":
            texts.append(ev.value)
        elif ev.kind == "reasoning":
            thinks.append(ev.value)
        elif ev.kind == "usage":
            usage = ev.value
        elif ev.kind == "citations":
            if isinstance(ev.value, list):
                citations.extend(ev.value)
            else:
                citations.append(ev.value)
        elif ev.kind == "dialogId":
            dialog_id = ev.value
        elif ev.kind == "control":
            controls.append(ev.value)
    full_text = "".join(texts).replace("\x00", "")
    if not full_text:
        for item in controls:
            if not (isinstance(item, tuple) and len(item) == 2):
                continue
            cname, cval = item
            if cname in ("sensitive_query", "sensitive_title") and isinstance(cval, dict):
                ctext = cval.get("content")
                if isinstance(ctext, str) and ctext.strip():
                    full_text = ctext
                    break
    full_think = "".join(thinks).replace("\x00", "")
    if full_think:
        content, think_content = full_text, full_think
    else:
        content, think_content = split_think_tags(full_text)
    return {
        "content": content,
        "thinking": think_content,
        "usage": usage,
        "citations": citations,
        "dialog_id": dialog_id,
        "controls": controls,
    }


def parse_chat_response(data: Any) -> dict:
    return aggregate_chat_events(parse_chat_stream(data))


class ThinkStreamState:
    def __init__(self):
        self.state = "init"

    def feed(self, kind: str, value: Any) -> List[dict]:
        out: List[dict] = []
        if kind == "reasoning":
            if self.state == "init":
                out.append({"type": "text", "content": THINK_OPEN})
                self.state = "think"
            if self.state == "think":
                out.append({"type": "text", "content": value})
            else:
                out.append({"type": "text", "content": THINK_OPEN + value + THINK_CLOSE})
        elif kind == "text":
            if self.state == "think":
                out.append({"type": "text", "content": THINK_CLOSE})
                self.state = "done"
            elif self.state == "init":
                self.state = "done"
            out.append({"type": "text", "content": value})
        return out

    def close(self) -> List[dict]:
        if self.state == "think":
            self.state = "done"
            return [{"type": "text", "content": THINK_CLOSE}]
        return []


def is_ultraspeed_model(model: str) -> bool:
    return "ultraspeed" in (model or "").lower()


def chat_url_for_model(model: str) -> str:
    if is_ultraspeed_model(model):
        return STUDIO_BASE + PATHS["fastchat_chat"]
    return STUDIO_BASE + PATHS["chat"]


def chat_url_for_body(body: dict) -> str:
    model = ((body or {}).get("modelConfig") or {}).get("model") or ""
    return chat_url_for_model(model)


def build_headers(
    json_content: bool = True,
    cookie_header: Optional[str] = None,
    extra: Optional[dict] = None,
) -> dict:
    headers = {
        "Accept": "*/*",
        "Origin": ORIGIN,
        "Referer": REFERER,
        "User-Agent": DEFAULT_UA,
        "x-timezone": DEFAULT_TIMEZONE,
    }
    if json_content:
        headers["Content-Type"] = "application/json"
    if cookie_header:
        headers["Cookie"] = cookie_header
    if extra:
        headers.update(extra)
    return headers


def build_cookies(
    service_token: str,
    user_id: str,
    xiaomichatbot_ph: str,
    slh: Optional[str] = None,
) -> dict:
    cookies = {
        "mimo-mi-st_serviceToken": service_token,
        "mimo-mi-st_ph": xiaomichatbot_ph,
        "userId": user_id,
    }
    if slh:
        cookies["mimo-mi-st_slh"] = slh
    return cookies


def build_cookies_from_account(account: Any) -> dict:
    if isinstance(account, dict):
        return build_cookies(
            account.get("service_token", ""),
            account.get("user_id", ""),
            account.get("xiaomichatbot_ph", ""),
            account.get("slh"),
        )
    return build_cookies(
        getattr(account, "service_token", ""),
        getattr(account, "user_id", ""),
        getattr(account, "xiaomichatbot_ph", ""),
        getattr(account, "slh", None),
    )


def build_cookie_header(cookies: dict) -> str:
    return "; ".join("%s=%s" % (k, v) for k, v in (cookies or {}).items() if v)


def build_params(ph: str, **extra: Any) -> dict:
    params = {"mimo-mi-st_ph": ph}
    params.update({k: v for k, v in extra.items() if v is not None})
    return params


def build_chat_body(
    query: str,
    thinking: bool = False,
    model: str = "mimo-v2.5-pro",
    multi_medias: Optional[list] = None,
    attachments: Optional[list] = None,
    conversation_id: Optional[str] = None,
    msg_id: Optional[str] = None,
    temperature: Optional[float] = None,
    top_p: Optional[float] = None,
    reasoning_effort: Optional[str] = None,
    web_search_status: str = "disabled",
) -> dict:
    model_config: dict = {
        "enableThinking": bool(thinking),
        "webSearchStatus": web_search_status,
        "model": model,
    }
    if temperature is not None:
        model_config["temperature"] = temperature
    if top_p is not None:
        model_config["topP"] = top_p
    if reasoning_effort:
        model_config["reasoning_effort"] = reasoning_effort
    elif thinking:
        model_config["reasoning_effort"] = "high"
    return {
        "msgId": msg_id or uuid.uuid4().hex[:32],
        "conversationId": conversation_id or uuid.uuid4().hex[:32],
        "query": query,
        "modelConfig": model_config,
        "multiMedias": multi_medias or [],
        "attachments": attachments or [],
    }



def build_conversation_save_body(conversation_id: str, title: str = "新对话", conv_type: str = "chat") -> dict:
    return {"conversationId": conversation_id, "title": title, "type": conv_type}


def build_conversation_delete_body(conversation_ids: Sequence[str]) -> list:
    return list(conversation_ids or [])


def build_upload_info_body(file_name: str, md5: str) -> dict:
    return {"fileName": file_name, "fileContentMd5": md5}


def build_resource_parse_params(file_url: str, object_name: str, model: str, ph: str) -> dict:
    return {
        "fileUrl": file_url,
        "objectName": object_name,
        "model": model,
        "mimo-mi-st_ph": ph,
    }


def build_put_headers(md5: str) -> dict:
    return {"Content-Type": "application/octet-stream", "content-md5": md5}


def md5_hex(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def build_tts_generate_body(
    conversation_id: str,
    msg_id: str,
    user_content: str,
    text: str,
    audio_config: dict,
    model_code: str,
    scene: str = "BRIEF_DESCRIPTION",
) -> dict:
    return {
        "conversationId": conversation_id,
        "msgId": msg_id,
        "content": {
            "messages": [
                {"role": "user", "content": user_content},
                {"role": "assistant", "content": text},
            ],
            "audio": audio_config,
        },
        "modelConfig": {"modelCode": model_code, "scene": scene},
    }


def build_asr_recognize_body(
    conversation_id: str,
    msg_id: str,
    audio_url: str,
    language: str = "auto",
    model_code: str = "mimo-v2.5-asr",
) -> dict:
    return {
        "conversationId": conversation_id,
        "msgId": msg_id,
        "audioUrl": audio_url,
        "language": language,
        "modelConfig": {"modelCode": model_code},
    }


def generate_tts_style(speed: float, style_hint: str = "") -> str:
    if style_hint:
        return style_hint
    if speed < 0.8:
        return "语速较慢，声音沉稳柔和"
    if speed > 1.2:
        return "语速稍快，声音明亮有活力"
    return "语速正常，声音自然流畅"


def _require_code0(data: Any) -> dict:
    j = parse_json_body(data)
    if not isinstance(j, dict):
        raise MimoApiError(502, str(data)[:500])
    if j.get("code") not in (0, None):
        raise MimoApiError(502, json.dumps(j, ensure_ascii=False))
    return j


def parse_upload_info(data: Any) -> dict:
    j = _require_code0(data)
    d = j.get("data")
    if not isinstance(d, dict) or not d.get("uploadUrl") or not d.get("resourceUrl") or not d.get("objectName"):
        raise MimoApiError(502, json.dumps(j, ensure_ascii=False))
    return d


def parse_resource_parse(data: Any) -> dict:
    j = _require_code0(data)
    d = j.get("data")
    if not isinstance(d, dict) or not d.get("id"):
        raise MimoApiError(502, json.dumps(j, ensure_ascii=False))
    return d


def parse_conversation_save(data: Any) -> dict:
    j = _require_code0(data)
    d = j.get("data")
    if not isinstance(d, dict):
        raise MimoApiError(502, json.dumps(j, ensure_ascii=False))
    return d


def parse_conversation_delete(data: Any) -> bool:
    j = parse_json_body(data)
    return isinstance(j, dict) and j.get("code") == 0


def parse_tts_generate(data: Any) -> str:
    j = _require_code0(data)
    task_id = (j.get("data") or {}).get("taskId")
    if task_id is None:
        raise MimoApiError(502, json.dumps(j, ensure_ascii=False))
    return str(task_id)


parse_asr_recognize = parse_tts_generate


def parse_tts_status(data: Any) -> dict:
    j = _require_code0(data)
    d = j.get("data") or {}
    return {
        "task_id": d.get("taskId"),
        "status": d.get("status") or "unknown",
        "audio_url": d.get("audioUrl") or "",
        "audit": d.get("audit"),
        "raw": j,
    }


def parse_asr_status(data: Any) -> dict:
    j = _require_code0(data)
    d = j.get("data") or {}
    return {
        "task_id": d.get("taskId"),
        "status": d.get("status") or "unknown",
        "text": d.get("text") or "",
        "audit": d.get("audit"),
        "raw": j,
    }


def parse_user_info(data: Any) -> dict:
    j = _require_code0(data)
    d = j.get("data")
    if not isinstance(d, dict):
        raise MimoApiError(502, json.dumps(j, ensure_ascii=False))
    return d


def parse_sign_key(data: Any) -> dict:
    j = parse_json_body(data)
    if not isinstance(j, dict) or not j.get("signKey"):
        raise MimoApiError(502, str(data)[:300])
    return {
        "sign_key": j.get("signKey"),
        "expires_at": j.get("expiresAt"),
        "epoch": j.get("epoch"),
    }


def parse_login_url_response(status_code: int, headers: Any, body: Any = "") -> str:
    location = ""
    if headers is not None:
        try:
            location = headers.get("location") or headers.get("Location") or ""
        except Exception:
            location = ""
    if location:
        return location
    parsed = parse_json_body(body)
    if isinstance(parsed, dict):
        return parsed.get("loginUrl") or parsed.get("login_url") or ""
    return ""


def compute_x_sign(
    sign_key: str,
    method: str,
    pathname: str,
    query: Any = None,
    body: Any = b"",
    timestamp: Optional[int] = None,
) -> str:
    if isinstance(body, (bytes, bytearray)):
        body_bytes = bytes(body)
    elif body is None:
        body_bytes = b""
    elif isinstance(body, str):
        body_bytes = body.encode("utf-8")
    else:
        body_bytes = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    body_md5 = hashlib.md5(body_bytes).hexdigest()
    if isinstance(query, str):
        items = urllib.parse.parse_qsl(query, keep_blank_values=True)
    elif isinstance(query, dict):
        items = list(query.items())
    else:
        items = list(query or [])
    sorted_query = "&".join(
        "%s=%s" % (k, v) for k, v in sorted((str(k), str(v)) for k, v in items)
    )
    ts = int(time.time() if timestamp is None else timestamp)
    payload = "\n".join([method.upper(), pathname, sorted_query, body_md5, str(ts)])
    return hmac.new(sign_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def model_kind(name: str) -> str:
    n = (name or "").lower()
    if "asr" in n:
        return "asr"
    if any(t in n for t in ("tts", "voiceclone", "voicedesign")):
        return "tts"
    return "chat"


def parse_model_version(name: str):
    m = re.search(r"v(\d+)(?:\.(\d+))?", (name or "").lower())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2) or 0)


def latest_series(names: Iterable[str]) -> List[str]:
    groups = {"chat": [], "tts": [], "asr": []}
    for n in names:
        groups[model_kind(n)].append(n)
    out: List[str] = []
    for kind in ("chat", "tts", "asr"):
        ver_map = [(n, parse_model_version(n)) for n in groups[kind]]
        versioned = [(n, v) for n, v in ver_map if v]
        if not versioned:
            continue
        latest = max(v for _, v in versioned)
        out.extend(n for n, v in versioned if v == latest)
    return out


def extract_models_from_config(config: Any) -> List[str]:
    j = parse_json_body(config)
    if not isinstance(j, dict):
        return []
    data = j.get("data") if isinstance(j.get("data"), dict) else j
    names: List[str] = []
    seen = set()
    for key in ("modelConfigListNg", "modelConfigList"):
        for item in data.get(key) or []:
            name = (item or {}).get("model")
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return names


def build_model_catalog(
    bot_config: Any = None,
    fastchat_config: Any = None,
    extra_ultra: Optional[Sequence[str]] = None,
    claw_models: Optional[Sequence[str]] = None,
) -> Tuple[List[str], Dict[str, dict]]:
    raw: List[str] = []
    seen = set()
    for cfg in (bot_config, fastchat_config):
        for name in extract_models_from_config(cfg):
            if name not in seen:
                seen.add(name)
                raw.append(name)
    for name in (EXTRA_ULTRA_MODELS if extra_ultra is None else extra_ultra):
        if name not in seen:
            seen.add(name)
            raw.append(name)
    for name in (CLAW_MODELS if claw_models is None else claw_models):
        if name not in seen:
            seen.add(name)
            raw.append(name)
    ultra_names = [n for n in raw if "ultraspeed" in n.lower()]
    base_names = [n for n in raw if "ultraspeed" not in n.lower()]
    models = list(dict.fromkeys(ultra_names + latest_series(base_names)))
    meta = {n: {"owned_by": model_kind(n), "kind": model_kind(n)} for n in models}
    return models, meta


def model_context(model_id: str) -> Optional[dict]:
    m = (model_id or "").lower()
    if any(prefix in m for prefix in ("v2.5-pro", "v2-pro", "v2.5")):
        return {"context_length": 1048576, "max_output_tokens": 131072}
    if "v2.6-pro" in m:
        return {"context_length": 1048576, "max_output_tokens": 131072}
    if "v2.6-flash" in m or "v2-flash" in m:
        return {"context_length": 262144, "max_output_tokens": 65536}
    if "v2-omni" in m:
        return {"context_length": 262144, "max_output_tokens": 131072}
    return None


_ACCOUNT_ALIASES = {
    "mimo-mi-st_servicetoken": "service_token",
    "xiaomichatbot_servicetoken": "service_token",
    "servicetoken": "service_token",
    "mimo-mi-st_ph": "xiaomichatbot_ph",
    "xiaomichatbot_ph": "xiaomichatbot_ph",
    "userid": "user_id",
    "user_id": "user_id",
    "mimo-mi-st_slh": "slh",
}
_ALIAS_GROUPS = {
    "service_token": ["mimo-mi-st_serviceToken", "xiaomichatbot_serviceToken", "serviceToken"],
    "user_id": ["userId"],
    "xiaomichatbot_ph": ["mimo-mi-st_ph", "xiaomichatbot_ph"],
    "slh": ["mimo-mi-st_slh"],
}


def parse_cookie_string(cookie_text: Any) -> Dict[str, str]:
    if not cookie_text:
        return {}
    text = str(cookie_text).strip()
    text = re.sub(r"(?i)^cookie\s*:\s*", "", text)
    if ";" not in text and "\n" in text:
        parts = text.splitlines()
    else:
        parts = text.split(";")
    out: Dict[str, str] = {}
    for part in parts:
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        v = v.strip().strip("\"'")
        if k:
            out[k] = v
    return out


def normalize_account_fields(mapping: Any) -> Dict[str, str]:
    out = {"service_token": "", "user_id": "", "xiaomichatbot_ph": "", "slh": ""}
    if not isinstance(mapping, dict):
        return out
    for k, v in mapping.items():
        field = _ACCOUNT_ALIASES.get(str(k).strip().lower())
        if not field:
            continue
        if isinstance(v, str):
            v = v.strip().strip("\"'")
        elif v is None:
            v = ""
        else:
            v = str(v)
        if v and not out.get(field):
            out[field] = v
    return out


def _extract_fields_from_text(text: str) -> Dict[str, str]:
    out = {"service_token": "", "user_id": "", "xiaomichatbot_ph": "", "slh": ""}
    for field, names in _ALIAS_GROUPS.items():
        for name in names:
            m = re.search(re.escape(name) + r'="?([^";\s&]+)', text or "")
            if m:
                out[field] = m.group(1).strip("\"'")
                break
    return out


def _shell_unquote(value: str) -> str:
    value = (value or "").strip()
    if value.startswith("$'") or value.startswith('$"'):
        value = value[2:]
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return value


def parse_curl_command(curl_command: Any) -> Optional[dict]:
    if not curl_command:
        return None
    text = str(curl_command)
    text = re.sub(r"\\\s*\r?\n", " ", text)
    text = re.sub(r"\^\s*\r?\n", " ", text)
    cookie_text = ""
    flag_re = re.compile(r"(?:^|\s)(?:-b|--cookie)\s+(\$?'[^']*'|\$?\"[^\"]*\"|\S+)")
    hdr_re = re.compile(r"(?:^|\s)(?:-H|--header)\s+(\$?'[^']*'|\$?\"[^\"]*\"|\S+)")
    for m in flag_re.finditer(text):
        candidate = _shell_unquote(m.group(1)).strip()
        if candidate:
            cookie_text = candidate
            break
    if not cookie_text:
        for m in hdr_re.finditer(text):
            candidate = _shell_unquote(m.group(1)).strip()
            if re.match(r"(?i)^cookie\s*:", candidate):
                cookie_text = re.sub(r"(?i)^cookie\s*:\s*", "", candidate)
                break
    fields: Dict[str, str] = {}
    if cookie_text:
        fields = normalize_account_fields(parse_cookie_string(cookie_text))
    if not fields.get("service_token"):
        fields = _extract_fields_from_text(cookie_text or text)
    if not fields.get("service_token"):
        return None
    return fields


def parse_account_input(data: Any) -> Optional[dict]:
    if data is None:
        return None
    if isinstance(data, dict):
        fields = {"service_token": "", "user_id": "", "xiaomichatbot_ph": "", "slh": ""}
        for key in ("cookie", "cookies", "cookie_header", "cookieHeader"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                got = normalize_account_fields(parse_cookie_string(val))
                for k, v in got.items():
                    if v and not fields.get(k):
                        fields[k] = v
            elif isinstance(val, dict):
                got = normalize_account_fields(val)
                for k, v in got.items():
                    if v and not fields.get(k):
                        fields[k] = v
        direct = normalize_account_fields(data)
        for k, v in direct.items():
            if v and not fields.get(k):
                fields[k] = v
        return fields if any(fields.values()) else None
    if isinstance(data, (bytes, bytearray)):
        text = data.decode("utf-8", "replace")
    else:
        text = str(data)
    text_stripped = text.strip()
    if not text_stripped:
        return None
    if "curl" in text_stripped.lower() or re.search(r"\s-(?:H|b)\s", " " + text_stripped):
        fields = parse_curl_command(text_stripped)
        if fields:
            return fields
    fields = normalize_account_fields(parse_cookie_string(text_stripped))
    if not fields.get("service_token"):
        fields = _extract_fields_from_text(text_stripped)
    return fields if any(fields.values()) else None


def build_claw_request(request_id: str, method: str, params: Optional[dict] = None) -> dict:
    return {"type": "req", "id": request_id, "method": method, "params": params or {}}


def build_claw_connect_request(request_id: str = "1", ua: str = DEFAULT_UA) -> dict:
    return build_claw_request(
        request_id,
        "connect",
        {
            "minProtocol": 3,
            "maxProtocol": 4,
            "client": {
                "id": "cli",
                "version": "mimo-claw-ui",
                "platform": "Linux",
                "mode": "cli",
            },
            "role": "operator",
            "scopes": [
                "operator.admin",
                "operator.read",
                "operator.write",
                "operator.approvals",
                "operator.pairing",
            ],
            "caps": ["tool-events"],
            "userAgent": ua,
            "locale": "en-US",
        },
    )


def build_claw_sessions_create(request_id: str = "sc") -> dict:
    return build_claw_request(request_id, "sessions.create", {})


def build_claw_sessions_subscribe(key: str, request_id: str = "sub") -> dict:
    return build_claw_request(request_id, "sessions.messages.subscribe", {"key": key})


def build_claw_sessions_send(key: str, prompt: str, request_id: str = "s1") -> dict:
    return build_claw_request(request_id, "sessions.send", {"key": key, "message": prompt})


def parse_claw_frame(raw: Any) -> Optional[dict]:
    j = parse_json_body(raw)
    return j if isinstance(j, dict) else None


def extract_claw_assistant_parts(message: dict) -> Tuple[List[str], List[str]]:
    texts: List[str] = []
    thinks: List[str] = []
    for part in (message or {}).get("content") or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "thinking":
            thinks.append(part.get("thinking") or "")
        elif part.get("type") == "text":
            texts.append(part.get("text") or "")
    return texts, thinks


def build_claw_transcript(messages: Any, max_chars: int = 8000) -> str:
    lines: List[str] = []
    for m in list(messages or [])[-14:]:
        if isinstance(m, dict):
            role = m.get("role") or "?"
            content = m.get("content")
        else:
            role = getattr(m, "role", None) or "?"
            content = getattr(m, "content", None)
        if isinstance(content, list):
            content = "\n".join(
                p.get("text", "") for p in content
                if isinstance(p, dict) and p.get("type") == "text"
            )
        if not isinstance(content, str) or not content.strip():
            continue
        lines.append("%s: %s" % (role, content.strip()))
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[-max_chars:]
    return text

