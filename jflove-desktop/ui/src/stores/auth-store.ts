/**
 * 认证状态管理（桌面端）
 *
 * 与 Web 端 `jflove-web/src/stores/auth-store.ts` 的差异：
 *   - **没有 `token` 字段** —— 令牌只在 Python 侧。这不是疏漏：若将来有页面
 *     误以为能读到 JWT，TypeScript 会直接编译报错，而不是静默拿到 null；
 *   - `initFromStorage()`（同步读 localStorage）改为 `bootstrap()`（异步问 Python），
 *     因为权威会话在 Python，桌面端还支持真正的"免登录恢复"；
 *   - `isEncrypted` 由 Python 报告的 `session_ready` 决定。
 */

import { create } from 'zustand';
import {
  authService, isLoginStep,
  type LoginStep, type SessionView,
} from '../services/auth-service';
import { loadServerHistory, serverHistoryService } from '../services/server-history-service';
import {
  effectiveExpireAt,
  getAuthSnapshot,
  getTokenExpiresAt,
  setAuthSnapshot,
} from '../utils/session';

type Role = 'admin' | 'user';

interface AuthState {
  // 状态
  isLoggedIn: boolean;
  userId: number | null;
  username: string | null;
  role: Role | null;
  serverUrl: string;
  isAdmin: boolean;
  isEncrypted: boolean;
  /** Access Token 过期时间（Unix 秒）；随心跳续约更新 */
  expiresAt: number | null;
  /** 启动引导（恢复会话 + 加载地址历史）是否完成 */
  bootstrapped: boolean;

  // 启动引导
  bootstrap: () => Promise<void>;

  // 密钥交换
  keyExchange: (serverUrl: string) => Promise<void>;

  // 登录 / 登出
  /**
   * 登录第一步。
   *
   * 返回两步验证中间态时，store **不**置为已登录，由页面继续引导。
   */
  login: (username: string, password: string) => Promise<LoginStep | null>;

  /** 会话心跳：让 Python 侧续约，并把新快照同步到渲染层 */
  keepalive: () => Promise<void>;

  /** 登录第二步：提交 TOTP 验证码 */
  totpVerify: (challengeToken: string, code: string) => Promise<void>;

  /** 登录第二步（另一分支）：完成 TOTP 配置，返回一次性恢复码 */
  /**
   * 登录第二步（另一分支）：完成 TOTP 首次配置。
   *
   * 返回恢复码与会话快照，但**不立即切换登录态** ——
   * 恢复码只此一次，必须先让用户看到并保存（否则忘记 TOTP 即永久锁死）。
   * 用户确认后由页面调用 `applySession(view)` 进入系统。
   */
  totpSetup: (
    challengeToken: string, code: string,
  ) => Promise<{ recoveryCodes: string[]; view: SessionView }>;

  /** 应用一次会话快照为已登录状态（供 TOTP 配置确认后使用） */
  applySession: (view: SessionView) => void;
  logout: () => Promise<void>;

  // 检查会话是否过期
  isTokenExpired: () => boolean;
}

/** 把 Python 的会话快照映射成 store 状态（并同步缓存到 session 模块） */
function applySessionView(view: SessionView): Partial<AuthState> {
  const snap = setAuthSnapshot({
    loggedIn: Boolean(view.logged_in),
    username: view.username || '',
    role: view.role || '',
    userId: view.user_id ?? null,
    isAdmin: Boolean(view.is_admin),
    serverUrl: view.server_url || getAuthSnapshot().serverUrl,
    sessionReady: Boolean(view.session_ready),
    expiresAt: view.expires_at ? Number(view.expires_at) : null,
    sessionId: view.session_id || '',
    keyExchangeTime: Number(view.key_exchange_time || 0),
  });
  return {
    isLoggedIn: snap.loggedIn,
    expiresAt: snap.expiresAt,
    userId: snap.userId,
    username: snap.username || null,
    role: snap.role ? (snap.role as Role) : null,
    serverUrl: snap.serverUrl,
    isAdmin: snap.isAdmin,
    isEncrypted: snap.sessionReady,
  };
}

const LOGGED_OUT: Partial<AuthState> = {
  isLoggedIn: false,
  userId: null,
  username: null,
  role: null,
  isAdmin: false,
  isEncrypted: false,
  expiresAt: null,
};

export const useAuthStore = create<AuthState>((set) => ({
  isLoggedIn: false,
  userId: null,
  username: null,
  role: null,
  serverUrl: '',
  isAdmin: false,
  isEncrypted: false,
  expiresAt: null,
  bootstrapped: false,

  bootstrap: async () => {
    // ① 地址历史（纯本地文件，不出网）
    await loadServerHistory();
    set({ serverUrl: serverHistoryService.getDefault() });

    // ② 问 Python：有没有可恢复的会话（有则它已顺手完成 ECDH）
    try {
      const view = await authService.restore();
      set({ ...applySessionView(view), bootstrapped: true });
      if (view.restore_error) {
        // 服务端不可达等：按未登录处理，登录页会展示地址输入
        set({ ...LOGGED_OUT, bootstrapped: true });
      }
    } catch {
      set({ ...LOGGED_OUT, bootstrapped: true });
    }
  },

  keyExchange: async (serverUrl: string) => {
    const view = await authService.keyExchange(serverUrl);
    set(applySessionView(view));
    // 只有连接成功才记录地址（与 Web 端一致）
    if (view.server_url) {
      serverHistoryService.record(view.server_url);
    }
  },

  login: async (username, password) => {
    // 登录由 Python 服务层完成（它会写 session_manager + session.json），
    // 返回值本身就是会话快照，不需要再问一次 session()
    const result = await authService.login(username, password);

    // v1.11.0 认证体系 v2.0：两步验证中间态 —— **不是**错误，也不是已登录
    if (isLoginStep(result)) {
      return result;
    }
    set(applySessionView(result));
    return null;
  },

  totpVerify: async (challengeToken, code) => {
    const view = await authService.totpVerify(challengeToken, code);
    set(applySessionView(view));
  },

  totpSetup: async (challengeToken, code) => {
    const view = await authService.totpSetup(challengeToken, code);
    // ⚠ 不在此 set 登录态：恢复码必须先展示。
    // 历史坑：原实现在此直接置登录，页面 effect 立刻跳走，
    // 恢复码永远看不到（实测桌面端/Web 端同病）。
    return { recoveryCodes: view.recovery_codes ?? [], view };
  },

  applySession: (view) => {
    set(applySessionView(view));
  },

  logout: async () => {
    try {
      const view = await authService.logout();
      set(applySessionView(view));
    } catch {
      // 即使 Python 侧清理失败，也要把渲染态退回登录页
      set({ ...LOGGED_OUT });
    }
  },

  isTokenExpired: () => {
    // v1.11.3：只做判定，**不再据此登出**。
    //
    // 旧实现会在快照到期时 set(LOGGED_OUT) 并调用 authService.logout()，
    // 而桌面端的续约发生在 Python 侧、渲染层快照可能滞后 —— 于是
    // "Access Token 还差 9 分钟才过期、refresh token 还能用 30 天" 的情况下
    // 也会被强制登出，服务端还会把那枚 refresh token 一起吊销。
    // 现在由 `keepalive` 定时续约 + 桥事件刷新快照；真正失效由 Python 判定。
    const effective = effectiveExpireAt(getTokenExpiresAt());
    return Boolean(effective) && Date.now() / 1000 >= (effective as number);
  },

  keepalive: async () => {
    const view = await authService.keepalive();
    set(applySessionView(view));
  },
}));
