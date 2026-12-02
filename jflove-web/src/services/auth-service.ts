/**
 * 认证服务
 *
 * 对标桌面端 src/services/auth_service.py。
 * 密钥交换 / 管理员检测 / 初始化管理员 / 登录 / 登出 / 静默续约。
 */

import { httpClient } from '../utils/http-client';
import {
  generateKeyPair, deriveSessionKey,
} from '../utils/crypto';
import {
  setSessionKey, setSessionId, setKeyExchangeTime,
  setServerUrl, setToken, saveUserInfo,
  setTokenExpiresAt, clearSession, getLocalSessionMaxSeconds,
  setRefreshToken, flushSessionWrites,
} from '../utils/session';
import { resetTokenManager } from '../utils/token-manager';
import type {
  KeyExchangeResponse,
  AdminExistsResponse,
  AuthResult,
  LoginStepResult,
  TotpSetupResult,
} from '../types/models';
export const authService = {
  /**
   * 执行 X25519 密钥交换。
   * 生成临时密钥对 → 发送公钥到服务端 → ECDH + HKDF 派生 session_key。
   */
  async keyExchange(serverUrl?: string): Promise<void> {
    if (serverUrl) setServerUrl(serverUrl);

    const { publicKeyB64, privateKey } = await generateKeyPair();

    const resp = await httpClient.postPlain<KeyExchangeResponse>(
      '/api/v1/auth/key-exchange',
      { client_public_key: publicKeyB64 },
    );

    const sessionKey = await deriveSessionKey(privateKey, resp.server_public_key);

    setSessionKey(sessionKey);
    setSessionId(resp.session_id);
    setKeyExchangeTime(Date.now() / 1000);
  },

  /** 检查服务端是否已有管理员 */
  async adminExists(): Promise<boolean> {
    const resp = await httpClient.getPlain<AdminExistsResponse>(
      '/api/v1/auth/admin-exists',
    );
    return resp.exists;
  },

  /** 初始化管理员账号 */
  async initAdmin(username: string, password: string): Promise<void> {
    await httpClient.post('/api/v1/auth/init-admin', {
      username,
      password,
    });
  },

  /** 用户登录 */
  async login(
    username: string,
    password: string,
    localMaxSeconds?: number,
  ): Promise<AuthResult | LoginStepResult> {
    const body: Record<string, unknown> = {
      username,
      password,
    };

    const maxSec = localMaxSeconds ?? getLocalSessionMaxSeconds();
    if (maxSec) {
      body.requested_ttl_seconds = maxSec;
    }

    const result = await httpClient.post<LoginStepResult>(
      '/api/v1/auth/login',
      body,
    );

    // 认证体系 v2.0：登录可能是两步的，这里只处理「直接成功」分支；
    // 需要 TOTP 的分支由调用方（LoginPage）根据 status 决定下一步。
    if (result.status && result.status !== 'ok') {
      return result as unknown as AuthResult;
    }

    await this.persistAuth(result as AuthResult);
    return result as AuthResult;
  },

  /**
   * 第二步：提交 TOTP 验证码完成登录。
   *
   * @param challengeToken 第一步返回的中间态令牌
   * @param code 6 位验证码（或恢复码 XXXX-XXXX）
   * @param localMaxSeconds 可选的有效期请求
   */
  async verifyTotp(
    challengeToken: string,
    code: string,
    localMaxSeconds?: number,
  ): Promise<AuthResult> {
    const body: Record<string, unknown> = {
      challenge_token: challengeToken,
      code,
    };
    const maxSec = localMaxSeconds ?? getLocalSessionMaxSeconds();
    if (maxSec) body.requested_ttl_seconds = maxSec;

    const result = await httpClient.post<AuthResult>(
      '/api/v1/auth/totp/verify',
      body,
    );
    await this.persistAuth(result);
    return result;
  },

  /**
   * 第二步（另一分支）：完成 TOTP 首次配置。
   *
   * 用户把 secret / provisioning_uri 导入认证器后，提交一次验证码确认。
   * 响应附带 `recovery_codes` —— **只返回这一次**，必须提示用户保存。
   */
  async confirmTotpSetup(
    challengeToken: string,
    code: string,
    localMaxSeconds?: number,
  ): Promise<TotpSetupResult> {
    const body: Record<string, unknown> = {
      challenge_token: challengeToken,
      code,
    };
    const maxSec = localMaxSeconds ?? getLocalSessionMaxSeconds();
    if (maxSec) body.requested_ttl_seconds = maxSec;

    const result = await httpClient.post<TotpSetupResult>(
      '/api/v1/auth/totp/setup',
      body,
    );
    // 注意：这里**不**调用 persistAuth。
    // 首次配置 TOTP 会下发一次性恢复码，必须先让用户看到并保存，
    // 再由调用方（LoginPage）在用户确认后调用 persistAuth 并进入系统。
    return result;
  },

  /**
   * 统一持久化登录结果（token / refresh token / 用户信息 / 过期时间）。
   *
   * v1.11.0：凭据改为**加密落盘**（异步）。这里 await 写入完成，
   * 避免用户在「登录成功但还没写完」的窗口内刷新页面导致登录态丢失。
   */
  async persistAuth(result: AuthResult): Promise<void> {
    setToken(result.token);
    // v1.11.0：refresh token 用于无感续约，必须一起持久化
    if (result.refresh_token) {
      setRefreshToken(result.refresh_token);
    }
    saveUserInfo(result.user_id, result.username, result.role);
    // 服务端返回 expires_in（秒），转换为绝对时间戳
    const expiresAt = (Date.now() / 1000) + (result.expires_in || 3600);
    setTokenExpiresAt(expiresAt);
    // 等待加密落盘完成再返回（调用方 await 后才会跳转）
    await flushSessionWrites();

    // v1.11.0：把本地 DEK 同步到服务端（供换浏览器/换设备恢复）。
    // 失败不阻断登录 —— 本机 IndexedDB 里仍有副本，本地解密照常。
    void this.syncDekWithServer();
  },

  /**
   * 把本地 DEK 同步到服务端（若服务端还没有）。
   *
   * 设计意图：DEK 平时只存 IndexedDB；同步一份（服务端用主密钥包裹）
   * 是为了「换浏览器/清空站点数据后仍能解密旧配置备份」。
   *
   * 为什么用 `void`（不 await）：这是登录后的增强动作，让用户先进入系统；
   * 失败只影响换机恢复能力，不影响本次登录。
   */
  async syncDekWithServer(): Promise<void> {
    try {
      const { getOrCreateDek, dekToBase64, saveDekFromServer } = await import(
        '../utils/local-crypto'
      );
      const existing = await httpClient.get<{
        has_dek: boolean; dek?: string | null; decrypt_failed?: boolean;
      }>('/api/v1/users/me/dek');

      // ① 服务端有可用 DEK → **取回**（换浏览器/清空站点数据后的恢复路径）
      if (existing?.has_dek && existing.dek) {
        await saveDekFromServer(existing.dek);
        return;
      }

      // ② 服务端有包裹值但解不开（主密钥换过）→ 明确告警，不静默覆盖
      if (existing?.decrypt_failed) {
        console.warn(
          '[auth] 服务端 DEK 无法解包（主密钥可能已更换），'
          + '本地配置备份将无法解密；如需重置请由用户确认后操作。',
        );
        return;
      }

      // ③ 服务端还没有 → 上传本地 DEK（首次在本机登录）
      const dek = await getOrCreateDek();
      await httpClient.post('/api/v1/users/me/dek', { dek: dekToBase64(dek) });
    } catch (e) {
      // 不阻断登录；留痕便于排查（禁止静默吞掉）
      console.warn('[auth] DEK 与服务端同步失败（不影响本次登录）：', e);
    }
  },

  /** 登出 */
  async logout(): Promise<void> {
    // v1.11.0：后端已提供 logout 接口，先尽力通知服务端清理会话密钥，
    // 再清本地状态。网络失败不影响本地登出（用户意图是「我要退出」）。
    try {
      await httpClient.post('/api/v1/auth/logout', {});
    } catch {
      // 忽略：服务端可能已不可达，本地清理照常进行
    }
    resetTokenManager();
    clearSession();
  },

  /**
   * 静默续约（仅重新密钥交换，不动 JWT token）。
   * 由 http-client 在 401 时自动调用。
   */
  async resyncSession(): Promise<void> {
    const { publicKeyB64, privateKey } = await generateKeyPair();

    const resp = await httpClient.postPlain<KeyExchangeResponse>(
      '/api/v1/auth/key-exchange',
      { client_public_key: publicKeyB64 },
    );

    const sessionKey = await deriveSessionKey(privateKey, resp.server_public_key);

    setSessionKey(sessionKey);
    setSessionId(resp.session_id);
    setKeyExchangeTime(Date.now() / 1000);
  },

  /** 刷新会话密钥（用户手动触发，原 session_key 立即失效） */
  async refreshSessionKey(): Promise<void> {
    await this.resyncSession();
  },
};
