#!/usr/bin/env python3
"""Pure-protocol Xiaomi account login + MiMo studio SSO harvest (no browser/CDP).

Flow: genLoginUrl -> serviceLoginAuth2 -> securityStatus=16 identity/authStart
      -> /identity/list -> verifyEmail -> sendEmailTicket -> mailbox OTP
      -> verifyEmail -> identity/result/check -> serviceLoginAuth2/end
      -> mimo.mi.com/sts -> studio cookies -> user/mi/get check.

Logs are redacted: no password, OTP, token, cookie value, or identity token.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import random
import re
import sys
import time
import urllib.parse
import sys

_d = os.path.dirname(os.path.abspath(__file__))
if _d not in sys.path:
    sys.path.insert(0, _d)

import requests

UA = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/154.0.8037.92 Safari/537.36')
ACCOUNT = 'https://account.xiaomi.com'
GEN_LOGIN = 'https://mimo.mi.com/studio/open-apis/v1/genLoginUrl'
USER_MI_GET = 'https://mimo.mi.com/studio/open-apis/user/mi/get'
DEFAULT_PROXY = os.environ.get('MIMO_PROXY', '')
EMAIL_FLAG = 8


def _default(tag):
    pass


def redact(obj):
    """Return a log-safe copy: only booleans/lengths/status codes."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in ('password', 'hash', 'user', 'EUI', 'ticket', 'icode', 'code'):
                out[k] = '<len:%d>' % len(str(v)) if v not in (None, '') else ''
            elif k in ('serviceToken', 'xiaomichatbot_ph', 'slh', 'userId', 'passToken',
                       'cUserId', 'passInfo', 'identity_session', 'cookies'):
                out[k] = '<set len:%d>' % len(str(v)) if v not in (None, '') else ''
            else:
                out[k] = redact(v)
        return out
    if isinstance(obj, list):
        return [redact(x) for x in obj]
    return obj


def _sq(v):
    v = (v or '').strip()
    if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
        v = v[1:-1]
    return v


def _strip_json_prefix(txt):
    txt = txt or ''
    for pre in ('&&&START&&&', '@json:'):
        if txt.startswith(pre):
            txt = txt[len(pre):]
    return txt


def _encrypt_aes(fields, a4=None):
    import reg_proto
    return reg_proto.encrypt_aes(fields)

def _get_mail_module():
    import mail_sepic
    return mail_sepic

def _mail_ts(m):
    import datetime
    raw = str((m or {}).get('ts') or (m or {}).get('date') or '')
    try:
        return datetime.datetime.fromisoformat(raw.replace('Z', '+00:00')).timestamp()
    except Exception:
        return 0


def wait_otp(email, since=None, budget=150, interval=3, mail=None, log=print, ignore_ids=None):
    """Poll sepic.space mailbox for a fresh 6-digit Xiaomi code."""
    mail = mail or _get_mail_module()
    t0 = time.time()
    cutoff = (since - 60.0) if since else (t0 - 30.0)
    while time.time() - t0 < budget:
        try:
            msgs = mail._list(email) or []
            msgs.sort(key=_mail_ts, reverse=True)
            for m in msgs:
                if ignore_ids and m.get('id') in ignore_ids:
                    continue
                if _mail_ts(m) and _mail_ts(m) < cutoff:
                    continue
                code = m.get('code')
                if not code:
                    full = mail._full(email, m.get('id')) or m
                    code = mail._code_from(full) or m.get('code')
                if code and re.fullmatch(r'\d{6}', str(code)):
                    log('otp received len=6')
                    return str(code)
        except Exception as e:
            log('mail poll err', type(e).__name__, str(e)[:80])
        time.sleep(interval)
    return None


def _follow(s, url, log=print, referer=ACCOUNT + '/', max_hops=12):
    """Follow redirects manually, logging only host/path/status (no query values)."""
    cur = url
    for hop in range(max_hops):
        r = s.get(cur, allow_redirects=False, timeout=25,
                  headers={'User-Agent': UA, 'Accept': 'text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8', 'Referer': referer})
        p = urllib.parse.urlsplit(r.url)
        log('hop', hop, r.status_code, p.netloc + p.path, 'len', len(r.content))
        if r.status_code not in (301, 302, 303, 307, 308):
            return r
        loc = r.headers.get('Location')
        if not loc:
            return r
        cur = urllib.parse.urljoin(r.url, loc)
    raise RuntimeError('too many redirects')


