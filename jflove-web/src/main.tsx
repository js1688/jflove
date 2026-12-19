import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { useAuthStore } from './stores/auth-store';
import { hydrateSettingsFromStorage } from './stores/settings-store';
import { ensureRenewed, resyncSession } from './utils/http-client';
import { authService } from './services/auth-service';
import { shouldRenew } from './utils/token-manager';
import { getKeyExchangeTime, hydrateSecretsFromStorage } from './utils/session';
import './index.css';

// 用非空断言：异步函数内 TS 无法把 `root` 的收窄带到闭包里
const rootEl = document.getElementById('root');
if (!rootEl) throw new Error('未找到 #root 元素');
const root = rootEl as HTMLElement;

/**
 * 启动引导（认证体系 v2.0，v1.11.0；v1.11.2 扩为「全量预热 + 旧明文迁移」）
 *
 * ⚠ **顺序至关重要**：
 *   1. 先 `await hydrateSecretsFromStorage()` —— 它做两件事：
 *      ① 把旧明文 `jflove_*` 条目迁移成加密信封（幂等，见 local-crypto
 *      `migrateLocalStorage()`）；② 解密**全部**会话键（token / refresh /
 *      用户名 / 角色 / 用户 ID / 服务器地址 / 过期时间 / 登录有效期 /
 *      笔记目录）与服务器地址历史到内存缓存。
 *   2. 再 `initFromStorage()` 恢复登录态 —— 它调 `getToken()` 等同步 getter，
 *      读的是**内存缓存**；顺序颠倒会误判未登录、跳到登录页。
 *   3. 密码等其他偏好 store（settings-store）的初值也在模块加载时取过，
 *      这里回填一次真实值。
 *
 * 加密存储是异步的（IndexedDB 取 DEK + ChaCha20 解密），因此整体是 async；
 * 渲染放在它之后，避免用假的未登录态渲染第一帧。
 */
/**
 * 会话心跳（v1.11.3）。
 *
 * 浏览器里续约原本只发生在「发请求前」（http-client 的 shouldRenew）。
 * 页面空闲超过 1 小时时没有任何请求，refresh token 不会被用掉，
 * 路由守卫/刷新页面会先看到过期的 access 快照。
 * 这里每 60 秒检查一次，临近过期就主动续约（与桌面端 Python 心跳同口径）。
 */
function startSessionKeepalive(): void {
  const tick = (): void => {
    if (!useAuthStore.getState().isLoggedIn) return;
    // v1.12.0：服务端 session_key 有 24h TTL，提前到 20h 静默刷新 ECDH 会话密钥
    const exchangedAt = getKeyExchangeTime();
    if (exchangedAt && Date.now() / 1000 - exchangedAt >= 20 * 3600) {
      // 审查 M1：必须走 refresh=true + 旧会话 proof（旧 session_key 立即失效），
      // 不能用普通 key-exchange（旧会话会残留到 24h TTL）。
      void authService.refreshSessionKey().catch((e) => {
        console.warn('[session] 心跳刷新会话密钥失败：', e);
      });
    }
    if (!shouldRenew()) return;
    void ensureRenewed().catch((e) => {
      // 网络抖动不登出；真正失效由 401 处理链决定
      console.warn('[session] 心跳续约失败：', e);
    });
  };
  tick();
  window.setInterval(tick, 60_000);
}

async function bootstrap(): Promise<void> {
  // 解密凭据到内存（含旧明文迁移）。
  // ⚠ **不要**在这里 `.catch(() => {})` 静默吞掉异常 —— 那会让
  // 「加密改造导致登录态恢复失败」完全无声（用户只看到要重新登录，
  // 开发者也拿不到任何线索）。失败时明确告警，但仍继续启动
  // （用户可用密码重新登录，不至于整站打不开）。
  try {
    await hydrateSecretsFromStorage();
  } catch (e) {
    console.error('[session] 凭据解密失败，将按未登录启动：', e);
  }

  // 从存储恢复登录态（token / 用户信息；session_key 不持久化，
  // 需要重新密钥交换，由 http-client 在 401 时自动触发）
  useAuthStore.getState().initFromStorage();
  // 回填设置项（笔记目录 / 登录有效期）—— 它们的初值是在预热前取的
  hydrateSettingsFromStorage();

  // 免登录恢复后预建立加密会话（session_key 不持久化）。
  // 复用 http-client 的单飞 resyncSession，与请求时的惰性建立共用同一锁，
  // 避免并发触发两次密钥交换导致会话冲突。
  if (useAuthStore.getState().isLoggedIn) {
    resyncSession().catch((e) => {
      // ⚠ 不要静默：恢复会话密钥失败的原因必须可见（否则表现为"刷新就掉登录"）
      console.error('[session] 启动时恢复加密会话失败，将需要重新登录：', e);
      useAuthStore.getState().logout();
    });
  }

  startSessionKeepalive();

  createRoot(root).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}

void bootstrap();
