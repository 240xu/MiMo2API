import base64,json,time,urllib.parse,hashlib,os,sys,re,random,io
import os
if '/opt/pylibs' in sys.path: sys.path.remove('/opt/pylibs')
import requests
import numpy as np
from PIL import Image
sys.path.insert(0,'/opt/mimo-chain/proto')
import miverify_v2 as mv
MASKS=[7274496,9483264,19220,235]
ALPH='ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789()'
MOD=0x00C1E3934D1614465B33053E7F48EE4EC87B14B95EF88947713D25EECBFF7E74C7977D02DC1D9451F79DD5D1C10C29ACB6A9B4D6FB7D0A0279B6719E1772565F09AF627715919221AEF91899CAE08C0D686D748B20A3603BE2318CA6BC2B59706592A9219D0BF05C9F65023A21D2330807252AE0066D59CEEFA5F2748EA80BAB81
EXP=0x10001
UA=mv.UA
S=requests.Session()
S.headers.update({'User-Agent':UA,'Referer':'https://static-verify.sec.xiaomi.com/'})

def extract(v,m):
    n=0
    for r in range(23,-1,-1):
        if (m>>r)&1: n=(n<<1)+((v>>r)&1)
    return n
def b64enc(data):
    out=''; i=0; L=len(data)
    while i<L:
        rem=L-i
        if rem>=3:
            v=(data[i]<<16)|(data[i+1]<<8)|data[i+2]; out+=''.join(ALPH[extract(v,m)] for m in MASKS); i+=3
        elif rem==2:
            v=(data[i]<<16)|(data[i+1]<<8); out+=''.join(ALPH[extract(v,m)] for m in MASKS[:3])+'.'; i+=2
        else:
            v=data[i]<<16; out+=''.join(ALPH[extract(v,m)] for m in MASKS[:2])+'..'; i+=1
    return out
def aes_enc(data,key):
    from cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes
    from cryptography.hazmat.primitives import padding
    p=padding.PKCS7(128).padder(); raw=p.update(data)+p.finalize()
    e=Cipher(algorithms.AES(key.encode()),modes.CBC(b'0'*16)).encryptor(); return e.update(raw)+e.finalize()
def rsa_hex(key):
    for _ in range(100):
        ps=bytes(x or 1 for x in os.urandom(128-3-len(key.encode())))
        em=b'\x00\x02'+ps+b'\x00'+key.encode()
        c=pow(int.from_bytes(em,'big'),EXP,MOD); h=format(c,'x')
        if len(h)%2: h='0'+h
        if len(h)==256: return h
    raise RuntimeError('rsa')
def md5(s): return hashlib.md5(s.encode() if isinstance(s,str) else s).hexdigest()
def jsonp(t):
    i=t.find('('); j=t.rfind(')'); return json.loads(t[i+1:j])
def obf(e,c_arr,s):
    out=e; i=0
    while i<len(s):
        cv=int(s[i:i+2],16); i+=2; ch=chr(cv)
        pos=(c_arr[0]*cv*cv+c_arr[2]*cv+c_arr[4])%len(e)
        out=out[:pos]+ch+out[pos:]
    return out

def enc_x(x,ch):
    n=[ord(c)-87 if ord(c)>57 else ord(c)-48 for c in ch[-2:]]
    n=36*n[0]+n[1]
    a=int(round(x))+n
    groups=[[],[],[],[],[]]; seen=set(); u=0
    for c in ch[:-2]:
        if c not in seen:
            seen.add(c); groups[u].append(c); u=0 if u+1==5 else u+1
    g=[1,2,5,10,50]; out=''; f=a; d=4
    while f>0 and d>=0:
        if f-g[d]>=0 and groups[d]:
            out+=groups[d][0]; f-=g[d]
        else:
            groups.pop(d); g.pop(d); d-=1
    return out

def enc_int(t):
    e='()*,-./0123456789:?@ABCDEFGHIJKLMNOPQRSTUVWXYZ_abcdefghijklmnopqr'
    n=len(e); r=''; i=abs(int(t)); o=i//n
    if o>=n: o=n-1
    if o: r=e[o]
    s=''
    if t<0: s+='!'
    if r: s+='$'
    return s+r+e[i%n]

