/**
 * 用户管理服务（admin only）
 *
 * 对标桌面端 src/services/user_service.py。
 * 接口路径与后端 user_controller.py 保持一致：
 *   - GET/POST  /api/v1/users                   列表 / 创建
 *   - DELETE    /api/v1/users/{user_id}         删除
 *   - PUT       /api/v1/users/{user_id}/password 修改密码（body: password）
 *   - PUT       /api/v1/users/{user_id}/enabled  启用/禁用（body: enabled）
 *   - PUT       /api/v1/users/{user_id}/totp/required 强制两步验证（v1.11.2）
 *   - POST      /api/v1/users/{user_id}/totp/reset   重置两步验证（v1.11.2）
 * 注：http-client.get 内部用 POST 发送。
 *
 * v1.11.2 新增「账号安全」自助接口（当前用户，token 由 Python 侧自动注入）：
 *   - POST /api/v1/users/me/password
 *   - GET  /api/v1/users/me/totp
 *   - POST /api/v1/users/me/totp/setup
 *   - POST /api/v1/users/me/totp/confirm
 *   - POST /api/v1/users/me/totp/reset
 */

import { httpClient } from '../utils/http-client';
import type { User } from '../types/models';

/** 自己的两步验证状态（GET /users/me/totp） */
export interface MyTotpStatus {
  enabled: boolean;
  required: boolean;
  confirmed_at?: string | null;
}

/** 开启两步验证第一步的返回（POST /users/me/totp/setup） */
export interface TotpSetupStart {
  /** Base32 密钥（手动输入用） */
  secret_base32: string;
  /** `otpauth://` URI（二维码用） */
  provisioning_uri: string;
  /** 第二步回传的中间态令牌 */
  challenge_token: string;
  /** 中间态有效期（秒） */
  expires_in: number;
}

/** 完成两步验证配置的返回（POST /users/me/totp/confirm） */
export interface TotpSetupConfirm {
  message: string;
  /** 一次性恢复码（**只返回这一次**，必须提示用户保存） */
  recovery_codes: string[];
}

export const userService = {
  /** 获取用户列表（v1.11.2：后端新增 totp 字段，缺字段时按未启用展示） */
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

  /** 修改用户密码 */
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

  // ── v1.11.2 账号安全（当前用户自助） ────────────────────────────

  /**
   * 修改自己的密码（校验原密码）。
   *
   * 成功后服务端吊销该账号全部令牌 —— 调用方必须清会话并回登录页。
   */
  async changeOwnPassword(oldPassword: string, newPassword: string): Promise<void> {
    await httpClient.post('/api/v1/users/me/password', {
      old_password: oldPassword,
      new_password: newPassword,
    });
  },

  /** 查询自己的两步验证状态 */
  async getMyTotpStatus(): Promise<MyTotpStatus> {
    return await httpClient.get<MyTotpStatus>('/api/v1/users/me/totp');
  },

  /** 开启两步验证第一步：生成密钥 / 二维码 / 中间态令牌 */
  async beginTotpSetup(): Promise<TotpSetupStart> {
    return await httpClient.post<TotpSetupStart>('/api/v1/users/me/totp/setup');
  },

  /**
   * 开启两步验证第二步：提交 6 位验证码。
   *
   * 返回的恢复码**只此一次**，界面必须先展示并要求用户确认已保存。
   */
  async confirmTotpSetup(
    challengeToken: string,
    code: string,
  ): Promise<TotpSetupConfirm> {
    return await httpClient.post<TotpSetupConfirm>('/api/v1/users/me/totp/confirm', {
      challenge_token: challengeToken,
      code,
    });
  },

  /**
   * 重置自己的两步验证（需要当前密码）。
   *
   * 成功后全部设备下线 —— 调用方必须清会话并回登录页。
   */
  async resetMyTotp(password: string): Promise<void> {
    await httpClient.post('/api/v1/users/me/totp/reset', {
      password,
    });
  },

  // ── v1.11.2 管理员管控 ────────────────────────────────────────

  /** 强制 / 取消强制某个用户启用两步验证 */
  async setUserTotpRequired(userId: number, required: boolean): Promise<void> {
    await httpClient.put(`/api/v1/users/${userId}/totp/required`, {
      required,
    });
  },

  /** 重置某个用户的两步验证（该用户全部设备下线） */
  async resetUserTotp(userId: number): Promise<void> {
    await httpClient.post(`/api/v1/users/${userId}/totp/reset`);
  },
};
