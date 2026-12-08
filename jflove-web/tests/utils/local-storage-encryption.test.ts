/**
 * 本地存储**整键**加密测试（v1.11.2）
 *
 * 覆盖 v1.11.0 遗留的行为空洞 + v1.11.2 的新增行为：
 *   1. `setEncryptedItem` 成功时写入信封，且明文不出现在 localStorage；
 *   2. **IndexedDB 不可用时不再明文落盘**（返回 false + console.warn）——
 *      这正是 v1.11.0「降级明文」造成的安全空洞；
 *   3. `getEncryptedItem` 对旧原始字符串（JWT / URL）直接返回，不因
 *      `JSON.parse` 失败丢值；
 *   4. `scanLocalStorage()` 的计数与明细（供安全状态页展示，AC-9）；
 *   5. `migrateLocalStorage()` 把旧明文重新加密，且**幂等**（AC-8）。
 *
 * 环境说明：jsdom 没有 IndexedDB，这里用 `tests/helpers/fake-indexeddb.ts` 的
 * 内存替身跑真正的 DEK → ChaCha20-Poly1305 路径。
 */

import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  installFakeIndexedDB,
  resetFakeIndexedDB,
  uninstallFakeIndexedDB,
} from '../helpers/fake-indexeddb';

/** 用 resetModules 后重新 import，保证 DEK 单飞缓存 / 模块状态是干净的 */
async function loadCrypto() {
  return import('../../src/utils/local-crypto');
}

/** 断言所有 `jflove_*` 条目的值都是加密信封 */
async function expectAllJfloveKeysEncrypted(): Promise<number> {
  const { isLocalEnvelope } = await loadCrypto();
  let checked = 0;
  for (let i = 0; i < localStorage.length; i += 1) {
    const key = localStorage.key(i);
    if (!key?.startsWith('jflove_')) continue;
    const raw = localStorage.getItem(key);
    expect(raw, `${key} 不应为空`).toBeTruthy();
    let parsed: unknown;
    try {
      parsed = JSON.parse(raw as string);
    } catch {
      throw new Error(`${key} 不是合法 JSON（很可能是明文原始字符串）`);
    }
    expect(isLocalEnvelope(parsed), `${key} 不是加密信封`).toBe(true);
    checked += 1;
  }
  return checked;
}

beforeEach(() => {
  vi.resetModules();
  localStorage.clear();
  resetFakeIndexedDB();
  installFakeIndexedDB();
});

afterEach(() => {
  vi.restoreAllMocks();
});

afterAll(() => {
  uninstallFakeIndexedDB();
});

describe('setEncryptedItem：成功即密文', () => {
  it('写入的是信封，且 localStorage 中不含明文', async () => {
    const lc = await loadCrypto();
    const ok = await lc.setEncryptedItem('jflove_token', 'eyJhbGciOiJFUzI1NiJ9.SECRET_LEGACY');

    expect(ok).toBe(true);
    const raw = localStorage.getItem('jflove_token') as string;
    expect(raw).not.toContain('eyJhbGciOiJFUzI1NiJ9');
    expect(raw).not.toContain('SECRET_LEGACY');
    expect(lc.isLocalEnvelope(JSON.parse(raw))).toBe(true);
    // 往返读回原值
    expect(await lc.getEncryptedItem('jflove_token')).toBe('eyJhbGciOiJFUzI1NiJ9.SECRET_LEGACY');
  });
});

describe('IndexedDB 不可用：不落明文（安全空洞回归）', () => {
  it('返回 false 且不写 localStorage，并告警', async () => {
    // 先卸载替身再加载模块：模块内的 DEK 单飞缓存必须是空的
    uninstallFakeIndexedDB();
    const lc = await loadCrypto();
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});

    const ok = await lc.setEncryptedItem('jflove_token', 'eyJ.SECRET.TOKEN');

    expect(ok).toBe(false);
    // 关键断言：既没有密文，更不能有明文
    expect(localStorage.getItem('jflove_token')).toBeNull();
    expect(warn).toHaveBeenCalled();
  });
});