def enc_traj(x,passtime):
    # simple trajectory ending at x
    pts=[[0,0,0],[max(1,x//3),1,120],[2*x//3,0,260],[x,0,passtime]]
    diffs=[]; o=0
    for i in range(len(pts)-1):
        e=round(pts[i+1][0]-pts[i][0]); n=round(pts[i+1][1]-pts[i][1]); r=round(pts[i+1][2]-pts[i][2])
        if e or n or r:
            if not e and not n: o+=r
            else: diffs.append((e,n,r+o)); o=0
    if o: diffs.append((e,n,o))
    mapping={(1,0):'s',(2,0):'t',(1,-1):'u',(1,1):'v',(0,1):'w',(0,-1):'x',(3,0):'y',(2,-1):'z',(2,1):'~'}
    xs=[]; ys=[]; ts=[]
    for e,n,t in diffs:
        sym=mapping.get((e,n))
        if sym: ys.append(sym)
        else: xs.append(enc_int(e)); ys.append(enc_int(n))
        ts.append(enc_int(t))
    return ''.join(xs)+'!!'+''.join(ys)+'!!'+''.join(ts)

def human_traj(x,T):
    import math
    pts=[[-18,45,0],[0,0,0]]
    steps=14+random.randrange(0,12)
    startT=60+random.randrange(0,80)
    for i in range(1,steps):
        f=i/steps
        if f<0.5:
            e=4*f*f*f
        else:
            e=1-math.pow(-2*f+2,3)/2
        e=max(0.0,min(1.0,e+(random.random()-0.5)*0.06))
        nx=int(round(x*e+(random.random()-0.5)*3))
        nx=max(0,min(x+6,nx))
        ny=int(round((random.random()-0.5)*5+math.sin(f*math.pi*2)*1.5))
        nt=int(round(startT+(T-startT)*f+(random.random()-0.5)*70))
        if len(pts)>2:
            lastt=pts[-1][2]
            if nt<lastt+8: nt=lastt+8
        pts.append([nx,ny,nt])
    pts.append([x,0,T])
    return pts

def enc_human_traj(x,T):
    pts=human_traj(x,T)
    return enc_traj_pts(pts)

def enc_traj_pts(pts):
    diffs=[]; o=0
    for i in range(len(pts)-1):
        e=round(pts[i+1][0]-pts[i][0]); n=round(pts[i+1][1]-pts[i][1]); r=round(pts[i+1][2]-pts[i][2])
        if e or n or r:
            if not e and not n: o+=r
            else: diffs.append((e,n,r+o)); o=0
    if o: diffs.append((e,n,o))
    mapping={(1,0):'s',(2,0):'t',(1,-1):'u',(1,1):'v',(0,1):'w',(0,-1):'x',(3,0):'y',(2,-1):'z',(2,1):'~'}
    xs=[]; ys=[]; ts=[]
    for e,n,t in diffs:
        sym=mapping.get((e,n))
        if sym: ys.append(sym)
        else: xs.append(enc_int(e)); ys.append(enc_int(n))
        ts.append(enc_int(t))
    return ''.join(xs)+'!!'+''.join(ys)+'!!'+''.join(ts)

def unscramble(src):
    e=[6,11,7,10,4,12,3,1,0,5,2,9,8]; Ut=[]
    for r in range(52):
        t=2*e[(r%26)//2]+r%2
        if ((r//2)%2)==0: t += -1 if (r%2) else 1
        if r<26: t+=26
        Ut.append(t)
    H=src.shape[0]; out=np.zeros((H,260,3),np.uint8); a=H//2
    for i in range(52):
        c=(Ut[i]%26)*12+1; u=a if Ut[i]>25 else 0
        out[(a if 25<i else 0):(a if 25<i else 0)+a, (i%26)*10:(i%26)*10+10]=src[u:u+a, c:c+10]
    return out

def _solve_event(ev, debug=False):
    c=ev['c']; ch=ev['l']; lang='en-us'
    # gettype
    cb='geetest_'+str(int(time.time()*1000))
    r=S.get('https://api.geetest.com/gettype.php',params={'gt':c,'callback':cb},timeout=20)
    gd=jsonp(r.text)['data']
    cfg={'gt':c,'challenge':ch,'product':'bind','lang':lang,'https':True}; cfg.update(gd)
    cfg['cc']=8; cfg['ww']=(os.environ.get('EP_MODE')=='real'); cfg['i']='-1!!'*73+'-1'
    key=''.join(random.choice('0123456789abcdef') for _ in range(16))
    raw=json.dumps(cfg,separators=(',',':'),ensure_ascii=False).encode()
    wget=b64enc(aes_enc(raw,key))+rsa_hex(key)
    cb='geetest_'+str(int(time.time()*1000))
    r=S.get('https://api.geetest.com/get.php',params={'gt':c,'challenge':ch,'lang':lang,'pt':0,'client_type':'web','w':wget,'callback':cb},timeout=20)
    j1=jsonp(r.text)
    if j1.get('status')!='success': raise RuntimeError('get.php failed: '+r.text[:200])
    d1=j1['data']; c1=d1['c']; s1=d1['s']; api=d1.get('api_server','api.geevisit.com')
    # ajax0
    e_const='M(*((1((M(('; n_str='-1magic data'*73+'-1'; i_str=cfg['i']
    passtime=random.randint(250,600)
    if os.environ.get('EP_MODE')=='real':
        nowms=int(time.time()*1000); nav=nowms-2200
        perf_tm={'a':nav,'b':0,'c':0,'d':0,'e':0,'f':nav+20,'g':nav+30,'h':nav+45,'i':nav+50,'j':nav+120,'k':nav+90,'l':nav+130,'m':nav+280,'n':nav+310,'o':nav+420,'p':nav+900,'q':nav+950,'r':nav+980,'s':nav+2100,'t':nav+2200,'u':nav+2300}
        aj_ep={'v':'9.2.0-guwyxh','te':False,'$_BBn':True,'ven':'Google Inc. (Intel)','ren':'ANGLE (Intel, Mesa Intel(R) UHD Graphics 620 (KBL GT2), OpenGL 4.6)','fp':'a1b2c3d4e5f60718','lp':None,'em':{'ph':12,'cp':3,'ek':'11','wd':4,'nt':0,'si':0,'sc':0},'tm':perf_tm,'dnf':'dnf','by':2}
    else:
        aj_ep={'v':'9.2.0-guwyxh','te':False,'$_BBn':False,'ven':-1,'ren':-1,'fp':None,'lp':None,'em':{'ph':0,'cp':0,'ek':'11','wd':0,'nt':0,'si':0,'sc':0},'tm':-1,'dnf':'dnf','by':2}
    aj={'lang':lang,'type':'fullpage','tt':obf(e_const,c1,s1),'light':-1,'s':md5(b64enc(e_const.encode())),'h':md5(b64enc(n_str.encode())),'hh':md5(n_str),'hi':md5(i_str),'vip_order':-1,'ct':-1,'ep':aj_ep,'passtime':passtime,'rp':md5(c+ch+str(passtime)),'captcha_token':'961060379','tsfq':'xovrayel'}
    raw2=json.dumps(aj,separators=(',',':'),ensure_ascii=False).encode()
    wajax=b64enc(aes_enc(raw2,key))
    cb='geetest_'+str(int(time.time()*1000))
    r=S.get('https://'+api+'/ajax.php',params={'gt':c,'challenge':ch,'lang':lang,'pt':0,'client_type':'web','w':wajax,'callback':cb},timeout=20)
    j2=jsonp(r.text)
    if debug: print('ajax0',j2)
    if j2.get('status')!='success' or j2.get('data',{}).get('result')!='slide': raise RuntimeError('ajax0 not slide: '+r.text[:200])
    # is_next
    cb='geetest_'+str(int(time.time()*1000))
    params={'is_next':'true','type':'slide3','gt':c,'challenge':ch,'lang':lang,'https':'true','protocol':'https://','product':'embed','api_server':api,'isPC':'true','autoReset':'true','width':'100%','callback':cb}
    r=S.get('https://'+api+'/get.php',params=params,timeout=20)
    j3=jsonp(r.text)
    if debug: print('is_next',{k:j3.get(k) for k in ['challenge','bg','fullbg','slice','ypos','xpos','height','mobile','s']})
    if 'challenge' not in j3: raise RuntimeError('is_next failed '+r.text[:200])
    ch2=j3['challenge']; ypos=int(j3.get('ypos',0)); c2=j3.get('c',c1); s2=j3.get('s',s1)
    # download images
    imgbase='https://static.geetest.com/'
    def getimg(path):
        rr=S.get(imgbase+path,timeout=20); rr.raise_for_status(); return np.array(Image.open(io.BytesIO(rr.content)).convert('RGBA' if path.endswith('.png') else 'RGB'))
    bg=getimg(j3['bg']); full=getimg(j3['fullbg']); sl=getimg(j3['slice'])
    dbg=unscramble(bg); dfull=unscramble(full)
    D=np.abs(dbg.astype(int)-dfull.astype(int)).sum(axis=2)
    mask=(D>15).astype(float)
    alpha=(sl[:,:,3]>128).astype(float); mh,mw=alpha.shape
    # match alpha mask around ypos
    best=(-1,0,0)
    for y0 in range(max(0,ypos-4), min(160-mh, ypos+5)+1):
        for x0 in range(0,260-mw+1):
            score=(mask[y0:y0+mh,x0:x0+mw]*alpha).sum()/alpha.sum()
            if score>best[0]: best=(score,x0,y0)
    score,x0,y0=best
    if debug: print('gap match',best,'alpha bbox',np.where(alpha>0)[1].min(),np.where(alpha>0)[1].max(),np.where(alpha>0)[0].min(),np.where(alpha>0)[0].max())
    # params
    passtime2=int(os.environ.get('PASSTIME_OVERRIDE','0')) or random.randint(500,1000)
    imgload=random.randint(150,500)
    ur=enc_x(x0,ch2)
    aa_mode=os.environ.get('AA_MODE','traj')
    if aa_mode=='omit': aa=None
    elif aa_mode=='human': passtime2=random.randint(800,1300); aa=obf(enc_human_traj(x0,passtime2),c2,s2)
    elif aa_mode=='raw': aa='aa-trajectory'
    elif aa_mode=='raw_obf': aa=obf('aa-trajectory',c2,s2)
    else: aa=obf(enc_traj(x0,passtime2),c2,s2)
    ep={'v':'7.9.3','$_BIT':False,'me':False,'tm':-1,'td':-1}
    if os.environ.get('EP_MODE')=='real':
        nowms=int(time.time()*1000); nav=nowms-2500
        tm={'a':nav,'b':0,'c':0,'d':0,'e':0,'f':nav+20,'g':nav+30,'h':nav+45,'i':nav+50,'j':nav+120,'k':nav+90,'l':nav+130,'m':nav+280,'n':nav+310,'o':nav+420,'p':nav+900,'q':nav+950,'r':nav+980,'s':nav+2100,'t':nav+2200,'u':nav+2300}
        ep={'v':'7.9.3','$_BIT':False,'me':True,'tm':tm,'td':-1}
    sp={'lang':lang,'userresponse':ur,'passtime':passtime2}
    if os.environ.get('IMGLOAD','1')!='0': sp['imgload']=imgload
    if aa is not None: sp['aa']=aa
    sp['ep']=ep
    h9=os.environ.get('H9S9','1816378497')
    if h9!='omit': sp['h9s9']=h9
    xo=os.environ.get('X_OVERRIDE')
    if xo is not None: sp['userresponse']=enc_x(int(xo),ch2)
    sp['rp']=md5(c+ch2[:32]+str(passtime2))
    key2=''.join(random.choice('0123456789abcdef') for _ in range(16))
    raw3=json.dumps(sp,separators=(',',':'),ensure_ascii=False).encode()
    wslide=b64enc(aes_enc(raw3,key2))+rsa_hex(key2)
    if os.environ.get('EP_MODE')=='real': time.sleep(0.8)
    cb='geetest_'+str(int(time.time()*1000))
    params={'gt':c,'challenge':ch2,'lang':lang,'$_BCm':0,'client_type':'web'}
    q=urllib.parse.urlencode(params)+'&w='+wslide+'&callback='+cb
    r=S.get('https://'+api+'/ajax.php?'+q,timeout=20)
    if debug: print('SLIDE RESP',r.text[:500])
    j4=jsonp(r.text)
    if not (j4.get('success') or j4.get('validate') or j4.get('result')=='success'):
        raise RuntimeError('slide verify failed: '+r.text[:300])
    validate=j4.get('validate','')
    o=validate.split('|')[0]
    seccode=o+'|jordan'
    # Xiaomi verify
    url=mv.HOST+'/captcha/v2/gt/dk/verify?'+urllib.parse.urlencode({'k':ev.get('k',mv.K),'locale':ev.get('locale','en_us'),'_t':int(time.time()*1000)})
    hdr={'Content-Type':'application/x-www-form-urlencoded; charset=UTF-8','User-Agent':UA,'Origin':'https://global.account.xiaomi.com','Referer':mv.REG_URL}
    body={'e':ev.get('e',''),'challenge':ch2,'seccode':seccode}
    rv=S.post(url,data=body,headers=hdr,timeout=20)
    if debug: print('XIAOMI VERIFY',rv.status_code,rv.text[:500])
    jv=rv.json()
    if jv.get('code')==0 and jv.get('data',{}).get('result') and jv.get('data',{}).get('token'):
        return jv['data']['token']
    raise RuntimeError('xiaomi verify failed: '+rv.text[:300])

def solve_event(ev, debug=None):
    """Pure-HTTP Geetest v2 slide solver: returns Xiaomi vToken flag string."""
    os.environ.setdefault('AA_MODE', 'human')
    os.environ.setdefault('EP_MODE', 'real')
    if debug is None:
        debug = os.environ.get('GEETEST_DEBUG') == '1'
    return _solve_event(ev, debug=debug)

if __name__=='__main__':
    ev=mv.create_event()
    print('EVENT',{k:(v[:16] if k=='e' else v) for k,v in ev.items() if k not in ('session','url')})
    tok=solve_event(ev)
    print('TOKEN',tok)
