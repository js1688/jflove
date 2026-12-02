import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { useAuthStore } from './stores/auth-store';
import { resyncSession } from './utils/http-client';
import { hydrateSecretsFromStorage } from './utils/session';
import './index.css';

// 用非空断言：异步函数内 TS 无法把 `root` 的收窄带到闭包里
const rootEl = document.getElementById('root');
if (!rootEl) throw new Error('未找到 #root 元素');
const root = rootEl as HTMLElement;

/**
 * 启动引导（认证体系 v2.0，v1.11.0）
 *
 * ⚠ **顺序至关重要**：
 *   1. 先从加密存储解密凭据到内存（`hydrateSecretsFromStorage`）；
 *   2. 再 `initFromStorage()` 恢复登录态 —— 它会调 `getToken()`，
 *      而 `getToken()` 读的是**内存缓存**。
 * 若顺序颠倒，首帧会读到空 token → 误判未登录 → 跳到登录页
 * （用户看到"明明登录过却要重新登录"）。
 *
 * 加密存储是异步的（IndexedDB 取 DEK + ChaCha20 解密），因此整体是 async；
 * 渲染放在它之后，避免用假的未登录态渲染第一帧。
 */
async function bootstrap(): Promise<void> {
  // 解密凭据到内存。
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

  createRoot(root).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}

void bootstrap();
