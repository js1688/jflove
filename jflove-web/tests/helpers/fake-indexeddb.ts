/**
 * 极简内存版 IndexedDB（测试替身）
 *
 * 只覆盖 `src/utils/local-crypto.ts` 用到的 API：
 *   `indexedDB.open(name, version)` / `db.objectStoreNames.contains` /
 *   `db.createObjectStore` / `db.transaction(name, mode)` /
 *   `store.get(key)` / `store.put(value, key)` / `tx.oncomplete`。
 *
 * 为什么需要：jsdom **不提供 IndexedDB**，而 v1.11.2 的验收要求
 * 「localStorage 中所有 `jflove_*` 值都是加密信封」「旧明文写入后 hydrate 变信封」——
 * 这些路径必须先成功取到 DEK。没有替身就只能测纯加密函数，
 * 测不到「键级落盘」这一段（而缺陷恰好最可能出现在那里）。
 *
 * 真机验证仍由浏览器跑（脚本 `scripts/verify/web_shot.mjs` 与人工验证）。
 */

type Handler = (() => void) | null;

interface FakePlaceholder {
  [key: string]: unknown;
}

/** 每个库（DB 名）→ 每个 objectStore → 键值 */
const databases = new Map<string, Map<string, Map<string, unknown>>>();

function schedule(fn: () => void): void {
  // 生产 IndexedDB 的回调是异步的；用微任务保持一致语义
  queueMicrotask(fn);
}

function createRequest(): FakePlaceholder {
  return {
    result: undefined,
    error: null,
    onupgradeneeded: null as Handler,
    onsuccess: null as Handler,
    onerror: null as Handler,
  };
}

function makeDatabase(name: string): FakePlaceholder {
  if (!databases.has(name)) databases.set(name, new Map());
  const stores = databases.get(name) as Map<string, Map<string, unknown>>;

  const db: FakePlaceholder = {
    objectStoreNames: {
      contains: (storeName: string) => stores.has(storeName),
    },
    createObjectStore: (storeName: string) => {
      if (!stores.has(storeName)) stores.set(storeName, new Map());
      return { name: storeName };
    },
    transaction: (storeName: string) => {
      if (!stores.has(storeName)) stores.set(storeName, new Map());
      const store = stores.get(storeName) as Map<string, unknown>;

      const tx: FakePlaceholder = {
        oncomplete: null as Handler,
        onerror: null as Handler,
        error: null,
        objectStore: () => ({
          get: (key: string) => {
            const req = createRequest();
            schedule(() => {
              req.result = store.get(key);
              (req.onsuccess as Handler)?.();
            });
            return req;
          },
          put: (value: unknown, key: string) => {
            const req = createRequest();
            schedule(() => {
              store.set(key, value);
              req.result = key;
              (req.onsuccess as Handler)?.();
              // writeDek 依靠 tx.oncomplete 判断写入完成
              (tx.oncomplete as Handler)?.();
            });
            return req;
          },
        }),
      };
      return tx;
    },
  };
  return db;
}

/** 工厂对象（仅实现 open） */
const fakeFactory = {
  open: (name: string) => {
    const req = createRequest();
    const stores = databases.get(name);
    const needsUpgrade = !stores;

    schedule(() => {
      const db = makeDatabase(name);
      // 先赋值 result：local-crypto 会在 onupgradeneeded 里读 `req.result`
      req.result = db;
      // 首次打开触发建表；再次打开（同版本）不再触发，避免把已有 DEK 清空
      if (needsUpgrade) (req.onupgradeneeded as Handler)?.();
      (req.onsuccess as Handler)?.();
    });
    return req;
  },
};

/** 安装替身（覆盖全局 indexedDB） */
export function installFakeIndexedDB(): void {
  (globalThis as unknown as { indexedDB: unknown }).indexedDB = fakeFactory;
}

/** 卸载替身（模拟「隐私模式 / IndexedDB 不可用」） */
export function uninstallFakeIndexedDB(): void {
  (globalThis as unknown as { indexedDB: unknown }).indexedDB = undefined;
}

/** 清空所有库（每个用例前调用，隔离 DEK） */
export function resetFakeIndexedDB(): void {
  databases.clear();
}
