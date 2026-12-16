/**
 * HTTP 客户端测试
 *
 * 覆盖安全宪法 §9.6 testing 第④⑤类：
 *   - 错误响应加密（404/401 解密后 detail 正确）
 *   - 白名单边界（明文/加密路径处理）
 *   - 加密请求构造（token 在加密 body 内，不走 Authorization header）
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { httpClient } from '../../src/utils/http-client';
import {
  setSessionKey, setSessionId, setToken,
  setServerUrl, clearSession,
} from '../../src/utils/session';
import {
  generateKeyPair, deriveSessionKey,
  encryptEnvelope, decryptEnvelope,
} from '../../src/utils/crypto';

/** 生成测试用 session_key */
async function makeSessionKey(): Promise<Uint8Array> {
  const alice = await generateKeyPair();
  const bob = await generateKeyPair();
  return deriveSessionKey(alice.privateKey, bob.publicKeyB64);
}

/** 构造加密响应 JSON */
async function makeEncryptedResponse(
  sessionKey: Uint8Array,
  data: Record<string, unknown>,
): Promise<Response> {
  const plaintext = new TextEncoder().encode(JSON.stringify(data));
  const { nonce, ciphertext } = encryptEnvelope(sessionKey, plaintext);
  const body = JSON.stringify({ nonce, ciphertext });
  return new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
}

