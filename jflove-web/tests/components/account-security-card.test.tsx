/**
 * 账号安全卡片组件测试（v1.11.2 需求 FR-1）
 *
 * 覆盖三条**用户可见**的关键分支：
 *   1. 两次新密码不一致 → 本地拦截（不发请求、弹窗不关、toast 提示）；
 *   2. 修改密码成功 → 调用接口后清会话并跳登录页（服务端已吊销令牌）；
 *   3. 重置两步验证 → 必须输入当前密码，成功后同样回登录页。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../src/services/user-service', () => ({
  userService: {
    getMyTotpStatus: vi.fn(),
    changeOwnPassword: vi.fn(),
    beginTotpSetup: vi.fn(),
    confirmTotpSetup: vi.fn(),
    resetMyTotp: vi.fn(),
  },
}));

const { logoutMock } = vi.hoisted(() => ({
  logoutMock: vi.fn<() => Promise<void>>().mockResolvedValue(undefined),
}));

vi.mock('../../src/stores/auth-store', () => ({
  useAuthStore: {
    getState: () => ({ logout: logoutMock }),
  },
}));

import { userService } from '../../src/services/user-service';
import { useToastStore } from '../../src/components/ui/Overlay';
import { AccountSecurityCard } from '../../src/components/AccountSecurityCard';
import type { TotpStatus } from '../../src/types/models';

const getStatusMock = vi.mocked(userService.getMyTotpStatus);
const changePwMock = vi.mocked(userService.changeOwnPassword);
const resetTotpMock = vi.mocked(userService.resetMyTotp);

const STATUS_OFF: TotpStatus = { enabled: false, required: false, confirmed_at: null };
const STATUS_ON: TotpStatus = { enabled: true, required: true, confirmed_at: '2026-12-07T10:00:00Z' };

function renderCard() {
  return render(
    <MemoryRouter initialEntries={['/settings']}>
      <Routes>
        <Route path="/settings" element={<AccountSecurityCard />} />
        <Route path="/login" element={<div>LOGIN_PAGE</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

/** 取当前 toast 条目的标题（用于断言用户看到了错误提示） */
function toastTitles(): string[] {
  return useToastStore.getState().items.map((i) => i.title);
}

beforeEach(() => {
  vi.clearAllMocks();
  useToastStore.setState({ items: [] });
  getStatusMock.mockResolvedValue(STATUS_OFF);
  changePwMock.mockResolvedValue(undefined);
  resetTotpMock.mockResolvedValue(undefined);
});

describe('AccountSecurityCard：状态与修改密码', () => {
  it('挂载时读取状态并显示「未启用」', async () => {
    renderCard();

    expect(await screen.findByText('未启用')).toBeInTheDocument();
    expect(getStatusMock).toHaveBeenCalledTimes(1);
  });

  it('两次输入的新密码不一致：本地拦截，不发请求且弹窗保持打开', async () => {
    renderCard();
    await screen.findByText('未启用');

    fireEvent.click(screen.getByRole('button', { name: /修改密码/ }));
    fireEvent.change(screen.getByLabelText('原密码'), { target: { value: 'old-pass' } });
    fireEvent.change(screen.getByLabelText('新密码'), { target: { value: 'new-pass-1' } });
    fireEvent.change(screen.getByLabelText('确认新密码'), { target: { value: 'new-pass-2' } });
    fireEvent.click(screen.getByRole('button', { name: '确认修改' }));

    expect(changePwMock).not.toHaveBeenCalled();
    expect(toastTitles()).toContain('两次输入的新密码不一致');
    // 弹窗未关闭（否则用户要重填全部内容）
    expect(screen.getByLabelText('确认新密码')).toBeInTheDocument();
  });

  it('修改密码成功：调用接口 → 清会话 → 跳登录页', async () => {
    renderCard();
    await screen.findByText('未启用');

    fireEvent.click(screen.getByRole('button', { name: /修改密码/ }));
    fireEvent.change(screen.getByLabelText('原密码'), { target: { value: 'old-pass' } });
    fireEvent.change(screen.getByLabelText('新密码'), { target: { value: 'new-pass-123' } });
    fireEvent.change(screen.getByLabelText('确认新密码'), { target: { value: 'new-pass-123' } });
    fireEvent.click(screen.getByRole('button', { name: '确认修改' }));

    await waitFor(() => expect(changePwMock).toHaveBeenCalledWith('old-pass', 'new-pass-123'));
    await waitFor(() => expect(logoutMock).toHaveBeenCalled());
    expect(await screen.findByText('LOGIN_PAGE')).toBeInTheDocument();
  });

  it('接口失败时展示服务端错误并保持弹窗（保留已填内容）', async () => {
    changePwMock.mockRejectedValueOnce(new Error('原密码错误'));
    renderCard();
    await screen.findByText('未启用');

    fireEvent.click(screen.getByRole('button', { name: /修改密码/ }));
    fireEvent.change(screen.getByLabelText('原密码'), { target: { value: 'bad' } });
    fireEvent.change(screen.getByLabelText('新密码'), { target: { value: 'new-pass-123' } });
    fireEvent.change(screen.getByLabelText('确认新密码'), { target: { value: 'new-pass-123' } });
    fireEvent.click(screen.getByRole('button', { name: '确认修改' }));

    await waitFor(() => expect(toastTitles()).toContain('修改密码失败'));
    expect(screen.getByLabelText('确认新密码')).toBeInTheDocument();
    expect(screen.queryByText('LOGIN_PAGE')).toBeNull();
  });
});

describe('AccountSecurityCard：重置两步验证', () => {
  it('已启用时显示重置入口；输入密码确认后重置并回登录页', async () => {
    getStatusMock.mockResolvedValue(STATUS_ON);
    renderCard();

    expect(await screen.findByText('已启用（管理员强制）')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /重置两步验证/ }));

    fireEvent.change(screen.getByLabelText('当前密码'), { target: { value: 'current-pass' } });
    fireEvent.click(screen.getByRole('button', { name: '确认重置' }));

    await waitFor(() => expect(resetTotpMock).toHaveBeenCalledWith('current-pass'));
    await waitFor(() => expect(logoutMock).toHaveBeenCalled());
    expect(await screen.findByText('LOGIN_PAGE')).toBeInTheDocument();
  });

  it('未输入密码时不发请求并提示', async () => {
    getStatusMock.mockResolvedValue(STATUS_ON);
    renderCard();
    await screen.findByText('已启用（管理员强制）');

    fireEvent.click(screen.getByRole('button', { name: /重置两步验证/ }));
    fireEvent.click(screen.getByRole('button', { name: '确认重置' }));

    expect(resetTotpMock).not.toHaveBeenCalled();
    expect(toastTitles()).toContain('请输入当前密码');
  });
});
