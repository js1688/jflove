/**
 * 服务端地址历史服务（本地加密存储，v1.11.2）
 *
 * 对标桌面端 src/services/server_history_service.py。
 *
 * ## v1.11.2：从「同步读 localStorage」改为「内存缓存 + 异步加密落盘」
 *
 * 需求 FR-3.2 要求**所有** `jflove_*` 条目都是密文信封。历史地址（
 * `jflove_server_history`）也在这个范围内，但它被 `SettingsPage` 同步读取
 * （`useState(() => serverHistoryService.listHistory())`），不能改成 async。
 * 处理方式与 `utils/session.ts` 一致：
 *   1. 启动时 `hydrateServerHistory()` 解密到内存（由 `session` 预热统一调用）；
 *   2. `listHistory()` 同步读内存；
 *   3. `record()` / `delete()` 同步更新内存 + 异步加密落盘。
 *
 * 未预热时回退读取旧明文（兼容旧数据；加密条目在未预热的同步路径下读不出，
 * 由启动预热覆盖 —— 这条兜底路径只为「迁移前」的旧数据服务）。
 */

import { MAX_SERVER_HISTORY, DEFAULT_SERVER_URL } from '../config/constants';

/** localStorage 键名（`jflove_*` 前缀 ⇒ 由 `local-crypto` 加密） */
export const SERVER_HISTORY_KEY = 'jflove_server_history';

/** 内存缓存；`null` = 尚未预热 */
let _history: string[] | null = null;

/** 待落盘的写入队列（供 `flushServerHistoryWrites` 等待） */
let pendingWrites: Promise<void>[] = [];

/**
 * 启动时预热：解密历史地址到内存。
 *
 * 幂等：已预热则直接返回。由 `session.hydrateSecretsFromStorage()` 调用。
 */
export async function hydrateServerHistory(): Promise<void> {
  if (_history !== null) return;
  try {
    const { getEncryptedItem } = await import('../utils/local-crypto');
    const value = await getEncryptedItem<unknown>(SERVER_HISTORY_KEY);
    _history = Array.isArray(value)
      ? value.filter((v): v is string => typeof v === 'string')
      : [];
  } catch (e) {
    console.warn('[server-history] 历史地址解密失败，按空列表启动：', e);
    _history = [];
  }
}

/**
 * 等待历史地址的加密写入完成。
 *
 * 登录流程 `flushSessionWrites()` 会顺带等待它，避免「刚连接的地址
 * 在刷新页面后消失」。
 */
export async function flushServerHistoryWrites(): Promise<void> {
  while (pendingWrites.length > 0) {
    await Promise.allSettled(pendingWrites.slice());
  }
}

/** 异步加密落盘当前内存快照（失败只告警，不阻断操作） */
function persistHistory(): void {
  const snapshot = (_history ?? []).slice();
  const job = (async () => {
    try {
      const { setEncryptedItem } = await import('../utils/local-crypto');
      const ok = await setEncryptedItem(SERVER_HISTORY_KEY, snapshot);
      if (!ok) {
        console.warn('[server-history] 历史地址未能加密落盘（仅内存态）');
      }
    } catch (e) {
      console.warn('[server-history] 历史地址写入失败（仅内存态）：', e);
    }
  })();
  pendingWrites.push(job);
  void job.finally(() => {
    pendingWrites = pendingWrites.filter((p) => p !== job);
  });
}

/**
 * 清空内存缓存（数据重置 / 测试隔离用）。
 *
 * 调用后 `listHistory()` 会重新从 localStorage 读取（加密条目由
 * `hydrateServerHistory()` 解密，用于应用启动路径）。
 */
export function resetServerHistoryCache(): void {
  _history = null;
}

/**
 * 规范化服务端地址：
 *  - 去除首尾空白与尾部斜杠
 *  - **空串原样返回**：v1.5.0 起空串表示「同源」（请求走相对路径 `/api/...`，
 *    由 nginx / dev proxy 反代到后端）。这能避免跨源 CORS 预检 —— 否则每次
 *    业务调用都会先发一条 `OPTIONS`，服务端收到的 HTTP 条数翻倍
 *  - 未带协议（如 `127.0.0.1:8989`）时自动补全 `http://`，
 *    否则会被当成相对路径发往当前站点（那是"同源"，不是用户想要的地址）
 */
export function normalizeServerUrl(input: string): string {
  let url = input.trim();
  if (!url) return url;
  if (!/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(url)) {
    url = `http://${url}`;
  }
  return url.replace(/\/+$/, '');
}

/** 读取历史列表（内存缓存；未预热时回退旧明文 JSON） */
function listHistoryInternal(): string[] {
  if (_history !== null) return _history;
  // 未预热：仅为兼容「迁移前的旧明文」——旧值是 JSON 数组，可同步解析
  try {
    const raw = localStorage.getItem(SERVER_HISTORY_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      _history = parsed.filter((v): v is string => typeof v === 'string');
      return _history;
    }
  } catch {
    // 加密信封无法同步解密 → 交给启动预热
    return [];
  }
  return [];
}

export const serverHistoryService = {
  /** 获取历史地址列表（最近使用的在前） */
  listHistory(): string[] {
    try {
      return listHistoryInternal().slice();
    } catch {
      return [];
    }
  },

  /** 获取默认地址（历史首项，无历史则兜底） */
  getDefault(): string {
    const history = this.listHistory();
    return history[0] || DEFAULT_SERVER_URL;
  },

  /** 记录成功连接的地址（去重 + 置顶 + 限 10 条）。空串（同源）不入历史 */
  record(url: string): void {
    const normalized = url.replace(/\/+$/, '');
    // 同源模式（空串）没有"地址"可记，也不需要出现在历史列表里
    if (!normalized) return;
    const history = this.listHistory().filter(
      (h) => h.replace(/\/+$/, '') !== normalized,
    );
    history.unshift(normalized);
    if (history.length > MAX_SERVER_HISTORY) {
      history.length = MAX_SERVER_HISTORY;
    }
    _history = history;
    persistHistory();
  },

  /** 删除某条历史记录 */
  delete(url: string): void {
    const normalized = url.replace(/\/+$/, '');
    _history = this.listHistory().filter(
      (h) => h.replace(/\/+$/, '') !== normalized,
    );
    persistHistory();
  },
};
