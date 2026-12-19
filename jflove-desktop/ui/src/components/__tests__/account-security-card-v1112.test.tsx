/**
 * v1.11.2 账号安全卡片（`AccountSecurityCard`）关键状态分支
 *
 * 判据（需求 FR-1 / 设计 §3.1）：
 *   - 状态三态：已启用 / 被强制 / 未启用（决定展示「开启」还是「重置」）；
 *   - 修改密码：两次新密码不一致必须**本地拦截**（服务层零调用）；
 *   - 改密成功：清会话 + 回登录页（服务端已吊销全部令牌）；
 *   - 开启两步验证三步：二维码/密钥 → 6 位验证码 → 8 个恢复码（只此一次）；
 *   - 重置：红色「全部设备下线」警示 + 当前密码 + 成功后清会话。
 *
 * 只替身化「会碰网络/存储」的层（user-service / auth store / navigate / 会话清理 /
 * 二维码画布）；组件的状态机与渲染是真实实现。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const serviceMock = vi.hoisted(() => ({
  getMyTotpStatus: vi.fn(),
  changeOwnPassword: vi.fn(),
  beginTotpSetup: vi.fn(),
  confirmTotpSetup: vi.fn(),
  resetMyTotp: vi.fn(),
}));

const authState = vi.hoisted(() => ({
  isAdmin: false,
  logout: vi.fn(async () => undefined),
}));

const navigateMock = vi.hoisted(() => vi.fn());
const clearSessionMock = vi.hoisted(() => vi.fn());

vi.mock('../../services/user-service', () => ({ userService: serviceMock }));
vi.mock('../../stores/auth-store', () => ({
  useAuthStore: Object.assign(
    (
      selector: (state: typeof authState) => unknown,
    ) => selector(authState),
    { getState: () => authState },
  ),
}));
vi.mock('../../utils/session', () => ({ clearSession: clearSessionMock }));
vi.mock('react-router', () => ({ useNavigate: () => navigateMock }));
vi.mock('../QrCode', () => ({
  QrCode: ({ value }: { value: string }) => <div data-testid="qr">{value}</div>,
}));

import { AccountSecurityCard } from '../AccountSecurityCard';

const RECOVERY_CODES = [
  'AAAA-BBBB',
  'CCCC-DDDD',
  'EEEE-FFFF',
  'GGGG-HHHH',
  'IIII-JJJJ',
  'KKKK-LLLL',
  'MMMM-NNNN',
  'OOOO-PPPP',
];

beforeEach(() => {
  serviceMock.getMyTotpStatus.mockReset();
  serviceMock.changeOwnPassword.mockReset();
  serviceMock.beginTotpSetup.mockReset();
  serviceMock.confirmTotpSetup.mockReset();
  serviceMock.resetMyTotp.mockReset();
  authState.isAdmin = false;
  authState.logout.mockClear();
  navigateMock.mockClear();
  clearSessionMock.mockClear();
  // 默认：未启用（各用例可覆盖）
  serviceMock.getMyTotpStatus.mockResolvedValue({
    enabled: false,
    required: false,
    confirmed_at: null,
  });
});

describe('两步验证状态三态', () => {
  it('已启用：展示「已启用」+ 重置入口，不展示开启入口', async () => {
    serviceMock.getMyTotpStatus.mockResolvedValue({
      enabled: true,
      required: true,
      confirmed_at: '2026-12-07T10:00:00Z',
    });
    render(<AccountSecurityCard />);

    expect(await screen.findByText('已启用')).toBeTruthy();
    expect(screen.getByRole('button', { name: '重置两步验证' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '开启两步验证' })).toBeNull();
  });

  it('被强制（未启用）：展示「被强制」并提示由管理员强制', async () => {
    serviceMock.getMyTotpStatus.mockResolvedValue({
      enabled: false,
      required: true,
      confirmed_at: null,
    });
    render(<AccountSecurityCard />);

    expect(await screen.findByText('被强制')).toBeTruthy();
    expect(screen.getByText(/由管理员强制启用/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '开启两步验证' })).toBeTruthy();
  });

  it('未启用且未被强制：展示「未启用」+ 开启入口', async () => {
    render(<AccountSecurityCard />);

    expect(await screen.findByText('未启用')).toBeTruthy();
    expect(screen.getByRole('button', { name: '开启两步验证' })).toBeTruthy();
  });

  it('状态读取失败：展示错误并可重试（不静默）', async () => {
    serviceMock.getMyTotpStatus.mockRejectedValueOnce(new Error('网络不可达'));
    render(<AccountSecurityCard />);

    expect(await screen.findByText(/状态读取失败：网络不可达/)).toBeTruthy();
    serviceMock.getMyTotpStatus.mockResolvedValue({ enabled: true, required: true });
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByText('已启用')).toBeTruthy();
  });
});

describe('修改密码', () => {
  it('两次新密码不一致：本地拦截，服务层零调用', async () => {
    render(<AccountSecurityCard />);
    await screen.findByText('未启用');
    fireEvent.click(screen.getByRole('button', { name: '修改密码' }));

    fireEvent.change(screen.getByLabelText('原密码'), { target: { value: 'Old12345' } });
    fireEvent.change(screen.getByLabelText('新密码'), { target: { value: 'New12345' } });
    fireEvent.change(screen.getByLabelText('确认新密码'), { target: { value: 'Different' } });
    fireEvent.click(screen.getByRole('button', { name: '确认修改' }));

    expect(await screen.findByText('两次输入的新密码不一致')).toBeTruthy();
    expect(serviceMock.changeOwnPassword).not.toHaveBeenCalled();
  });

  it('一致时调用服务；成功后清会话并回登录页', async () => {
    serviceMock.changeOwnPassword.mockResolvedValue(undefined);
    render(<AccountSecurityCard />);
    await screen.findByText('未启用');
    fireEvent.click(screen.getByRole('button', { name: '修改密码' }));

    fireEvent.change(screen.getByLabelText('原密码'), { target: { value: 'Old12345' } });
    fireEvent.change(screen.getByLabelText('新密码'), { target: { value: 'New12345' } });
    fireEvent.change(screen.getByLabelText('确认新密码'), { target: { value: 'New12345' } });
    fireEvent.click(screen.getByRole('button', { name: '确认修改' }));

    await waitFor(() => expect(serviceMock.changeOwnPassword).toHaveBeenCalledWith(
      'Old12345', 'New12345',
    ));
    await waitFor(() => expect(authState.logout).toHaveBeenCalled());
    expect(clearSessionMock).toHaveBeenCalled();
    expect(navigateMock).toHaveBeenCalledWith('/login', { replace: true });
  });

  it('服务端拒绝（如原密码错误）：展示错误且不清会话', async () => {
    serviceMock.changeOwnPassword.mockRejectedValue(new Error('原密码错误'));
    render(<AccountSecurityCard />);
    await screen.findByText('未启用');
    fireEvent.click(screen.getByRole('button', { name: '修改密码' }));

    fireEvent.change(screen.getByLabelText('原密码'), { target: { value: 'WrongPwd' } });
    fireEvent.change(screen.getByLabelText('新密码'), { target: { value: 'New12345' } });
    fireEvent.change(screen.getByLabelText('确认新密码'), { target: { value: 'New12345' } });
    fireEvent.click(screen.getByRole('button', { name: '确认修改' }));

    expect(await screen.findByText('原密码错误')).toBeTruthy();
    expect(authState.logout).not.toHaveBeenCalled();
  });
});

describe('开启两步验证三步流程', () => {
  it('二维码/密钥 → 验证码 → 8 个恢复码', async () => {
    serviceMock.beginTotpSetup.mockResolvedValue({
      secret_base32: 'JBSWY3DPEHPK3PXP',
      provisioning_uri: 'otpauth://totp/JFLove:alice?secret=JBSWY3DPEHPK3PXP',
      challenge_token: 'ch-1',
      expires_in: 300,
    });
    serviceMock.confirmTotpSetup.mockResolvedValue({
      message: '两步验证已启用',
      recovery_codes: RECOVERY_CODES,
    });

    const { container } = render(<AccountSecurityCard />);
    await screen.findByText('未启用');
    fireEvent.click(screen.getByRole('button', { name: '开启两步验证' }));

    // 第 1 步：二维码 + Base32 密钥
    expect(await screen.findByText('JBSWY3DPEHPK3PXP')).toBeTruthy();
    expect(screen.getByTestId('qr').textContent).toContain('otpauth://');
    fireEvent.click(screen.getByRole('button', { name: '我已扫码，下一步' }));

    // 第 2 步：6 位验证码
    fireEvent.change(screen.getByLabelText('6 位验证码'), { target: { value: '123456' } });
    fireEvent.click(screen.getByRole('button', { name: '验证并启用' }));
    await waitFor(() => expect(serviceMock.confirmTotpSetup).toHaveBeenCalledWith(
      'ch-1', '123456',
    ));

    // 第 3 步：8 个恢复码（只展示一次）
    expect(await screen.findByText('请立即保存以下恢复码')).toBeTruthy();
    expect(container.querySelectorAll('code').length).toBe(8);
    fireEvent.click(screen.getByRole('button', { name: '我已保存恢复码' }));
    // v1.12.0：开启 TOTP 后服务端吊销全部令牌 → 当前设备也清会话回登录页
    await waitFor(() => expect(authState.logout).toHaveBeenCalled());
    expect(clearSessionMock).toHaveBeenCalled();
  });

  it('验证码格式非法：本地拦截，不调用确认接口', async () => {
    serviceMock.beginTotpSetup.mockResolvedValue({
      secret_base32: 'JBSWY3DPEHPK3PXP',
      provisioning_uri: 'otpauth://totp/JFLove:alice?secret=JBSWY3DPEHPK3PXP',
      challenge_token: 'ch-1',
      expires_in: 300,
    });
    render(<AccountSecurityCard />);
    await screen.findByText('未启用');
    fireEvent.click(screen.getByRole('button', { name: '开启两步验证' }));
    await screen.findByText('JBSWY3DPEHPK3PXP');
    fireEvent.click(screen.getByRole('button', { name: '我已扫码，下一步' }));

    // 只输入 3 位（按钮此时禁用，但直接改值后仍会被提交逻辑拦住）
    fireEvent.change(screen.getByLabelText('6 位验证码'), { target: { value: '123' } });
    const submit = screen.getByRole('button', { name: '验证并启用' });
    expect((submit as HTMLButtonElement).disabled).toBe(true);
    expect(serviceMock.confirmTotpSetup).not.toHaveBeenCalled();
  });
});

describe('重置两步验证', () => {
  it('红色警示「全部设备下线」+ 密码校验 + 成功后清会话', async () => {
    serviceMock.getMyTotpStatus.mockResolvedValue({
      enabled: true,
      required: false,
      confirmed_at: '2026-12-07T10:00:00Z',
    });
    serviceMock.resetMyTotp.mockResolvedValue(undefined);

    render(<AccountSecurityCard />);
    expect(await screen.findByText('已启用')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '重置两步验证' }));

    // 「全部设备下线」同时出现在标题与正文，按多元素断言
    expect(screen.getAllByText(/全部设备下线/).length).toBeGreaterThan(0);
    expect(screen.getByText(/重置会清除当前账号的两步验证配置/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('当前密码'), { target: { value: 'CurrentPwd1' } });
    fireEvent.click(screen.getByRole('button', { name: '确认重置' }));

    await waitFor(() => expect(serviceMock.resetMyTotp).toHaveBeenCalledWith('CurrentPwd1'));
    await waitFor(() => expect(authState.logout).toHaveBeenCalled());
    expect(clearSessionMock).toHaveBeenCalled();
    expect(navigateMock).toHaveBeenCalledWith('/login', { replace: true });
  });

  it('空密码：本地拦截，不调用重置接口', async () => {
    serviceMock.getMyTotpStatus.mockResolvedValue({ enabled: true, required: false });
    render(<AccountSecurityCard />);
    expect(await screen.findByText('已启用')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '重置两步验证' }));

    const submit = screen.getByRole('button', { name: '确认重置' });
    expect((submit as HTMLButtonElement).disabled).toBe(true);
    expect(serviceMock.resetMyTotp).not.toHaveBeenCalled();
  });
});

describe('管理员账号', () => {
  it('展示「恒强制启用」说明（只提供重置，不提供关闭语义）', async () => {
    authState.isAdmin = true;
    serviceMock.getMyTotpStatus.mockResolvedValue({ enabled: true, required: true });
    render(<AccountSecurityCard />);

    expect(await screen.findByText(/管理员账号恒强制启用/)).toBeTruthy();
  });
});
