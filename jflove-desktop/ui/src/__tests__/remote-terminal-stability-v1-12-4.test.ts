/**
 * v1.12.4 远程终端稳定性修复（UI 状态机）
 *
 * 钉住：
 * 1. 打开远程终端先建 connecting 标签，收到 host status ready 才置 ready；
 * 2. ready/failed 事件早于标签创建到达时不丢（建标签时消费）；
 * 3. 远程终端在 connecting 状态收到 closed 时也移除标签（不留「连接中」僵尸）；
 * 4. 同一设备重复打开去重（连点/双击只发一次 open）。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../services/remote-service', () => ({
  remoteService: {
    closeSession: vi.fn().mockResolvedValue({ ok: true }),
    listConnections: vi.fn().mockResolvedValue([]),
  },
  localTermService: {
    open: vi.fn(),
    status: vi.fn().mockResolvedValue({ status: 'pending' }),
  },
  remoteTermService: {
    openDevice: vi.fn(),
    closeSession: vi.fn().mockResolvedValue({ ok: true }),
  },
}));

import { useRemoteStore } from '../stores/remote-store';
import { remoteTermService } from '../services/remote-service';

const mockedOpenDevice = vi.mocked(remoteTermService.openDevice);

function openResult(sessionId: string) {
  return {
    session_id: sessionId,
    remote_session_id: 'remote-' + sessionId,
    port: 12345,
    token: 'tok',
  };
}

describe('远程终端标签状态机（v1.12.4 稳定性修复）', () => {
  beforeEach(() => {
    useRemoteStore.setState({ tabs: [], activeTabId: null });
    mockedOpenDevice.mockReset();
  });

  it('打开远程终端先显示 connecting，收到 ready 后再置 ready', async () => {
    mockedOpenDevice.mockResolvedValueOnce(openResult('term-connecting-1'));
    await useRemoteStore
      .getState()
      .openRemoteTerminal({ device_id: 'dev-1', name: '设备1' });
    let tab = useRemoteStore.getState().tabs.find((t) => t.id === 'term-connecting-1');
    expect(tab?.status).toBe('connecting');

    useRemoteStore.getState().markSessionReady('term-connecting-1');
    tab = useRemoteStore.getState().tabs.find((t) => t.id === 'term-connecting-1');
    expect(tab?.status).toBe('ready');
  });

  it('ready 事件早于标签创建：建标签时直接置 ready', async () => {
    useRemoteStore.getState().markSessionReady('term-early-ready-1');
    mockedOpenDevice.mockResolvedValueOnce(openResult('term-early-ready-1'));
    await useRemoteStore
      .getState()
      .openRemoteTerminal({ device_id: 'dev-2', name: '设备2' });
    const tab = useRemoteStore.getState().tabs.find((t) => t.id === 'term-early-ready-1');
    expect(tab?.status).toBe('ready');
  });

  it('failed 事件早于标签创建：建标签时保留失败原因', async () => {
    useRemoteStore.getState().markSessionFailed('term-early-failed-1', '被控端启动失败');
    mockedOpenDevice.mockResolvedValueOnce(openResult('term-early-failed-1'));
    await useRemoteStore
      .getState()
      .openRemoteTerminal({ device_id: 'dev-3', name: '设备3' });
    const tab = useRemoteStore.getState().tabs.find((t) => t.id === 'term-early-failed-1');
    expect(tab?.status).toBe('failed');
    expect(tab?.message).toContain('被控端启动失败');
  });

  it('failed 之后再收到 ready：不覆盖失败原因', async () => {
    useRemoteStore.getState().markSessionFailed('term-early-failed-2', '启动失败原因');
    useRemoteStore.getState().markSessionReady('term-early-failed-2');
    mockedOpenDevice.mockResolvedValueOnce(openResult('term-early-failed-2'));
    await useRemoteStore
      .getState()
      .openRemoteTerminal({ device_id: 'dev-3b', name: '设备3b' });
    const tab = useRemoteStore.getState().tabs.find((t) => t.id === 'term-early-failed-2');
    expect(tab?.status).toBe('failed');
    expect(tab?.message).toContain('启动失败原因');
  });

  it('closed 事件早于标签创建：打开时直接报会话已结束，不建僵尸标签', async () => {
    expect(useRemoteStore.getState().handleSessionExit('term-early-closed-1', '会话已结束'))
      .toBeNull();
    mockedOpenDevice.mockResolvedValueOnce(openResult('term-early-closed-1'));
    await expect(
      useRemoteStore.getState().openRemoteTerminal({ device_id: 'dev-6', name: '设备6' }),
    ).rejects.toThrow('会话已结束');
    expect(
      useRemoteStore.getState().tabs.some((t) => t.id === 'term-early-closed-1'),
    ).toBe(false);
  });

  it('远程终端在 connecting 状态收到 closed 也移除标签', () => {
    useRemoteStore.setState({
      tabs: [
        {
          id: 'term-closed-connecting-1',
          kind: 'remote_term',
          connectionId: 0,
          title: '设备4',
          subtitle: '',
          port: 1,
          token: 't',
          status: 'connecting',
          view: 'terminal',
          jumpChain: [],
          message: '正在连接…',
        },
      ],
      activeTabId: 'term-closed-connecting-1',
    });
    const closed = useRemoteStore
      .getState()
      .handleSessionExit('term-closed-connecting-1', '会话已结束');
    expect(closed?.id).toBe('term-closed-connecting-1');
    expect(useRemoteStore.getState().tabs).toHaveLength(0);
  });

  it('已失败标签收到 ready（含消息）不覆盖失败状态与原因', () => {
    useRemoteStore.setState({
      tabs: [
        {
          id: 'term-failed-live-1',
          kind: 'remote_term',
          connectionId: 0,
          title: '设备7',
          subtitle: '',
          port: 1,
          token: 't',
          status: 'failed',
          view: 'terminal',
          jumpChain: [],
          message: '启动失败原因',
        },
      ],
      activeTabId: 'term-failed-live-1',
    });
    useRemoteStore.getState().markSessionReady('term-failed-live-1', '已连接');
    const tab = useRemoteStore.getState().tabs.find((t) => t.id === 'term-failed-live-1');
    expect(tab?.status).toBe('failed');
    expect(tab?.message).toBe('启动失败原因');
  });

  it('同一设备重复打开只发一次 open', async () => {
    let resolveOpen: (value: ReturnType<typeof openResult>) => void = () => undefined;
    mockedOpenDevice.mockImplementationOnce(
      () => new Promise((resolve) => { resolveOpen = resolve; }),
    );
    const first = useRemoteStore
      .getState()
      .openRemoteTerminal({ device_id: 'dev-dup', name: '设备5' });
    const second = useRemoteStore
      .getState()
      .openRemoteTerminal({ device_id: 'dev-dup', name: '设备5' });
    expect(mockedOpenDevice).toHaveBeenCalledTimes(1);
    resolveOpen(openResult('term-dup-1'));
    await Promise.all([first, second]);
    expect(
      useRemoteStore.getState().tabs.filter((t) => t.id === 'term-dup-1'),
    ).toHaveLength(1);
  });
});
