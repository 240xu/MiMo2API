import asyncio
import hashlib
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

try:
    import httpx as _httpx  # noqa
    HAS_HTTPX = True
except Exception:
    HAS_HTTPX = False

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import mimo_protocol as mp

FIX = Path(__file__).resolve().parent / "fixtures"


def fixture_text(name):
    return (FIX / name).read_text(encoding="utf-8")


def fixture_json(name):
    return json.loads(fixture_text(name))


class SSEParserTests(unittest.TestCase):
    def _assert_chunk_invariant(self, text):
        base = mp.parse_chat_response(text)
        for size in (1, 2, 3, 7, 13, 64):
            parser = mp.MimoSSEParser()
            events = []
            for i in range(0, len(text), size):
                events.extend(parser.feed(text[i:i + size]))
            events.extend(parser.finish())
            agg = mp.aggregate_chat_events(events)
            self.assertEqual(agg, base, "chunk size %s mismatch" % size)
        return base

    def test_react_thinking_fixture(self):
        agg = self._assert_chunk_invariant(fixture_text("react_chat_thinking.sse"))
        self.assertEqual(agg["content"], "pong")
        self.assertEqual(agg["thinking"], "pong")
        self.assertEqual(agg["usage"]["totalTokens"], 3805)
        self.assertEqual(agg["usage"]["nativeUsage"]["prompt_tokens"], 3800)
        self.assertEqual(agg["dialog_id"], {"content": "36238860"})
        evs = mp.parse_chat_stream(fixture_text("react_chat_thinking.sse"))
        kinds = [e.kind for e in evs]
        self.assertIn("dialogId", kinds)
        self.assertIn("reasoning", kinds)
        self.assertIn("text", kinds)
        self.assertEqual(evs[-1].kind, "finish")

    def test_react_plain_fixture(self):
        agg = self._assert_chunk_invariant(fixture_text("react_chat_plain.sse"))
        self.assertEqual(agg["content"], "pong")
        self.assertIn("single word", agg["thinking"])
        self.assertEqual(agg["usage"]["totalTokens"], 3816)
        self.assertEqual(agg["usage"]["promptTokens"], 3800)

    def test_fastchat_new_event_fixture(self):
        agg = self._assert_chunk_invariant(fixture_text("fastchat_chat.sse"))
        self.assertEqual(agg["content"], "pong")
        self.assertIn("single word", agg["thinking"])
        self.assertEqual(agg["usage"]["totalTokens"], 3119)

    def test_fastchat_legacy_fixture(self):
        agg = self._assert_chunk_invariant(fixture_text("fastchat_legacy.sse"))
        self.assertEqual(agg["content"], "hello world")
        self.assertEqual(agg["thinking"], "")
        self.assertEqual(agg["citations"], ["ref-a", "ref-b"])
        self.assertEqual(agg["usage"]["totalTokens"], 15)

    def test_error_fixtures(self):
        cases = [
            ("react_chat_bad_model.sse", 502, "模型名称错误"),
            ("fastchat_legacy_error.sse", 502, "legacy boom"),
            ("react_chat_message_error.sse", 502, "rate limit"),
            ("react_chat_dup.sse", 429, "do not submit repeatedly"),
        ]
        for name, status, text in cases:
            with self.subTest(name=name):
                with self.assertRaises(mp.MimoApiError) as cm:
                    mp.parse_chat_stream(fixture_text(name))
                self.assertEqual(cm.exception.status_code, status)
                self.assertIn(text, cm.exception.message)
        with self.assertRaises(mp.MimoApiError) as cm:
            mp.parse_chat_stream(fixture_text("react_chat_unauthorized.json"))
        err = cm.exception
        self.assertEqual(err.status_code, 401)
        self.assertEqual(err.category, "auth_required")
        self.assertTrue(err.login_url and "account.xiaomi.com" in err.login_url)

    def test_sensitive_query_fallback_text(self):
        evs = mp.parse_chat_stream(fixture_text("react_chat_sensitive.sse"))
        self.assertTrue(any(e.kind == "control" for e in evs))
        agg = mp.aggregate_chat_events(evs)
        self.assertIn("这个问题我暂时无法回答", agg["content"])
        self.assertEqual(agg["thinking"], "")

    def test_duplicate_error_is_429_category(self):
        with self.assertRaises(mp.MimoApiError) as cm:
            mp.parse_chat_stream(fixture_text("react_chat_dup.sse"))
        self.assertEqual(cm.exception.category, "duplicate")
        self.assertTrue(cm.exception.info.duplicate)

    def test_sse_decoder_comments_multiline_crlf_bom(self):
        raw = (
            "\ufeff: keepalive\r\n"
            "id: 1\r\n"
            "event: message\r\n"
            "data: {\"a\": 1,\r\n"
            "data: \"b\": 2}\r\n"
            "\r\n"
            "data: [DONE]\r\n\r\n"
        )
        dec = mp.SSEDecoder()
        evs = []
        for ch in [raw[:5], raw[5:17], raw[17:]]:
            evs.extend(dec.feed(ch))
        evs.extend(dec.flush())
        self.assertEqual(len(evs), 2)
        self.assertEqual(evs[0].event, "message")
        self.assertEqual(json.loads(evs[0].data), {"a": 1, "b": 2})
        self.assertEqual(evs[0].id, "1")
        self.assertEqual(evs[1].data, "[DONE]")

    def test_think_stream_state(self):
        st = mp.ThinkStreamState()
        out = []
        out += st.feed("reasoning", "r1")
        out += st.feed("reasoning", "r2")
        out += st.feed("text", "ok")
        out += st.close()
        self.assertEqual(out[0]["content"], mp.THINK_OPEN)
        self.assertEqual("".join(x["content"] for x in out), mp.THINK_OPEN + "r1r2" + mp.THINK_CLOSE + "ok")
        st2 = mp.ThinkStreamState()
        self.assertEqual(st2.feed("text", "plain"), [{"type": "text", "content": "plain"}])
        self.assertEqual(st2.close(), [])
        st3 = mp.ThinkStreamState()
        out3 = st3.feed("reasoning", "only")
        out3 += st3.close()
        self.assertEqual("".join(x["content"] for x in out3), mp.THINK_OPEN + "only" + mp.THINK_CLOSE)

    def test_split_think_tags(self):
        text = "pre" + mp.THINK_OPEN + "think" + mp.THINK_CLOSE + "post"
        self.assertEqual(mp.split_think_tags(text), ("prepost", "think"))
        self.assertEqual(mp.split_think_tags("no tags"), ("no tags", ""))
        self.assertEqual(mp.split_think_tags(mp.THINK_OPEN + "unclosed"), (mp.THINK_OPEN + "unclosed", ""))


