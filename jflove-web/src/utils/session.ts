/**
 * 会话管理模块
 *
 * 对标桌面端 src/utils/session.py 和移动端 lib/utils/session.dart。
 *
 * session_key 仅存内存闭包变量，不进入 Zustand store 或 localStorage，
 * 页面关闭即清除。token 可持久化到 localStorage 用于免登录恢复。
 */

import { SESSION_TTL_OPTIONS, DEFAULT_SERVER_URL } from '../config/constants';

// ── 内存中的 session_key（闭包变量，不暴露到全局） ──

let _sessionKey: Uint8Array | null = null;
let _sessionId: string | null = null;
let _keyExchangeTime: number | null = null;

// ── localStorage key ──

const STORAGE_KEYS = {
  token: 'jflove_token',
  serverUrl: 'jflove_server_url',
  username: 'jflove_username',
  role: 'jflove_role',
  userId: 'jflove_user_id',
  tokenExpiresAt: 'jflove_token_expires_at',
  localSessionMaxSeconds: 'jflove_session_max_seconds',
  notesDiskId: 'jflove_notes_disk_id',
  notesPath: 'jflove_notes_path',
  // v1.11.0 认证体系 v2.0：一次性刷新令牌（用于无感续约）
  refreshToken: 'jflove_refresh_token',
};

// ── Session Key 管理 ──

export function getSessionKey(): Uint8Array | null {
  return _sessionKey;
}

export function setSessionKey(key: Uint8Array | null): void {
  _sessionKey = key;
}

export function getSessionId(): string | null {
  return _sessionId;
}

export function setSessionId(id: string | null): void {
  _sessionId = id;
}

export function getKeyExchangeTime(): number | null {
  return _keyExchangeTime;
}

export function setKeyExchangeTime(time: number | null): void {
  _keyExchangeTime = time;
}

/** 是否已建立加密会话 */
export function isEncrypted(): boolean {
  return _sessionKey !== null && _sessionId !== null;
}

// ── Token 持久化（v1.11.0：加密存储 + 内存缓存） ──
//
// 设计约束：`getToken()` 有 11 处**同步**调用（http-client、媒体播放器等），
// 改成 async 会牵动全局并引入竞态。因此采用「内存缓存 + 启动时异步预热」：
//   - 启动时调用 `hydrateSecretsFromStorage()` 解密一次，结果放内存；
//   - 之后 `getToken()` / `getRefreshToken()` 同步读内存；
//   - 写入时同步更新内存 + 异步落盘（密文）。
// 内存里的明文是必要的：加密只解决「磁盘静态数据」，挡不住进程内存读取。

/** 内存中的 token 缓存（启动时从加密存储解密填充） */
let _tokenCache: string | null = null;
/** 内存中的 refresh token 缓存 */
let _refreshCache: string | null = null;
/** 是否已完成从存储的预热 */
let _hydrated = false;

/**
 * 启动时预热：从加密存储解密 token 与 refresh token 到内存。
 *
 * 必须在应用渲染前调用（`main.tsx`），否则首帧 `getToken()` 会是空的。
 */
export async function hydrateSecretsFromStorage(): Promise<void> {
  const { getEncryptedItem } = await import('./local-crypto');
  if (_hydrated) return;
  try {
    const token = await getEncryptedItem<string>(STORAGE_KEYS.token);
    const refresh = await getEncryptedItem<string>(STORAGE_KEYS.refreshToken);
    _tokenCache = token ?? null;
    _refreshCache = refresh ?? null;
  } catch {
    _tokenCache = null;
    _refreshCache = null;
  }
  _hydrated = true;
}

/** 是否已完成预热（供路由守卫判断，避免预热前误判未登录） */
export function isSecretsHydrated(): boolean {
  return _hydrated;
}

export function getToken(): string | null {
  return _tokenCache;
}

/** 待落盘的写入队列（供 `flushSessionWrites` 等待） */
let pendingWrites: Promise<void>[] = [];

/**
 * 记录一次异步加密写入（内部用）。
 *
 * 为什么需要队列：`setToken` 是同步 API，但加密落盘是异步的（要取 DEK）。
 * 若用户在这个窗口内刷新页面，登录态会丢失 —— 所以登录流程末尾应
 * `await flushSessionWrites()`，确保跳转前数据已落盘。
 */
function trackWrite(job: Promise<void>): void {
  pendingWrites.push(job);
  void job.finally(() => {
    pendingWrites = pendingWrites.filter((p) => p !== job);
  });
}

/**
 * 等待所有待落盘的会话写入完成。
 *
 * 登录成功、令牌续约后调用，确保「跳转/继续操作」前本地已持久化。
 */
export async function flushSessionWrites(): Promise<void> {
  while (pendingWrites.length > 0) {
    await Promise.allSettled(pendingWrites.slice());
  }
}

export function setToken(token: string | null): void {
  _tokenCache = token;
  // 同步更新内存（立即生效），异步加密落盘（可被 flushSessionWrites 等待）
  trackWrite((async () => {
    const { setEncryptedItem, removeEncryptedItem } = await import('./local-crypto');
    if (token) {
      await setEncryptedItem(STORAGE_KEYS.token, token);
    } else {
      removeEncryptedItem(STORAGE_KEYS.token);
    }
  })());
}

