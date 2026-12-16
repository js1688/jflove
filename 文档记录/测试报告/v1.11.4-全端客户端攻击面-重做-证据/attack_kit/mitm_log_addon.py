import json, time, pathlib
from mitmproxy import http
OUT = pathlib.Path('/tmp/jfattack2/tls_capture.jsonl')
def response(flow: http.HTTPFlow):
    req = flow.request
    try:
        rbody = req.get_text(strict=False) or ''
    except Exception:
        rbody = ''
    try:
        sbody = flow.response.get_text(strict=False) or ''
    except Exception:
        sbody = ''
    rec = {'t': time.time(), 'method': req.method, 'path': req.path, 'scheme': req.scheme,
           'req_body': rbody[:3000], 'status': flow.response.status_code,
           'resp_len': len(flow.response.content or b''), 'resp_body': sbody[:3000],
           'ua': req.headers.get('User-Agent', '')}
    with open(OUT, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')
