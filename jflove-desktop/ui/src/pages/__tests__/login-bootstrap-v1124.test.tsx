/**
 * 登录页「引导口令」交互与文案回归（v1.12.4）
 *
 * 用户反馈：移动端普通登录表单里也有引导口令框，像忘删的字段。
 * 三端统一后：先连接服务器 → 仅当服务端「尚无管理员」时进入创建管理员步骤，
 * 才显示引导口令字段，并给出完整说明（位置 / 环境变量 / 复制整行 / 成功后失效）。
 */
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const bridgeMock = vi.hoisted(() => ({
  onBridgeEvent: () => () => undefined,
  callBridge: async () => ({}),
  callShell: async () => true,
  isBridgeReady: () => true,
  getChannelObject: () => null,
  whenBridgeReady: async () => undefined,
}));
vi.mock('../../utils/desktop-bridge', () => bridgeMock);

const { keyExchangeMock, loginMock, adminExistsMock, initAdminMock } =
  vi.hoisted(() => ({
    keyExchangeMock: vi.fn<() => Promise<void>>().mockResolvedValue(undefined),
    loginMock: vi
      .fn<() => Promise<null>>()
      .mockResolvedValue(null),
    adminExistsMock: vi.fn<() => Promise<boolean>>(),
    initAdminMock: vi.fn<() => Promise<void>>().mockResolvedValue(undefined),
  }));

vi.mock('../../stores/auth-store', () => ({
  useAuthStore: () => ({
    login: loginMock,
    totpVerify: vi.fn(),
    totpSetup: vi.fn(),
    applySession: vi.fn(),
    keyExchange: keyExchangeMock,
    isLoggedIn: false,
  }),
}));

vi.mock('../../services/auth-service', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/auth-service')>();
  return {
    ...actual,
    authService: {
      ...actual.authService,
      adminExists: adminExistsMock,
      initAdmin: initAdminMock,
    },
  };
});

vi.mock('../../services/server-history-service', () => ({
  serverHistoryService: {
    getDefault: () => 'http://127.0.0.1:8989',
    listHistory: () => [],
    delete: vi.fn(),
  },
}));

import { LoginPage } from '../LoginPage';

function renderLogin() {
  return render(
    <MemoryRouter>
      <LoginPage />
    </MemoryRouter>,
  );
}

async function connect() {
  fireEvent.click(screen.getByText('连接服务端'));
  await waitFor(() => expect(keyExchangeMock).toHaveBeenCalled());
}

describe('登录页引导口令（v1.12.4）', () => {
  beforeEach(() => {
    keyExchangeMock.mockClear();
    loginMock.mockClear();
    adminExistsMock.mockReset();
    initAdminMock.mockClear();
  });

  afterEach(() => cleanup());

  it('已存在管理员：连接后是普通登录，不出现引导口令框', async () => {
    adminExistsMock.mockResolvedValue(true);
    renderLogin();
    await connect();

    expect(await screen.findByText('用户名')).toBeTruthy();
    expect(screen.queryByText('引导口令')).not.toBeTruthy();
    expect(screen.queryByText('引导口令怎么填')).not.toBeTruthy();
  });

  it('无管理员：连接后进入创建管理员，引导口令带完整说明', async () => {
    adminExistsMock.mockResolvedValue(false);
    renderLogin();
    await connect();

    expect(await screen.findByText('引导口令')).toBeTruthy();
    expect(screen.getByText('引导口令怎么填')).toBeTruthy();
    expect(screen.getByText(/仅首次创建管理员时需要/)).toBeTruthy();
    expect(
      screen.getByText(/jflove-db\/init-admin-token\.txt/),
    ).toBeTruthy();
    expect(screen.getByText(/\/data\/init-admin-token\.txt/)).toBeTruthy();
    expect(screen.getByText(/JFLOVE_INIT_ADMIN_TOKEN/)).toBeTruthy();
  });

  it('创建管理员未填引导口令：给出提示且不发 init-admin 请求', async () => {
    adminExistsMock.mockResolvedValue(false);
    renderLogin();
    await connect();

    const textInputs = await screen.findAllByRole('textbox');
    fireEvent.change(textInputs[textInputs.length - 1], { target: { value: 'admin' } });
    const pwInputs = document.querySelectorAll('input[type="password"]');
    fireEvent.change(pwInputs[0], { target: { value: 'Str0ngPass@123' } });
    fireEvent.change(pwInputs[1], { target: { value: 'Str0ngPass@123' } });
    fireEvent.click(screen.getByText('创建管理员并登录'));

    expect(await screen.findByText(/请填写引导口令/)).toBeTruthy();
    expect(initAdminMock).not.toHaveBeenCalled();
  });
});
