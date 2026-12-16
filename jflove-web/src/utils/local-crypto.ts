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
 * 他可以直接调用本模块的解密函数拿到明文。
 *
 * v1.11.4 修正（上一版表述过度）：DEK 存在**同一个浏览器 profile** 的
 * IndexedDB（`jflove-local/keys/local-dek`，未加密的 32 字节），密文在同 profile
 * 的 localStorage。因此**能读该 profile 目录的离线工具可以同时拿到 DEK 与密文**，
 * 逐窗口试解即可还原 token / refresh token / 用户名（本轮实测：offset 1042 命中
 * DEK 并解出凭据）。所以本模块**不挡**「有人拷贝整个 profile 离线分析」。
 *
 * 它实际能挡/能提高门槛的是：
 *   - 只扫 localStorage / 只读单个 LevelDB 值的工具（拿到的是密文）；
 *   - 其他源的页面读取（同源策略）；
 *   - 浏览器扩展/同步工具顺手扫描 localStorage 的明文检索。
 *
 * 若要真正挡住「拷贝 profile」，需要把 DEK 换成不可导出、且不能与密文同 profile
 * （如服务端下发 + 口令派生），属后续版本产品决策。
 *
 * **真正的 Web 端安全靠的是**：不引入 XSS（DOMPurify 清洗已有）、
 * 短命 token（1 小时）、refresh token 一次性可吊销。
 *
 * 加密原语复用工程既有的 `@noble/ciphers` ChaCha20-Poly1305，
 * 不引入新库（AGENTS.md §9.5 第 17 条）。
 *
 * v1.11.2 起本模块覆盖**全部** `jflove_*` 条目（不再只有 token / refresh）：
 * 新增 `scanLocalStorage()`（状态页可验证）与 `migrateLocalStorage()`
 * （启动时把旧明文重新加密，幂等），且 DEK 不可用时**不再明文落盘**。
 */

import { chacha20poly1305 } from '@noble/ciphers/chacha';

const DB_NAME = 'jflove-local';
const DB_STORE = 'keys';
const DEK_KEY = 'local-dek';

/** 加密信封格式版本 */
const FORMAT_VERSION = 1;

/**
 * 本模块负责加密的 localStorage 键前缀。
 *
 * `jflove_*` 是全部业务键的约定前缀（会话凭据 / 用户信息 / 偏好 / 服务器历史）。
 * `jflove.theme`（点号）是**公开的界面偏好**，不进加密范围 ——
 * 它由 `index.html` 的内联脚本同步读取以完成首屏防闪烁，
 * 加密会让那段同步脚本失效（v1.11.2 决策）。
 */
const KEY_PREFIX = 'jflove_';

/** 打开（或创建）IndexedDB */
function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    // 隐私模式 / 企业策略 / 非浏览器环境可能没有 indexedDB：
    // 这里必须显式拒绝（而不是抛出 ReferenceError），让调用方统一按
    // 「DEK 不可用」处理 —— 见 setEncryptedItem（不落明文）。
    if (typeof indexedDB === 'undefined' || indexedDB === null) {
      reject(new Error('IndexedDB 不可用'));
      return;
    }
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

/** 进行中的 DEK 初始化（单飞，防并发重复生成） */
let dekInitPromise: Promise<Uint8Array> | null = null;

/**
 * DEK 切换锁（v1.11.2 实机验证发现）。
 *
 * 场景：新浏览器登录 → 本地生成 DEK-A 并先写入凭据；随后登录后同步
 * `GET /users/me/dek` 返回服务端旧 DEK-B（换设备恢复）→ 覆盖本地 DEK。
 * 若不处理，凭据是用 DEK-A 加密的、存储里却是 DEK-B → 刷新必 `invalid tag`。
 *
 * 因此 `saveDekFromServer` 必须先：① 拿旧 DEK 解密现有条目；② 用新 DEK
 * 重新加密；③ 才替换存储中的 DEK。切换期间所有读写等待该 Promise，
 * 避免出现"用旧 DEK 写入、却用新 DEK 解密"的中间态。
 */
let dekSwitchPromise: Promise<void> | null = null;

/** 等待 DEK 切换完成（没有切换则立即返回） */
async function waitDekSwitch(): Promise<void> {
  if (dekSwitchPromise) await dekSwitchPromise;
}

/**
 * 用新 DEK 重新加密所有 `jflove_*` 条目（DEK 切换专用）。
 *
 * 只处理可解密的信封；解不开的条目保持原样并计数失败（调用方决定是否继续切换）。
 *
 * @param oldDek 旧 DEK（当前条目使用的密钥）
 * @param newDek 新 DEK（切换后要使用的密钥）
 * @returns `{reencrypted, failed}` 统计
 */
