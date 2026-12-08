/**
 * 会话存储**全量加密**测试（v1.11.2 需求 FR-3.2 / AC-7 / AC-8）
 *
 * 与 v1.11.0 的差异：那时只有 token / refresh 走加密，其它键（用户名 / 角色 /
 * 服务器地址 / 笔记目录 / 服务器历史…）仍是明文。本用例锁死两件事：
 *   1. 启动 hydrate 时会把**旧明文**迁移成信封，且数据仍能被同步 getter 读到；
 *   2. setter 写入的所有 `jflove_*` 键都是信封，任何键里都不含明文值。
 *
 * 以及「IndexedDB 不可用只保留内存态、不落明文」这条（FR-3.2 最后一句）。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  installFakeIndexedDB,
  resetFakeIndexedDB,
  uninstallFakeIndexedDB,
} from '../helpers/fake-indexeddb';

/** 旧明文样本（模拟 v1.11.1 用户升级前的 localStorage） */
const LEGACY: Record<string, string> = {
  jflove_token: 'eyJhbGciOiJFUzI1NiJ9.LEGACY_TOKEN.SIG',
  jflove_refresh_token: 'LEGACY_REFRESH_TOKEN',
  jflove_username: 'alice',
  jflove_role: 'admin',
  jflove_user_id: '7',
  jflove_server_url: 'http://legacy.example.com:8989',
  jflove_token_expires_at: '1800000000',
  jflove_session_max_seconds: '3600',
  jflove_notes_disk_id: '3',
  jflove_notes_path: '/notes/legacy',
  jflove_server_history: JSON.stringify(['http://legacy.example.com:8989']),
};