describe('getEncryptedItem：兼容旧值不丢数据', () => {
  it('旧原始字符串（非 JSON，如 JWT / URL）原样返回', async () => {
    const lc = await loadCrypto();
    localStorage.setItem('jflove_server_url', 'http://localhost:8989');
    localStorage.setItem('jflove_token', 'eyJhbGciOiJFUzI1NiJ9.PAYLOAD.SIG');

    expect(await lc.getEncryptedItem('jflove_server_url')).toBe('http://localhost:8989');
    expect(await lc.getEncryptedItem('jflove_token')).toBe('eyJhbGciOiJFUzI1NiJ9.PAYLOAD.SIG');
  });

  it('旧 JSON 数组（服务器历史）原样返回', async () => {
    const lc = await loadCrypto();
    localStorage.setItem('jflove_server_history', JSON.stringify(['http://a.com', 'http://b.com']));
    expect(await lc.getEncryptedItem('jflove_server_history')).toEqual([
      'http://a.com',
      'http://b.com',
    ]);
  });
});

describe('scanLocalStorage：计数与明细', () => {
  it('区分信封与明文，并报告 DEK 可用性', async () => {
    const lc = await loadCrypto();
    await lc.setEncryptedItem('jflove_token', 'SECRET');

    // 手动塞一条旧明文（模拟升级前的数据）
    localStorage.setItem('jflove_username', 'alice');
    // 非 jflove_ 前缀的键不参与统计（主题偏好走 jflove.theme）
    localStorage.setItem('jflove.theme', 'dark');
    localStorage.setItem('other_key', 'x');

    const scan = await lc.scanLocalStorage();
    expect(scan.total).toBe(2);
    expect(scan.encrypted).toBe(1);
    expect(scan.plaintext).toBe(1);
    expect(scan.dekAvailable).toBe(true);
    expect(scan.keys).toEqual([
      expect.objectContaining({ key: 'jflove_token', encrypted: true }),
      expect.objectContaining({ key: 'jflove_username', encrypted: false }),
    ]);
  });

  it('没有 DEK 时 dekAvailable=false（只探测、不生成）', async () => {
    const lc = await loadCrypto();
    localStorage.setItem('jflove_username', 'bob');

    const scan = await lc.scanLocalStorage();
    expect(scan.dekAvailable).toBe(false);
    // 只读扫描不应顺手生成 DEK（否则用户一打开状态页存储就被改动了）
    expect(await lc.hasDek()).toBe(false);
  });
});

describe('migrateLocalStorage：旧明文迁移且幂等', () => {
  it('原始字符串 / JSON 值都转成信封，值语义不变；重复执行不再迁移', async () => {
    const lc = await loadCrypto();
    const legacyJwt = 'eyJhbGciOiJFUzI1NiJ9.LEGACY.PAYLOAD';
    localStorage.setItem('jflove_token', legacyJwt);
    localStorage.setItem('jflove_server_url', 'http://a.com:8989');
    localStorage.setItem('jflove_user_id', '7');
    localStorage.setItem('jflove_server_history', JSON.stringify(['http://a.com:8989']));
    localStorage.setItem('jflove_notes_path', '/notes/root');

    const first = await lc.migrateLocalStorage();
    expect(first.migrated).toBe(5);
    expect(first.failed).toBe(0);
    expect(first.skipped).toBe(0);

    // 全部变为信封（这是 AC-7 的直接证据）
    expect(await expectAllJfloveKeysEncrypted()).toBe(5);

    // 数据仍可读（AC-8：迁移不丢值）
    expect(await lc.getEncryptedItem('jflove_token')).toBe(legacyJwt);
    expect(await lc.getEncryptedItem('jflove_server_url')).toBe('http://a.com:8989');
    expect(await lc.getEncryptedItem('jflove_user_id')).toBe(7);
    expect(await lc.getEncryptedItem('jflove_server_history')).toEqual(['http://a.com:8989']);
    expect(await lc.getEncryptedItem('jflove_notes_path')).toBe('/notes/root');

    // 幂等：再次执行没有新迁移，也不会二次加密（密文仍在且可解）
    const second = await lc.migrateLocalStorage();
    expect(second.migrated).toBe(0);
    expect(second.skipped).toBe(5);
    expect(await lc.getEncryptedItem('jflove_token')).toBe(legacyJwt);
  });

  it('IndexedDB 不可用时迁移失败计数，但不写明文（旧值保持可读）', async () => {
    uninstallFakeIndexedDB();
    const lc = await loadCrypto();
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    localStorage.setItem('jflove_token', 'eyJ.LEGACY');

    const result = await lc.migrateLocalStorage();
    expect(result.migrated).toBe(0);
    expect(result.failed).toBe(1);
    // 不落新明文（旧明文原样保留，供用户重新登录后迁移）
    expect(localStorage.getItem('jflove_token')).toBe('eyJ.LEGACY');
  });
});

