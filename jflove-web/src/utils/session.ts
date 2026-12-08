/**
 * 会话管理模块
 *
 * 对标桌面端 src/utils/session.py 和移动端 lib/utils/session.dart。
 *
 * session_key 仅存内存闭包变量，不进入 Zustand store 或 localStorage，
 * 页面关闭即清除。
 *
 * ## v1.11.2：全部 localStorage 键改为「内存缓存 + 异步加密落盘」
 *
 * 为什么不能直接改成 async：`getToken()` 等 getter 有 11 处**同步**调用
 * （http-client、媒体播放器、stores 初始化），改签名会牵动全局并引入竞态。
 * 因此：
 *   1. 启动时 `hydrateSecretsFromStorage()` 一次性解密**全部**键到内存，
 *      并顺手把旧明文迁移成密文（幂等）；
 *   2. 之后 getter 同步读内存（与旧行为一致）；
 *   3. setter 同步更新内存 + 异步加密落盘（可用 `flushSessionWrites()` 等待）。
 *
 * 内存里的明文是必要的：加密只解决「磁盘静态数据」，挡不住进程内存读取。
 */

import { SESSION_TTL_OPTIONS, DEFAULT_SERVER_URL } from '../config/constants';
import { hydrateServerHistory, flushServerHistoryWrites } from '../services/server-history-service';

// ── 内存中的 session_key（闭包变量，不暴露到全局） ──

let _sessionKey: Uint8Array | null = null;
let _sessionId: string | null = null;
let _keyExchangeTime: number | null = null;

// ── localStorage key ──

/** 全部持久化键（v1.11.2：一律加密落盘，见 `local-crypto.ts`） */
export const STORAGE_KEYS = {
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
} as const;

/** 键名集合 */
type StoredKeyName = keyof typeof STORAGE_KEYS;

/**
 * 内存缓存。
 *
 * 统一用字符串存（与旧 localStorage 的原始值一一对应）：
 * 数字键（user_id / 过期时间 / 笔记磁盘 ID / 有效期）由 getter 自行 `parseInt` /
 * `parseFloat`，字符串键（令牌 / 用户名 / 角色 / 路径 / 服务器地址）原样使用。
 * 这样「迁移前后语义一致」（旧值本来就是字符串）。
 */
const _cache: Record<StoredKeyName, string | null> = {
  token: null,
  serverUrl: null,
  username: null,
  role: null,
  userId: null,
  tokenExpiresAt: null,
  localSessionMaxSeconds: null,
  notesDiskId: null,
  notesPath: null,
  refreshToken: null,
};

/** 是否已完成从存储的预热 */
let _hydrated = false;

/**
 * 缓存代际（清理会话时递增）。
 *
 * 用途：异步落盘可能晚于 `clearSession()` 完成 —— 若不拦，登出后
 * 在途的写任务会把令牌又写回 localStorage（"登出不彻底"）。
 * 每次持久化前比对代际，过期任务直接丢弃。
 */
let _generation = 0;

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

// ── 加密落盘队列 ──

/** 待落盘的写入队列（供 `flushSessionWrites` 等待） */
let pendingWrites: Promise<void>[] = [];

/**
 * 记录一次异步加密写入（内部用）。
 *
 * 为什么需要队列：setter 是同步 API，但加密落盘是异步的（要取 DEK）。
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
 * 把一个键的值异步加密写入（`value === null` 表示删除）。
 *
 * 失败只告警、不抛：`setEncryptedItem` 在 DEK 不可用时返回 false
 * （此时**不落明文**，仅内存态），写任务的失败不能让调用方（同步 setter）崩掉。
 */
function persist(name: StoredKeyName, value: string | null): void {
  const generation = _generation;
  trackWrite((async () => {
    // 会话已被清理（登出）：丢弃在途写入，避免把令牌写回去
    if (generation !== _generation) return;
    try {
      const { setEncryptedItem, removeEncryptedItem } = await import('./local-crypto');
      // 再次比对：await 期间可能已完成登出（clearSession 递增了代际）
      if (generation !== _generation) return;
      if (value === null) {
        removeEncryptedItem(STORAGE_KEYS[name]);
        return;
      }
      const ok = await setEncryptedItem(STORAGE_KEYS[name], value);
      if (!ok) {
        // 明确告警：这条数据本次只在内存里，刷新页面就会丢
        console.warn(`[session] ${name} 未能加密落盘（IndexedDB 不可用？仅内存态）`);
      }
    } catch (e) {
      console.warn(`[session] 写入 ${name} 失败（仅内存态）：`, e);
    }
  })());
}

/** 同步更新内存并异步落盘 */
function setCached(name: StoredKeyName, value: string | null): void {
  _cache[name] = value;
  persist(name, value);
}

/**
 * 等待所有待落盘的会话写入完成。
 *
 * 登录成功、令牌续约后调用，确保「跳转/继续操作」前本地已持久化。
 * 同时等待服务器地址历史的写入（它也是加密落盘，走自己的队列）。
 */
export async function flushSessionWrites(): Promise<void> {
  while (pendingWrites.length > 0) {
    await Promise.allSettled(pendingWrites.slice());
  }
  // 历史地址也是加密写入（走自己的队列），一并等待
  await flushServerHistoryWrites();
}

// ── 启动预热（全量解密 + 迁移旧明文） ──

/**
 * 启动时预热：解密**全部** `STORAGE_KEYS` 到内存，并把旧明文迁移为密文。
 *
 * 必须在应用渲染前调用（`main.tsx`），否则首帧 `getToken()` / 用户信息
 * 会是空的（表现为"刷一下就掉登录"）。
 *
 * 顺序：**先迁移、后读取** —— 迁移把旧明文换成信封，读取走同一条解密路径，
 * 保证迁移前后取到的值一致（AC-8）。迁移幂等，重复启动不会二次加密。
 */
