/**
 * 用户管理服务（admin only + v1.11.2 自助账号安全）
 *
 * 对标桌面端 src/services/user_service.py。
 * 接口路径与后端 user_controller.py 保持一致：
 *   - GET/POST  /api/v1/users                     列表 / 创建
 *   - DELETE    /api/v1/users/{user_id}           删除
 *   - PUT       /api/v1/users/{user_id}/password  修改密码（body: password）
 *   - PUT       /api/v1/users/{user_id}/enabled   启用/禁用（body: enabled）
 *
 * v1.11.2 新增（认证体系 v2.0 自助 / 管理接口，见设计文档 v1.11.2 §2.2）：
 *   - POST /api/v1/users/me/password              自助改密（验原密码）
 *   - GET  /api/v1/users/me/totp                  自身 TOTP 状态
 *   - POST /api/v1/users/me/totp/setup            自助开启（第一步）
 *   - POST /api/v1/users/me/totp/confirm          自助开启（第二步）
 *   - POST /api/v1/users/me/totp/reset            自助重置（验密码）
 *   - PUT  /api/v1/users/{id}/totp/required       管理员强制开关
 *   - POST /api/v1/users/{id}/totp/reset          管理员重置他人
 *
 * 注：http-client.get 内部用「加密信封放进 URL query」发送（浏览器禁止 GET body）。
 * token 由 http-client 自动注入请求体，调用方无需传。
 */

import { httpClient } from '../utils/http-client';
import type {
  AdminTotpResetResult,
  TotpSetupBegin,
  TotpSetupConfirm,
  TotpStatus,
  User,
} from '../types/models';

export const userService = {
  /** 获取用户列表（v1.11.2：每项含 totp_enabled / totp_required / totp_confirmed_at） */
  async listUsers(): Promise<User[]> {
    const resp = await httpClient.get<{ users: User[] }>('/api/v1/users');
    return resp.users;
  },

  /** 创建用户 */
  async createUser(username: string, password: string): Promise<void> {
    await httpClient.post('/api/v1/users', {
      username,
      password,
    });
  },

  /** 修改用户密码（管理员改他人） */
  async changePassword(userId: number, newPassword: string): Promise<void> {
    await httpClient.put(`/api/v1/users/${userId}/password`, {
      password: newPassword,
    });
  },

  /** 删除用户 */
  async deleteUser(userId: number): Promise<void> {
    await httpClient.delete(`/api/v1/users/${userId}`);
  },

  /** 启用/禁用用户 */
  async setEnabled(userId: number, enabled: boolean): Promise<void> {
    await httpClient.put(`/api/v1/users/${userId}/enabled`, {
      enabled,
    });
  },

  // ── v1.11.2 自助账号安全 ──

  /**
   * 修改自己的密码（必须提供原密码，防会话劫持后改密锁死账号）。
   *
   * 成功后服务端吊销该账号全部令牌 ⇒ 调用方应清本地会话并回登录页。
   */
  async changeOwnPassword(oldPassword: string, newPassword: string): Promise<void> {
    await httpClient.post('/api/v1/users/me/password', {
      old_password: oldPassword,
      new_password: newPassword,
    });
  },

  /** 查询自己的两步验证状态 */
  async getMyTotpStatus(): Promise<TotpStatus> {
    return httpClient.get<TotpStatus>('/api/v1/users/me/totp');
  },

  /** 开启两步验证第一步：获取 Base32 密钥 + otpauth URI + 配置令牌 */
  async beginTotpSetup(): Promise<TotpSetupBegin> {
    return httpClient.post<TotpSetupBegin>('/api/v1/users/me/totp/setup');
  },

  /**
   * 开启两步验证第二步：提交验证码完成配置。
   *
   * 响应带 `recovery_codes`（**只返回这一次**），必须引导用户保存。
   */
  async confirmTotpSetup(challengeToken: string, code: string): Promise<TotpSetupConfirm> {
    return httpClient.post<TotpSetupConfirm>('/api/v1/users/me/totp/confirm', {
      challenge_token: challengeToken,
      code,
    });
  },

  /**
   * 重置自己的两步验证（必须提供当前密码）。
   *
   * 重置后本账号全部令牌立即失效 ⇒ 调用方应清本地会话并回登录页。
   */
  async resetMyTotp(password: string): Promise<void> {
    await httpClient.post('/api/v1/users/me/totp/reset', { password });
  },

  // ── v1.11.2 管理员 TOTP 管控 ──

  /** 强制/取消强制某个普通用户启用两步验证（管理员不可被设置） */
  async setUserTotpRequired(userId: number, required: boolean): Promise<void> {
    await httpClient.put(`/api/v1/users/${userId}/totp/required`, { required });
  },

  /** 管理员重置目标用户的 TOTP（会使其全部设备下线） */
  async resetUserTotp(userId: number): Promise<AdminTotpResetResult> {
    return httpClient.post<AdminTotpResetResult>(`/api/v1/users/${userId}/totp/reset`);
  },
};