class CatalogTests(unittest.TestCase):
    def test_model_catalog_from_fixtures_matches_offline_catalog(self):
        models, meta = mp.build_model_catalog(
            fixture_json("bot_config.json"), fixture_json("fastchat_config.json")
        )
        expected = json.loads((ROOT / "app" / "offline_catalog.json").read_text(encoding="utf-8"))
        self.assertEqual(models, expected["models"])
        self.assertEqual(len(models), 11)
        self.assertEqual(meta, expected["meta"])
        self.assertIn("mimo-v2.6-pro-ultraspeed-studio", models)
        self.assertIn("mimo-v2.5-pro-ultraspeed", models)
        self.assertIn("mimo-v2.6-flash", models)
        self.assertIn("mimo-v2.6-pro/c", models)
        self.assertEqual(mp.model_kind("mimo-v2.5-asr"), "asr")
        self.assertEqual(mp.model_kind("mimo-v2.5-tts-vc"), "tts")
        self.assertEqual(mp.model_kind("mimo-v2.6-flash"), "chat")

    def test_model_context(self):
        self.assertEqual(mp.model_context("mimo-v2.6-flash")["context_length"], 262144)
        self.assertEqual(mp.model_context("mimo-v2.6-pro")["max_output_tokens"], 131072)
        self.assertEqual(mp.model_context("mimo-v2.5-pro-ultraspeed")["context_length"], 1048576)
        self.assertEqual(mp.model_context("mimo-v2.6-pro-ultraspeed-studio")["context_length"], 1048576)
        self.assertIsNone(mp.model_context("unknown-model"))

    def test_latest_series_drops_old_versions(self):
        names = ["mimo-v2.5-flash", "mimo-v2.6-flash", "mimo-v2.5-tts", "mimo-v2.6-pro/c"]
        out = mp.latest_series(names)
        self.assertIn("mimo-v2.6-flash", out)
        self.assertNotIn("mimo-v2.5-flash", out)
        self.assertIn("mimo-v2.5-tts", out)
        self.assertIn("mimo-v2.6-pro/c", out)


