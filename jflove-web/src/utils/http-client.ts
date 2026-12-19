/**
 * 加密 HTTP 客户端
 *
 * 对标桌面端 src/utils/http_client.py 和移动端 lib/utils/http_service.dart。
 * 所有加密 API 调用统一走此模块，自动处理：
 *   - 加密信封（请求体加密 + 响应体解密）
 *   - ECDH 静默续约（401 会话过期自动重新密钥交换 + 重发）
 *   - 明文白名单豁免
 *
 * services/ 和 UI 层禁止直接使用 fetch()。
 */

import { ECDH_401_PATTERNS, REQUEST_TIMEOUT_MS, STREAM_TIMEOUT_MS } from '../config/constants';
import { encryptEnvelope, decryptEnvelope, generateKeyPair, deriveSessionKey } from './crypto';
import {
  getSessionKey, setSessionKey,
  getSessionId, setSessionId,
  getToken,
  getRefreshToken,
  setKeyExchangeTime,
  getServerUrl,
  clearSession,
} from './session';
import { renewAccessToken, shouldRenew } from './token-manager';
import { ApiError } from '../types/models';
import { splitDownloadMetaFrame } from './stream-frame';
import type { KeyExchangeResponse } from '../types/models';

// ── 单飞续约控制 ──

let resyncPromise: Promise<void> | null = null;

// ── 请求构建 ──

function baseUrl(): string {
  return getServerUrl();
}

// ── 网络异常 → 中文文案（v1.10.26，P7） ──

/**
 * 把浏览器 `fetch` 抛出的技术异常转成用户能看懂的中文。
 *
 * 背景（v1.10.26 P7）：`fetch` 在网络不通/跨域被拒时抛的是
 * `TypeError: Failed to fetch`，原实现直接拼成
 * `网络错误：Failed to fetch` —— 中文里夹一段英文，普通用户读不懂，
 * 也无从判断是"地址填错""服务端没起"还是"跨域被拦"。
 *
 * 这里按常见成因给出可操作的中文提示；识别不出的保留原文（截断），
 * 便于排查时仍有线索，但不至于刷屏。
 *
 * ⚠ 不要在这里暴露 URL 里的业务参数（安全宪法 §9.4）。
 */
function humanizeNetworkError(e: unknown): string {
  const raw = e instanceof Error ? e.message : String(e ?? '');
  const low = raw.toLowerCase();

  // fetch 在连接被拒 / DNS 失败 / CORS 预检失败时统一报这两个
  if (low.includes('failed to fetch') || low.includes('networkerror')) {
    return '无法连接服务器，请检查服务端地址是否正确、服务是否已启动，'
      + '以及是否允许当前站点的跨域访问';
  }
  if (low.includes('load failed')) {
    return '无法连接服务器，请检查服务端地址与网络连接';
  }
  if (low.includes('timeout') || low.includes('timed out')) {
    return '请求超时，请检查网络后重试';
  }
  if (low.includes('cors') || low.includes('cross-origin')) {
    return '请求被浏览器的跨域策略拦截，请确认服务端已允许当前站点访问';
  }
  if (low.includes('ssl') || low.includes('certificate')) {
    return 'HTTPS 证书校验失败，请检查服务端证书配置';
  }
  const brief = raw.replace(/\s+/g, ' ').trim();
  return brief.length > 120 ? `${brief.substring(0, 120)}…` : brief;
}

// ── 响应信封判定与解密（BL-3） ──

/**
 * 判断响应体是否为**加密信封**（只判形状，不尝试解密）。
 *
 * 与桌面端 `src/utils/http_client.py::_is_envelope`（v1.5.1 修复 M-4 时引入）保持同一口径：
 * 不是信封 → 按明文处理；是信封 → 必须能解开。
 */
function isEnvelope(body: unknown): body is { nonce: string; ciphertext: string } {
  if (typeof body !== 'object' || body === null) return false;
  const { nonce, ciphertext } = body as Record<string, unknown>;
  return typeof nonce === 'string' && typeof ciphertext === 'string';
}

/**
 * 服务端明文响应白名单（成功响应可以不是信封）。
 * v1.11.4：不再按响应形状判断是否解密（攻击者可注入「非信封 200」伪造业务数据）。
 */
const PLAIN_RESPONSE_PATHS = [
  '/health',
  '/api/v1/auth/key-exchange',
  '/api/v1/auth/admin-exists',
];

