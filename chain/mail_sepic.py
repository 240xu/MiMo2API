import base64, json, os, re, sys, time, urllib.parse, urllib.request
API = os.environ.get("MIMO_MAIL_API_BASE", "https://mail-api.sepic.space/api")
KEY = os.environ.get("MIMO_MAIL_API_KEY", "")
PROXY = os.environ.get("MIMO_MAIL_PROXY", "")

def log(*a):
    print(time.strftime("%H:%M:%S"), "mail_sepic", *a, flush=True)

def _req(path, email):
    qs = urllib.parse.urlencode({"email": email, "k": KEY})
    url = API + "/" + path + "?" + qs
    proxies = {"http": PROXY, "https": PROXY} if PROXY else {}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
    req = urllib.request.Request(url, headers={"User-Agent": "mimo-chain/1.0"})
    with opener.open(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

def _dec(v):
    if not v:
        return ""
    if isinstance(v, list):
        v = chr(10).join(str(x) for x in v)
    try:
        return base64.b64decode(str(v)).decode("utf-8", "replace")
    except Exception:
        return str(v)

def _list(address):
    j = _req("list", address)
    out = []
    for m in j.get("messages") or []:
        out.append({"id": m.get("id"), "date": m.get("ts") or m.get("date") or "", "from": m.get("from") or "", "subject": m.get("subject") or "", "code": m.get("code")})
    return out

def _full(address, mid):
    j = _req("latest", address)
    m = None
    if isinstance(j.get("message"), dict) and j["message"].get("id") == mid:
        m = j["message"]
    if m is None:
        for x in j.get("messages") or []:
            if x.get("id") == mid:
                m = x
                break
    if m is None:
        return None
    text = _dec(m.get("text")) or _dec(m.get("body_preview"))
    html = _dec(m.get("html"))
    code = m.get("code")
    if not code:
        blob = text + chr(10) + re.sub(r"<[^>]+>", " ", html)
        mm = re.search(r"\b(\d{6})\b", blob)
        if mm:
            code = mm.group(1)
    return {"id": m.get("id"), "from": m.get("from") or "", "subject": m.get("subject") or "", "date": m.get("ts") or m.get("received_at") or "", "body": {"text": text, "html": html}, "code": code}

def _code_from(msg):
    if not msg:
        return None
    if isinstance(msg, dict) and msg.get("code"):
        return str(msg["code"])
    body = (msg or {}).get("body") or {}
    if not isinstance(body, dict):
        body = {}
    text = str(body.get("text") or "") + chr(10) + str(body.get("html") or "")
    text = re.sub(r"<[^>]+>", " ", text)
    m = re.search(r"\b(\d{6})\b", text)
    if m:
        return m.group(1)
    m = re.search(r"verification code is\s+(\S+)", text, re.I)
    if m:
        return m.group(1)
    return None

def wait_message(address, timeout=15, wait=5):
    end = time.time() + max(1, timeout)
    while time.time() < end:
        try:
            msgs = _list(address)
        except Exception as e:
            log("list err", repr(e)[:80])
            time.sleep(2)
            continue
        if msgs:
            msgs.sort(key=lambda m: str(m.get("date") or ""), reverse=True)
            m = _full(address, msgs[0].get("id"))
            code = _code_from(m) or msgs[0].get("code")
            if code:
                return {"status": 200, "message": {"code": str(code)}}
        time.sleep(1.5)
    return {"status": 200, "message": {}}

def parse_verification(msg):
    return _code_from(msg)