def _is_json_resp(r):
    ct = (r.headers.get('content-type') or '').lower()
    return 'json' in ct or (r.text or '').lstrip().startswith(('&&&START&&&', '@json:', '{'))


def _json(r):
    return json.loads(_strip_json_prefix(r.text))


def _cookies_dict(s):
    out = {}
    for c in s.cookies:
        out[c.name] = _sq(c.value)
    return out


def login(email, password, proxy=None, log=print, timeout=25, otp_budget=150, a4=None, mail=None):
    """Run pure-HTTP login. Returns {'harvest': {...}, 'cookies': {...}, 'ok': bool, ...}."""
    if not email or not password:
        raise ValueError('email and password required')
    proxy = DEFAULT_PROXY if proxy is None else proxy
    s = requests.Session()
    if proxy:
        s.proxies.update({'http': proxy, 'https': proxy})
    s.headers.update({'User-Agent': UA, 'Accept-Language': 'en-US,en;q=0.9'})
    stages = {}

    # 1. genLoginUrl -> login page params
    r = s.get(GEN_LOGIN, allow_redirects=True, timeout=timeout)
    final = r.url
    pu = urllib.parse.urlsplit(final)
    q = dict(urllib.parse.parse_qsl(pu.query, keep_blank_values=True))
    log('stage1 genLoginUrl ->', pu.netloc + pu.path, 'len', len(r.content))
    submit = {k: q.get(k, '') for k in ('callback', 'sid', 'qs', 'serviceParam', '_sign')}
    for k, v in q.items():
        if not k.startswith('_'):
            submit[k] = v

    # 2. serviceLoginAuth2 (EUI AES user, MD5(pwd) upper)
    enc = _encrypt_aes({'user': email}, a4=a4)
    body = dict(submit)
    body.update({
        'user': enc['encryptedParams']['user'],
        'cc': '',
        'hash': hashlib.md5(password.encode()).hexdigest().upper(),
        '_json': 'true',
        'policyName': 'miaccount',
        'captCode': '',
        'deviceFingerprint': ''.join(random.choice('0123456789abcdef') for _ in range(32)),
    })
    hdr = {
        'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
        'EUI': enc['EUI'],
        'Origin': ACCOUNT,
        'Referer': final,
    }
    r2 = s.post(ACCOUNT + '/pass/serviceLoginAuth2', data=body, headers=hdr, timeout=timeout, allow_redirects=False)
    j = _json(r2)
    stages['auth2'] = {'http': r2.status_code, 'code': j.get('code'), 'result': j.get('result'),
                       'securityStatus': j.get('securityStatus')}
    log('stage2 auth2', stages['auth2'])
    if j.get('code') != 0:
        raise RuntimeError('serviceLoginAuth2 failed code=%s desc=%s' % (j.get('code'), j.get('desc') or j.get('description')))

    notif = j.get('notificationUrl') or ''
    loc = j.get('location') or ''
    if not notif and not loc:
        raise RuntimeError('auth2 ok but no notificationUrl/location (securityStatus=%s)' % j.get('securityStatus'))

    if notif:
        # 3. Open identity authStart SPA (sets deviceId cookie)
        r3 = s.get(notif, allow_redirects=True, timeout=timeout)
        pu3 = urllib.parse.urlsplit(r3.url)
        q3 = dict(urllib.parse.parse_qsl(pu3.query, keep_blank_values=True))
        stages['authStart'] = {'http': r3.status_code, 'path': pu3.path, 'len': len(r3.content),
                               'sid': q3.get('sid'), 'has_context': bool(q3.get('context'))}
        log('stage3 authStart', stages['authStart'])

        sid = q3.get('sid') or submit.get('sid') or 'mimo-mi-st'
        ctx = q3.get('context') or ''
        locale = q3.get('_locale') or 'en'

        # 4. identity/list -> required verification methods
        r4 = s.get(ACCOUNT + '/identity/list', params={'sid': sid, 'supportedMask': 0, '_locale': locale, 'context': ctx},
                   headers={'Accept': 'application/json, text/plain, */*', 'X-Requested-With': 'XMLHttpRequest', 'Referer': r3.url},
                   timeout=timeout)
        jl = _json(r4)
        options = jl.get('options') or []
        stages['identity_list'] = {'http': r4.status_code, 'code': jl.get('code'), 'flag': jl.get('flag'),
                                   'options': options, 'directVerify': jl.get('directVerify'),
                                   'externalId_present': bool(jl.get('externalId'))}
        log('stage4 identity/list', stages['identity_list'])
        if jl.get('code') == 0 and jl.get('location'):
            last = _follow(s, jl['location'], log=log, referer=r3.url)
        elif jl.get('code') == 2:
            # only email OTP is supported by this pure protocol implementation
            opt_flags = set(str(x) for x in options)
            if str(EMAIL_FLAG) not in opt_flags and int(jl.get('flag') or 0) != EMAIL_FLAG:
                raise RuntimeError('identity/list needs unsupported verification options=%s flag=%s' % (options, jl.get('flag')))
            r5 = s.get(ACCOUNT + '/identity/auth/verifyEmail', params={'_flag': EMAIL_FLAG, '_json': 'true'},
                       headers={'Accept': 'application/json, text/plain, */*', 'X-Requested-With': 'XMLHttpRequest', 'Referer': r3.url},
                       timeout=timeout)
            jv = _json(r5)
            stages['verify_email_page'] = {'http': r5.status_code, 'code': jv.get('code'),
                                           'masked': bool(jv.get('maskedEmail')), 'contentType': jv.get('contentType')}
            log('stage5 verifyEmail specs', stages['verify_email_page'])
            if jv.get('code') != 0:
                raise RuntimeError('GET verifyEmail failed code=%s desc=%s' % (jv.get('code'), jv.get('description')))

            # 6. send email ticket (snapshot existing mail ids to avoid reusing registration OTP)
            seen_ids = set()
            try:
                mail_mod = mail or _get_mail_module()
                seen_ids = {m.get('id') for m in (mail_mod._list(email) or []) if m.get('id')}
            except Exception:
                seen_ids = set()
            t_send = time.time()
            r6 = s.post(ACCOUNT + '/identity/auth/sendEmailTicket?_dc=%d' % int(t_send * 1000),
                        data={'_flag': EMAIL_FLAG, 'retry': 0, 'icode': '', '_json': 'true'},
                        headers={'Accept': 'application/json, text/plain, */*', 'X-Requested-With': 'XMLHttpRequest',
                                 'Origin': ACCOUNT, 'Referer': r3.url,
                                 'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8'},
                        timeout=timeout)
            jt = _json(r6)
            stages['send_ticket'] = {'http': r6.status_code, 'code': jt.get('code'), 'desc': str(jt.get('desc') or jt.get('description') or '')[:80]}
            log('stage6 sendEmailTicket', stages['send_ticket'])
            if jt.get('code') != 0:
                raise RuntimeError('sendEmailTicket failed code=%s desc=%s' % (jt.get('code'), jt.get('desc') or jt.get('description')))

            # 7. read OTP from mailbox
            otp = wait_otp(email, since=t_send, budget=otp_budget, mail=mail, log=log, ignore_ids=seen_ids)
            if not otp:
                raise RuntimeError('OTP timeout from mailbox for email domain=%s' % email.split('@')[-1])
            stages['otp'] = {'received': True}

            # 8. submit email OTP
            r8 = s.post(ACCOUNT + '/identity/auth/verifyEmail?_dc=%d' % int(time.time() * 1000),
                        data={'_flag': EMAIL_FLAG, 'ticket': otp, 'trust': 'false', '_json': 'true'},
                        headers={'Accept': 'application/json, text/plain, */*', 'X-Requested-With': 'XMLHttpRequest',
                                 'Origin': ACCOUNT, 'Referer': r3.url,
                                 'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8'},
                        timeout=timeout)
            jr = _json(r8)
            loc_res = jr.get('location') or ''
            stages['verify_submit'] = {'http': r8.status_code, 'code': jr.get('code'),
                                       'has_location': bool(loc_res), 'desc': str(jr.get('desc') or jr.get('description') or '')[:80]}
            log('stage8 verifyEmail', stages['verify_submit'])
            if jr.get('code') != 0:
                raise RuntimeError('verifyEmail failed code=%s desc=%s' % (jr.get('code'), jr.get('desc') or jr.get('description')))
            if not loc_res:
                raise RuntimeError('verifyEmail ok but no location')
            last = _follow(s, loc_res, log=log, referer=r3.url)
        else:
            raise RuntimeError('unexpected identity/list code=%s desc=%s' % (jl.get('code'), jl.get('desc') or jl.get('reason')))
    else:
        stages['direct_location'] = {'has_location': bool(loc)}
        log('stage3 direct location')
        last = _follow(s, loc, log=log)

    # 9. final studio URL & user/mi/get
    final_url = last.url if last is not None else final
    h = {'User-Agent': UA, 'Accept': '*/*', 'Origin': 'https://mimo.mi.com',
         'Referer': 'https://mimo.mi.com/studio/', 'Accept-Language': 'zh-CN', 'x-timeZone': 'Asia/Shanghai'}
    rmi = s.get(USER_MI_GET, headers=h, timeout=timeout, allow_redirects=False)
    mi_code = None
    try:
        mi_code = _json(rmi).get('code')
    except Exception:
        pass
    stages['user_mi_get'] = {'http': rmi.status_code, 'code': mi_code}
    log('stage9 user/mi/get', stages['user_mi_get'])

    cookies = _cookies_dict(s)
    service_token = cookies.get('mimo-mi-st_serviceToken') or cookies.get('serviceToken') or cookies.get('xiaomichatbot_serviceToken') or ''
    ph = cookies.get('mimo-mi-st_ph') or cookies.get('xiaomichatbot_ph') or ''
    slh = cookies.get('mimo-mi-st_slh') or cookies.get('xiaomichatbot_slh') or ''
    uid = cookies.get('userId') or ''
    harvest = {
        'serviceToken': service_token,
        'xiaomichatbot_ph': ph,
        'userId': uid,
        'slh': slh,
        'login_wall': not (service_token and ph),
        'url': final_url,
    }
    ok = bool(service_token and ph and rmi.status_code == 200 and mi_code == 0)
    result = {
        'ok': ok,
        'harvest': harvest,
        'cookies': cookies,
        'stages': stages,
        'user_mi_http': rmi.status_code,
        'user_mi_code': mi_code,
        'cookie_names': sorted(cookies.keys()),
    }
    log('done ok=%s st=%s ph=%s slh=%s uid=%s user_mi=%s/%s' % (
        ok, bool(service_token), bool(ph), bool(slh), bool(uid), rmi.status_code, mi_code))
    return result


