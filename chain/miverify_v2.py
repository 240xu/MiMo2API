#!/usr/bin/env python3
'''Pure-HTTP client for Xiaomi MiVerify v2 events / verification.'''
import base64, json, random, time, urllib.parse
from cryptography.hazmat.primitives import padding as sympad, serialization
from cryptography.hazmat.primitives.asymmetric import padding as asympad
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

PUBLIC_KEY = '''-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEArxfNLkuAQ/BYHzkzVwtu
g+0abmYRBVCEScSzGxJIOsfxVzcuqaKO87H2o2wBcacD3bRHhMjTkhSEqxPjQ/FE
XuJ1cdbmr3+b3EQR6wf/cYcMx2468/QyVoQ7BADLSPecQhtgGOllkC+cLYN6Md34
Uii6U+VJf0p0q/saxUTZvhR2ka9fqJ4+6C6cOghIecjMYQNHIaNW+eSKunfFsXVU
+QfMD0q2EM9wo20aLnos24yDzRjh9HJc6xfr37jRlv1/boG/EABMG9FnTm35xWrV
R0nw3cpYF7GZg13QicS/ZwEsSd4HyboAruMxJBPvK3Jdr4ZS23bpN0cavWOJsBqZ
VwIDAQAB
-----END PUBLIC KEY-----'''
ALPH = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789!@#$%^&*'
K = '8027422fb0eb42fbac1b521ec4a7961f'
HOST = 'https://verify.sec.xiaomi.com'
REG_URL = 'https://global.account.xiaomi.com/fe/service/register/email?region=SG&sid=api-platform&_locale=en_US&_uRegion=SG'
UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0.8037.92 Safari/537.36'

def _pub():
    return serialization.load_pem_public_key(PUBLIC_KEY.encode())

def encrypt_payload(data):
    key = ''.join(random.choice(ALPH) for _ in range(16))
    raw = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()
    padder = sympad.PKCS7(128).padder()
    padded = padder.update(raw) + padder.finalize()
    enc = Cipher(algorithms.AES(key.encode()), modes.CBC(b'0102030405060708')).encryptor()
    ct = enc.update(padded) + enc.finalize()
    s = base64.b64encode(_pub().encrypt(base64.b64encode(key.encode()), asympad.PKCS1v15())).decode()
    d = base64.b64encode(ct).decode()
    return s, d

def build_event_data(scene='register', ua=UA, typ=0, force=True, uid='', url=REG_URL, width=1440, height=900, lang='zh-CN'):
    now = int(time.time() * 1000)
    env = {'p1':'0.1','p2':'','p3':'Linux x86_64','p4':'Gecko','p5':lang,'p6':'Netscape','p7':'Mozilla','p8':True,'p9':ua,'p10':-480,'p11':'','p12':width,'p13':height,'p14':width,'p15':height,'p16':width,'p17':height,'p18':url,'p19':'','p20':'','p21':'','p22':0,'p23':'','p24':'','p25':'','p26':'','p27':'','p28':'','p29':0,'p30':0,'p31':0,'p32':'0.74','p33':'','p34':url}
    coo = {'a1':[width,height]}
    for i in range(2, 15): coo['a%d' % i] = []
    return {'type':typ,'startTs':now-1500,'endTs':now,'env':env,'action':coo,'force':force,'talkBack':False,'uid':uid,'nonce':{'t':int(time.time()),'r':random.randint(0, 9007199254740991)},'version':'2.0','scene':scene}

def create_event(session=None, scene='register', locale='en_US', force=True, uid='', typ=0, ua=UA, timeout=20):
    import requests
    own = session is None
    s = session or requests.Session()
    data = build_event_data(scene=scene, ua=ua, typ=typ, force=force, uid=uid)
    ss, dd = encrypt_payload(data)
    body = urllib.parse.urlencode({'s':ss,'d':dd,'a':scene})
    hdr = {'Content-Type':'application/x-www-form-urlencoded; charset=UTF-8','User-Agent':ua,'Origin':'https://global.account.xiaomi.com','Referer':REG_URL,'Accept':'*/*'}
    now = int(time.time() * 1000)
    url = HOST + '/captcha/v2/data?' + urllib.parse.urlencode({'k':K,'locale':locale,'_t':now})
    r = s.post(url, data=body, headers=hdr, timeout=timeout)
    try:
        j = r.json()
    except Exception:
        raise RuntimeError('data non-json http=%s body=%s' % (r.status_code, r.text[:160]))
    if j.get('code') != 0:
        raise RuntimeError('data error code=%s msg=%s' % (j.get('code'), str(j.get('msg'))[:80]))
    d = j.get('data') or {}
    u = d.get('url') or ''
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)
    ev = {kk: (vv[0] if vv else '') for kk, vv in q.items()}
    ev['result'] = bool(d.get('result'))
    ev['token'] = d.get('token') or ''
    ev['id'] = d.get('id') or ''
    ev['url'] = u
    ev['session'] = s if own else None
    return ev

def verify_gt(session, event, challenge, seccode, timeout=20):
    import requests
    url = HOST + '/captcha/v2/gt/dk/verify?' + urllib.parse.urlencode({'k':event.get('k', K),'locale':event.get('locale','en_us'),'_t':int(time.time()*1000)})
    hdr = {'Content-Type':'application/x-www-form-urlencoded; charset=UTF-8','User-Agent':UA,'Origin':'https://global.account.xiaomi.com','Referer':REG_URL}
    body = {'e':event.get('e',''),'challenge':challenge,'seccode':seccode}
    r = session.post(url, data=body, headers=hdr, timeout=timeout)
    try:
        return r.json()
    except Exception:
        return {'code':-1,'msg':r.text[:160]}

def event_summary(ev):
    return {'t':ev.get('t'),'locale':ev.get('locale'),'eventId':ev.get('id') or ev.get('eventId'),'e_len':len(ev.get('e','')),'c':ev.get('c','')[:12],'l':ev.get('l','')[:12]}

if __name__ == '__main__':
    ev = create_event()
    print(json.dumps(event_summary(ev), ensure_ascii=False))