/** 切换计划中的单条：键名 + 解密后的值 */
interface SwitchPlan {
  key: string;
  value: unknown;
}

/**
 * 阶段 1：把全部 `jflove_*` 条目用旧 DEK 解到内存（**不写存储**）。
 *
 * 与桌面端同构（v1.11.2 审查 S-1）：先预检，任一条解不开就整体放弃、
 * 磁盘一个字节都不动。早期实现是「边解边写」，中途失败会让已重写的条目
 * 变成只有新密钥能解、而存储里仍是旧密钥 ⇒ 永久不可读。
 *
 * @param oldDek 旧 DEK
 * @returns `{plans, failed}`；`failed` 非空时不建议继续切换
 */
function collectSwitchPlans(
  oldDek: Uint8Array,
): { plans: SwitchPlan[]; failed: number } {
  const plans: SwitchPlan[] = [];
  let failed = 0;
  for (let i = 0; i < localStorage.length; i += 1) {
    const key = localStorage.key(i);
    if (!key || !key.startsWith(KEY_PREFIX)) continue;
    const realKey = key;
    const raw = localStorage.getItem(realKey);
    if (!raw) continue;
    let parsed: unknown;
    let value: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch {
      // 旧原始字符串（JWT / URL）：按字符串整体重加密
      plans.push({ key: realKey, value: raw });
      continue;
    }
    if (!isLocalEnvelope(parsed)) {
      plans.push({ key: realKey, value: parsed });
      continue;
    }
    try {
      value = decryptLocal(parsed, oldDek);
      plans.push({ key: realKey, value });
    } catch {
      failed += 1;
    }
  }
  return { plans, failed };
}

/** 阶段 3：把内存里的值全部用新 DEK 写回 */
function applySwitchPlans(plans: SwitchPlan[], newDek: Uint8Array): number {
  let written = 0;
  for (const { key, value } of plans) {
    localStorage.setItem(key, JSON.stringify(encryptLocal(value, newDek)));
    written += 1;
  }
  return written;
}

/** 回滚：把已写入的条目用旧 DEK 写回（值仍在内存里，必然可行） */
function rollbackSwitchPlans(plans: SwitchPlan[], oldDek: Uint8Array): boolean {
  try {
    for (const { key, value } of plans) {
      localStorage.setItem(key, JSON.stringify(encryptLocal(value, oldDek)));
    }
    return true;
  } catch {
    return false;
  }
}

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
 * 只读探测 DEK 是否可用（**不会创建**新 DEK）。
 *
 * 用途：状态页「DEK 可用性」与 `scanLocalStorage()` —— 单纯为了展示/诊断，
 * 不应顺手生成密钥（生成会写 IndexedDB，用户没要求登录就被改动了存储）。
 *
 * @returns 是否已存在可用的 32 字节 DEK
 */