// ── 服务器地址 ──

export function getServerUrl(): string {
  return localStorage.getItem(STORAGE_KEYS.serverUrl) || DEFAULT_SERVER_URL;
}

export function setServerUrl(url: string): void {
  localStorage.setItem(STORAGE_KEYS.serverUrl, url);
}

// ── 用户信息持久化 ──

export function getPersistedUsername(): string | null {
  return localStorage.getItem(STORAGE_KEYS.username);
}

export function getPersistedRole(): 'admin' | 'user' | null {
  return localStorage.getItem(STORAGE_KEYS.role) as 'admin' | 'user' | null;
}

export function getPersistedUserId(): number | null {
  const v = localStorage.getItem(STORAGE_KEYS.userId);
  return v ? parseInt(v, 10) : null;
}

export function saveUserInfo(userId: number, username: string, role: string): void {
  localStorage.setItem(STORAGE_KEYS.userId, String(userId));
  localStorage.setItem(STORAGE_KEYS.username, username);
  localStorage.setItem(STORAGE_KEYS.role, role);
}

// ── Token 过期时间 ──

export function getTokenExpiresAt(): number | null {
  const v = localStorage.getItem(STORAGE_KEYS.tokenExpiresAt);
  return v ? parseFloat(v) : null;
}

export function setTokenExpiresAt(expiresAt: number | null): void {
  if (expiresAt) {
    localStorage.setItem(STORAGE_KEYS.tokenExpiresAt, String(expiresAt));
  } else {
    localStorage.removeItem(STORAGE_KEYS.tokenExpiresAt);
  }
}

// ── Refresh Token 持久化（v1.11.0 认证体系 v2.0） ──
//
// 说明：refresh token 是**一次性**的，每次续约都会轮换。
// 它必须持久化（否则页面刷新后无法无感续约），存储位置与 token 一致（localStorage）。
// 安全边界：refresh token 只能通过加密通道换取新令牌，无法单独用于访问业务接口。

export function getRefreshToken(): string | null {
  return _refreshCache;
}

export function setRefreshToken(token: string | null): void {
  _refreshCache = token;
  trackWrite((async () => {
    const { setEncryptedItem, removeEncryptedItem } = await import('./local-crypto');
    if (token) {
      await setEncryptedItem(STORAGE_KEYS.refreshToken, token);
    } else {
      removeEncryptedItem(STORAGE_KEYS.refreshToken);
    }
  })());
}

// ── 登录有效期偏好 ──

export function getLocalSessionMaxSeconds(): number {
  const v = localStorage.getItem(STORAGE_KEYS.localSessionMaxSeconds);
  if (v) return parseInt(v, 10);
  // 默认取最后一个选项（30 天）
  return SESSION_TTL_OPTIONS[SESSION_TTL_OPTIONS.length - 1].value;
}

export function setLocalSessionMaxSeconds(seconds: number): void {
  localStorage.setItem(STORAGE_KEYS.localSessionMaxSeconds, String(seconds));
}

// ── 笔记目录偏好 ──

export function getNotesDiskId(): number | null {
  const v = localStorage.getItem(STORAGE_KEYS.notesDiskId);
  return v ? parseInt(v, 10) : null;
}

export function setNotesDiskId(diskId: number | null): void {
  if (diskId !== null) {
    localStorage.setItem(STORAGE_KEYS.notesDiskId, String(diskId));
  } else {
    localStorage.removeItem(STORAGE_KEYS.notesDiskId);
  }
}

export function getNotesPath(): string {
  return localStorage.getItem(STORAGE_KEYS.notesPath) || '';
}

export function setNotesPath(path: string): void {
  localStorage.setItem(STORAGE_KEYS.notesPath, path);
}

// ── 清除所有会话状态 ──

/** 登出时清除所有持久化数据 + 内存状态 */
export function clearSession(): void {
  _sessionKey = null;
  _sessionId = null;
  _keyExchangeTime = null;
  // v1.11.0：清掉内存中的凭据缓存
  _tokenCache = null;
  _refreshCache = null;

  Object.values(STORAGE_KEYS).forEach((key) => {
    // 保留服务器地址历史和登录有效期偏好（用户偏好，不随登出清除）
    if (key === STORAGE_KEYS.serverUrl) return;
    if (key === STORAGE_KEYS.localSessionMaxSeconds) return;
    localStorage.removeItem(key);
  });
}

// ── 有效过期时间（取 JWT exp 与 local_max 较小者） ──

export function effectiveExpireAt(tokenExpiresAt: number | null): number | null {
  if (!tokenExpiresAt) return null;
  const keyExchangeTime = getKeyExchangeTime();
  if (!keyExchangeTime) return tokenExpiresAt;
  const localMax = getLocalSessionMaxSeconds();
  const localExpire = keyExchangeTime + localMax;
  return Math.min(tokenExpiresAt, localExpire);
}