/** 是否属于明文响应白名单（仅 3 条） */
export function isPlainResponsePath(path: string): boolean {
  const clean = (path || '').split('?')[0];
  return PLAIN_RESPONSE_PATHS.some(
    (p) => clean === p || clean.startsWith(`${p}/`),
  );
}

/** 非白名单响应无法验证时的统一文案（不展示服务端/中间人给的原文） */
export const UNVERIFIED_RESPONSE_TEXT = '响应无法验证（未加密或格式异常）';

/**
 * 给加密请求明文注入重放防护字段（v1.11.4）：
 * `_ts`（毫秒时间戳）+ `_nonce`（16 字节随机数 Base64）。
 */
function withReplayFields(body: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = { ...body };
  if (out._ts === undefined) out._ts = Date.now();
  if (out._nonce === undefined) {
    const raw = crypto.getRandomValues(new Uint8Array(16));
    out._nonce = btoa(String.fromCharCode(...raw));
  }
  return out;
}

/**
 * 解密成功响应体（BACKLOG BL-3）。
 *
 * - 形状不是信封：明文白名单路径（`/health`、`key-exchange`、`admin-exists`）→ 原样返回，不误伤；
 * - 形状是信封但解密失败 → 抛 `ApiError(502, '响应解密失败（会话密钥不匹配或响应被篡改）')`。
 *
 * ⚠ `502` 是**客户端合成**的状态码（服务端此刻的状态是 `200`），语义是"本次会话隧道这一侧
 * 出了故障"（会话密钥不匹配 / 响应被中间人篡改），**不要**理解为"服务端返回了 502"。
 *
 * 修复前该失败会落进外层 `catch` 被包成 `ApiError(0, '网络错误：…')`，
 * 把"解密失败"误导成"网络问题"（排查方向被带偏）。文案**不含** `nonce` / `ciphertext`
 * 等信封细节（安全宪法 §9.4：错误 detail 不暴露内容与元数据）。
 */
function decryptResponse<T>(
  sessionKey: Uint8Array,
  body: unknown,
  path = '',
): T {
  if (!isEnvelope(body)) {
    // v1.11.4 fail-closed：只有明文白名单允许非信封；其余 200 非信封视为被篡改
    if (isPlainResponsePath(path)) return body as T;
    throw new ApiError(502, '响应解密失败（会话密钥不匹配或响应被篡改）');
  }
  let plain: Uint8Array;
  try {
    plain = decryptEnvelope(sessionKey, body.nonce, body.ciphertext);
  } catch {
    throw new ApiError(502, '响应解密失败（会话密钥不匹配或响应被篡改）');
  }
  return JSON.parse(new TextDecoder().decode(plain)) as T;
}

// ── 加密请求 ──

async function encryptedRequest<T>(
  method: string,
  path: string,
  body: Record<string, unknown> = {},
  extraHeaders: Record<string, string> = {},
): Promise<T> {
  // 已登录但加密会话未建立（如页面刷新后免登录恢复）：自动重新密钥交换
  if ((!getSessionKey() || !getSessionId()) && getToken()) {
    await resyncSession();
  }

  // ── 主动续约（认证体系 v2.0）──
  // 在令牌**即将过期**时就换新，避免「请求失败 → 401 → 重发」打断长任务。
  // 续约是单飞的：并发请求只会触发一次真实续约。
  if (shouldRenew()) {
    await ensureRenewed();
  }

  const sessionKey = getSessionKey();
  const sessionId = getSessionId();

  if (!sessionKey || !sessionId) {
    throw new ApiError(0, '未建立加密会话，请先进行密钥交换');
  }

  // 注入 token
  const token = getToken();
  if (token) {
    body.token = token;
  }
  const url = `${baseUrl()}${path}`;
  const bodyJson = new TextEncoder().encode(JSON.stringify(withReplayFields(body)));
  const { nonce, ciphertext } = encryptEnvelope(sessionKey, bodyJson);
  const envelope = JSON.stringify({ nonce, ciphertext });

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

  try {
    const response = await fetch(url, {
      method,
      headers: {
        'Content-Type': 'application/json',
        'X-Session-ID': sessionId,
        ...extraHeaders,
      },
      // 所有方法（含 GET）都发送加密 body：后端通过 await request.body() 读取
      body: envelope,
      signal: controller.signal,
    });

    clearTimeout(timeoutId);

    // 401 自动续约
    if (response.status === 401) {
      return handle401AndRetry<T>(method, path, body, response, extraHeaders);
    }

    if (!response.ok) {
      // 405：请求方法不被该接口支持（服务端版本不兼容），给用户明确提示
      if (response.status === 405) {
        throw new ApiError(405, '服务端不支持该请求方式（405），请确认服务端版本与 Web 端兼容。');
      }
      const errorBody = await tryDecryptError(response, sessionKey, path);
      throw new ApiError(response.status, errorBody?.detail || `HTTP ${response.status}`);
    }

    // 解密失败单独判定：形状是信封但解不开 → 合成 502（BL-3），不落入下方「网络错误」
    return decryptResponse<T>(sessionKey, await response.json(), path);
  } catch (e) {
    clearTimeout(timeoutId);
    if (e instanceof ApiError) throw e;
    if (e instanceof DOMException && e.name === 'AbortError') {
      throw new ApiError(0, '请求超时');
    }
    throw new ApiError(0, humanizeNetworkError(e));
  }
}