def main():
    ap = argparse.ArgumentParser(description='Pure-protocol Xiaomi login + MiMo studio harvest')
    ap.add_argument('--email', required=True)
    ap.add_argument('--password', default=os.environ.get('MIMO_PASSWORD'))
    ap.add_argument('--proxy', default=os.environ.get('MIMO_PROXY', DEFAULT_PROXY),
                    help='HTTP proxy URL; empty string = direct')
    ap.add_argument('--out', help='write harvest dict (6 fields) to JSON file')
    ap.add_argument('--cookies-out', help='write cookie name->value dict to JSON file (sensitive)')
    ap.add_argument('--otp-budget', type=int, default=150)
    ap.add_argument('--print-json', action='store_true', help='print full result JSON (contains secrets)')
    args = ap.parse_args()
    pw = args.password
    if not pw:
        raise SystemExit('password required (--password or MIMO_PASSWORD)')
    def log(*a):
        print(time.strftime('%H:%M:%S'), *a, flush=True)
    res = login(args.email, pw, proxy=(args.proxy or None), log=log, otp_budget=args.otp_budget)
    if args.out:
        with open(args.out, 'w') as f:
            json.dump(res['harvest'], f)
        log('wrote harvest ->', args.out)
    if args.cookies_out:
        with open(args.cookies_out, 'w') as f:
            json.dump(res['cookies'], f)
        os.chmod(args.cookies_out, 0o600)
        log('wrote cookies ->', args.cookies_out)
    if args.print_json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(json.dumps({
            'ok': res['ok'],
            'harvest': {k: ('<set:' + str(len(v)) + '>' if isinstance(v, str) and k != 'url' else v) for k, v in res['harvest'].items()},
            'cookie_names': res['cookie_names'],
            'user_mi_http': res['user_mi_http'],
            'user_mi_code': res['user_mi_code'],
            'stages': res['stages'],
        }, ensure_ascii=False, default=str))
    return 0 if res['ok'] else 3


if __name__ == '__main__':
    sys.exit(main())