/** 同一断言：所有 `jflove_*` 键的值都是信封 */
async function assertAllEnvelopes(): Promise<void> {
  const { isLocalEnvelope } = await import('../../src/utils/local-crypto');
  for (let i = 0; i < localStorage.length; i += 1) {
    const key = localStorage.key(i);
    if (!key?.startsWith('jflove_')) continue;
    const raw = localStorage.getItem(key) as string;
    let parsed: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch {
      throw new Error(`${key} 仍是明文原始字符串：${raw.slice(0, 16)}…`);
    }
    expect(isLocalEnvelope(parsed), `${key} 不是加密信封`).toBe(true);
  }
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

describe('hydrateSecretsFromStorage：全量预热 + 旧明文迁移', () => {
  it('11 个旧明文键迁移为信封，同步 getter 读到原值', async () => {
    Object.entries(LEGACY).forEach(([k, v]) => localStorage.setItem(k, v));

    const session = await import('../../src/utils/session');
    const { scanLocalStorage } = await import('../../src/utils/local-crypto');
    const { serverHistoryService } = await import('../../src/services/server-history-service');

    await session.hydrateSecretsFromStorage();

    // 预热后同步 getter 与旧行为一致（AC-8：不需要重新登录、历史地址不丢）
    expect(session.getToken()).toBe(LEGACY.jflove_token);
    expect(session.getRefreshToken()).toBe(LEGACY.jflove_refresh_token);
    expect(session.getPersistedUsername()).toBe('alice');
    expect(session.getPersistedRole()).toBe('admin');
    expect(session.getPersistedUserId()).toBe(7);
    expect(session.getServerUrl()).toBe('http://legacy.example.com:8989');
    expect(session.getTokenExpiresAt()).toBe(1800000000);
    expect(session.getLocalSessionMaxSeconds()).toBe(3600);
    expect(session.getNotesDiskId()).toBe(3);
    expect(session.getNotesPath()).toBe('/notes/legacy');
    expect(serverHistoryService.listHistory()).toEqual(['http://legacy.example.com:8989']);

    // 迁移结果：全部信封、无明文
    const scan = await scanLocalStorage();
    expect(scan.total).toBe(11);
    expect(scan.encrypted).toBe(11);
    expect(scan.plaintext).toBe(0);
    expect(scan.dekAvailable).toBe(true);
    await assertAllEnvelopes();
  });

  it('空存储启动不报错，且不会凭空生成 DEK（除非要写入）', async () => {
    const session = await import('../../src/utils/session');
    const { scanLocalStorage } = await import('../../src/utils/local-crypto');

    await session.hydrateSecretsFromStorage();

    expect(session.getToken()).toBeNull();
    expect(session.getServerUrl()).toBe('');
    const scan = await scanLocalStorage();
    expect(scan.total).toBe(0);
    expect(scan.dekAvailable).toBe(false); // hydrate 只读，不应创建密钥
  });
});

describe('setter：所有写入都是密文（AC-7）', () => {
  it('写入会话键 + 历史地址后全部 `jflove_*` 都是信封且不含明文值', async () => {
    const session = await import('../../src/utils/session');
    const { serverHistoryService } = await import('../../src/services/server-history-service');
    const { scanLocalStorage } = await import('../../src/utils/local-crypto');

    await session.hydrateSecretsFromStorage();

    session.setToken('eyJhbGciOiJFUzI1NiJ9.NEW_TOKEN.SIG');
    session.setRefreshToken('NEW_REFRESH_TOKEN');
    session.saveUserInfo(9, 'bob', 'user');
    session.setServerUrl('http://b.com:8989');
    session.setTokenExpiresAt(1234567890);
    session.setLocalSessionMaxSeconds(7200);
    session.setNotesDiskId(4);
    session.setNotesPath('/notes/new');
    serverHistoryService.record('http://b.com:8989');

    await session.flushSessionWrites();

    const scan = await scanLocalStorage();
    expect(scan.total).toBe(11);
    expect(scan.plaintext).toBe(0);
    expect(scan.encrypted).toBe(11);
    await assertAllEnvelopes();

    // 任何键里都不应出现明文令牌 / 用户名 / 地址
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i);
      if (!key?.startsWith('jflove_')) continue;
      const raw = localStorage.getItem(key) as string;
      expect(raw).not.toContain('NEW_TOKEN');
      expect(raw).not.toContain('NEW_REFRESH_TOKEN');
      expect(raw).not.toContain('bob');
      expect(raw).not.toContain('http://b.com:8989');
    }
  });

  it('clearSession 清空凭据但仍保留用户偏好（服务器地址 / 登录有效期）', async () => {
    const session = await import('../../src/utils/session');
    const { getEncryptedItem } = await import('../../src/utils/local-crypto');

    await session.hydrateSecretsFromStorage();
    session.setToken('TOKEN');
    session.setRefreshToken('REFRESH');
    session.saveUserInfo(2, 'carol', 'user');
    session.setServerUrl('http://keep.example.com');
    session.setLocalSessionMaxSeconds(10800);
    await session.flushSessionWrites();

    session.clearSession();

    expect(session.getToken()).toBeNull();
    expect(session.getRefreshToken()).toBeNull();
    expect(session.getPersistedUsername()).toBeNull();
    // 偏好不随登出清除（既有约定保持）
    expect(await getEncryptedItem('jflove_server_url')).toBe('http://keep.example.com');
    // 会话键统一以字符串落盘（与旧 localStorage 原始值一致）
    expect(await getEncryptedItem('jflove_session_max_seconds')).toBe('10800');
  });
});

describe('IndexedDB 不可用：只保留内存态，不落明文', () => {
  it('写入返回内存值，localStorage 不出现任何 jflove_ 明文', async () => {
    uninstallFakeIndexedDB();
    const session = await import('../../src/utils/session');
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});

    await session.hydrateSecretsFromStorage();

    session.setToken('eyJhbGciOiJFUzI1NiJ9.NO_DISK_TOKEN');
    session.setRefreshToken('NO_DISK_REFRESH');
    session.saveUserInfo(1, 'dave', 'user');

    await session.flushSessionWrites();

    // 内存里仍有（本次会话可用）
    expect(session.getToken()).toBe('eyJhbGciOiJFUzI1NiJ9.NO_DISK_TOKEN');
    expect(session.getPersistedUsername()).toBe('dave');

    // 磁盘上没有任何明文 —— 这是本条需求的核心
    expect(localStorage.getItem('jflove_token')).toBeNull();
    expect(localStorage.getItem('jflove_refresh_token')).toBeNull();
    expect(localStorage.getItem('jflove_username')).toBeNull();
    expect(warn).toHaveBeenCalled();
  });
});
