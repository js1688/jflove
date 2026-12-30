/**
 * 远程连接状态（v1.10.0）
 *
 * 只保存「页面需要展示的东西」；凭据原文不在此 store 中出现。
 */
import { create } from 'zustand';
import {
  localTermService,
  remoteService,
  remoteTermService,
  type RemoteConnectionDetail,
  type RemoteConnectionInput,
  type RemoteConnectionSummary,
} from '../services/remote-service';

export type SessionStatus = 'connecting' | 'ready' | 'failed' | 'closed';

/** 会话类型：ssh 有终端+文件；sftp 只有文件；local 只有终端 */
export type SessionKind = 'ssh' | 'sftp' | 'local' | 'remote_term';

/** 终端标签创建前到达的状态事件（ready / failed / closed） */
interface EarlyTerminalState {
  status: 'ready' | 'failed' | 'closed';
  message: string;
}

/**
 * 早到的终端状态事件。
 *
 * 打开远程终端是「Python 发起 open → 收到 open_ok → 返回桥响应 → JS 建标签」，
 * 而被控端 PTY 的 ready/failed 事件可能赶在桥响应之前到达；直接 patchTab 会因
 * 标签尚不存在而丢弃，标签就会永远停在「连接中」。这里先记下，建标签时消费。
 */
const earlyTerminalStates = new Map<string, EarlyTerminalState>();
const EARLY_TERMINAL_LIMIT = 64;

/** 同一设备的打开请求去重（防连点/双击产生多个会话；重复调用等待同一个 Promise） */
const openingDevices = new Map<string, Promise<void>>();

function rememberEarlyTerminal(id: string, state: EarlyTerminalState): void {
  const existing = earlyTerminalStates.get(id);
  // 已记录 failed 后，不再让 closed / ready 覆盖失败原因
  if (existing?.status === 'failed' && state.status !== 'failed') return;
  earlyTerminalStates.delete(id);
  earlyTerminalStates.set(id, state);
  while (earlyTerminalStates.size > EARLY_TERMINAL_LIMIT) {
    const first = earlyTerminalStates.keys().next().value;
    if (first === undefined) break;
    earlyTerminalStates.delete(first);
  }
}

/**
 * 需要用户回答的会话提示（主机指纹 / 键盘交互）。
 *
 * 为什么放进 store：`hostkey_ask` / `otp_ask` 事件可能早于 SessionPage 挂载
 * （会话在 `session_open` 返回后立刻后台建链），旧实现只由 SessionPage 订阅 ⇒
 * 事件丢失 ⇒ 等待 30/60 秒超时后连接失败。现在由 AppLayout 常驻的
 * `useRemoteSessionSync` 接收并排队，SessionPage 挂载后即可看到。
 */
export type PendingPrompt =
  | { kind: 'hostkey'; sessionId: string; host: string; fingerprint: string }
  | { kind: 'otp'; sessionId: string; prompt: string };


export interface SessionTab {
  id: string;
  kind: SessionKind;
  /** SSH/SFTP 连接 ID；kind=local 时是本地终端配置 ID（0=默认终端） */
  connectionId: number;
  title: string;
  subtitle: string;
  port: number;
  token: string;
  status: SessionStatus;
  view: 'terminal' | 'files';
  jumpChain: Array<{ label: string; phase: string }>;
  message: string;
}

interface EditorState {
  mode: 'create' | 'edit';
  id?: number;
  detail?: RemoteConnectionDetail;
  /** 新建时预选的连接类型；编辑时由 detail.mode 决定 */
  connectionMode?: 'ssh' | 'sftp';
  /** 全量连接（不受搜索词过滤），供「跳板连接」下拉使用 */
  allConnections?: RemoteConnectionSummary[];
}

interface RemoteState {
  connections: RemoteConnectionSummary[];
  keyword: string;
  loading: boolean;
  error: string;
  editor: EditorState | null;
  tabs: SessionTab[];
  activeTabId: string | null;
  /** 等待用户回答的提示队列（见 PendingPrompt 注释） */
  pendingPrompts: PendingPrompt[];

