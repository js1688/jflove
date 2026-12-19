/**
 * 云盘挂载页（v1.12.0 重设计）
 *
 * 模型：**挂载点** =（远端目录 → 本地目录），两端**自动保持一致**：
 *   - 远端新增 / 修改 / 删除 → 自动落到本地（远端删除会删掉本地缓存）；
 *   - 本地新增 / 修改 → 自动上传到远端；
 *   - **本地删除只删本地缓存，绝不回传远端**（远端删除只能在文件管理页做）；
 *   - 读取「仅在线」文件时由文件系统（Windows CfAPI / Linux FUSE）按需下载。
 *
 * v1.12.0 重设计（大目录优先）：
 *   - 左侧只做**挂载点管理**（列表 / 开关 / 新建 / 编辑 / 删除 / 刷新）；
 *   - 右侧只做**文件浏览**：目录式导航 + 搜索 + 状态筛选 + 分页（每页 100 条），
 *     不再一次拉全量、不再每 1 秒全量轮询；
 *   - 删除多处重复的统计与「正在同步」小卡片 → 统一显示一行「传输中 N 项 → 查看」，
 *     传输详情到「传输任务」页看（同一套 `transfer_manager`，挂载下载也在这里）；
 *   - 下载失败保留「失败」状态与原因，可一键「重试下载」。
 *
 * 配置真相在 Python（`mounts_{username}.json`），渲染层不落盘任何配置。
 * 文件字节不进渲染层：传输由 Python 侧 `transfer_manager` 完成。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { PageHeader } from '../components/PageHeader';
import { DirTreeModal } from '../components/DirTreeModal';
import { ConfirmDialog } from '../components/ConfirmDialog';
import { LoadingSpinner } from '../components/LoadingSpinner';
import {
  Badge,
  Button,
  EmptyState,
  Icon,
  IconButton,
  Modal,
  Switch,
  toast,
} from '../components/ui';
import { onBridgeEvent } from '../utils/desktop-bridge';
import { fileService } from '../services/file-service';
import {
  mountService,
  type MountFile,
  type MountInfo,
  type MountInput,
} from '../services/mount-service';

/** 字节数 → 紧凑可读大小 */
function fmtSize(bytes: number): string {
  if (!bytes) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value.toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}

/** 每页文件数（分页加载，避免上万条一次渲染） */
const PAGE_SIZE = 100;

/** 兜底轮询间隔（毫秒）：进度靠事件推送，定时器只做低频兜底 */
const POLL_MS = 15000;

/** 挂载点统计轮询间隔（毫秒） */
const MOUNT_POLL_MS = 15000;

/** 状态 → 展示文案 */
const FILE_STATE_LABEL: Record<MountFile['state'], string> = {
  synced: '已同步',
  pending: '待上传',
  hashing: '校验中',
  uploading: '上传中',
  finalizing: '服务端处理中',
  downloading: '下载中',
  failed: '失败',
  online: '在线',
};

/** 状态筛选选项 */
const STATE_FILTERS: { value: string; label: string }[] = [
  { value: '', label: '全部' },
  { value: 'synced', label: '已同步' },
  { value: 'online', label: '在线' },
  { value: 'downloading', label: '下载中' },
  { value: 'uploading', label: '上传中' },
  { value: 'failed', label: '失败' },
];

/** 状态 → 徽标色调 */
function stateTone(state: MountFile['state']): 'success' | 'brand' | 'warning' | 'danger' | 'neutral' {
  if (state === 'synced') return 'success';
  if (state === 'hashing' || state === 'uploading' || state === 'finalizing' ||
    state === 'downloading') return 'brand';
  if (state === 'pending') return 'warning';
  if (state === 'failed') return 'danger';
  return 'neutral';
}

/** 状态 → 动作描述（用于「正在传输」汇总行） */
function stateAction(state: MountFile['state']): string {
  if (state === 'hashing') return '正在校验';
  if (state === 'uploading') return '正在上传';
  if (state === 'finalizing') return '服务端合并校验中';
  if (state === 'downloading') return '正在下载';
  if (state === 'pending') return '等待上传';
  if (state === 'failed') return '失败';
  return '';
}

