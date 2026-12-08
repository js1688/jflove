/**
 * v1.11.2 账号安全 · 自助服务路径用例
 *
 * 判据（需求 FR-1 / 设计 §2.2 / §3.1）：
 *   - 自助改密 / TOTP 查询 / 开启三步 / 重置 / 管理员管控**逐个对上后端路径**；
 *   - 方法 / 路径 / 请求体字段名与后端 controller 精确一致（不接受"大致对"）；
 *   - 全部经 `httpClient`（Python 桥转发，天然加密），不出现任何直接 fetch。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const httpMock = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  delete: vi.fn(),
}));

vi.mock('../../utils/http-client', () => ({ httpClient: httpMock }));

import { userService } from '../user-service';

beforeEach(() => {
  httpMock.get.mockReset();
  httpMock.post.mockReset();
  httpMock.put.mockReset();
  httpMock.delete.mockReset();
});

describe('账号安全 · 当前用户自助接口', () => {
  it('修改自己的密码 → POST /users/me/password', async () => {
    httpMock.post.mockResolvedValue({ message: 'ok' });
    await userService.changeOwnPassword('OldPwd123', 'NewPwd456');
    expect(httpMock.post).toHaveBeenCalledWith('/api/v1/users/me/password', {
      old_password: 'OldPwd123',
      new_password: 'NewPwd456',
    });
  });

  it('查询自己的两步验证状态 → GET /users/me/totp', async () => {
    const status = { enabled: true, required: true, confirmed_at: '2026-12-07T10:00:00Z' };
    httpMock.get.mockResolvedValue(status);
    await expect(userService.getMyTotpStatus()).resolves.toEqual(status);
    expect(httpMock.get).toHaveBeenCalledWith('/api/v1/users/me/totp');
  });

  it('开启两步验证第一步 → POST /users/me/totp/setup', async () => {
    const start = {
      secret_base32: 'JBSWY3DPEHPK3PXP',
      provisioning_uri: 'otpauth://totp/JFLove:alice?secret=JBSWY3DPEHPK3PXP',
      challenge_token: 'ch-1',
      expires_in: 300,
    };
    httpMock.post.mockResolvedValue(start);
    await expect(userService.beginTotpSetup()).resolves.toEqual(start);
    expect(httpMock.post).toHaveBeenCalledWith('/api/v1/users/me/totp/setup');
  });

  it('开启两步验证第二步 → POST /users/me/totp/confirm（回传中间态与验证码）', async () => {
    httpMock.post.mockResolvedValue({ message: 'ok', recovery_codes: ['AAAA-BBBB'] });
    const result = await userService.confirmTotpSetup('ch-1', '123456');
    expect(result.recovery_codes).toEqual(['AAAA-BBBB']);
    expect(httpMock.post).toHaveBeenCalledWith('/api/v1/users/me/totp/confirm', {
      challenge_token: 'ch-1',
      code: '123456',
    });
  });

  it('重置自己的两步验证 → POST /users/me/totp/reset（带当前密码）', async () => {
    httpMock.post.mockResolvedValue({ message: 'ok' });
    await userService.resetMyTotp('CurrentPwd1');
    expect(httpMock.post).toHaveBeenCalledWith('/api/v1/users/me/totp/reset', {
      password: 'CurrentPwd1',
    });
  });
});

describe('管理员 TOTP 管控接口', () => {
  it('强制/取消强制 → PUT /users/{id}/totp/required', async () => {
    httpMock.put.mockResolvedValue({ message: 'ok' });
    await userService.setUserTotpRequired(7, true);
    expect(httpMock.put).toHaveBeenCalledWith('/api/v1/users/7/totp/required', {
      required: true,
    });
  });

  it('重置目标用户 TOTP → POST /users/{id}/totp/reset', async () => {
    httpMock.post.mockResolvedValue({ message: 'ok' });
    await userService.resetUserTotp(7);
    expect(httpMock.post).toHaveBeenCalledWith('/api/v1/users/7/totp/reset');
  });
});
