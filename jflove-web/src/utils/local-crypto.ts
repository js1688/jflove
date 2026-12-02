/**
 * 本地配置加密（认证体系 v2.0，v1.11.0）
 *
 * ## 要解决什么问题
 *
 * Web 端此前把 token / refresh token 明文存进 `localStorage`，
 * 任何能执行同源脚本的东西（XSS、浏览器扩展、取证工具读 profile 目录）
 * 都能直接拿到登录凭据。
 *
 * ## 方案：DEK + IndexedDB
 *
 * 浏览器**没有**操作系统密钥库可用（不像桌面端能走 DPAPI/Keychain），
 * 因此采用：
 *   1. 生成 32 字节 DEK（Web Crypto 的 `getRandomValues`）；
 *   2. DEK 存 **IndexedDB**（比 localStorage 更隔离，且不随同源脚本的
 *      `localStorage` 遍历轻易暴露）；
 *   3. 业务数据用 DEK 加密后存 localStorage（只有密文）。
 *
 * ## 诚实的安全边界（必须让使用者知道）
 *
 * 这个方案**不能**抵御 XSS —— 攻击者若能在同源执行任意 JS，
 * 他可以直接调用本模块的解密函数拿到明文。它挡住的是：
 *   - 有人直接翻浏览器 profile 目录里的 LevelDB 文件（只有密文）；
 *   - 其他源的页面读取（同源策略）；
 *   - 备份/同步工具扫描 localStorage（只有密文）。
 *
 * **真正的 Web 端安全靠的是**：不引入 XSS（DOMPurify 清洗已有）、
 * 短命 token（1 小时）、refresh token 一次性可吊销。
 *
 * 加密原语复用工程既有的 `@noble/ciphers` ChaCha20-Poly1305，
 * 不引入新库（AGENTS.md §9.5 第 17 条）。
 */

import { chacha20poly1305 } from '@noble/ciphers/chacha';

const DB_NAME = 'jflove-local';
const DB_STORE = 'keys';
const DEK_KEY = 'local-dek';

/** 加密信封格式版本 */
const FORMAT_VERSION = 1;

/** 打开（或创建）IndexedDB */
function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(DB_STORE)) {
        db.createObjectStore(DB_STORE);
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

/** 从 IndexedDB 读取 DEK（Uint8Array） */
async function readDek(): Promise<Uint8Array | null> {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(DB_STORE, 'readonly');
    const req = tx.objectStore(DB_STORE).get(DEK_KEY);
    req.onsuccess = () => {
      const v: unknown = req.result;
      // IndexedDB 的 structured clone 对 Uint8Array 一般保留类型，但
      // 某些浏览器/隐私模式会退化成 ArrayBuffer 或普通数组 —— 三种都要兼容，
      // 否则会静默拿到错误长度、解密必然失败（表现为「刷新后掉登录」）。
      let out: Uint8Array | null = null;
      if (v instanceof Uint8Array) {
        out = v;
      } else if (v instanceof ArrayBuffer) {
        out = new Uint8Array(v);
      } else if (Array.isArray(v)) {
        out = new Uint8Array(v as number[]);
      } else if (v && typeof v === 'object' && 'length' in (v as object)) {
        const arr = v as { length: number; [i: number]: number };
        const tmp = new Uint8Array(arr.length);
        for (let i = 0; i < arr.length; i += 1) tmp[i] = arr[i];
        out = tmp;
      }
      // 长度校验：非 32 字节视为无效，让上层重新生成
      if (out && out.length !== 32) out = null;
      resolve(out);
    };
    req.onerror = () => reject(req.error);
  });
}

/** 写入 DEK 到 IndexedDB */
async function writeDek(dek: Uint8Array): Promise<void> {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(DB_STORE, 'readwrite');
    tx.objectStore(DB_STORE).put(dek, DEK_KEY);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

/**
 * 获取或创建本地 DEK。
 *
 * @returns 32 字节 DEK
 */
/** 进行中的 DEK 初始化（单飞，防并发重复生成） */
let dekInitPromise: Promise<Uint8Array> | null = null;

/**
 * 获取或创建本地 DEK。
 *
 * ⚠ **必须单飞**：并发调用时若各自 `readDek()` 都读到空，
 * 就会各自生成不同的 DEK 并互相覆盖 —— 先写入的那份密文随即无法解开
 * （表现为「登录后刷新页面掉登录」，错误是 `invalid tag`）。
 * 这是本项目实测踩过的真实故障，不要改回无锁版本。
 *
 * @returns 32 字节 DEK
 */
export async function getOrCreateDek(): Promise<Uint8Array> {
  if (dekInitPromise) return dekInitPromise;

  dekInitPromise = (async () => {
    const existing = await readDek();
    if (existing && existing.length === 32) return existing;

    const dek = crypto.getRandomValues(new Uint8Array(32));
    await writeDek(dek);
    return dek;
  })();

  try {
    return await dekInitPromise;
  } catch (e) {
    // 初始化失败（如 IndexedDB 被禁用）→ 清掉缓存，允许后续重试
    dekInitPromise = null;
    throw e;
  }
}

/**
 * 保存服务端下发的 DEK（用于换浏览器/换设备恢复）。
 *
 * @param dekB64 Base64 编码的 DEK
 */
export async function saveDekFromServer(dekB64: string): Promise<Uint8Array> {
  const binary = atob(dekB64);
  const dek = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) dek[i] = binary.charCodeAt(i);
  if (dek.length !== 32) throw new Error('服务端下发的 DEK 长度非法');
  await writeDek(dek);
  // 覆盖后让单飞缓存指向新密钥（否则后续仍用旧的内存副本）
  dekInitPromise = Promise.resolve(dek);
  return dek;
}

