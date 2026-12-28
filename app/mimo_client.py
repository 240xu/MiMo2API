"""Mimo API 客户端 (协议解析全部委托 app.mimo_protocol 离线层)。"""

import asyncio
import os
from typing import Any, AsyncIterator, Tuple

import httpx

from .config import MimoAccount
from .mimo_protocol import (
    FASTCHAT_API_BASE,
    MimoApiError,
    MimoSSEParser,
    NormalizedEvent,
    PATHS,
    STUDIO_BASE,
    ThinkStreamState,
    aggregate_chat_events,
    build_asr_recognize_body,
    build_chat_body,
    build_conversation_delete_body,
    build_conversation_save_body,
    build_cookies_from_account,
    build_headers,
    build_params,
    build_resource_parse_params,
    build_tts_generate_body,
    build_upload_info_body,
    chat_url_for_body,
    extract_error_text,
    normalize_usage,
    parse_asr_status,
    parse_conversation_delete,
    parse_conversation_save,
    parse_json_body,
    parse_login_url_response,
    parse_resource_parse,
    parse_sign_key,
    parse_tts_generate,
    parse_tts_status,
    parse_upload_info,
    parse_user_info,
    split_think_tags,
)

MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0
RETRY_MAX_DELAY = 10.0


class MimoClient:
    API_URL = STUDIO_BASE + PATHS["chat"]
    FASTCHAT_API_URL = STUDIO_BASE + PATHS["fastchat_chat"]
    _t = float(os.getenv("MIMO_CLIENT_TIMEOUT", "0") or "0")
    TIMEOUT = None if _t <= 0 else _t
    _DUP_ERR = "do not submit repeatedly"
    _MIMO_SSE_PREFIXES = {
        "webSearch", "getTime", "getTimeInfo", "sessionSearch",
        "imageSearch", "fileSearch", "getLocation", "webExtract",
        "getWeather", "calculator",
    }

    def __init__(self, account: MimoAccount):
        self.account = account

    def _url_for(self, body: dict) -> str:
        return chat_url_for_body(body)

    def _create_headers(self) -> dict:
        return build_headers()

    def _create_cookies(self) -> dict:
        return build_cookies_from_account(self.account)

    def _create_request_body(
        self,
        query: str,
        thinking: bool,
        model: str = "mimo-v2.5-pro",
        multi_medias: list = None,
        attachments: list = None,
        conversation_id: str = None,
        temperature: float = None,
        top_p: float = None,
        reasoning_effort: str = None,
    ) -> dict:
        return build_chat_body(
            query,
            thinking=thinking,
            model=model,
            multi_medias=multi_medias,
            attachments=attachments,
            conversation_id=conversation_id,
            temperature=temperature,
            top_p=top_p,
            reasoning_effort=reasoning_effort,
        )

    @staticmethod
    def _normalize_usage(data):
        return normalize_usage(data)

    @staticmethod
    def _error_text(raw: str, parsed=None) -> str:
        return extract_error_text(raw, parsed)

    @classmethod
    def _raise_sse_error(cls, text: str):
        raise MimoApiError(429 if cls._DUP_ERR in (text or "") else 502, text)

    async def _iter_sse_events(self, response):
        parser = MimoSSEParser()

        async def chunks():
            if hasattr(response, "aiter_text"):
                async for chunk in response.aiter_text():
                    yield chunk
            else:
                async for line in response.aiter_lines():
                    yield line + "\n"

        async for chunk in chunks():
            for ev in parser.feed(chunk):
                yield ev.kind, ev.value
            if parser._done:
                break
        for ev in parser.finish():
            yield ev.kind, ev.value

    async def _call_api_once(
        self,
        query: str,
        thinking: bool = False,
        model: str = "mimo-v2.5-pro",
        multi_medias: list = None,
        attachments: list = None,
        conversation_id: str = None,
        reasoning_effort: str = None,
        temperature: float = None,
        top_p: float = None,
    ) -> Tuple[str, str, dict, list]:
        body = self._create_request_body(
            query, thinking, model, multi_medias, attachments,
            conversation_id, temperature=temperature, top_p=top_p,
            reasoning_effort=reasoning_effort,
        )
        async with httpx.AsyncClient(timeout=self.TIMEOUT) as client:
            response = await client.post(
                self._url_for(body),
                params=build_params(self.account.xiaomichatbot_ph),
                headers=self._create_headers(),
                cookies=self._create_cookies(),
                json=body,
            )
            if response.status_code != 200:
                raise MimoApiError(response.status_code, response.text)
            events = []
            async for kind, value in self._iter_sse_events(response):
                events.append(NormalizedEvent(kind, value))
            agg = aggregate_chat_events(events)
            return agg["content"], agg["thinking"], agg["usage"], agg["citations"]

    async def call_api(
        self,
        query: str,
        thinking: bool = False,
        model: str = "mimo-v2.5-pro",
        multi_medias: list = None,
        attachments: list = None,
        conversation_id: str = None,
        reasoning_effort: str = None,
        temperature: float = None,
        top_p: float = None,
    ) -> Tuple[str, str, dict, list]:
        last_error = None
        for attempt in range(MAX_RETRIES):
            try:
                return await self._call_api_once(
                    query, thinking, model, multi_medias, attachments,
                    conversation_id, reasoning_effort, temperature, top_p,
                )
            except MimoApiError as e:
                last_error = e
                if e.status_code in (401, 403, 404):
                    raise
                if attempt < MAX_RETRIES - 1:
                    if self._DUP_ERR in str(e.response_body):
                        delay = [12, 25][min(attempt, 1)]
                    else:
                        delay = min(RETRY_BASE_DELAY * (2 ** attempt), RETRY_MAX_DELAY)
                    print(f"[Retry] {attempt+1}/{MAX_RETRIES} failed ({e.status_code}), retry in {delay}s...")
                    await asyncio.sleep(delay)
            except Exception as e:
                last_error = e
                if attempt < MAX_RETRIES - 1:
                    delay = min(RETRY_BASE_DELAY * (2 ** attempt), RETRY_MAX_DELAY)
                    print(f"[Retry] {attempt+1}/{MAX_RETRIES} failed ({e}) in {delay}s...")
                    await asyncio.sleep(delay)
        raise last_error

    async def stream_api(
        self,
        query: str,
        thinking: bool = False,
        model: str = "mimo-v2.5-pro",
        multi_medias: list = None,
        attachments: list = None,
        conversation_id: str = None,
        reasoning_effort: str = None,
        temperature: float = None,
        top_p: float = None,
    ) -> AsyncIterator[dict]:
        emitted_any = 0
        for attempt in range(3):
            try:
                async for item in self._stream_attempt(
                    query, thinking, model, multi_medias, attachments,
                    conversation_id, reasoning_effort, temperature, top_p,
                ):
                    emitted_any += 1
                    yield item
                return
            except MimoApiError as e:
                if (
                    self._DUP_ERR in str(e.response_body)
                    and emitted_any == 0 and attempt < 2
                ):
                    delay = [12, 25][attempt]
                    print(f"[Retry-stream] dup error, retry in {delay}s (attempt {attempt+1}/3)")
                    await asyncio.sleep(delay)
                    continue
                raise

    async def _stream_attempt(
        self,
        query, thinking, model, multi_medias, attachments,
        conversation_id, reasoning_effort, temperature=None, top_p=None,
    ):
        body = self._create_request_body(
            query, thinking, model, multi_medias, attachments,
            conversation_id, temperature=temperature, top_p=top_p,
            reasoning_effort=reasoning_effort,
        )
        state = ThinkStreamState()
        async with httpx.AsyncClient(timeout=self.TIMEOUT) as client:
            async with client.stream(
                "POST",
                self._url_for(body),
                params=build_params(self.account.xiaomichatbot_ph),
                headers=self._create_headers(),
                cookies=self._create_cookies(),
                json=body,
            ) as response:
                if response.status_code != 200:
                    error_body = await response.aread()
                    raise MimoApiError(response.status_code, error_body.decode(errors="replace"))
                async for kind, value in self._iter_sse_events(response):
                    if kind == "usage":
                        yield {"type": "usage", **value}
                    elif kind == "citations":
                        yield {"type": "citations", "data": value}
                    elif kind in ("reasoning", "text"):
                        for item in state.feed(kind, value):
                            yield item
                    elif kind == "control":
                        cname, cval = value if isinstance(value, tuple) and len(value) == 2 else ("", value)
                        if cname in ("sensitive_query", "sensitive_title") and isinstance(cval, dict):
                            ctext = cval.get("content")
                            if isinstance(ctext, str) and ctext.strip():
                                for item in state.feed("text", ctext):
                                    yield item
                    elif kind == "finish":
                        break
                for item in state.close():
                    yield item

    @staticmethod
    def _parse_think_tags(text: str) -> Tuple[str, str]:
        return split_think_tags(text)


    async def _request_json(
        self,
        method: str,
        path: str,
        body: Any = None,
        params: dict = None,
        timeout: float = 60,
        follow_redirects: bool = False,
    ):
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.request(
                method,
                STUDIO_BASE + path,
                params=params,
                headers=self._create_headers(),
                cookies=self._create_cookies(),
                json=body,
                follow_redirects=follow_redirects,
            )
        return resp

    async def _json_ok(self, method: str, path: str, body: Any = None, params: dict = None, timeout: float = 60):
        resp = await self._request_json(method, path, body=body, params=params, timeout=timeout)
        if resp.status_code != 200:
            raise MimoApiError(resp.status_code, resp.text)
        return parse_json_body(resp.text)

    async def delete_conversations(self, conversation_ids: list) -> bool:
        if not conversation_ids:
            return True
        try:
            resp = await self._request_json(
                "POST",
                PATHS["conversation_delete"],
                body=build_conversation_delete_body(conversation_ids),
                params=build_params(self.account.xiaomichatbot_ph),
                timeout=30,
            )
            if resp.status_code == 200:
                return parse_conversation_delete(resp.text)
            print(f"[Cleanup] MiMo delete failed: HTTP {resp.status_code}")
            return False
        except Exception as e:
            print(f"[Cleanup] MiMo delete error: {e}")
            return False

    async def get_config(self, fastchat: bool = False):
        path = PATHS["fastchat_bot_config"] if fastchat else PATHS["bot_config"]
        return await self._json_ok("GET", path, timeout=20)

    async def get_user_info(self) -> dict:
        data = await self._json_ok(
            "GET", PATHS["user_mi_get"],
            params=build_params(self.account.xiaomichatbot_ph),
        )
        return parse_user_info(data)

    async def get_sign_key(self) -> dict:
        resp = await self._request_json(
            "GET", PATHS["user_sign_key"],
            params=build_params(self.account.xiaomichatbot_ph),
        )
        if resp.status_code != 200:
            raise MimoApiError(resp.status_code, resp.text)
        out = parse_sign_key(resp.text)
        out["server_time"] = resp.headers.get("x-server-time", "")
        return out

    async def get_login_url(self) -> str:
        resp = await self._request_json(
            "GET", PATHS["gen_login_url"],
            params=build_params(self.account.xiaomichatbot_ph),
            follow_redirects=False,
        )
        url = parse_login_url_response(resp.status_code, resp.headers, resp.text)
        if not url and resp.status_code >= 400:
            raise MimoApiError(resp.status_code, resp.text)
        return url

    async def logout(self):
        resp = await self._request_json(
            "POST", PATHS["user_logout"],
            params=build_params(self.account.xiaomichatbot_ph),
        )
        return parse_json_body(resp.text)

    async def get_ws_ticket(self) -> str:
        data = await self._json_ok(
            "GET", PATHS["ws_ticket"],
            params=build_params(self.account.xiaomichatbot_ph),
        )
        return str(((data or {}).get("data") or {}).get("ticket") or "")

    async def save_conversation(self, conversation_id: str, title: str = "新对话", conv_type: str = "chat") -> dict:
        data = await self._json_ok(
            "POST", PATHS["conversation_save"],
            body=build_conversation_save_body(conversation_id, title, conv_type),
            params=build_params(self.account.xiaomichatbot_ph),
        )
        return parse_conversation_save(data)

    async def gen_upload_info(self, file_name: str, md5: str) -> dict:
        data = await self._json_ok(
            "POST", PATHS["resource_upload_info"],
            body=build_upload_info_body(file_name, md5),
            params=build_params(self.account.xiaomichatbot_ph),
        )
        return parse_upload_info(data)

    async def parse_resource(self, file_url: str, object_name: str, model: str) -> dict:
        params = build_resource_parse_params(
            file_url, object_name, model, self.account.xiaomichatbot_ph
        )
        data = await self._json_ok(
            "POST", PATHS["resource_parse"], body={}, params=params,
        )
        return parse_resource_parse(data)

    async def tts_generate(
        self,
        conversation_id: str,
        msg_id: str,
        user_content: str,
        text: str,
        audio_config: dict,
        model_code: str,
    ) -> str:
        data = await self._json_ok(
            "POST", PATHS["tts_generate"],
            body=build_tts_generate_body(
                conversation_id, msg_id, user_content, text, audio_config, model_code
            ),
            params=build_params(self.account.xiaomichatbot_ph),
        )
        return parse_tts_generate(data)

    async def tts_status(self, task_id: str) -> dict:
        data = await self._json_ok(
            "GET", PATHS["tts_status"],
            params=build_params(self.account.xiaomichatbot_ph, taskId=str(task_id)),
        )
        return parse_tts_status(data)

    async def asr_recognize(
        self,
        conversation_id: str,
        msg_id: str,
        audio_url: str,
        language: str = "auto",
        model_code: str = "mimo-v2.5-asr",
    ) -> str:
        data = await self._json_ok(
            "POST", PATHS["asr_recognize"],
            body=build_asr_recognize_body(
                conversation_id, msg_id, audio_url, language, model_code
            ),
            params=build_params(self.account.xiaomichatbot_ph),
            timeout=120,
        )
        return parse_tts_generate(data)

    async def asr_status(self, task_id: str) -> dict:
        data = await self._json_ok(
            "GET", PATHS["asr_status"],
            params=build_params(self.account.xiaomichatbot_ph, taskId=str(task_id)),
        )
        return parse_asr_status(data)