export async function hydrateSecretsFromStorage(): Promise<void> {
  if (_hydrated) return;

  // 旧明文迁移（IndexedDB 不可用时迁移会失败，此时仍可读旧明文，见 getEncryptedItem）
  try {
    const { migrateLocalStorage } = await import('./local-crypto');
    const migration = await migrateLocalStorage();
    if (migration.failed > 0) {
      console.warn(
        `[session] 旧明文迁移失败 ${migration.failed} 条（IndexedDB 不可用？），`
        + '这些条目将仅在内存中可用',
      );
    }
  } catch (e) {
    console.warn('[session] 旧明文迁移失败，仍按现有数据启动：', e);
  }

  try {
    const { getEncryptedItem } = await import('./local-crypto');
    const names = Object.keys(STORAGE_KEYS) as StoredKeyName[];
    for (const name of names) {
      const value = await getEncryptedItem<unknown>(STORAGE_KEYS[name]);
      // 统一转字符串：旧值是字符串，新写入的也是字符串（见 setCached）
      _cache[name] = value === null || value === undefined ? null : String(value);
    }
  } catch (e) {
    // 解密失败（换浏览器 / DEK 丢失）→ 按未登录启动，但必须留痕
    console.warn('[session] 凭据解密失败，按未登录启动：', e);
    (Object.keys(STORAGE_KEYS) as StoredKeyName[]).forEach((name) => {
      _cache[name] = null;
    });
  }

  // 服务器地址历史（也是加密条目，需要预热后才能同步读取）
  try {
    await hydrateServerHistory();
  } catch (e) {
    console.warn('[session] 服务器地址历史预热失败：', e);
  }

  _hydrated = true;
}

/** 是否已完成预热（供路由守卫判断，避免预热前误判未登录） */
export function isSecretsHydrated(): boolean {
  return _hydrated;
}

// ── Token ──

/** 读取内存中的访问令牌 */
export function getToken(): string | null {
  return _cache.token;
}

export function setToken(token: string | null): void {
  setCached('token', token);
}

/** 读取内存中的刷新令牌 */
export function getRefreshToken(): string | null {
  return _cache.refreshToken;
}

export function setRefreshToken(token: string | null): void {
  setCached('refreshToken', token);
}

// ── 服务器地址 ──

export function getServerUrl(): string {
  return _cache.serverUrl ?? DEFAULT_SERVER_URL;
}

export function setServerUrl(url: string): void {
  setCached('serverUrl', url);
}

// ── 用户信息持久化 ──

export function getPersistedUsername(): string | null {
  return _cache.username;
}

export function getPersistedRole(): 'admin' | 'user' | null {
  return _cache.role as 'admin' | 'user' | null;
}

export function getPersistedUserId(): number | null {
  const v = _cache.userId;
  return v ? parseInt(v, 10) : null;
}

export function saveUserInfo(userId: number, username: string, role: string): void {
  setCached('userId', String(userId));
  setCached('username', username);
  setCached('role', role);
}

// ── Token 过期时间 ──

export function getTokenExpiresAt(): number | null {
  const v = _cache.tokenExpiresAt;
  return v ? parseFloat(v) : null;
}

export function setTokenExpiresAt(expiresAt: number | null): void {
  setCached('tokenExpiresAt', expiresAt ? String(expiresAt) : null);
}

// ── 登录有效期偏好 ──

export function getLocalSessionMaxSeconds(): number {
  const v = _cache.localSessionMaxSeconds;
  if (v) return parseInt(v, 10);
  // 默认取最后一个选项（30 天）
  return SESSION_TTL_OPTIONS[SESSION_TTL_OPTIONS.length - 1].value;
}

export function setLocalSessionMaxSeconds(seconds: number): void {
  setCached('localSessionMaxSeconds', String(seconds));
}

// ── 笔记目录偏好 ──

export function getNotesDiskId(): number | null {
  const v = _cache.notesDiskId;
  return v ? parseInt(v, 10) : null;
}

export function setNotesDiskId(diskId: number | null): void {
  setCached('notesDiskId', diskId !== null ? String(diskId) : null);
}

export function getNotesPath(): string {
  return _cache.notesPath || '';
}

export function setNotesPath(path: string): void {
  setCached('notesPath', path);
}

// ── 本地存储加密状态（供安全状态页展示） ──

/**
 * 扫描全部 `jflove_*` 条目并返回加密状态。
 *
 * 直接复用 `local-crypto.scanLocalStorage()`（只读、不生成 DEK）。
 */
export async function getLocalStorageSecurityStatus(): Promise<
  import('./local-crypto').LocalStorageScanResult
> {
  const { scanLocalStorage } = await import('./local-crypto');
  return scanLocalStorage();
}

// ── 清除所有会话状态 ──

/** 登出时清除所有持久化数据 + 内存状态 */
export function clearSession(): void {
  _sessionKey = null;
  _sessionId = null;
  _keyExchangeTime = null;
  // 递增代际：作废所有在途的异步写入（避免登出后令牌被写回）
  _generation += 1;

  Object.entries(STORAGE_KEYS).forEach(([name, key]) => {
    // 保留服务器地址历史与登录有效期偏好（用户偏好，不随登出清除）
    if (name === 'serverUrl' || name === 'localSessionMaxSeconds') return;
    localStorage.removeItem(key);
    _cache[name as StoredKeyName] = null;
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
