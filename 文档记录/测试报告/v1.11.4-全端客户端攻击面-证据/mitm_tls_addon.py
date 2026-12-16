"""mitmproxy 反向代理 TLS 终止 + 抓取（用于“TLS 已被信任 CA 代理终止”的真实 TLS 验证）。

用法: mitmdump -q --mode reverse:http://127.0.0.1:8989 --listen-port 18443 -s mitm_addon.py
"""
import json, pathlib, time

LOG = pathlib.Path('/tmp/jfattack/tls_capture.jsonl')

def _rec(kind, flow, body_text):
    rec = {
        'kind': kind, 't': time.time(), 'method': flow.request.method,
        'path': flow.request.path, 'host': flow.request.host, 'scheme': flow.request.scheme,
        'status': getattr(flow.response, 'status_code', None) if flow.response else None,
        'tls': bool(getattr(getattr(flow, 'client_conn', None), 'tls_established', False)),
        'sni': getattr(getattr(flow, 'client_conn', None), 'sni', None),
        'headers': {k.lower(): v for k, v in flow.request.headers.items()},
        'body_text': body_text[:6000],
    }
    with open(LOG, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')

def request(flow):
    try:
        _rec('req_raw', flow, flow.request.get_text(strict=False))
    except Exception:
        pass

def response(flow):
    try:
        _rec('resp_raw', flow, flow.response.get_text(strict=False))
    except Exception:
        pass