class RequestBuilderTests(unittest.TestCase):
    def test_build_chat_body_and_url(self):
        body = mp.build_chat_body(
            "hi", thinking=True, model="mimo-v2.6-flash",
            multi_medias=[{"url": "x"}], attachments=[{"id": "a"}],
            conversation_id="c" * 32, msg_id="m" * 32,
            temperature=0.2, top_p=0.9,
        )
        self.assertEqual(body["msgId"], "m" * 32)
        self.assertEqual(body["conversationId"], "c" * 32)
        self.assertEqual(body["query"], "hi")
        self.assertEqual(body["modelConfig"]["enableThinking"], True)
        self.assertEqual(body["modelConfig"]["reasoning_effort"], "high")
        self.assertEqual(body["modelConfig"]["temperature"], 0.2)
        self.assertEqual(body["modelConfig"]["topP"], 0.9)
        self.assertEqual(body["multiMedias"], [{"url": "x"}])
        self.assertTrue(mp.chat_url_for_body(body).endswith("/open-apis/react/chat"))
        ultra = mp.build_chat_body("hi", thinking=False, model="mimo-v2.5-pro-ultraspeed")
        self.assertTrue(mp.chat_url_for_body(ultra).endswith("/fastchat/open-apis/bot/chat"))
        self.assertNotIn("reasoning_effort", mp.build_chat_body("hi", thinking=False)["modelConfig"])

    def test_headers_cookies_params(self):
        h = mp.build_headers(cookie_header="a=b", extra={"X-Test": "1"})
        self.assertEqual(h["Cookie"], "a=b")
        self.assertEqual(h["X-Test"], "1")
        self.assertEqual(h["x-timezone"], "Asia/Shanghai")
        c = mp.build_cookies("st", "uid", "ph", "slh")
        self.assertEqual(c["mimo-mi-st_serviceToken"], "st")
        self.assertEqual(c["mimo-mi-st_slh"], "slh")
        self.assertEqual(
            mp.build_cookie_header(c),
            "mimo-mi-st_serviceToken=st; mimo-mi-st_ph=ph; userId=uid; mimo-mi-st_slh=slh",
        )
        self.assertEqual(mp.build_params("p", taskId="9"), {"mimo-mi-st_ph": "p", "taskId": "9"})

    def test_upload_conversation_tts_asr_builders(self):
        self.assertEqual(mp.md5_hex(b"abc"), "900150983cd24fb0d6963f7d28e17f72")
        self.assertEqual(mp.build_upload_info_body("f.txt", "m"), {"fileName": "f.txt", "fileContentMd5": "m"})
        self.assertEqual(mp.build_put_headers("m")["content-md5"], "m")
        params = mp.build_resource_parse_params("u", "o", "model", "p")
        self.assertEqual(params["model"], "model")
        self.assertEqual(mp.build_conversation_save_body("c", "t", "tts"), {"conversationId": "c", "title": "t", "type": "tts"})
        self.assertEqual(mp.build_conversation_delete_body(["a", "b"]), ["a", "b"])
        tts = mp.build_tts_generate_body("c", "m", "style", "text", {"format": "wav", "voice": "Mia"}, "mimo-v2.5-tts")
        self.assertEqual(tts["content"]["messages"][1], {"role": "assistant", "content": "text"})
        self.assertEqual(tts["modelConfig"]["scene"], "BRIEF_DESCRIPTION")
        asr = mp.build_asr_recognize_body("c", "m", "u", "zh")
        self.assertEqual(asr["modelConfig"]["modelCode"], "mimo-v2.5-asr")
        self.assertEqual(mp.generate_tts_style(1.0), "语速正常，声音自然流畅")
        self.assertEqual(mp.generate_tts_style(1.5), "语速稍快，声音明亮有活力")
        self.assertEqual(mp.generate_tts_style(1.0, "custom"), "custom")