  load: () => Promise<void>;
  setKeyword: (keyword: string) => void;
  openEditor: (mode: 'create' | 'edit', id?: number, connectionMode?: 'ssh' | 'sftp') => Promise<void>;
  closeEditor: () => void;
  saveConnection: (payload: RemoteConnectionInput) => Promise<number | null>;
  deleteConnection: (id: number) => Promise<void>;
  duplicateConnection: (id: number) => Promise<void>;

  openRemoteSession: (
    connection: Pick<RemoteConnectionSummary, 'id' | 'name' | 'host' | 'username' | 'mode'>,
  ) => Promise<void>;
  openLocalSession: (profileId: number, title: string) => Promise<void>;
  /** 打开某在线设备的远程终端（v1.12.0） */
  openRemoteTerminal: (device: { device_id: string; name: string }) => Promise<void>;
  /** 同账号在线设备（来自 controller WS 推送） */
  onlineDevices: Array<{ device_id: string; name: string; platform: string; app_version: string; can_host_terminal: boolean }>;
  setOnlineDevices: (devices: Array<{ device_id: string; name: string; platform: string; app_version: string; can_host_terminal: boolean }>) => void;
  /** 本机活跃的远控会话（v1.12.0 审查 M7：B 端可见/可断开） */
  hostSessions: Array<Record<string, unknown>>;
  setHostSessions: (sessions: Array<Record<string, unknown>>) => void;
  closeTab: (id: string) => Promise<void>;
  /**
   * 会话结束后处理标签（v1.10.10）。
   *
   * 只有**真正就绪过**的标签才自动关闭；连接失败/连接中的 SSH/本机标签保留，
   * 让用户能看到 `session_failed` 给出的原因；远程终端（同账号设备）没有可改配置，
   * closed 事件到达即移除（即便仍停在 connecting）。
   *
   * @returns 被关闭的标签（用于 toast）；未关闭时返回 null
   */
  handleSessionExit: (id: string, message: string) => SessionTab | null;
  /** 会话就绪兜底：终端首次输出 / 状态事件 ready 时调用（仅 connecting → ready） */
  markSessionReady: (id: string, message?: string) => void;
  /** 会话失败：标签已存在则标记 failed；尚未创建则记下，建标签时消费 */
  markSessionFailed: (id: string, message: string) => void;
  setActiveTab: (id: string) => void;
  setTabView: (id: string, view: 'terminal' | 'files') => void;
  patchTab: (id: string, patch: Partial<SessionTab>) => void;
  pushPrompt: (prompt: PendingPrompt) => void;
  resolvePrompt: (sessionId: string, kind: PendingPrompt['kind']) => void;
  dropPrompts: (sessionId: string) => void;
}

/** 从标签列表移除一个会话，并修正当前激活标签（自动关闭/手动关闭共用） */
function removeTab(
  state: Pick<RemoteState, 'tabs' | 'activeTabId'>,
  id: string,
): Pick<RemoteState, 'tabs' | 'activeTabId'> {
  const tabs = state.tabs.filter((item) => item.id !== id);
  const activeTabId =
    state.activeTabId === id ? (tabs[tabs.length - 1]?.id ?? null) : state.activeTabId;
  return { tabs, activeTabId };
}