/** 构造加密错误响应 JSON */
async function makeEncryptedError(
  sessionKey: Uint8Array,
  status: number,
  detail: string,
): Promise<Response> {
  const plaintext = new TextEncoder().encode(JSON.stringify({ detail }));
  const { nonce, ciphertext } = encryptEnvelope(sessionKey, plaintext);
  const body = JSON.stringify({ nonce, ciphertext });
  return new Response(body, {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('http-client 加密请求', () => {
  let sessionKey: Uint8Array;

  beforeEach(async () => {
    sessionKey = await makeSessionKey();
    setSessionKey(sessionKey);
    setSessionId('test-session-id');
    setToken('test-jwt-token');
    setServerUrl('http://test.local:8989');
  });

  afterEach(() => {
    clearSession();
    vi.restoreAllMocks();
  });

  it('POST 请求体是加密信封，token 在解密后的 body 内（不走 Authorization header）', async () => {
    const mockResponse = await makeEncryptedResponse(sessionKey, { message: '已重命名' });
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(mockResponse);

    await httpClient.post('/api/v1/files/rename', {
      disk_id: 1,
      path: 'a.txt',
      new_name: 'b.txt',
    });

    // 断言 fetch 被调用且带 X-Session-ID
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, options] = fetchMock.mock.calls[0];
    expect(url).toBe('http://test.local:8989/api/v1/files/rename');
    expect(options.headers['X-Session-ID']).toBe('test-session-id');

    // 断言没有 Authorization header
    expect(options.headers['Authorization']).toBeUndefined();

    // 断言 body 是加密信封，且 token 在解密后的 JSON 内
    const bodyObj = JSON.parse(options.body);
    expect(bodyObj.nonce).toBeTruthy();
    expect(bodyObj.ciphertext).toBeTruthy();

    const decrypted = decryptEnvelope(sessionKey, bodyObj.nonce, bodyObj.ciphertext);
    const parsed = JSON.parse(new TextDecoder().decode(decrypted));
    expect(parsed.token).toBe('test-jwt-token');
    expect(parsed.disk_id).toBe(1);
    expect(parsed.new_name).toBe('b.txt');
  });

  it('GET 请求改走 POST + 加密 body（URL 不再出现 nonce/ciphertext）', async () => {
    const mockResponse = await makeEncryptedResponse(sessionKey, { disks: [] });
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(mockResponse);

    await httpClient.get('/api/v1/files/disks');

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, options] = fetchMock.mock.calls[0];
    // v1.11.4 P2-9：读接口改为 POST + 加密 body + 兼容头（服务端据此路由回 GET）
    expect(options.method).toBe('POST');
    expect(options.headers['X-JFLove-Read-Method']).toBe('GET');
    expect(String(url)).toBe('http://test.local:8989/api/v1/files/disks');
    expect(options.headers['X-Session-ID']).toBe('test-session-id');

    // 加密信封在 body 中（nonce/ciphertext），token 在解密后的 JSON 内
    const bodyObj = JSON.parse(options.body);
    expect(bodyObj.nonce).toBeTruthy();
    expect(bodyObj.ciphertext).toBeTruthy();
    const decrypted = decryptEnvelope(sessionKey, bodyObj.nonce, bodyObj.ciphertext);
    const parsed = JSON.parse(new TextDecoder().decode(decrypted));
    expect(parsed.token).toBe('test-jwt-token');
    // v1.11.4 P1-4：请求明文带重放防护字段
    expect(typeof parsed._ts).toBe('number');
    expect(typeof parsed._nonce).toBe('string');
  });

  it('成功响应解密后返回业务数据', async () => {
    const respData = { files: [{ name: 'a.txt', is_dir: false }] };
    const mockResponse = await makeEncryptedResponse(sessionKey, respData);
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(mockResponse);

    const result = await httpClient.post<{ files: unknown[] }>('/api/v1/files/list', {
      disk_id: 1,
      path: '',
    });

    expect(result.files).toHaveLength(1);
    expect(result.files[0]).toEqual({ name: 'a.txt', is_dir: false });
  });

  it('加密错误响应解密后抛出 ApiError（detail 正确）', async () => {
    const mockResponse = await makeEncryptedError(sessionKey, 403, '对目标磁盘没有读取权限');
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(mockResponse);

    await expect(
      httpClient.post('/api/v1/files/list', { disk_id: 1, path: '' }),
    ).rejects.toMatchObject({
      status: 403,
      detail: '对目标磁盘没有读取权限',
    });
  });

  it('未建立加密会话时抛 ApiError', async () => {
    clearSession();
    setSessionKey(null);
    setSessionId(null);

    await expect(
      httpClient.post('/api/v1/auth/login', { username: 'a', password: 'b' }),
    ).rejects.toMatchObject({ status: 0 });
  });

  it('明文 POST（key-exchange）不带加密信封', async () => {
    const mockResponse = new Response(
      JSON.stringify({ session_id: 's1', server_public_key: 'dGVzdA==' }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    );
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(mockResponse);

    const result = await httpClient.postPlain<{ session_id: string }>(
      '/api/v1/auth/key-exchange',
      { client_public_key: 'dGVzdA==' },
    );

    expect(result.session_id).toBe('s1');
    const [url, options] = fetchMock.mock.calls[0];
    expect(url).toContain('/api/v1/auth/key-exchange');
    // 明文请求 body 不是加密信封
    const bodyObj = JSON.parse(options.body);
    expect(bodyObj.nonce).toBeUndefined();
    expect(bodyObj.client_public_key).toBe('dGVzdA==');
  });

  it('GET 超长 path 走加密 body 后完整无截断，URL 不含任何 query', async () => {
    const mockResponse = await makeEncryptedResponse(sessionKey, { files: [] });
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(mockResponse);

    // 构造超长相对路径（>4KB）；v1.11.4 起放进加密 body，不再受 URL 长度约束
    const longPath = `dir/${'sub/'.repeat(1200)}target.txt`;
    expect(longPath.length).toBeGreaterThan(4000);

    await httpClient.get('/api/v1/files/list', { disk_id: 1, path: longPath });

    const [url, options] = fetchMock.mock.calls[0];
    expect(options.method).toBe('POST');
    expect(String(url)).not.toContain('?');
    expect(String(url)).not.toContain('target.txt');
    expect(String(url)).not.toContain('/sub/');

    const bodyObj = JSON.parse(options.body);
    const decrypted = decryptEnvelope(
      sessionKey, bodyObj.nonce, bodyObj.ciphertext,
    );
    const parsed = JSON.parse(new TextDecoder().decode(decrypted));
    expect(parsed.path).toBe(longPath);
    expect(parsed.disk_id).toBe(1);
  });

  it('downloadStream 走真 GET + URL query 信封并返回加密流 + 续传响应头', async () => {
    // 构造带 body 的流式响应（stream-frame 帧内容此处不展开，仅验证请求形态）
    const streamBody = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new Uint8Array([1, 2, 3]));
        controller.close();
      },
    });
    const mockResponse = new Response(streamBody, {
      status: 200,
      headers: {
        'Content-Type': 'application/octet-stream',
        'X-Encrypted-Stream': 'v1',
        'X-Stream-Offset': '524288',
        'X-Stream-Total': '1048576',
        'X-File-Version': '1048576:1760000000',
      },
    });
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(mockResponse);

    const result = await httpClient.downloadStream('/api/v1/files/download', {
      disk_id: 1,
      path: 'a.txt',
      filename: 'a.txt',
      range_start: 524288,
    });

    // 返回加密流 + 续传元数据（v1.9.0）
    expect(result.stream).toBeInstanceOf(ReadableStream);
    expect(result.headers).toEqual({
      encryptedStream: 'v1',
      streamOffset: 524288,
      streamTotal: 1048576,
      fileVersion: '1048576:1760000000',
    });
    const [url, options] = fetchMock.mock.calls[0];
    // v1.11.4 P2-9：流式下载同样改 POST + 加密 body（URL 无 query）
    expect(options.method).toBe('POST');
    expect(options.headers['X-Session-ID']).toBe('test-session-id');
    expect(options.headers['X-JFLove-Read-Method']).toBe('GET');
    expect(options.body).toBeTruthy();
    expect(String(url)).not.toContain('?');
    expect(String(url)).not.toContain('524288');

    // 解密后参数完整（token + 下载参数 + 续传偏移）
    const bodyObj = JSON.parse(options.body);
    const decrypted = decryptEnvelope(
      sessionKey, bodyObj.nonce, bodyObj.ciphertext,
    );
    const parsed = JSON.parse(new TextDecoder().decode(decrypted));
    expect(parsed.token).toBe('test-jwt-token');
    expect(parsed.path).toBe('a.txt');
    expect(parsed.range_start).toBe(524288);
    // 新协议请求带重放字段与 meta_frame 声明
    expect(typeof parsed._ts).toBe('number');
    expect(typeof parsed._nonce).toBe('string');
    expect(parsed.meta_frame).toBe(true);
  });

  // ── BL-3：响应解密失败不得被误报为「网络错误」 ──

  /**
   * 用一份**不属于当前会话**的密钥造信封：
   * 形状是合法信封（有 nonce / ciphertext），但本会话的 session_key 解不开。
   */
  async function makeUndecryptableEnvelope(): Promise<Response> {
    const foreignKey = await makeSessionKey();
    const plaintext = new TextEncoder().encode(JSON.stringify({ files: [] }));
    const { nonce, ciphertext } = encryptEnvelope(foreignKey, plaintext);
    return new Response(JSON.stringify({ nonce, ciphertext }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  it('BL-3 POST：200 + 解不开的信封 → ApiError(502)，文案不含 nonce/ciphertext', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(await makeUndecryptableEnvelope());

    const err = await httpClient
      .post('/api/v1/files/list', { disk_id: 1, path: '' })
      .then(() => null, (e: unknown) => e as { status: number; detail: string });

    expect(err).not.toBeNull();
    // 修复前此处是 ApiError(0, '网络错误：…')，把「解密失败」误导成网络问题
    expect(err!.status).toBe(502);
    expect(err!.detail).toContain('响应解密失败');
    // 不暴露信封细节（安全宪法 §9.4）
    expect(err!.detail).not.toContain('nonce');
    expect(err!.detail).not.toContain('ciphertext');
  });

  it('BL-3 GET：200 + 解不开的信封 → ApiError(502)（URL query 信封路径同判定）', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(await makeUndecryptableEnvelope());

    await expect(httpClient.get('/api/v1/files/disks')).rejects.toMatchObject({
      status: 502,
      detail: '响应解密失败（会话密钥不匹配或响应被篡改）',
    });
  });

  it('v1.11.4 P0-1：非白名单的伪造磁盘明文 200 → 502，不返回伪造数据', async () => {
    const forged = {
      disks: [{ id: 99, name: 'REDO-FORGED-DISK', can_write: true }],
    };
    const mockResponse = new Response(JSON.stringify(forged), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(mockResponse);

    const err = await httpClient
      .get('/api/v1/files/disks', {})
      .then(() => null, (e: unknown) => e as { status: number; detail: string });

    expect(err).not.toBeNull();
    expect(err!.status).toBe(502);
    expect(err!.detail).toContain('响应解密失败');
    expect(err!.detail).not.toContain('REDO-FORGED-DISK');
  });

  it('v1.11.4：非白名单的明文错误 detail 不被信任', async () => {
    const mockResponse = new Response(
      JSON.stringify({ detail: '伪造的权限不足' }),
      { status: 403, headers: { 'Content-Type': 'application/json' } },
    );
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(mockResponse);

    const err = await httpClient
      .post('/api/v1/files/list', { disk_id: 1 })
      .then(() => null, (e: unknown) => e as { status: number; detail: string });

    expect(err).not.toBeNull();
    expect(err!.detail).not.toContain('伪造的权限不足');
  });

  it('BL-3 边界：200 + 明文 body（非信封形状）→ 直返成功，不误伤明文白名单路径', async () => {
    const mockResponse = new Response(
      JSON.stringify({ exists: true }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    );
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(mockResponse);

    const result = await httpClient.post<{ exists: boolean }>(
      '/api/v1/auth/admin-exists',
      {},
    );
    // 形状不是信封 ⇒ 按明文直返（对齐桌面端 _is_envelope 口径），不得抛 502
    expect(result.exists).toBe(true);
  });
});

describe('v1.11.5 刷新会话密钥（proof）', () => {
  it('refreshSessionKey 带 refresh=true + proof + 旧 X-Session-ID', async () => {
    const sessionKey = await makeSessionKey();
    setSessionKey(sessionKey);
    setSessionId('old-session-id');
    setToken('test-jwt-token');
    setServerUrl('http://test.local:8989');
    const { authService } = await import('../../src/services/auth-service');
    // 用真实密钥对生成新公钥（keyExchangeResp 的 server_public_key 需为合法 32B base64）
    const { generateKeyPair } = await import('../../src/utils/crypto');
    const serverKp = await generateKeyPair();
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({
        session_id: 'new-session-id',
        server_public_key: serverKp.publicKeyB64,
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    );
    await authService.refreshSessionKey();
    const [, options] = fetchMock.mock.calls[0];
    expect(options.headers['X-Session-ID']).toBe('old-session-id');
    const body = JSON.parse(String(options.body));
    expect(body.refresh).toBe(true);
    expect(typeof body.proof).toBe('string');
    expect(body.proof.length).toBeGreaterThan(10);
    expect(body.proof).not.toContain('=');
    clearSession();
    vi.restoreAllMocks();
  });
});