class ResponseParserTests(unittest.TestCase):
    def test_upload_and_conversation_fixtures(self):
        info = mp.parse_upload_info(fixture_text("upload_info.json"))
        self.assertEqual(info["objectName"], "multimedia/1000000000/probe.txt")
        self.assertIn("uploadUrl", info)
        parsed = mp.parse_resource_parse(fixture_text("resource_parse.json"))
        self.assertEqual(parsed["id"], "82a50a7f9cb52ab3d330c65a1cd99d34")
        self.assertEqual(parsed["tokenUsage"], 28)
        conv = mp.parse_conversation_save(fixture_text("conversation_save.json"))
        self.assertEqual(conv["title"], "proto probe")
        self.assertTrue(mp.parse_conversation_delete(fixture_text("conversation_delete.json")))
        self.assertFalse(mp.parse_conversation_delete("{\"code\":1}"))
        with self.assertRaises(mp.MimoApiError):
            mp.parse_upload_info("{\"code\":500,\"msg\":\"bad\"}")

    def test_tts_and_asr_fixtures(self):
        self.assertEqual(mp.parse_tts_generate(fixture_text("tts_generate.json")), "36238868")
        pending = mp.parse_tts_status(fixture_text("tts_status_pending.json"))
        self.assertEqual(pending["status"], "generating")
        success = mp.parse_tts_status(fixture_text("tts_status_success.json"))
        self.assertEqual(success["status"], "success")
        self.assertIn("audio_url", success)
        self.assertEqual(mp.parse_asr_recognize(fixture_text("asr_recognize.json")), "36238889")
        asr = mp.parse_asr_status(fixture_text("asr_status.json"))
        self.assertEqual(asr["status"], "success")
        self.assertEqual(asr["text"], "你好，这是离线协议测试。")

    def test_user_sign_and_login_fixtures(self):
        user = mp.parse_user_info(fixture_text("user_mi_get.json"))
        self.assertEqual(user["bannedStatus"], "NOT_BANNED")
        self.assertTrue(user["reactEnabled"])
        sk = mp.parse_sign_key(fixture_text("sign_key.json"))
        self.assertEqual(sk["sign_key"], "REDACTED")
        self.assertEqual(sk["epoch"], 1798430400)
        login = fixture_json("gen_login_url.json")
        url = mp.parse_login_url_response(login["status"], {"location": login["location"]})
        self.assertTrue(url.startswith("https://account.xiaomi.com/pass/serviceLogin"))
        self.assertEqual(mp.parse_login_url_response(200, {}, "{\"loginUrl\":\"https://x\"}"), "https://x")


