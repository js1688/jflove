import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { useAuthStore } from './stores/auth-store';
import { isBridgeReady, onBridgeEvent } from './utils/desktop-bridge';
import type { SessionView } from './services/auth-service';
import './index.css';

const rootElement = document.getElementById('root');
if (!rootElement) throw new Error('未找到 #root 元素');
const root: HTMLElement = rootElement;

/**
 * 会话同步（v1.11.3）。
 *
 * 桌面端的令牌续约发生在 Python 侧，渲染层拿到的 `expires_at` 只是快照。
 * 若不在续约后刷新，界面会在登录 1 小时后误判"会话结束"并触发登出
 * （还会把服务端 30 天的 refresh token 一起吊销）。这里做两件事：
 *   1. 订阅 Python 的 `auth.session_changed`（续约成功时推送）；
 *   2. 每 60 秒调用一次 `auth.keepalive`，让 Python 在到期前主动续约。
 */
function startSessionSync(): void {
  if (!isBridgeReady()) return;

  onBridgeEvent('auth.session_changed', (payload) => {
    useAuthStore.getState().applySession(payload as SessionView);
  });

  const tick = (): void => {
    void useAuthStore.getState().keepalive().catch(() => {
      // 网络抖动不登出：真正失效由 Python 侧判定并通过快照反馈
    });
  };
  tick();
  window.setInterval(tick, 60_000);
}

/**
 * 启动引导（桌面端与 Web 端的差异点）
 *
 * Web 端：同步读 localStorage 恢复登录态 → 立即渲染 → 再异步补密钥交换，
 * 因此会先闪一下登录页再跳走。
 *
 * 桌面端：**先问 Python 有没有可恢复的会话**（`auth_service.try_restore_session()`
 * 会读 `%APPDATA%\JFLove\storage\session.json` 并顺手重建 ECDH 会话），
 * 拿到结果再挂载 React —— 免登录启动时不会闪登录页。
 *
 * 桥不可用（例如页面被浏览器直接打开）时不阻塞渲染，按未登录处理，
 * 登录页会给出明确提示。
 */
async function bootstrap(): Promise<void> {
  try {
    await useAuthStore.getState().bootstrap();
  } catch (e) {
    console.warn('[jflove] 启动引导失败，将按未登录状态渲染：', e);
  }

  startSessionSync();

  createRoot(root).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}

void bootstrap();
