/**
 * 自助 / 管理员 TOTP 服务接口测试（v1.11.2）
 *
 * 只校验「路径 / 方法 / 请求字段」与设计文档 §2.2 一致 —— 加解密与网络由
 * `http-client` 承担（已有独立测试）。这层最容易出错的是**路径拼错**或
 * **字段名与后端不一致**（后端看 `old_password` / `new_password`，
 * 前端写成 `oldPwd` 就会 422 且只在运行期暴露）。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const post = vi.fn();
const get = vi.fn();
const put = vi.fn();
const del = vi.fn();

vi.mock('../../src/utils/http-client', () => ({
  httpClient: {
    post: (...args: unknown[]) => post(...args),
    get: (...args: unknown[]) => get(...args),
    put: (...args: unknown[]) => put(...args),
    delete: (...args: unknown[]) => del(...args),
  },
}));

import { userService } from '../../src/services/user-service';

beforeEach(() => {
  post.mockReset();
  get.mockReset();
  put.mockReset();
  del.mockReset();
});

describe('user-service：自助账号安全（v1.11.2）', () => {
  it('changeOwnPassword → POST /users/me/password，字段 old_password/new_password', async () => {
    post.mockResolvedValue({});
    await userService.changeOwnPassword('old-secret', 'new-secret');

    expect(post).toHaveBeenCalledWith('/api/v1/users/me/password', {
      old_password: 'old-secret',
      new_password: 'new-secret',
    });
  });

  it('getMyTotpStatus → GET /users/me/totp', async () => {
    get.mockResolvedValue({ enabled: false, required: false, confirmed_at: null });
    const status = await userService.getMyTotpStatus();

    expect(get).toHaveBeenCalledWith('/api/v1/users/me/totp');
    expect(status).toEqual({ enabled: false, required: false, confirmed_at: null });
  });

  it('beginTotpSetup → POST /users/me/totp/setup', async () => {
    post.mockResolvedValue({
      secret_base32: 'JBSWY3DPEHPK3PXP',
      provisioning_uri: 'otpauth://totp/JFLove:alice?secret=JBSWY3DPEHPK3PXP',
      challenge_token: 'challenge',
      expires_in: 300,
    });
    const begin = await userService.beginTotpSetup();

    expect(post).toHaveBeenCalledWith('/api/v1/users/me/totp/setup');
    expect(begin.challenge_token).toBe('challenge');
    expect(begin.secret_base32).toBe('JBSWY3DPEHPK3PXP');
  });

  it('confirmTotpSetup → POST /users/me/totp/confirm，回传 challenge_token + code', async () => {
    post.mockResolvedValue({ message: '两步验证已启用', recovery_codes: ['AAAA-BBBB'] });
    const res = await userService.confirmTotpSetup('challenge', '123456');

    expect(post).toHaveBeenCalledWith('/api/v1/users/me/totp/confirm', {
      challenge_token: 'challenge',
      code: '123456',
    });
    expect(res.recovery_codes).toEqual(['AAAA-BBBB']);
  });

  it('resetMyTotp → POST /users/me/totp/reset，带当前密码', async () => {
    post.mockResolvedValue({});
    await userService.resetMyTotp('current-password');

    expect(post).toHaveBeenCalledWith('/api/v1/users/me/totp/reset', {
      password: 'current-password',
    });
  });
});

describe('user-service：管理员 TOTP 管控（v1.11.2）', () => {
  it('setUserTotpRequired → PUT /users/{id}/totp/required', async () => {
    put.mockResolvedValue({});
    await userService.setUserTotpRequired(5, true);

    expect(put).toHaveBeenCalledWith('/api/v1/users/5/totp/required', { required: true });
  });

  it('resetUserTotp → POST /users/{id}/totp/reset', async () => {
    post.mockResolvedValue({ message: '已重置', username: 'bob', was_enabled: true, still_required: false });
    const res = await userService.resetUserTotp(9);

    expect(post).toHaveBeenCalledWith('/api/v1/users/9/totp/reset');
    expect(res.still_required).toBe(false);
  });
});