class AccountParsingTests(unittest.TestCase):
    def test_cookie_variants_and_slh(self):
        cookie = "foo=1; mimo-mi-st_serviceToken=\"tok123\"; mimo-mi-st_ph=ph9; userId=42; mimo-mi-st_slh=slh7"
        fields = mp.parse_account_input(cookie)
        self.assertEqual(fields["service_token"], "tok123")
        self.assertEqual(fields["user_id"], "42")
        self.assertEqual(fields["xiaomichatbot_ph"], "ph9")
        self.assertEqual(fields["slh"], "slh7")
        old = "xiaomichatbot_serviceToken=oldtok; xiaomichatbot_ph=oldph; userId=99"
        f2 = mp.parse_account_input("Cookie: " + old)
        self.assertEqual((f2["service_token"], f2["xiaomichatbot_ph"], f2["user_id"]), ("oldtok", "oldph", "99"))

    def test_curl_bash_and_header_variants(self):
        cookie = "mimo-mi-st_serviceToken=tokA; userId=77; mimo-mi-st_ph=phA"
        curl1 = "curl 'https://mimo.mi.com/studio/open-apis/react/chat' -H 'Cookie: " + cookie + "' --data-raw '{}'"
        f1 = mp.parse_account_input(curl1)
        self.assertEqual(f1["service_token"], "tokA")
        self.assertEqual(f1["user_id"], "77")
        self.assertEqual(f1["xiaomichatbot_ph"], "phA")
        curl2 = "curl 'https://x' -b \"" + cookie + "\""
        f2 = mp.parse_curl_command(curl2)
        self.assertEqual(f2["service_token"], "tokA")
        curl3 = "curl 'https://x' -b $'" + cookie + "' --compressed"
        f3 = mp.parse_curl_command(curl3)
        self.assertEqual(f3["user_id"], "77")
        self.assertIsNone(mp.parse_curl_command("curl 'https://x' -H 'Cookie: foo=bar'"))

    def test_cmd_caret_and_dict_input(self):
        cmd = "curl \"https://mimo.mi.com/studio\" ^\r\n  -H \"Cookie: mimo-mi-st_serviceToken=tokC; userId=5; mimo-mi-st_ph=phC\""
        f = mp.parse_curl_command(cmd)
        self.assertEqual(f["service_token"], "tokC")
        d = {"cookies": "mimo-mi-st_serviceToken=tokD; userId=6; mimo-mi-st_ph=phD"}
        got = mp.parse_account_input(d)
        self.assertEqual((got["service_token"], got["user_id"], got["xiaomichatbot_ph"]), ("tokD", "6", "phD"))
        direct = mp.parse_account_input({"serviceToken": "s", "userId": "u", "xiaomichatbot_ph": "p"})
        self.assertEqual(direct["service_token"], "s")
        self.assertIsNone(mp.parse_account_input("no cookies here"))


