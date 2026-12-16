import json, pathlib, time
LOG = pathlib.Path('/tmp/jfattack/tls_android.jsonl')
def _rec(kind, flow, body_text):
    with open(LOG, 'a', encoding='utf-8') as f:
        f.write(json.dumps({'kind':kind,'t':time.time(),'method':flow.request.method,'path':flow.request.path,
            'tls':bool(getattr(getattr(flow,'client_conn',None),'tls_established',False)),
            'headers':{k.lower():v for k,v in flow.request.headers.items()},
            'status':getattr(flow.response,'status_code',None) if flow.response else None,
            'body_text':body_text[:6000]}, ensure_ascii=False)+'\n')
def request(flow):
    try: _rec('req_raw', flow, flow.request.get_text(strict=False))
    except Exception: pass
def response(flow):
    try: _rec('resp_raw', flow, flow.response.get_text(strict=False))
    except Exception: pass
