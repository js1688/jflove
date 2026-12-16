import sys, pathlib, hmac, hashlib, base64, struct, time
DESK='/home/tanjun/文档/code/jflove/jflove-desktop'; sys.path.insert(0, DESK)
from src.utils.crypto import generate_x25519_keypair, derive_session_key
from src.utils.session import session_manager
from src.utils.http_client import http_client
import requests
def totp(s):
    k=base64.b32decode(s+'='*(-len(s)%8)); t=int(time.time()//30)
    h=hmac.new(k, struct.pack('>Q',t), hashlib.sha1).digest(); o=h[-1]&15
    return f'{(struct.unpack(">I",h[o:o+4])[0]&0x7fffffff)%1000000:06d}'
B='http://127.0.0.1:18090'; priv,pub=generate_x25519_keypair()
d=requests.post(B+'/api/v1/auth/key-exchange',json={'client_public_key':pub},timeout=10).json()
session_manager.server_url=B; session_manager.session_id=d['session_id']; session_manager.session_key=derive_session_key(priv,d['server_public_key'])
res=http_client.post('/api/v1/auth/login',{'username':'attacker','password':'Str0ng-Test-Pass!23'})
if res.get('status')=='totp_required':
    res=http_client.post('/api/v1/auth/totp/verify',{'challenge_token':res['challenge_token'],'code':totp(pathlib.Path('/tmp/jfattack/data/totp_secret.txt').read_text())})
session_manager.token=res['token']
print('create ssh:', http_client.post('/api/v1/ssh/connections/create',{'name':'disk-leak-probe','host':'10.0.0.9','port':22,'username':'root','auth_type':'password','password':'SSH-PLAINTEXT-PROBE-987'}))