class ErrorAndClawTests(unittest.TestCase):
    def test_error_info_categories(self):
        banned = mp.parse_error_payload(461, "{\"code\":461,\"msg\":\"banned\"}")
        self.assertTrue(banned.banned)
        self.assertEqual(banned.error_type, "banned")
        ver = mp.parse_error_payload(200, "{\"code\":87001,\"msg\":\"verify\"}")
        self.assertTrue(ver.verify_required)
        self.assertEqual(ver.error_type, "verify_required")
        bal = mp.parse_error_payload(200, "{\"code\":1113,\"msg\":\"余额不足\"}")
        self.assertTrue(bal.balance_insufficient)
        dup = mp.parse_error_payload(502, "do not submit repeatedly")
        self.assertTrue(dup.duplicate)
        self.assertEqual(dup.error_type, "duplicate")

    def test_compute_x_sign_stable(self):
        sig1 = mp.compute_x_sign("key", "post", "/open-apis/react/chat", {"a": "2", "b": "1"}, {"x": 1}, timestamp=1700000000)
        sig2 = mp.compute_x_sign("key", "POST", "/open-apis/react/chat", {"b": "1", "a": "2"}, {"x": 1}, timestamp=1700000000)
        self.assertEqual(sig1, sig2)
        self.assertEqual(len(sig1), 64)
        sig3 = mp.compute_x_sign("key", "POST", "/open-apis/react/chat", {"a": "2", "b": "1"}, {"x": 1}, timestamp=1700000001)
        self.assertNotEqual(sig1, sig3)

    def test_claw_frames_and_transcript(self):
        req = mp.build_claw_connect_request("1", "UA")
        self.assertEqual(req["method"], "connect")
        self.assertEqual(req["params"]["minProtocol"], 3)
        self.assertEqual(mp.build_claw_sessions_create()["method"], "sessions.create")
        sub = mp.build_claw_sessions_subscribe("k1")
        self.assertEqual(sub["params"], {"key": "k1"})
        send = mp.build_claw_sessions_send("k1", "hi")
        self.assertEqual(send["params"], {"key": "k1", "message": "hi"})
        frame = mp.parse_claw_frame("{\"event\":\"session.message\",\"payload\":{\"message\":{\"role\":\"assistant\",\"content\":[{\"type\":\"thinking\",\"thinking\":\"th\"},{\"type\":\"text\",\"text\":\"ok\"}]}}}")
        self.assertEqual(frame["event"], "session.message")
        texts, thinks = mp.extract_claw_assistant_parts(frame["payload"]["message"])
        self.assertEqual((texts, thinks), (["ok"], ["th"]))
        transcript = mp.build_claw_transcript([{"role": "user", "content": "hello"}], max_chars=100)
        self.assertEqual(transcript, "user: hello")
        long_t = mp.build_claw_transcript([{"role": "user", "content": "x" * 50}], max_chars=10)
        self.assertEqual(len(long_t), 10)


class FakeTextResponse:
    def __init__(self, text, status=200, headers=None):
        self.text = text
        self.status_code = status
        self.headers = headers or {}

    async def aiter_text(self):
        for i in range(0, len(self.text), 5):
            yield self.text[i:i + 5]

    async def aread(self):
        return self.text.encode("utf-8")


class _StreamCtx:
    def __init__(self, resp):
        self.resp = resp

    async def __aenter__(self):
        return self.resp

    async def __aexit__(self, *a):
        return False


class FakeAsyncClient:
    response_body = ""
    last = None
    responses = {}
    put_status = 200

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, **kw):
        FakeAsyncClient.last = ("post", url, kw)
        path = url.split("mimo.mi.com/studio")[-1]
        if path in FakeAsyncClient.responses:
            return FakeTextResponse(FakeAsyncClient.responses[path])
        return FakeTextResponse(FakeAsyncClient.response_body)

    async def put(self, url, **kw):
        FakeAsyncClient.last = ("put", url, kw)
        return FakeTextResponse("", status=FakeAsyncClient.put_status)

    def stream(self, method, url, **kw):
        FakeAsyncClient.last = ("stream", url, kw)
        return _StreamCtx(FakeTextResponse(FakeAsyncClient.response_body))

    async def request(self, method, url, **kw):
        FakeAsyncClient.last = ("request", url, kw)
        path = url.split("mimo.mi.com/studio")[-1]
        headers = {}
        if path == "/open-apis/v1/genLoginUrl":
            headers["location"] = fixture_json("gen_login_url.json")["location"]
        if path.endswith("/sign-key"):
            headers["x-server-time"] = "1798430400"
        return FakeTextResponse(FakeAsyncClient.responses.get(path, "{}"), headers=headers)