// ── 加密读请求（POST + 兼容头，不再把信封放进 URL） ──

/**
 * 加密 GET：浏览器禁止 GET/HEAD 携带 body（fetch/XHR 均丢弃），
 * 因此把加密信封放入 URL query（?nonce=...&ciphertext=...）发送。
 * 信封内容为 ChaCha20-Poly1305 密文，URL 中不泄漏明文业务参数；
 * 服务端 middleware 在请求体为空时从 query 读取信封（全局通用改动）。
 */
async function getQueryEncrypted<T>(
  path: string,
  body: Record<string, unknown> = {},
): Promise<T> {
  // v1.11.4 P2-9：浏览器 GET 不能带 body，旧实现把加密信封塞进 URL query
  // （代理日志/浏览器历史可见）。现改为 POST + 加密 body，加兼容头让服务端
  // 把它路由到原 GET 处理逻辑；旧服务端不认这个头会返回 405，错误提示可见。
  return encryptedRequest<T>('POST', path, body, {
    'X-JFLove-Read-Method': 'GET',
  });
}

// ── 401 处理 ──

async function handle401AndRetry<T>(
  method: string,
  path: string,
  body: Record<string, unknown>,
  response: Response,
  extraHeaders: Record<string, string> = {},
): Promise<T> {
  // 优先解密错误信封获取真实 detail（后端错误响应均为加密信封）
  const sessionKey = getSessionKey();
  const detail = sessionKey
    ? (await tryDecryptError(response, sessionKey, path))?.detail || ''
    : await extractErrorDetail(response);

  // v1.12.0：服务端在会话密钥已过期、无法加密 detail 时回 `X-JFLove-Session-Expired: 1`
  if (response.headers.get('X-JFLove-Session-Expired') === '1') {
    await resyncSession();
    if (method === 'GET') {
      return getQueryEncrypted<T>(path, body);
    }
    return encryptedRequest<T>(method, path, body, extraHeaders);
  }

  // 检查是否为 ECDH 会话过期类 401 → 静默续约后重发
  if (ECDH_401_PATTERNS.some(p => detail.includes(p))) {
    await resyncSession();
    if (method === 'GET') {
      // 浏览器 GET 无法携带 body，续约后仍需走 URL query 信封
      return getQueryEncrypted<T>(path, body);
    }
    return encryptedRequest<T>(method, path, body, extraHeaders);
  }

  // 登录接口的 401 是"用户名或密码错误"，不应清除会话密钥，直接抛错由 UI 展示
  if (path === '/api/v1/auth/login' || path === '/api/v1/auth/totp/verify'
      || path === '/api/v1/auth/totp/setup') {
    throw new ApiError(401, detail || '用户名或密码错误');
  }

  // 续约接口自身失败 → 说明 refresh token 已失效（重放检测/吊销/过期），直接登出
  if (path === '/api/v1/auth/renew' || path === '/api/v1/auth/refresh') {
    clearSession();
    throw new ApiError(401, detail || '登录状态已失效，请重新登录');
  }

  // 其余 JWT 类 401：**先尝试用 refresh token 续约一次**（v1.11.0）。
  // 典型场景：本地时钟偏差导致预续约没触发，或服务端刚轮换过密钥。
  // 续约成功就重发原请求，用户完全无感；失败才登出。
  if (getRefreshToken()) {
    const renewed = await ensureRenewed();
    if (renewed) {
      if (method === 'GET') {
        return getQueryEncrypted<T>(path, body);
      }
      return encryptedRequest<T>(method, path, body, extraHeaders);
    }
  }

  // 兜底：清除会话，让 UI 层处理（跳登录页）
  clearSession();
  throw new ApiError(401, detail);
}

