"""
v1.11.4 区间下载回归测试（CfAPI 按需水合的生产路径）

覆盖 `file_service.download_range` 的五个判据：
  1. 只读平台要求的区间（不把整个文件拉下来）；
  2. 文件尾自动缩短（min(length, total-offset)）；
  3. 偏移越界（416）返回空区间；
  4. 服务端未按请求偏移返回时必须报错（否则会把错位内容当有效数据）；
  5. 流提前结束（短读）必须报错，不能让"半截内容"被当成成功。

用假的 `stream_request` + 假的帧解析器，不联网、不依赖服务端。
"""

from __future__ import annotations

import pytest

from src.services import file_service
from src.utils.http_client import ApiError


class _FakeResp:
    """最小响应对象：headers / raw / close()"""

    def __init__(self, headers: dict, chunks: list[bytes]):
        self.headers = headers
        self.raw = object()
        self._chunks = iter(chunks)
        self.closed = False
        self._used = 0

    def next_chunk(self) -> bytes | None:
        self._used += 1
        try:
            return next(self._chunks)
        except StopIteration:
            return None

    def close(self) -> None:
        self.closed = True


def _patch(monkeypatch, chunks, *, total="20", offset_echo=None, raise_416=False):
    """替换 stream_request 与帧解析器；返回 (调用记录, 响应对象)

    v1.11.4：download_range 请求会带 `meta_frame=True`，首帧是加密 meta 帧
    （JSON 明文），之后才是数据帧。这里按同样顺序喂给替身解析器。
    """
    calls: list[dict] = []
    resp_holder: list[_FakeResp] = []

    def fake_stream(method, path, payload):  # noqa: ANN001, ANN202
        if raise_416:
            raise ApiError(416, "起始偏移越界")
        calls.append(dict(payload))
        headers = {
            "X-Stream-Offset": str(
                payload["range_start"] if offset_echo is None else offset_echo
            ),
            "X-Stream-Total": str(total),
        }
        resp = _FakeResp(headers, chunks)
        resp_holder.append(resp)
        return resp

    def fake_parse(raw, key):  # noqa: ANN001, ANN202
        assert resp_holder, "解析器必须在响应创建后调用"
        reply = resp_holder[-1]
        if not getattr(reply, "_meta_done", False):
            reply._meta_done = True
            import json as _json

            return _json.dumps({
                "type": "meta",
                "file_size": int(total),
                "range_start": int(
                    calls[-1]["range_start"] if offset_echo is None else offset_echo
                ),
            }).encode()
        return reply.next_chunk()

    monkeypatch.setattr(file_service.http_client, "stream_request", fake_stream)
    monkeypatch.setattr(file_service, "parse_stream_frame", fake_parse)
    return calls, resp_holder


def test_按区间只取所需字节(monkeypatch):
    """offset=10 / length=5：只返回 5 字节，且请求带 range_start=10"""
    calls, resp = _patch(monkeypatch, [b"0123456789"])
    data = file_service.download_range(2, "a.bin", 10, 5)
    assert data == b"01234"
    assert calls == [{
        "disk_id": 2, "path": "a.bin", "range_start": 10, "meta_frame": True,
    }]
    assert resp[0].closed, "读完必须关闭响应，不能泄漏连接"


def test_文件尾自动缩短(monkeypatch):
    """total=12 / offset=10 / length=5 ⇒ 只需要 2 字节"""
    _calls, resp = _patch(monkeypatch, [b"01"], total="12")
    assert file_service.download_range(2, "a.bin", 10, 5) == b"01"
    assert resp[0].closed


def test_偏移越界返回空区间(monkeypatch):
    """服务端 416（平台在文件尾请求）⇒ 空字节，不抛异常"""
    _patch(monkeypatch, [], raise_416=True)
    assert file_service.download_range(2, "a.bin", 999, 5) == b""


def test_服务端偏移不符必须报错(monkeypatch):
    """服务端没按 range_start 返回 ⇒ 拒绝拼接（宁可失败也不产出错位文件）"""
    _patch(monkeypatch, [b"0123456789"], offset_echo=9)
    with pytest.raises(ValueError):
        file_service.download_range(2, "a.bin", 10, 5)


def test_短读必须报错(monkeypatch):
    """流提前结束、拿不到 length 字节 ⇒ ValueError（不能当成功）"""
    _patch(monkeypatch, [b"abc", None])
    with pytest.raises(ValueError):
        file_service.download_range(2, "a.bin", 0, 5)