export const useRemoteStore = create<RemoteState>((set, get) => ({
  connections: [],
  keyword: '',
  loading: false,
  error: '',
  editor: null,
  tabs: [],
  activeTabId: null,
  pendingPrompts: [],
  onlineDevices: [],
  hostSessions: [],

  load: async () => {
    set({ loading: true, error: '' });
    try {
      const connections = await remoteService.listConnections(get().keyword);
      set({ connections });
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) });
    } finally {
      set({ loading: false });
    }
  },

  setKeyword: (keyword) => set({ keyword }),

  openEditor: async (mode, id, connectionMode) => {
    // 跳板下拉必须看到**全量**连接：当前列表可能被搜索框过滤，不能拿它当选项源。
    let allConnections: RemoteConnectionSummary[] = get().connections;
    try {
      allConnections = await remoteService.listConnections('');
    } catch {
      // 拉全量失败不阻塞编辑：退回当前列表（最坏情况是搜索时选项不全）
    }
    if (mode === 'edit' && id !== undefined) {
      const { connection } = await remoteService.getConnection(id);
      set({ editor: { mode, id, detail: connection, allConnections } });
      return;
    }
    set({ editor: { mode, connectionMode, allConnections } });
  },

  closeEditor: () => set({ editor: null }),

  saveConnection: async (payload) => {
    const { editor } = get();
    try {
      if (editor?.mode === 'edit' && editor.id !== undefined) {
        await remoteService.updateConnection(editor.id, payload);
        set({ editor: null });
        await get().load();
        return editor.id;
      }
      const { id } = await remoteService.createConnection(payload);
      set({ editor: null });
      await get().load();
      return id;
    } catch (err) {
      set({ error: err instanceof Error ? err.message : String(err) });
      return null;
    }
  },

  deleteConnection: async (id) => {
    await remoteService.deleteConnection(id);
    await get().load();
  },

  duplicateConnection: async (id) => {
    await remoteService.duplicateConnection(id);
    await get().load();
  },

  openRemoteSession: async (connection) => {
    const result = await remoteService.openSession(connection.id, 80, 24);
    const kind: SessionKind = connection.mode === 'sftp' ? 'sftp' : 'ssh';
    const tab: SessionTab = {
      id: result.session_id,
      kind,
      connectionId: connection.id,
      title: connection.name,
      subtitle: `${connection.username}@${connection.host}`,
      port: result.port,
      token: result.token,
      status: 'connecting',
      view: kind === 'sftp' ? 'files' : 'terminal',
      jumpChain: [],
      message: '',
    };
    set((state) => ({ tabs: [...state.tabs, tab], activeTabId: tab.id }));
  },

  openLocalSession: async (profileId, title) => {
    const result = await localTermService.open(profileId, 80, 24);
    const early = earlyTerminalStates.get(result.session_id);
    earlyTerminalStates.delete(result.session_id);
    const earlyFailed = early && early.status !== 'ready';
    const tab: SessionTab = {
      id: result.session_id,
      kind: 'local',
      connectionId: profileId,
      title,
      subtitle: '本机终端',
      port: result.port,
      token: result.token,
      status: early?.status === 'ready'
        ? 'ready'
        : earlyFailed
          ? 'failed'
          : 'connecting',
      view: 'terminal',
      jumpChain: [],
      message: early?.status === 'ready'
        ? (early.message || '已连接')
        : earlyFailed
          ? (early.message || '会话已结束')
          : '',
    };
    set((state) => ({ tabs: [...state.tabs, tab], activeTabId: tab.id }));
    // 标签页建好后再补查一次：启动失败的事件可能早于本方法返回（v1.10.7 审查 S1），
    // 若不补查，失败信息会被 patchTab 丢掉，用户只看到一直"连接中"的黑屏。
    void localTermService
      .status(tab.id)
      .then((state) => {
        if (state.status === 'failed') {
          get().patchTab(tab.id, {
            status: 'failed',
            message: state.message || '本机终端启动失败',
          });
        }
      })
      .catch(() => {
        // 补查失败不影响主流程（事件通道仍在）
      });
  },

  setOnlineDevices: (devices) => set({ onlineDevices: devices }),
  setHostSessions: (sessions) => set({ hostSessions: sessions }),

  openRemoteTerminal: async (device) => {
    const existing = openingDevices.get(device.device_id);
    if (existing) return existing;
    const task = (async () => {
      const result = await remoteTermService.openDevice(device.device_id, 80, 24);
      const early = earlyTerminalStates.get(result.session_id);
      earlyTerminalStates.delete(result.session_id);
      if (early?.status === 'closed') {
        throw new Error(early.message || '会话已结束');
      }
      const status: SessionStatus = early?.status === 'ready'
        ? 'ready'
        : early?.status === 'failed'
          ? 'failed'
          : 'connecting';
      const message = early?.status === 'ready'
        ? (early.message || '已连接')
        : early?.status === 'failed'
          ? (early.message || '打开远程终端失败')
          : '正在连接…';
      const tab: SessionTab = {
        id: result.session_id,
        kind: 'remote_term',
        connectionId: 0,
        title: device.name || device.device_id,
        subtitle: `同账号设备 ${device.device_id.slice(0, 8)}…`,
        port: result.port,
        token: result.token,
        status,
        view: 'terminal',
        jumpChain: [],
        message,
      };
      set((state) => ({ tabs: [...state.tabs, tab], activeTabId: tab.id }));
    })();
    openingDevices.set(device.device_id, task);
    try {
      await task;
    } finally {
      if (openingDevices.get(device.device_id) === task) {
        openingDevices.delete(device.device_id);
      }
    }
  },

  closeTab: async (id) => {
    const tab = get().tabs.find((item) => item.id === id);
    if (!tab) return;
    // 先摘标签再关 Python 会话：手动关闭触发的 closed 事件不能再算「自动结束」，
    // 否则会多弹一次「会话已结束」toast（事件到达时已查不到标签）。
    get().dropPrompts(id);
    set((state) => removeTab(state, id));
    try {
      // Python 侧 `_h_session_close` 对 SSH 与本机会话都有效（统一从会话表取）
      await remoteService.closeSession(id);
    } catch {
      // 关闭失败不阻塞 UI
    }
    if (tab.kind === 'remote_term') {
      void remoteTermService.closeSession(id).catch(() => undefined);
    }
  },

  handleSessionExit: (id, message) => {
    const tab = get().tabs.find((item) => item.id === id);
    if (!tab) {
      // 标签尚未创建就收到结束事件：记下来，建标签时消费
      rememberEarlyTerminal(id, { status: 'closed', message });
      return null;
    }
    // 连接失败/未就绪的 SSH / 本机标签必须保留：用户要能看到失败原因并修正配置；
    // 远程终端（同账号设备）没有配置可改，结束事件到达即移除标签（即便还在 connecting）
    if (tab.status !== 'ready' && tab.kind !== 'remote_term') return null;
    // 会话已经结束，这里只是兜底回收 Python 侧残留（失败不影响 UI）
    void remoteService.closeSession(id).catch(() => {
      // 清理失败忽略：标签已经从界面移除
    });
    get().dropPrompts(id);
    set((state) => removeTab(state, id));
    return { ...tab, message };
  },

  markSessionReady: (id, message) =>
    set((state) => {
      const tab = state.tabs.find((item) => item.id === id);
      if (!tab) {
        rememberEarlyTerminal(id, { status: 'ready', message: message || '' });
        return state;
      }
      if (tab.status !== 'connecting') return state;
      return {
        tabs: state.tabs.map((item) =>
          item.id === id
            ? { ...item, status: 'ready', ...(message ? { message } : {}) }
            : item,
        ),
      };
    }),

  markSessionFailed: (id, message) =>
    set((state) => {
      const tab = state.tabs.find((item) => item.id === id);
      if (!tab) {
        rememberEarlyTerminal(id, { status: 'failed', message });
        return state;
      }
      return {
        tabs: state.tabs.map((item) =>
          item.id === id ? { ...item, status: 'failed', message } : item,
        ),
      };
    }),

  setActiveTab: (id) => set({ activeTabId: id }),

  setTabView: (id, view) =>
    set((state) => ({
      tabs: state.tabs.map((tab) => (tab.id === id ? { ...tab, view } : tab)),
    })),

  patchTab: (id, patch) =>
    set((state) => {
      // 标签可能已被关闭（迟到事件）：无命中就返回原 state，避免无意义的重渲染
      if (!state.tabs.some((tab) => tab.id === id)) return state;
      return {
        tabs: state.tabs.map((tab) => (tab.id === id ? { ...tab, ...patch } : tab)),
      };
    }),

  pushPrompt: (prompt) =>
    set((state) => {
      // 同一会话同一种提示只保留一条（重复事件不能叠成两条弹层）
      const exists = state.pendingPrompts.some(
        (item) => item.sessionId === prompt.sessionId && item.kind === prompt.kind,
      );
      if (exists) return state;
      return { pendingPrompts: [...state.pendingPrompts, prompt] };
    }),

  resolvePrompt: (sessionId, kind) =>
    set((state) => {
      const index = state.pendingPrompts.findIndex(
        (item) => item.sessionId === sessionId && item.kind === kind,
      );
      if (index < 0) return state;
      return {
        pendingPrompts: state.pendingPrompts.filter((_, position) => position !== index),
      };
    }),

  dropPrompts: (sessionId) =>
    set((state) => {
      const next = state.pendingPrompts.filter((item) => item.sessionId !== sessionId);
      return next.length === state.pendingPrompts.length
        ? state
        : { pendingPrompts: next };
    }),
}));