async function extractErrorDetail(response: Response): Promise<string> {
  try {
    const json = await response.json() as { detail?: string };
    return json.detail || '';
  } catch {
    return '';
  }
}

async function tryDecryptError(
  response: Response,
  sessionKey: Uint8Array,
  path = '',
): Promise<{ detail: string } | null> {
  try {
    const json: { nonce?: string; ciphertext?: string } = await response.json();
    if (json.nonce && json.ciphertext) {
      const decrypted = decryptEnvelope(sessionKey, json.nonce, json.ciphertext);
      return JSON.parse(new TextDecoder().decode(decrypted)) as { detail: string };
    }
    // v1.11.4 fail-closed：非白名单路径的明文错误不算可信 detail
    if (!isPlainResponsePath(path)) {
      return { detail: UNVERIFIED_RESPONSE_TEXT };
    }
    return json as { detail: string };
  } catch {
    return null;
  }
}

// ── Access Token 主动续约（认证体系 v2.0）──

/**
 * 用 refresh token 换取新令牌（单飞由 token-manager 保证）。
 *
 * 与 `resyncSession` 的区别：
 *   - `resyncSession` 换的是**会话密钥**（ECDH），解决「服务端重启 → session_key 失效」；
 *   - 本函数换的是 **JWT**，解决「Access Token 1 小时到期」。
 *   两者是不同层面的东西，401 时可能需要先做前者、再做后者。
 *
 * @returns 续约成功 true；失败（无 refresh token / 请求失败）false
 */
export async function ensureRenewed(): Promise<boolean> {
  return renewAccessToken(async (refreshToken: string) => {
    const sessionKey = getSessionKey();
    const sessionId = getSessionId();
    if (!sessionKey || !sessionId) {
      throw new Error('未建立加密会话');
    }
    // 注意：续约接口本身也走加密信封（不能用 encryptedRequest 以避免递归续约）
    const bodyJson = new TextEncoder().encode(
      JSON.stringify(withReplayFields({ refresh_token: refreshToken })),
    );
    const { nonce, ciphertext } = encryptEnvelope(sessionKey, bodyJson);
    const resp = await fetch(`${baseUrl()}/api/v1/auth/renew`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Session-ID': sessionId },
      body: JSON.stringify({ nonce, ciphertext }),
    });
    if (!resp.ok) {
      throw new Error(`令牌续约失败：HTTP ${resp.status}`);
    }
    const raw = await resp.json();
    const data = decryptResponse<{
      token: string; refresh_token: string; expires_in: number;
    }>(sessionKey, raw, '/api/v1/auth/renew');
    return data;
  });
}

// ── ECDH 静默续约 ──

/**
 * 重新密钥交换（单飞：并发调用只执行一次）。
 * 由 401 续约、请求前惰性建立、应用启动预建立（main.tsx）共用，避免并发冲突。
 */
export async function resyncSession(): Promise<void> {
  // 单飞续约：多个并发 401 只触发一次 key-exchange
  if (resyncPromise) {
    await resyncPromise;
    return;
  }

  resyncPromise = (async () => {
    try {
      const { publicKeyB64, privateKey } = await generateKeyPair();
      const resp = await fetch(`${baseUrl()}/api/v1/auth/key-exchange`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ client_public_key: publicKeyB64 }),
      });

      if (!resp.ok) {
        throw new Error(`密钥交换失败：HTTP ${resp.status}`);
      }

      const data: KeyExchangeResponse = await resp.json();
      const sessionKey = await deriveSessionKey(privateKey, data.server_public_key);

      setSessionKey(sessionKey);
      setSessionId(data.session_id);
      setKeyExchangeTime(Date.now() / 1000);
    } finally {
      resyncPromise = null;
    }
  })();

  await resyncPromise;
}

// ── 明文请求 ──