export async function hasDek(): Promise<boolean> {
  try {
    const existing = await readDek();
    return !!existing && existing.length === 32;
  } catch {
    // IndexedDB 不可用 / 读取失败 → 视为不可用（不抛错，供状态展示）
    return false;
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

  // 若本机已经有一个 DEK，必须先把现有密文迁移到新 DEK，再替换存储中的密钥。
  // 否则「登录时用本地新 DEK 写凭据 → 后台同步又覆盖成服务端旧 DEK」会静默
  // 导致下次刷新所有条目 `invalid tag`（v1.11.2 实机验证复现）。
  const oldDek = await readDek();
  if (oldDek && oldDek.length === 32
    && oldDek.every((byte, i) => byte === dek[i])) {
    // 同一把密钥：只刷新缓存，不重加密
    dekInitPromise = Promise.resolve(dek);
    return dek;
  }

  let release!: () => void;
  const switchPromise = new Promise<void>((resolve) => { release = resolve; });
  dekSwitchPromise = switchPromise;
  try {
    let plans: SwitchPlan[] = [];
    if (oldDek && oldDek.length === 32) {
      // 阶段 1：预检（不写存储）
      const collected = collectSwitchPlans(oldDek);
      if (collected.failed > 0) {
        throw new Error(
          `本地有 ${collected.failed} 个条目无法用当前 DEK 解密，已放弃切换服务端 DEK`
          + '（存储未被修改）',
        );
      }
      plans = collected.plans;

      // 阶段 2：换密钥
      await writeDek(dek);

      // 阶段 3：全量重写；失败则回滚
      try {
        applySwitchPlans(plans, dek);
      } catch {
        const rolled = rollbackSwitchPlans(plans, oldDek);
        await writeDek(oldDek);
        throw new Error(
          rolled
            ? '切换服务端 DEK 失败，已回滚到旧密钥（数据未受影响）'
            : '切换服务端 DEK 失败且回滚失败，本地数据可能不可读，请勿清空密钥',
        );
      }
      dekInitPromise = Promise.resolve(dek);
      return dek;
    }
    await writeDek(dek);
    // 覆盖后让单飞缓存指向新密钥（否则后续仍用旧的内存副本）
    dekInitPromise = Promise.resolve(dek);
    return dek;
  } finally {
    dekSwitchPromise = null;
    release();
  }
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
  // v1.11.2 审查 M-6：判据必须与脚本/桌面端同强度。
  // 早期只看「有 nonce/ciphertext 两个字段」，于是 {"nonce":"","ciphertext":""}
  // 这种空壳被判「已加密」→ 迁移跳过它、界面报绿色，坏数据静默合规。
  if (o.v !== FORMAT_VERSION) return false;
  if (typeof o.nonce !== 'string' || typeof o.ciphertext !== 'string') return false;
  if (o.nonce.length === 0 || o.ciphertext.length === 0) return false;
  let nonce: Uint8Array;
  let ciphertext: Uint8Array;
  try {
    nonce = b64ToBytes(o.nonce);
    ciphertext = b64ToBytes(o.ciphertext);
  } catch {
    return false;
  }
  // AES-GCM 风格：nonce 恰好 12B，密文至少 16B（认证标签）
  return nonce.length === 12 && ciphertext.length >= 16;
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
 * **IndexedDB 不可用时不再明文落盘**（v1.11.2 需求 FR-3.2 / 设计 §4.1）。
 *
 * v1.11.0 的实现是「加密失败就降级明文 + console.warn」—— 那让
 * 「说好的全量加密」在隐私模式 / 企业策略下**悄悄失效**，用户毫无察觉，
 * 直接违反需求「IndexedDB 不可用时只保留内存态，不得明文落盘」。
 *
 * 现在的语义：
 *   - 成功 → 写入密文信封，返回 `true`；
 *   - DEK 不可用（IndexedDB 被禁 / 无 DEK） → **不写 localStorage**，
 *     `console.warn` 告警并返回 `false`。调用方（`session.ts`）此时只保留内存态，
 *     并由界面「本地存储加密」卡片把「明文/不可用」暴露给用户。
 *
 * 为什么返回布尔而不是抛错：`session.ts` 的写入是「同步更新内存 + 异步落盘」，
 * 抛错会变成未处理的 Promise 拒绝（用户无感、控制台刷红）；
 * 布尔让调用方可以分支（告警文案可区分）。
 *
 * @param key localStorage 键名
 * @param value 值（任意可 JSON 序列化的数据）
 * @returns 是否已成功以密文落盘
 */
export async function setEncryptedItem(key: string, value: unknown): Promise<boolean> {
  // DEK 切换期间等待：否则可能用旧密钥写入、随后被新密钥解不开
  await waitDekSwitch();
  let dek: Uint8Array;
  try {
    dek = await getOrCreateDek();
  } catch (e) {
    // 安全功能不允许无声退化：必须可见（console + 界面状态卡）
    console.warn(
      `[local-crypto] 无法获取 DEK，${key} 不做落盘（仅保留内存态，不写明文）：`, e,
    );
    return false;
  }

  try {
    localStorage.setItem(key, JSON.stringify(encryptLocal(value, dek)));
    return true;
  } catch (e) {
    // 配额满 / 隐私模式写失败：同样不落明文，只告警
    console.warn(`[local-crypto] 写入 ${key} 失败（仅保留内存态）：`, e);
    return false;
  }
}

/**
 * 读取一个加密的 localStorage 条目。
 *
 * **兼容明文老数据**：
 *   - 非信封的 JSON 值 → 原样返回（如旧 `jflove_server_history` 的数组）；
 *   - 非信封且 `JSON.parse` 失败的**原始字符串**（旧 JWT / 旧服务器 URL）
 *     → 直接返回该字符串，**不能因为解析失败丢掉值**
 *     （v1.11.2 需求：兼容旧值，迁移时按字符串重新加密）。
 *
 * @param key localStorage 键名
 * @returns 值；不存在返回 null
 */
export async function getEncryptedItem<T = unknown>(key: string): Promise<T | null> {
  await waitDekSwitch();
  const raw = localStorage.getItem(key);
  if (!raw) return null;

  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    // 旧值可能是原始字符串（JWT / URL），不是 JSON —— 原样返回，不丢数据
    return raw as T;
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

// ── 全量扫描 / 旧明文迁移（v1.11.2） ──

/** 扫描结果中的单条键记录 */
export interface LocalStorageScanKey {
  /** 完整 localStorage 键名 */
  key: string;
  /** 是否为加密信封（false = 明文/异常格式） */
  encrypted: boolean;
}

/** localStorage 加密状态扫描结果（供安全状态页展示） */
export interface LocalStorageScanResult {
  /** 命中的 `jflove_*` 键总数 */
  total: number;
  /** 其中是加密信封的数量 */
  encrypted: number;
  /** 其中是明文（非信封）的数量 */
  plaintext: number;
  /**
   * 信封形态但**用当前 DEK 解不开**的数量（v1.11.2 复核 N-8）。
   *
   * 为什么必须有这一维：只看"是不是信封"时，全部条目被错误 DEK 加密
   * （换浏览器 / DEK 被覆盖）也显示绿色，而刷新后全部 `invalid tag`。
   * 这与桌面端 S-3 要修的属性完全相同。
   */
  undecryptable: number;
  /** 逐键明细（按 localStorage 枚举顺序） */
  keys: LocalStorageScanKey[];
  /** DEK 是否可用（决定「能否加密落盘」） */
  dekAvailable: boolean;
}

/** 列出所有待加密的 localStorage 键（`jflove_*`） */
function listEncryptedKeys(): string[] {
  const keys: string[] = [];
  try {
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i);
      if (key && key.startsWith(KEY_PREFIX)) keys.push(key);
    }
  } catch {
    // localStorage 不可用（极端隐私模式）→ 视为没有键
    return [];
  }
  return keys;
}

/**
 * 扫描全部 `jflove_*` 条目，统计密文 / 明文数量并返回明细。
 *
 * 只读：**不会创建 DEK**（`hasDek` 是纯探测）。因此用户仅打开安全状态页
 * 不会改变存储内容。
 *
 * @returns 扫描结果（`dekAvailable` 反映 IndexedDB 密钥是否可用）
 */
export async function scanLocalStorage(): Promise<LocalStorageScanResult> {
  const keys: LocalStorageScanKey[] = [];

  for (const key of listEncryptedKeys()) {
    const raw = localStorage.getItem(key);
    let encrypted = false;
    if (raw) {
      try {
        encrypted = isLocalEnvelope(JSON.parse(raw));
      } catch {
        encrypted = false;
      }
    }
    keys.push({ key, encrypted });
  }

  const encrypted = keys.filter(k => k.encrypted).length;
  const dekAvailable = await hasDek();

  // N-8：信封形态再验一次"能否解密"（有可用 DEK 时）
  let undecryptable = 0;
  if (dekAvailable) {
    let dek: Uint8Array | null = null;
    try {
      dek = await readDek();
    } catch {
      dek = null;
    }
    if (dek) {
      for (const item of keys) {
        if (!item.encrypted) continue;
        const raw = localStorage.getItem(item.key);
        if (!raw) continue;
        try {
          decryptLocal(JSON.parse(raw), dek);
        } catch {
          undecryptable += 1;
        }
      }
    }
  }

  return {
    total: keys.length,
    encrypted,
    plaintext: keys.length - encrypted,
    undecryptable,
    keys,
    dekAvailable,
  };
}

/** 迁移结果统计 */
export interface MigrateLocalStorageResult {
  /** 成功转为密文的条目数 */
  migrated: number;
  /** 迁移失败（DEK 不可用 / 写入失败）的条目数 */
  failed: number;
  /** 已经是密文而跳过的条目数 */
  skipped: number;
}

/**
 * 把旧明文 `jflove_*` 条目重新加密（v1.11.2 需求 FR-3.2「启动自动迁移」）。
 *
 * 幂等：已经是信封的条目直接跳过，重复执行不会二次加密。
 * 兼容旧格式：
 *   - 原始字符串（旧 JWT / 旧 URL）→ 作为字符串加密；
 *   - JSON 值（数组 / 数字 / 字符串）→ 按解析后的值加密；
 * 这样解密后的语义与迁移前完全一致（数据不丢，AC-8）。
 *
 * @returns 迁移统计（供启动日志与状态页使用）
 */
export async function migrateLocalStorage(): Promise<MigrateLocalStorageResult> {
  const result: MigrateLocalStorageResult = { migrated: 0, failed: 0, skipped: 0 };

  for (const key of listEncryptedKeys()) {
    const raw = localStorage.getItem(key);
    if (!raw) continue;

    let value: unknown;
    let alreadyEnvelope = false;
    try {
      value = JSON.parse(raw);
      alreadyEnvelope = isLocalEnvelope(value);
    } catch {
      // 旧原始字符串（JWT / URL）：JSON.parse 失败不是错误，按字符串迁移
      value = raw;
    }

    if (alreadyEnvelope) {
      result.skipped += 1;
      continue;
    }

    const ok = await setEncryptedItem(key, value);
    if (ok) result.migrated += 1;
    else result.failed += 1;
  }

  return result;
}