/** 把 DEK 编码为 Base64（上传给服务端） */
export function dekToBase64(dek: Uint8Array): string {
  let s = '';
  for (let i = 0; i < dek.length; i += 1) s += String.fromCharCode(dek[i]);
  return btoa(s);
}

/** Uint8Array → Base64 */
function bytesToB64(bytes: Uint8Array): string {
  let s = '';
  for (let i = 0; i < bytes.length; i += 1) s += String.fromCharCode(bytes[i]);
  return btoa(s);
}

/** Base64 → Uint8Array */
function b64ToBytes(b64: string): Uint8Array {
  const binary = atob(b64);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
  return out;
}

/** 本地加密信封结构 */
interface EncryptedEnvelope {
  v: number;
  nonce: string;
  ciphertext: string;
}

/** 判断对象是否为本地加密信封 */
export function isLocalEnvelope(value: unknown): value is EncryptedEnvelope {
  if (!value || typeof value !== 'object') return false;
  const o = value as Record<string, unknown>;
  return typeof o.nonce === 'string' && typeof o.ciphertext === 'string';
}

/**
 * 用 DEK 加密一段 JSON 可序列化的数据。
 *
 * @param data 待加密的数据
 * @param dek 32 字节 DEK
 * @returns 加密信封（可直接 `JSON.stringify` 后存储）
 */
export function encryptLocal(data: unknown, dek: Uint8Array): EncryptedEnvelope {
  const plaintext = new TextEncoder().encode(JSON.stringify(data));
  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const ciphertext = chacha20poly1305(dek, nonce).encrypt(plaintext);
  return {
    v: FORMAT_VERSION,
    nonce: bytesToB64(nonce),
    ciphertext: bytesToB64(ciphertext),
  };
}

/**
 * 解密本地加密信封。
 *
 * @param envelope 加密信封
 * @param dek 32 字节 DEK
 * @returns 解密后的数据
 * @throws Error 密文损坏 / 密钥不匹配
 */
export function decryptLocal<T = unknown>(
  envelope: EncryptedEnvelope,
  dek: Uint8Array,
): T {
  const nonce = b64ToBytes(envelope.nonce);
  const ciphertext = b64ToBytes(envelope.ciphertext);
  const plaintext = chacha20poly1305(dek, nonce).decrypt(ciphertext);
  return JSON.parse(new TextDecoder().decode(plaintext)) as T;
}

/**
 * 写入一个加密的 localStorage 条目。
 *
 * 若 keyring 不可用（IndexedDB 被禁用）则降级明文 —— 与桌面端策略一致，
 * 优先保证可用性，但会打警告。
 *
 * @param key localStorage 键名
 * @param value 值
 */
export async function setEncryptedItem(key: string, value: unknown): Promise<void> {
  try {
    const dek = await getOrCreateDek();
    localStorage.setItem(key, JSON.stringify(encryptLocal(value, dek)));
  } catch (e) {
    // 降级明文（IndexedDB 不可用：隐私模式、某些企业策略）。
    // ⚠ 必须告警：静默降级会让「说好的加密」悄悄失效，用户毫无察觉
    // （且与函数注释「会打警告」不一致）。这是安全功能，不允许无声退化。
    console.warn(
      `[local-crypto] 无法加密 ${key}，已降级为明文存储：`, e,
    );
    localStorage.setItem(key, JSON.stringify(value));
  }
}

/**
 * 读取一个加密的 localStorage 条目。
 *
 * **兼容明文老数据**：非信封格式原样返回（下次写入时自动转密文）。
 *
 * @param key localStorage 键名
 * @returns 值；不存在返回 null
 */
export async function getEncryptedItem<T = unknown>(key: string): Promise<T | null> {
  const raw = localStorage.getItem(key);
  if (!raw) return null;

  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }

  if (!isLocalEnvelope(parsed)) {
    return parsed as T;  // 明文老数据
  }

  try {
    const dek = await getOrCreateDek();
    return decryptLocal<T>(parsed, dek);
  } catch (e) {
    // 解密失败（换浏览器 / DEK 丢失 / 密文损坏）。
    // ⚠ 必须打日志：这个 catch 曾经静默吞掉「加密改造导致登录态恢复失败」，
    // 表现为用户莫名其妙要重新登录，开发者完全看不出原因（lessons 静默失败类）。
    console.warn(`[local-crypto] 解密 ${key} 失败，按无数据处理：`, e);
    return null;
  }
}

/** 删除条目（登出用） */
export function removeEncryptedItem(key: string): void {
  localStorage.removeItem(key);
}