const EMPTY_FORM: MountInput = {
  name: '',
  disk_id: 0,
  remote_path: '',
  local_path: '',
};

export function SyncPage() {
  const [mounts, setMounts] = useState<MountInfo[]>([]);
  const [disks, setDisks] = useState<{ id: number; name: string }[]>([]);
  const [selectedId, setSelectedId] = useState('');
  const [files, setFiles] = useState<MountFile[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [dirPath, setDirPath] = useState('');
  const [query, setQuery] = useState('');
  const [stateFilter, setStateFilter] = useState('');
  const [loading, setLoading] = useState(true);
  const [filesLoading, setFilesLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // 新建 / 编辑弹窗
  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState('');
  const [form, setForm] = useState<MountInput>(EMPTY_FORM);
  const [diskOpen, setDiskOpen] = useState(false);
  const [showRemotePicker, setShowRemotePicker] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<MountInfo | null>(null);

  const selected = useMemo(
    () => mounts.find((m) => m.id === selectedId) ?? null,
    [mounts, selectedId],
  );
  const selectedDiskName =
    disks.find((d) => d.id === form.disk_id)?.name ?? '';

  const loadMounts = useCallback(async () => {
    try {
      const list = await mountService.list();
      setMounts(list);
      setError(null);
      setSelectedId((prev) =>
        prev && list.some((m) => m.id === prev) ? prev : (list[0]?.id ?? ''),
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : '读取挂载点失败');
    } finally {
      setLoading(false);
    }
  }, []);

  // 请求序号：翻页/搜索连续触发时只认最后一次响应
  const pageSeq = useRef(0);

  const loadFiles = useCallback(async (
    mountId: string,
    opts: { dir?: string; q?: string; state?: string; off?: number } = {},
  ) => {
    if (!mountId) {
      setFiles([]);
      setTotal(0);
      return;
    }
    const seq = ++pageSeq.current;
    setFilesLoading(true);
    try {
      const page = await mountService.filesPage(mountId, {
        dir_path: opts.dir ?? dirPath,
        query: opts.q ?? query,
        state: opts.state ?? stateFilter,
        offset: opts.off ?? 0,
        limit: PAGE_SIZE,
      });
      if (seq !== pageSeq.current) return;
      setFiles(page.files);
      setTotal(page.total);
    } catch (e) {
      if (seq !== pageSeq.current) return;
      toast.error('读取文件列表失败', e instanceof Error ? e.message : '未知错误');
      setFiles([]);
      setTotal(0);
    } finally {
      if (seq === pageSeq.current) setFilesLoading(false);
    }
  }, [dirPath, query, stateFilter]);

  useEffect(() => {
    void loadMounts();
    // 普通用户也可访问的用户级磁盘接口（/api/v1/files/disks）。
    fileService
      .listDisks()
      .then((rows) => setDisks(rows.map((d) => ({ id: d.id, name: d.name }))))
      .catch(() => {});
  }, [loadMounts]);

  // 切换挂载点：重置目录/搜索/状态筛选并回到第一页
  useEffect(() => {
    setDirPath('');
    setQuery('');
    setStateFilter('');
    setOffset(0);
    void loadFiles(selectedId, { dir: '', q: '', state: '', off: 0 });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId]);

  // 自动同步在后台上传 / 下载：进度靠 transfer 事件推送刷新，定时器只做低频兜底
  useEffect(() => {
    if (!selectedId || !selected?.enabled) return;
    const refresh = () => {
      void loadFiles(selectedId);
    };
    const filesTimer = window.setInterval(refresh, POLL_MS);
    const mountsTimer = window.setInterval(() => {
      void mountService.list().then(setMounts).catch(() => {});
    }, MOUNT_POLL_MS);
    return () => {
      window.clearInterval(filesTimer);
      window.clearInterval(mountsTimer);
    };
  }, [selectedId, selected?.enabled, loadFiles]);

  // 进度**不能只靠定时器**：窗口在后台时 Chromium 会把 setInterval 节流到每分钟一次，
  // 大文件上传/合并期间界面看起来像卡住。传输进度本身由 Python 主动推送事件，
  // 这里订阅事件即时刷新（事件推送不受定时器节流影响）。
  useEffect(() => {
    if (!selectedId) return;
    let pendingRefresh = 0;
    const refresh = () => {
      if (pendingRefresh) return; // 合并突发事件：最多每 300ms 刷新一次
      pendingRefresh = window.setTimeout(() => {
        pendingRefresh = 0;
        void loadFiles(selectedId);
        void mountService.list().then(setMounts).catch(() => {});
      }, 300);
    };
    const offs = [
      onBridgeEvent('transfer.added', refresh),
      onBridgeEvent('transfer.updated', refresh),
      onBridgeEvent('transfer.removed', refresh),
    ];
    return () => {
      offs.forEach((off) => off());
      if (pendingRefresh) window.clearTimeout(pendingRefresh);
    };
  }, [selectedId, loadFiles]);

  const openCreate = async () => {
    let available = disks;
    if (available.length === 0) {
      try {
        const rows = await fileService.listDisks();
        available = rows.map((d) => ({ id: d.id, name: d.name }));
        setDisks(available);
      } catch {
        // 忽略：下面仍会用 0，保存时给出明确校验提示
      }
    }
    setEditingId('');
    setForm({ ...EMPTY_FORM, disk_id: available[0]?.id ?? 0 });
    setShowForm(true);
  };

  const openEdit = (mount: MountInfo) => {
    setEditingId(mount.id);
    setForm({
      name: mount.name,
      disk_id: mount.disk_id,
      remote_path: mount.remote_path,
      local_path: mount.local_path,
    });
    setShowForm(true);
  };

  const submitForm = async () => {
    try {
      if (editingId) {
        await mountService.update(editingId, form);
        toast.success('挂载点已更新');
      } else {
        await mountService.create(form);
        toast.success('挂载点已创建', '开关默认关闭，请手动打开');
      }
      setShowForm(false);
      await loadMounts();
    } catch (e) {
      toast.error('保存失败', e instanceof Error ? e.message : '未知错误');
    }
  };

  const toggleEnabled = async (mount: MountInfo, enabled: boolean) => {
    try {
      await mountService.setEnabled(mount.id, enabled);
      if (enabled) {
        // 打开开关后立刻拉一次增量，让文件列表有内容
        await mountService.refresh(mount.id);
      }
      await loadMounts();
      if (mount.id === selectedId) await loadFiles(mount.id);
      toast.success(enabled ? '挂载点已启用' : '挂载点已停用');
    } catch (e) {
      toast.error(enabled ? '启用失败' : '停用失败', e instanceof Error ? e.message : '未知错误');
    }
  };

  const refreshSelected = async () => {
    if (!selected) return;
    try {
      await mountService.refresh(selected.id);
      await loadMounts();
      await loadFiles(selected.id);
    } catch (e) {
      toast.error('同步失败', e instanceof Error ? e.message : '未知错误');
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    try {
      await mountService.remove(deleteTarget.id);
      setDeleteTarget(null);
      await loadMounts();
      toast.success('挂载点已删除', '本地已下载的文件不会被删除');
    } catch (e) {
      toast.error('删除失败', e instanceof Error ? e.message : '未知错误');
    }
  };

  const browseLocal = async () => {
    try {
      const path = await fileService.pickDirectory('选择本地缓存目录');
      if (path) setForm((f) => ({ ...f, local_path: path }));
    } catch (e) {
      toast.error('选择目录失败', e instanceof Error ? e.message : '未知错误');
    }
  };

  /** 重试下载失败的文件 */
  const retryDownload = async (relPath: string) => {
    if (!selected) return;
    try {
      await mountService.retry(selected.id, relPath);
      toast.success('已重新提交下载', relPath);
      await loadFiles(selected.id);
    } catch (e) {
      toast.error('重试下载失败', e instanceof Error ? e.message : '未知错误');
    }
  };

  /** 进入某个子目录 / 返回上一级 */
  const enterDir = (nextDir: string) => {
    setDirPath(nextDir);
    setOffset(0);
    void loadFiles(selectedId, { dir: nextDir, off: 0 });
  };

  const goUpDir = () => {
    const parts = dirPath.split('/').filter(Boolean);
    parts.pop();
    enterDir(parts.join('/'));
  };

  /** 搜索 / 状态筛选变化：回到第一页 */
  const applyFilter = (opts: { q?: string; state?: string }) => {
    const q = opts.q ?? query;
    const st = opts.state ?? stateFilter;
    setOffset(0);
    void loadFiles(selectedId, { q, state: st, off: 0 });
  };

  const goPage = (nextOffset: number) => {
    setOffset(nextOffset);
    void loadFiles(selectedId, { off: nextOffset });
  };

  const pageFiles = files;
  const filesOnly = files.filter((f) => !f.is_dir);
  const activeFiles = filesOnly.filter(
    (f) => f.state === 'hashing' || f.state === 'uploading' ||
      f.state === 'finalizing' || f.state === 'downloading' ||
      f.state === 'pending' || f.state === 'failed',
  );
  const activeCount = activeFiles.filter((f) => f.state !== 'failed').length;
  const failedCount = activeFiles.filter((f) => f.state === 'failed').length;

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="云盘挂载"
        subtitle="本地与远端自动保持一致：改动自动上传，读取时自动下载；本地删除不会影响远端"
        actions={
          <Button variant="primary" icon="plus" onClick={() => void openCreate()}>
            新建挂载点
          </Button>
        }
      />

      {loading && <LoadingSpinner text="加载挂载点…" />}

      {!loading && error && (
        <div className="px-4 py-3">
          <div className="card flex items-center gap-2 text-[13px] text-danger-600">
            <Icon name="error" size="sm" />
            {error}
          </div>
        </div>
      )}

      {!loading && !error && mounts.length === 0 && (
        <EmptyState
          icon="sync"
          title="还没有挂载点"
          description="新建一个挂载点，把远端目录映射到本地缓存目录；开关默认关闭，可随时停用"
        />
      )}

      {!loading && !error && mounts.length > 0 && (
        <div className="flex min-h-0 flex-1">
          {/* 左：挂载点管理（v1.12.0：这里的职责只有挂载点本身） */}
          <div className="w-[300px] shrink-0 space-y-2 overflow-y-auto border-r border-line-subtle p-3">
            {mounts.map((mount) => (
              <button
                key={mount.id}
                type="button"
                onClick={() => setSelectedId(mount.id)}
                className={`card w-full p-3 text-left ${
                  mount.id === selectedId ? 'border-brand-600 bg-brand-50' : ''
                }`}
              >
                <div className="flex items-center gap-2">
                  <Icon name="sync" size="sm" className="shrink-0 text-brand-600" />
                  <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-fg">
                    {mount.name}
                  </span>
                  <Badge tone={mount.enabled ? 'success' : 'neutral'}>
                    {mount.enabled ? '已启用' : '已停用'}
                  </Badge>
                </div>
                <div className="mt-2 space-y-0.5 text-[11.5px] text-subtle">
                  <div className="truncate">
                    远端：磁盘 {mount.disk_id}
                    {mount.remote_path ? ` / ${mount.remote_path}` : ' / 根目录'}
                  </div>
                  <div className="truncate" title={mount.local_path}>
                    本地：{mount.local_path}
                  </div>
                  <div>
                    共 {mount.status.total} 项 · 已同步 {mount.status.synced}
                    {mount.status.failed > 0 && ` · 失败 ${mount.status.failed}`}
                    {mount.status.online > 0 && ` · 在线 ${mount.status.online}`}
                  </div>
                </div>
              </button>
            ))}
          </div>

          {/* 右：文件浏览（目录式 + 搜索 + 状态筛选 + 分页） */}
          <div className="flex min-w-0 flex-1 flex-col">
            {!selected && (
              <div className="p-4 text-[13px] text-subtle">请选择左侧的挂载点</div>
            )}

            {selected && (
              <>
                <div className="flex flex-wrap items-center gap-2 border-b border-line-subtle px-4 py-3">
                  <span className="text-[13px] font-semibold text-fg">{selected.name}</span>
                  <span className="text-[11.5px] text-subtle">
                    {selected.enabled ? '已启用' : '已停用'}
                  </span>
                  <div className="ml-auto flex items-center gap-1">
                    <Switch
                      checked={selected.enabled}
                      onChange={(v) => void toggleEnabled(selected, v)}
                      label="启用挂载点"
                    />
                    <Button
                      size="sm"
                      icon="refresh"
                      disabled={!selected.enabled}
                      onClick={() => void refreshSelected()}
                    >
                      刷新
                    </Button>
                    <IconButton
                      icon="edit"
                      label="编辑挂载点"
                      size="sm"
                      onClick={() => openEdit(selected)}
                    />
                    <IconButton
                      icon="delete"
                      label="删除挂载点"
                      size="sm"
                      onClick={() => setDeleteTarget(selected)}
                    />
                  </div>
                </div>

                {!selected.enabled && (
                  <div className="px-4 py-3 text-[12.5px] text-subtle">
                    挂载点默认关闭。打开上方开关后会拉取远端清单。
                  </div>
                )}

                {selected.enabled && (
                  <>
                    {/* 一处「传输中」汇总，详情去传输任务页（v1.12.0：不再重复展示） */}
                    {(activeCount > 0 || failedCount > 0) && (
                      <div className="flex items-center gap-2 border-b border-line-subtle bg-hover/40 px-4 py-2 text-[12px]">
                        <Icon name="transfer" size="sm" className="shrink-0 text-brand-600" />
                        <span className="min-w-0 flex-1 truncate text-fg">
                          {activeCount > 0 ? `传输中 ${activeCount} 项` : ''}
                          {activeCount > 0 && failedCount > 0 ? ' · ' : ''}
                          {failedCount > 0 ? `失败 ${failedCount} 项` : ''}
                        </span>
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() => window.location.hash = '#/transfer'}
                        >
                          查看传输任务
                        </Button>
                      </div>
                    )}

                    {/* 目录导航 + 搜索 + 状态筛选 */}
                    <div className="flex flex-wrap items-center gap-2 border-b border-line-subtle px-4 py-2">
                      <button
                        type="button"
                        className="text-[12px] text-brand-600 hover:underline disabled:text-subtle"
                        disabled={!dirPath}
                        onClick={goUpDir}
                      >
                        ← 上一级
                      </button>
                      <span className="min-w-0 flex-1 truncate text-[11.5px] text-subtle">
                        /{dirPath}
                      </span>
                      <input
                        className="input !h-8 w-[180px]"
                        placeholder="搜索文件…"
                        value={query}
                        onChange={(e) => {
                          setQuery(e.target.value);
                          applyFilter({ q: e.target.value });
                        }}
                      />
                      <select
                        className="input !h-8 w-[130px]"
                        value={stateFilter}
                        onChange={(e) => {
                          setStateFilter(e.target.value);
                          applyFilter({ state: e.target.value });
                        }}
                      >
                        {STATE_FILTERS.map((item) => (
                          <option key={item.value} value={item.value}>
                            {item.label}
                          </option>
                        ))}
                      </select>
                    </div>

                    {filesLoading && <LoadingSpinner text="读取文件列表…" />}

                    {!filesLoading && pageFiles.length === 0 && (
                      <EmptyState
                        icon="files"
                        title="还没有文件"
                        description="往本地目录添加文件会自动上传；远端新增也会自动出现"
                      />
                    )}

                    {!filesLoading && pageFiles.length > 0 && (
                      <div className="min-h-0 flex-1 overflow-y-auto">
                        {pageFiles.map((file) => (
                          <div
                            key={file.rel_path}
                            className="flex items-center gap-3 border-b border-line-subtle px-4 py-2"
                          >
                            {file.is_dir ? (
                              <button
                                type="button"
                                className="flex min-w-0 flex-1 items-center gap-2 text-left"
                                onClick={() => enterDir(file.rel_path)}
                              >
                                <Icon name="folder" size="sm" className="shrink-0 text-subtle" />
                                <span className="min-w-0 flex-1 truncate text-[12.5px] text-fg">
                                  {file.rel_path.split('/').filter(Boolean).pop() || file.rel_path}
                                </span>
                              </button>
                            ) : (
                              <>
                                <Icon name="files" size="sm" className="shrink-0 text-subtle" />
                                <span className="min-w-0 flex-1 truncate text-[12.5px] text-fg">
                                  {file.rel_path.split('/').filter(Boolean).pop() || file.rel_path}
                                </span>
                              </>
                            )}
                            <span className="w-[88px] shrink-0 text-right text-[11.5px] text-subtle">
                              {file.is_dir ? '目录' : fmtSize(file.size)}
                            </span>
                            <span className="w-[110px] shrink-0 text-right">
                              {file.is_dir ? (
                                <span className="text-[11.5px] text-subtle">—</span>
                              ) : (
                                <span title={file.error || stateAction(file.state)}>
                                  <Badge tone={stateTone(file.state)}>
                                    {FILE_STATE_LABEL[file.state]}
                                    {file.state === 'downloading' && file.progress > 0
                                      ? ` ${file.progress}%`
                                      : ''}
                                  </Badge>
                                </span>
                              )}
                            </span>
                            {file.state === 'failed' && !file.is_dir && (
                              <Button
                                size="sm"
                                variant="ghost"
                                onClick={() => void retryDownload(file.rel_path)}
                              >
                                重试下载
                              </Button>
                            )}
                          </div>
                        ))}
                        {filesOnly.some((f) => f.state === 'failed' && f.error) && (
                          <div className="px-4 py-2 text-[11.5px] text-danger-700">
                            {filesOnly
                              .filter((f) => f.state === 'failed' && f.error)
                              .slice(0, 3)
                              .map((f) => `${f.rel_path}：${f.error}`)
                              .join('；')}
                          </div>
                        )}
                      </div>
                    )}

                    {/* 分页条 */}
                    {total > 0 && (
                      <div className="flex items-center justify-between border-t border-line-subtle px-4 py-2 text-[11.5px] text-subtle">
                        <span>
                          共 {total} 项 · 第 {Math.floor(offset / PAGE_SIZE) + 1} /{' '}
                          {Math.max(1, Math.ceil(total / PAGE_SIZE))} 页
                        </span>
                        <div className="flex items-center gap-1">
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={offset <= 0}
                            onClick={() => goPage(Math.max(0, offset - PAGE_SIZE))}
                          >
                            上一页
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={offset + PAGE_SIZE >= total}
                            onClick={() => goPage(offset + PAGE_SIZE)}
                          >
                            下一页
                          </Button>
                        </div>
                      </div>
                    )}
                  </>
                )}
              </>
            )}
          </div>
        </div>
      )}

      {/* 新建 / 编辑 */}
      {showForm && (
        <Modal
          open
          title={editingId ? '编辑挂载点' : '新建挂载点'}
          icon="sync"
          width={560}
          onClose={() => setShowForm(false)}
          footer={
            <>
              <Button variant="ghost" onClick={() => setShowForm(false)}>
                取消
              </Button>
              <Button variant="primary" icon="checked" onClick={() => void submitForm()}>
                保存
              </Button>
            </>
          }
        >
          <div className="space-y-3">
            <div>
              <div className="mb-1.5 text-[12px] font-medium text-muted">名称</div>
              <input
                className="input"
                placeholder="例如：照片库"
                value={form.name}
                onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
              />
            </div>

            <div>
              <div className="mb-1.5 text-[12px] font-medium text-muted">远端磁盘</div>
              <div className="relative">
                <button
                  type="button"
                  className="input flex w-full items-center justify-between text-left"
                  onClick={() => setDiskOpen((v) => !v)}
                >
                  <span className={selectedDiskName ? 'text-fg' : 'text-subtle'}>
                    {selectedDiskName || '请选择磁盘'}
                  </span>
                  <Icon name="expand" size="sm" />
                </button>
                {diskOpen && (
                  <>
                    <div className="fixed inset-0 z-10" onClick={() => setDiskOpen(false)} />
                    <div
                      className="absolute left-0 right-0 top-[calc(100%+6px)] z-20 overflow-hidden rounded-xl border border-line-subtle bg-surface py-1"
                      style={{ boxShadow: 'var(--e3)' }}
                    >
                      {disks.map((disk) => (
                        <button
                          key={disk.id}
                          type="button"
                          className="flex w-full items-center justify-between px-3 py-2 text-left text-[13px] hover:bg-hover"
                          onClick={() => {
                            setForm((f) => ({ ...f, disk_id: disk.id, remote_path: '' }));
                            setDiskOpen(false);
                          }}
                        >
                          <span>{disk.name}</span>
                          {disk.id === form.disk_id && (
                            <Icon name="checked" size="sm" className="text-brand-600" />
                          )}
                        </button>
                      ))}
                    </div>
                  </>
                )}
              </div>
            </div>

            <div>
              <div className="mb-1.5 text-[12px] font-medium text-muted">远端子目录</div>
              <div className="flex items-center gap-2">
                <input
                  className="input flex-1"
                  placeholder="磁盘内子目录，留空表示根目录"
                  value={form.remote_path}
                  onChange={(e) => setForm((f) => ({ ...f, remote_path: e.target.value }))}
                />
                <Button
                  size="sm"
                  icon="folder"
                  disabled={!form.disk_id}
                  onClick={() => setShowRemotePicker(true)}
                >
                  选择…
                </Button>
              </div>
            </div>

            <div>
              <div className="mb-1.5 text-[12px] font-medium text-muted">本地缓存目录</div>
              <div className="flex items-center gap-2">
                <input
                  className="input flex-1"
                  placeholder="选择或粘贴本地目录绝对路径"
                  value={form.local_path}
                  onChange={(e) => setForm((f) => ({ ...f, local_path: e.target.value }))}
                />
                <Button size="sm" icon="folder" onClick={() => void browseLocal()}>
                  浏览…
                </Button>
              </div>
            </div>

            <div className="rounded-lg border border-line-subtle px-3 py-2.5 text-[11.5px] text-subtle">
              新建后开关默认关闭；打开后本地目录与远端自动保持一致。
              本地删除只删本地缓存，不会删除远端文件。
            </div>
          </div>
        </Modal>
      )}

      {/* 远端目录选择（复用目录树弹窗） */}
      {showRemotePicker && form.disk_id > 0 && (
        <DirTreeModal
          diskId={form.disk_id}
          diskName={selectedDiskName}
          onSelect={(path) => {
            setForm((f) => ({ ...f, remote_path: path }));
            setShowRemotePicker(false);
          }}
          onClose={() => setShowRemotePicker(false)}
        />
      )}

      {deleteTarget && (
        <ConfirmDialog
          title="确认删除"
          message={`确定要删除挂载点「${deleteTarget.name}」吗？远端文件与本地已下载的文件都不会被删除。`}
          confirmLabel="删除"
          danger
          onConfirm={() => void confirmDelete()}
          onCancel={() => setDeleteTarget(null)}
        />
      )}
    </div>
  );
}