@unittest.skipUnless(HAS_HTTPX, "httpx not installed")
class ClientProtocolTests(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        from app.mimo_client import MimoClient
        self.MimoClient = MimoClient
        self.acc = SimpleNamespace(service_token="st", user_id="uid", xiaomichatbot_ph="ph")
        FakeAsyncClient.response_body = ""
        FakeAsyncClient.responses = {}
        FakeAsyncClient.last = None

    def test_call_api_react_thinking(self):
        FakeAsyncClient.response_body = fixture_text("react_chat_thinking.sse")
        with mock.patch("app.mimo_client.httpx.AsyncClient", FakeAsyncClient):
            content, think, usage, cit = asyncio.run(
                self.MimoClient(self.acc).call_api("pong", True, model="mimo-v2.6-flash")
            )
        self.assertEqual(content, "pong")
        self.assertEqual(think, "pong")
        self.assertEqual(usage["totalTokens"], 3805)
        self.assertEqual(cit, [])
        kind, url, kw = FakeAsyncClient.last
        self.assertEqual(kind, "post")
        self.assertTrue(url.endswith("/open-apis/react/chat"))
        self.assertEqual(kw["json"]["query"], "pong")
        self.assertTrue(kw["json"]["modelConfig"]["enableThinking"])
        self.assertEqual(kw["cookies"]["mimo-mi-st_serviceToken"], "st")

    def test_call_api_fastchat_url_and_legacy(self):
        FakeAsyncClient.response_body = fixture_text("fastchat_chat.sse")
        with mock.patch("app.mimo_client.httpx.AsyncClient", FakeAsyncClient):
            content, think, usage, cit = asyncio.run(
                self.MimoClient(self.acc).call_api("pong", False, model="mimo-v2.5-pro-ultraspeed")
            )
        self.assertEqual(content, "pong")
        self.assertIn("single word", think)
        self.assertTrue(FakeAsyncClient.last[1].endswith("/fastchat/open-apis/bot/chat"))

    def test_stream_api_wraps_think_tags(self):
        FakeAsyncClient.response_body = fixture_text("react_chat_plain.sse")

        async def collect():
            items = []
            async for ev in self.MimoClient(self.acc).stream_api("pong", True, model="mimo-v2.6-flash"):
                items.append(ev)
            return items

        with mock.patch("app.mimo_client.httpx.AsyncClient", FakeAsyncClient):
            items = asyncio.run(collect())
        text = "".join(x.get("content", "") for x in items if x.get("type") == "text")
        self.assertTrue(text.startswith(mp.THINK_OPEN))
        self.assertIn("pong", text)
        self.assertTrue(text.endswith(mp.THINK_CLOSE + "pong"))
        self.assertTrue(any(x.get("type") == "usage" for x in items))

    def test_call_api_error_propagates(self):
        FakeAsyncClient.response_body = fixture_text("react_chat_bad_model.sse")
        with mock.patch("app.mimo_client.httpx.AsyncClient", FakeAsyncClient):
            with self.assertRaises(mp.MimoApiError) as cm:
                asyncio.run(self.MimoClient(self.acc).call_api("hi", False, model="mimo-v2.6-flash"))
        self.assertEqual(cm.exception.status_code, 502)
        self.assertIn("模型名称错误", cm.exception.message)

    def test_extra_client_protocol_methods(self):
        FakeAsyncClient.responses = {
            "/open-apis/user/mi/get": fixture_text("user_mi_get.json"),
            "/open-apis/user/sign-key": fixture_text("sign_key.json"),
            "/open-apis/chat/conversation/save": fixture_text("conversation_save.json"),
            "/open-apis/resource/genUploadInfo": fixture_text("upload_info.json"),
            "/open-apis/resource/parse": fixture_text("resource_parse.json"),
            "/open-apis/tts/v2/generate": fixture_text("tts_generate.json"),
            "/open-apis/tts/generateStatus": fixture_text("tts_status_success.json"),
            "/open-apis/asr/recognize": fixture_text("asr_recognize.json"),
            "/open-apis/asr/recognizeStatus": fixture_text("asr_status.json"),
        }
        client = self.MimoClient(self.acc)
        with mock.patch("app.mimo_client.httpx.AsyncClient", FakeAsyncClient):
            user = asyncio.run(client.get_user_info())
            sk = asyncio.run(client.get_sign_key())
            login_url = asyncio.run(client.get_login_url())
            conv = asyncio.run(client.save_conversation("c" * 32, "t", "chat"))
            info = asyncio.run(client.gen_upload_info("probe.txt", "m"))
            parsed = asyncio.run(client.parse_resource(info["resourceUrl"], info["objectName"], "mimo-v2.6-flash"))
            task = asyncio.run(client.tts_generate("c", "m", "u", "t", {"format": "wav", "voice": "Mia"}, "mimo-v2.5-tts"))
            status = asyncio.run(client.tts_status(task))
            asr_task = asyncio.run(client.asr_recognize("c", "m", "u", "zh"))
            asr_res = asyncio.run(client.asr_status(asr_task))
        self.assertEqual(user["bannedStatus"], "NOT_BANNED")
        self.assertEqual(sk["sign_key"], "REDACTED")
        self.assertEqual(sk["server_time"], "1798430400")
        self.assertTrue(login_url.startswith("https://account.xiaomi.com"))
        self.assertEqual(conv["title"], "proto probe")
        self.assertEqual(info["objectName"], "multimedia/1000000000/probe.txt")
        self.assertEqual(parsed["id"], "82a50a7f9cb52ab3d330c65a1cd99d34")
        self.assertEqual(task, "36238868")
        self.assertEqual(status["status"], "success")
        self.assertEqual(asr_res["text"], "你好，这是离线协议测试。")
        self.assertEqual(asr_task, "36238889")

    def test_protocol_module_has_no_network_imports(self):
        import ast
        src = Path(mp.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        mods = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    mods.add(a.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods.add(node.module.split(".")[0])
        for bad in ("httpx", "requests", "urllib3", "websocket", "httpcore"):
            self.assertNotIn(bad, mods)


@unittest.skipUnless(HAS_HTTPX, "httpx not installed")
class UploadFlowOfflineTests(unittest.TestCase):
    def test_upload_media_and_text_offline(self):
        from types import SimpleNamespace
        from app import utils

        FakeAsyncClient.responses = {
            "/open-apis/resource/genUploadInfo": fixture_text("upload_info.json"),
            "/open-apis/resource/parse": fixture_text("resource_parse.json"),
        }
        FakeAsyncClient.last = None
        acc = SimpleNamespace(
            service_token="st", user_id="1000000000", xiaomichatbot_ph="ph"
        )

        async def _no_sleep(*a, **k):
            return None

        import base64
        png = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
        with mock.patch("app.utils.httpx.AsyncClient", FakeAsyncClient), mock.patch("asyncio.sleep", new=_no_sleep):
            res = asyncio.run(utils.upload_media_to_mimo(png, "image/png", acc, model="mimo-v2.6-flash"))
        self.assertEqual(res["mediaType"], "image")
        self.assertEqual(res["url"], "82a50a7f9cb52ab3d330c65a1cd99d34")
        self.assertEqual(res["tokenUsage"], 28)
        self.assertTrue(res["name"].endswith(".png"))
        self.assertEqual(FakeAsyncClient.last[0], "post")
        self.assertTrue(FakeAsyncClient.last[1].endswith("/open-apis/resource/parse"))
        self.assertEqual(FakeAsyncClient.last[2]["params"]["model"], "mimo-v2.6-flash")
        self.assertEqual(FakeAsyncClient.last[2]["cookies"]["userId"], "1000000000")

        with mock.patch("app.utils.httpx.AsyncClient", FakeAsyncClient), mock.patch("asyncio.sleep", new=_no_sleep):
            res2 = asyncio.run(utils.upload_text_file_to_mimo(
                "data:text/plain;base64," + base64.b64encode(b"hello").decode(),
                "probe.txt", "text/plain", acc, model="mimo-v2.6-flash",
            ))
        self.assertEqual(res2["mediaType"], "file")
        self.assertEqual(res2["name"], "probe.txt")
        self.assertEqual(res2["url"], "82a50a7f9cb52ab3d330c65a1cd99d34")