async function plainRequest<T>(
  method: string,
  path: string,
  body?: Record<string, unknown>,
  extraHeaders: Record<string, string> = {},
): Promise<T> {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

  try {
    const url = `${baseUrl()}${path}`;
    const options: RequestInit = {
      method,
      headers: { 'Content-Type': 'application/json', ...extraHeaders },
      signal: controller.signal,
    };
    if (body && method !== 'GET') {
      options.body = JSON.stringify(body);
    }

    const response = await fetch(url, options);
    clearTimeout(timeoutId);

    if (!response.ok) {
      throw new ApiError(response.status, `HTTP ${response.status}`);
    }

    return (await response.json()) as T;
  } catch (e) {
    clearTimeout(timeoutId);
    if (e instanceof ApiError) throw e;
    throw new ApiError(0, humanizeNetworkError(e));
  }
}

// ── 流式下载（GET + query 传信封，流式响应） ──

/**
 * 下载流响应头（v1.9.0 断点续传，AC-332/AC-335）。
 *
 * 服务端只在响应头放「偏移 / 总大小 / 版本标识」这类元数据，
 * **不含**文件名、路径、用户标识（安全宪法 §9.4）。
 * 旧服务端不返回这些头时为 null，客户端据此判定「服务端不支持 Range」。
 */
export interface DownloadStreamHeaders {
  /** 实际起始字节偏移（X-Stream-Offset） */
  streamOffset: number | null;
  /** 文件总字节（X-Stream-Total） */
  streamTotal: number | null;
  /** 远端文件版本标识（X-File-Version，形如 `"size:mtime"`） */
  fileVersion: string | null;
  /** 加密流协议版本（X-Encrypted-Stream） */
  encryptedStream: string | null;
}

/** 流式下载返回值：加密流 + 续传所需的响应头元数据 */
export interface DownloadStreamResult {
  stream: ReadableStream<Uint8Array>;
  headers: DownloadStreamHeaders;
}

/** 解析下载续传响应头（缺头 / 非法值一律按 null 处理，交调用方降级） */
function parseDownloadHeaders(headers: Headers): DownloadStreamHeaders {
  const readInt = (name: string): number | null => {
    const raw = headers.get(name);
    if (raw === null || raw.trim() === '') return null;
    const value = Number(raw);
    return Number.isFinite(value) && value >= 0 ? value : null;
  };
  return {
    streamOffset: readInt('X-Stream-Offset'),
    streamTotal: readInt('X-Stream-Total'),
    fileVersion: headers.get('X-File-Version') || null,
    encryptedStream: headers.get('X-Encrypted-Stream') || null,
  };
}

/**
 * 流式下载（v1.9.0 支持 `range_start`：请求体新增字段，响应头带续传元数据）。
 *
 * 请求仍是「GET + URL query 加密信封」——浏览器禁止 GET 携带 body；
 * `range_start` 属于业务参数，只进加密信封，**不进入 URL 明文**（安全宪法 §9.3/§9.4）。
 *
 * @param path 接口路径
 * @param body 加密请求体（含 range_start / disk_id / path / filename）
 * @param options.signal 用户取消信号（中止在途请求；临时数据由调用方决定保留）
 */