describe('saveDekFromServer：切换 DEK 前重加密（v1.11.2 实机回归）', () => {
  it('服务端下发新 DEK 后，旧 DEK 加密的条目仍能解密', async () => {
    const lc = await loadCrypto();
    await lc.setEncryptedItem('jflove_token', 'SECRET_TOKEN');
    await lc.setEncryptedItem('jflove_username', 'alice');

    const newDek = crypto.getRandomValues(new Uint8Array(32));
    const b64 = btoa(String.fromCharCode(...newDek));
    await lc.saveDekFromServer(b64);

    expect(await lc.getEncryptedItem('jflove_token')).toBe('SECRET_TOKEN');
    expect(await lc.getEncryptedItem('jflove_username')).toBe('alice');
    // 仍全部是信封，没有因切换退化成明文
    await expectAllJfloveKeysEncrypted();
  });
});

describe('saveDekFromServer 失败路径：存储不得被改坏（审查 S-1/S-2）', () => {
  it('有条目解不开时整体放弃切换，旧数据仍可读', async () => {
    const lc = await loadCrypto();
    await lc.setEncryptedItem('jflove_token', 'SECRET_TOKEN');
    const before = localStorage.getItem('jflove_token');

    // 塞一个用别的密钥加密的条目（模拟历史遗留 / 换过密钥）
    const foreignDek = crypto.getRandomValues(new Uint8Array(32));
    localStorage.setItem('jflove_foreign', JSON.stringify(lc.encryptLocal({ x: 1 }, foreignDek)));
    const foreignBefore = localStorage.getItem('jflove_foreign');

    const newDek = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32))));
    await expect(lc.saveDekFromServer(newDek)).rejects.toThrow();

    // 存储一个字节都没变，token 仍可解
    expect(localStorage.getItem('jflove_token')).toBe(before);
    expect(localStorage.getItem('jflove_foreign')).toBe(foreignBefore);
    expect(await lc.getEncryptedItem('jflove_token')).toBe('SECRET_TOKEN');
  });
});

describe('scanLocalStorage：必须暴露「解不开」维度（复核 N-8）', () => {
  it('全部条目被错误 DEK 加密时 undecryptable 必须大于 0', async () => {
    const lc = await loadCrypto();

    // 直接用一把"别人的"DEK 写入密文，并把当前 DEK 换成另一把 ——
    // 这样存储里全是结构合法的信封，但一条都解不开（换浏览器 / DEK 被覆盖）
    const foreignDek = crypto.getRandomValues(new Uint8Array(32));
    localStorage.setItem(
      'jflove_token',
      JSON.stringify(lc.encryptLocal('SECRET_TOKEN', foreignDek)),
    );
    localStorage.setItem(
      'jflove_username',
      JSON.stringify(lc.encryptLocal('alice', foreignDek)),
    );

    // 确保 DEK 已初始化（此时当前 DEK 必然不是 foreignDek）
    await lc.setEncryptedItem('jflove_placeholder', 'x');
    const scanBefore = await lc.scanLocalStorage();
    // 前置：此时密文由 foreignDek 写、当前 DEK 不是它
    expect(scanBefore.total).toBeGreaterThanOrEqual(2);

    const scan = await lc.scanLocalStorage();
    expect(scan.plaintext).toBe(0);          // 结构上都是信封
    expect(scan.undecryptable).toBeGreaterThan(0); // 但必须暴露"解不开"
  });
});
