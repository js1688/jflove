/**
 * 认证状态管理
 *
 * 对标桌面端 session_manager + auth_service 的状态部分。
 */

import { create } from 'zustand';
import {
  getToken,
  getPersistedUsername, getPersistedRole, getPersistedUserId,
  getTokenExpiresAt,
  getRefreshToken,
  getServerUrl, setServerUrl,
  isEncrypted,
  effectiveExpireAt,
  clearSession,
} from '../utils/session';
import { authService } from '../services/auth-service';
import { ensureRenewed } from '../utils/http-client';
import type { AuthResult, LoginStepResult } from '../types/models';
import { serverHistoryService, normalizeServerUrl } from '../services/server-history-service';

interface AuthState {
  // 状态
  isLoggedIn: boolean;
  token: string | null;
  userId: number | null;
  username: string | null;
  role: 'admin' | 'user' | null;
  serverUrl: string;
  isAdmin: boolean;
  isEncrypted: boolean;

  // 初始化（从 localStorage 恢复）
  initFromStorage: () => void;

  // 密钥交换
  keyExchange: (serverUrl: string) => Promise<void>;

  // 登录流程
  /**
   * 登录第一步。
   *
   * 返回 `LoginStepResult`：
   *   - `status='ok'` → 已完成，store 已置为已登录
   *   - 其他 → 需要页面继续走 TOTP 流程（store 此时仍未登录）
   */
  login: (username: string, password: string) => Promise<LoginStepResult>;

  /** 登录第二步：提交 TOTP 验证码 */
  verifyTotp: (challengeToken: string, code: string) => Promise<void>;

  /**
   * 登录第二步（另一分支）：完成 TOTP 首次配置。
   *
   * 返回恢复码 + 待应用的登录结果；**不切换登录态**（需用户先保存恢复码）。
   */
  confirmTotpSetup: (
    challengeToken: string,
    code: string,
  ) => Promise<{ recoveryCodes: string[]; auth: AuthResult }>;

  /** 用户在「我已保存恢复码」后调用：应用登录结果并进入系统 */
  applyAuthResult: (result: AuthResult) => Promise<void>;

  // 登出
  logout: () => Promise<void>;

  // 检查 token 是否过期
  isTokenExpired: () => boolean;
}

export const useAuthStore = create<AuthState>((set) => ({
  isLoggedIn: false,
  token: null,
  userId: null,
  username: null,
  role: null,
  serverUrl: getServerUrl(),
  isAdmin: false,
  isEncrypted: false,

  initFromStorage: () => {
    // v1.11.2：服务端地址等偏好改为「内存缓存 + 加密落盘」，
    // 模块初始化时缓存还是空的（预热发生在 main.tsx）。因此这里**总是**
    // 重新读一次缓存，保证未登录状态下也能显示用户上次填写的地址。
    set({ serverUrl: getServerUrl() });

    const token = getToken();
    const username = getPersistedUsername();
    const role = getPersistedRole();
    const userId = getPersistedUserId();

    if (token && username && role && userId) {
      set({
        isLoggedIn: true,
        token,
        username,
        role,
        userId,
        isAdmin: role === 'admin',
        serverUrl: getServerUrl(),
        isEncrypted: false, // session_key 不持久化，需要重新密钥交换
      });
    }
  },

  keyExchange: async (serverUrl: string) => {
    // 规范化地址（补全 http://、去尾部斜杠），避免相对路径请求
    const normalized = normalizeServerUrl(serverUrl);
    setServerUrl(normalized);
    await authService.keyExchange(normalized);
    serverHistoryService.record(normalized);
    set({
      serverUrl: normalized,
      isEncrypted: true,
    });
  },

  login: async (username, password) => {
    const result = await authService.login(username, password);

    // 认证体系 v2.0：可能是两步登录的中间态，此时**不能**置为已登录
    const step = result as LoginStepResult;
    if (step.status && step.status !== 'ok') {
      return step;
    }

    const auth = result as AuthResult;
    set({
      isLoggedIn: true,
      token: auth.token,
      userId: auth.user_id,
      username: auth.username,
      role: auth.role,
      isAdmin: auth.role === 'admin',
      isEncrypted: isEncrypted(),
    });
    return { status: 'ok' } as LoginStepResult;
  },

  verifyTotp: async (challengeToken, code) => {
    const result = await authService.verifyTotp(challengeToken, code);
    set({
      isLoggedIn: true,
      token: result.token,
      userId: result.user_id,
      username: result.username,
      role: result.role,
      isAdmin: result.role === 'admin',
      isEncrypted: isEncrypted(),
    });
  },

  confirmTotpSetup: async (challengeToken, code) => {
    // ⚠ 这里**不置登录态**：恢复码只返回这一次，必须先让用户看到并保存。
    // 历史坑：原先在此直接 set({isLoggedIn:true})，而页面负责展示恢复码；
    // React 会在同一批处理里先用「已登录」触发路由跳转的 effect，
    // 恢复码界面还没来得及渲染就被换掉了（实测恢复码永远看不到 → 忘记 TOTP 即锁死）。
    const result = await authService.confirmTotpSetup(challengeToken, code);
    return {
      recoveryCodes: result.recovery_codes ?? [],
      auth: {
        token: result.token,
        user_id: result.user_id,
        username: result.username,
        role: result.role,
        expires_in: result.expires_in,
        refresh_token: result.refresh_token,
      } as AuthResult,
    };
  },

  /** 把一次登录结果应用为已登录状态（供 TOTP 配置确认后使用） */
  applyAuthResult: async (result) => {
    // await：确保凭据已加密落盘，再让调用方跳转
    await authService.persistAuth(result);
    set({
      isLoggedIn: true,
      token: result.token,
      userId: result.user_id,
      username: result.username,
      role: result.role,
      isAdmin: result.role === 'admin',
      isEncrypted: isEncrypted(),
    });
  },

  logout: async () => {
    await authService.logout();
    set({
      isLoggedIn: false,
      token: null,
      userId: null,
      username: null,
      role: null,
      isAdmin: false,
      isEncrypted: false,
    });
  },

  isTokenExpired: () => {
    const tokenExpiresAt = getTokenExpiresAt();
    const effective = effectiveExpireAt(tokenExpiresAt);
    if (effective && Date.now() / 1000 >= effective) {
      // v1.11.3：只要还有 refresh token，**不要**在这里清会话。
      // 旧实现到点 clearSession() 会把 30 天滚动的 refresh token 一并删掉，
      // 空闲超过 1 小时再刷新页面就被迫重登（与服务端滚动续期口径冲突）。
      // 这里先触发一次续约；请求链路的 401 兜底还会再试一次。
      if (getRefreshToken()) {
        void ensureRenewed().catch(() => undefined);
        return false;
      }
      // 没有 refresh token：确实无法续约，按过期处理
      clearSession();
      set({
        isLoggedIn: false,
        token: null,
        userId: null,
        username: null,
        role: null,
        isAdmin: false,
        isEncrypted: false,
      });
      return true;
    }
    return false;
  },
}));