async function downloadStream(
  path: string,
  body: Record<string, unknown> = {},
  options: { signal?: AbortSignal } = {},
): Promise<DownloadStreamResult> {
  // 已登录但加密会话未建立（如页面刷新后免登录恢复）：自动重新密钥交换
  if ((!getSessionKey() || !getSessionId()) && getToken()) {
    await resyncSession();
  }

  // ── 主动续约（认证体系 v2.0）──
  // 在令牌**即将过期**时就换新，避免「请求失败 → 401 → 重发」打断长任务。
  // 续约是单飞的：并发请求只会触发一次真实续约。
  if (shouldRenew()) {
    await ensureRenewed();
  }

  const sessionKey = getSessionKey();
  const sessionId = getSessionId();

  if (!sessionKey || !sessionId) {
    throw new ApiError(0, '未建立加密会话');
  }

  const token = getToken();
  if (token) {
    body.token = token;
  }
  // v1.11.4：首帧改为加密 meta 帧（file_size / version），响应头不再给精确大小
  if (body.meta_frame === undefined) body.meta_frame = true;

  const url = `${baseUrl()}${path}`;
  const bodyJson = new TextEncoder().encode(JSON.stringify(withReplayFields(body)));
  const { nonce, ciphertext } = encryptEnvelope(sessionKey, bodyJson);
  const envelope = JSON.stringify({ nonce, ciphertext });

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), STREAM_TIMEOUT_MS);
  // 用户取消：外部 signal 中止同一条 fetch；取消后临时数据由调用方决定保留/清理
  const onUserAbort = () => controller.abort();
  if (options.signal) {
    if (options.signal.aborted) {
      clearTimeout(timeoutId);
      throw new DOMException('下载已取消', 'AbortError');
    }
    options.signal.addEventListener('abort', onUserAbort, { once: true });
  }

  try {
    const response = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Session-ID': sessionId,
        'X-JFLove-Read-Method': 'GET',
      },
      body: envelope,
      signal: controller.signal,
    });
    clearTimeout(timeoutId);

    if (!response.ok) {
      // 401 会话过期：静默续约后重发（续传偏移仍在加密 body 内，不受影响）
      if (response.status === 401) {
        const errDetail = sessionKey
          ? (await tryDecryptError(response, sessionKey, path))?.detail || ''
          : await extractErrorDetail(response);
        if (response.headers.get('X-JFLove-Session-Expired') === '1'
            || ECDH_401_PATTERNS.some(p => errDetail.includes(p))) {
          await resyncSession();
          return downloadStream(path, body, options);
        }
      }
      // 4xx（含 416 偏移越界）的 detail 也在加密信封里，解出来给用户看
      const errDetail = sessionKey
        ? (await tryDecryptError(response, sessionKey, path))?.detail || ''
        : await extractErrorDetail(response);
      throw new ApiError(
        response.status,
        errDetail || `流式请求失败：HTTP ${response.status}`,
      );
    }

    if (!response.body) {
      throw new ApiError(0, '响应体为空');
    }

    // v1.11.4：消费首帧加密 meta（file_size / version），把剩余流交调用方逐帧解密。
    // 旧服务端首帧不是 meta ⇒ split 原样返回流、meta 为 null，继续用响应头。
    const headers = parseDownloadHeaders(response.headers);
    let stream: ReadableStream<Uint8Array> = response.body;
    const { meta, stream: splitStream } = await splitDownloadMetaFrame(
      stream, sessionKey,
    );
    if (meta) {
      if (typeof meta.file_size === 'number') headers.streamTotal = meta.file_size;
      if (typeof meta.range_start === 'number') headers.streamOffset = meta.range_start;
      if (typeof meta.version === 'string') headers.fileVersion = meta.version;
    }
    stream = splitStream;
    return { stream, headers };
  } catch (e) {
    clearTimeout(timeoutId);
    if (e instanceof ApiError) throw e;
    if (options.signal?.aborted) {
      throw new DOMException('下载已取消', 'AbortError');
    }
    if (e instanceof DOMException && e.name === 'AbortError') {
      throw new ApiError(0, '流式请求超时');
    }
    throw new ApiError(0, humanizeNetworkError(e));
  } finally {
    options.signal?.removeEventListener('abort', onUserAbort);
  }
}

// ── 公开 API ──

export const httpClient = {
  /** 加密 POST */
  post: <T>(path: string, body?: Record<string, unknown>) =>
    encryptedRequest<T>('POST', path, body),

  /**
   * 加密 GET。
   * 浏览器禁止 GET 携带 body（fetch/XHR 均丢弃），故加密信封放入 URL query 发送
   * （?nonce=...&ciphertext=...），服务端 middleware 在请求体为空时从 query 读取，
   * 全局兼容，无需后端为各接口增加 POST 别名。
   */
  get: <T>(path: string, body?: Record<string, unknown>) =>
    getQueryEncrypted<T>(path, body),

  /** 加密 PUT */
  put: <T>(path: string, body?: Record<string, unknown>) =>
    encryptedRequest<T>('PUT', path, body),

  /** 加密 DELETE */
  delete: <T>(path: string, body?: Record<string, unknown>) =>
    encryptedRequest<T>('DELETE', path, body),

  /** 流式下载（加密流 + 续传响应头；调用方负责逐帧解密） */
  downloadStream: (
    path: string,
    body?: Record<string, unknown>,
    options?: { signal?: AbortSignal },
  ) => downloadStream(path, body, options),

  // ── 明文请求（白名单接口） ──

  /** 明文 POST（key-exchange）；可带附加头（刷新会话需旧 X-Session-ID） */
  postPlain: <T>(
    path: string,
    body: Record<string, unknown>,
    headers?: Record<string, string>,
  ) => plainRequest<T>('POST', path, body, headers),

  /** 明文 GET（admin-exists / health） */
  getPlain: <T>(path: string) =>
    plainRequest<T>('GET', path),
};
