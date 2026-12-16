import { useEffect, useState } from 'react';
import { useAuthStore } from '../stores/auth-store';
import { authService } from '../services/auth-service';
import { getSessionId, getKeyExchangeTime, isEncrypted } from '../utils/session';
// 仅类型引用（运行时用动态 import，避免把 local-crypto 拉进首屏 chunk 的静态依赖图）
import type { LocalStorageScanResult } from '../utils/local-crypto';
import { PageHeader } from '../components/PageHeader';
import { Badge, Button, Card, Icon, toast, type IconName } from '../components/ui';
import { formatElapsed } from '../utils/format';

/**
 * 安全状态页
 *
 * v1.5.0：✅/❌ emoji 换矢量图标徽标；卡片套令牌；刷新提示由手写 DOM
 * 改为全站统一 Toast（需求 AC-4/AC-5/AC-6）。
 *
 * v1.11.2：新增「本地存储加密」卡片 —— 展示 `jflove_*` localStorage 条目的
 * 已加密 / 明文数量与 DEK 可用性，并提供「重新检测」（需求 FR-3.3 / AC-9）。
 */
export function SecurityPage({ embedded = false }: { embedded?: boolean }) {
  const { username, role } = useAuthStore();
  const [refreshing, setRefreshing] = useState(false);
  // 定时刷新：免登录恢复后会话为异步建立，5 秒轮询一次以反映最新状态
  const [, setTick] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setTick(n => n + 1), 5000);
    return () => clearInterval(timer);
  }, []);

  const sessionId = getSessionId();
  const keyExchangeTime = getKeyExchangeTime();
  const encrypted = isEncrypted();

  // ── 本地存储加密状态（v1.11.2） ──
  const [scan, setScan] = useState<LocalStorageScanResult | null>(null);
  // loading 初值必须为 true（Web 端硬约束 §3：初值 false 会先渲染假的空态）
  const [scanning, setScanning] = useState(true);

  const handleScan = async () => {
    setScanning(true);
    try {
      // 动态加载：安全状态页不是首屏路径，没必要把加密模块打进主 chunk
      const { scanLocalStorage } = await import('../utils/local-crypto');
      setScan(await scanLocalStorage());
    } catch (e) {
      toast.error('检测本地存储加密状态失败', e instanceof Error ? e.message : undefined);
    } finally {
      setScanning(false);
    }
  };

  useEffect(() => {
    void handleScan();
    // 只在挂载时检测一次；「重新检测」按钮负责后续刷新
  }, []);

  /**
   * 本地存储加密状态徽标：全部为密文**且都能解密**才算「全部加密」。
   *
   * v1.11.2 复核 N-8：早期只判 `plaintext === 0`，于是"全部条目被错误 DEK 加密"
   * 也显示绿色（结构合法但一条都解不开，刷新后全部 invalid tag）。
   */
  // G-7：DEK 不可用时所有条目其实一条都解不开，不能给绿色徽标
  const storageOk = !!scan && scan.total > 0 && scan.dekAvailable
    && scan.plaintext === 0 && scan.undecryptable === 0;

  /** 会话已持续的时长（秒） */
  const durationSeconds = keyExchangeTime ? Date.now() / 1000 - keyExchangeTime : 0;
  const duration = keyExchangeTime ? formatElapsed(durationSeconds) : '—';

  const handleRefresh = async () => {
    setRefreshing(true);
    try {
      await authService.refreshSessionKey();
      toast.success('会话密钥已刷新', '后续通信使用新密钥');
    } catch (e) {
      toast.error('刷新失败', e instanceof Error ? e.message : undefined);
    } finally {
      setRefreshing(false);
    }
  };

  return (
    <div>
      {/* 嵌入移动端设置页时使用 h3 标题，避免页面出现多个 h1（Bug#11） */}
      {embedded ? (
        <h3 className="mb-2 text-[15px] font-semibold">安全状态</h3>
      ) : (
        <PageHeader title="安全状态" subtitle="会话与加密通道" />
      )}
      <div className={embedded ? '' : 'p-4'}>
        <Card pad="none">
          <StatusRow
            label="会话状态"
            icon={encrypted ? 'locked' : 'warning'}
            value={
              <Badge tone={encrypted ? 'success' : 'danger'} icon={encrypted ? 'checked' : 'alert'}>
                {encrypted ? '已加密（ChaCha20-Poly1305）' : '未建立加密会话'}
              </Badge>
            }
          />
          <StatusRow
            label="Session ID"
            value={<span className="mono text-[12.5px]">{sessionId ? `${sessionId.slice(0, 8)}…` : '—'}</span>}
          />
          <StatusRow
            label="密钥交换时间"
            value={
              keyExchangeTime
                ? `${new Date(keyExchangeTime * 1000).toLocaleString('zh-CN')}（持续 ${duration}）`
                : '—'
            }
          />
          <StatusRow
            label="当前用户"
            value={`${username || '—'}${role === 'admin' ? '（管理员）' : ''}`}
          />
          <StatusRow label="加密算法" value="X25519 ECDH + HKDF-SHA256" />
          <StatusRow label="前向保密" value="已启用（临时密钥、私钥用完即销毁）" />
        </Card>

        <Button
          variant="primary"
          className="mt-4 w-full"
          icon="refresh"
          loading={refreshing}
          disabled={refreshing || !encrypted}
          onClick={handleRefresh}
        >
          {refreshing ? '刷新中…' : '刷新会话密钥'}
        </Button>

        <p className="mt-2 text-center text-[11.5px] text-subtle">
          刷新后原会话密钥立即失效，需重新进行密钥交换
        </p>

        {/* v1.11.2：本地存储加密状态（可验证，不只靠"听说加密了"） */}
        <h3 className="mt-5 mb-2 text-[13px] font-semibold text-fg">本地存储加密</h3>
        <Card pad="none">
          <StatusRow
            label="加密条目"
            icon="locked"
            value={
              scan ? (
                <Badge tone={storageOk ? 'success' : 'warning'} icon={storageOk ? 'checked' : 'alert'}>
                  {scan.dekAvailable
                    ? `${scan.encrypted} / ${scan.total} 已加密`
                    : `${scan.encrypted} / ${scan.total} 已加密（DEK 不可用，无法校验）`}
                </Badge>
              ) : (
                <span className="text-[12.5px] text-subtle">{scanning ? '检测中…' : '—'}</span>
              )
            }
          />
          <StatusRow
            label="明文条目"
            value={
              scan ? (
                <Badge tone={scan.plaintext > 0 ? 'danger' : 'success'} icon={scan.plaintext > 0 ? 'alert' : 'checked'}>
                  {scan.plaintext > 0 ? `${scan.plaintext} 条明文` : '无明文'}
                </Badge>
              ) : (
                <span className="text-[12.5px] text-subtle">—</span>
              )
            }
          />
          <StatusRow
            label="DEK 可用性（IndexedDB）"
            value={
              scan ? (
                <Badge tone={scan.dekAvailable ? 'success' : 'danger'} icon={scan.dekAvailable ? 'checked' : 'close'}>
                  {scan.dekAvailable ? '可用（加密落盘生效）' : '不可用（仅内存态，不落明文）'}
                </Badge>
              ) : (
                <span className="text-[12.5px] text-subtle">—</span>
              )
            }
          />
          <StatusRow label="加密算法" value="ChaCha20-Poly1305（DEK 存 IndexedDB）" />
          {!!scan && scan.undecryptable > 0 && (
            <div
              className="mt-3 rounded-md border px-3 py-2 text-[11.5px]"
              style={{
                backgroundColor: 'var(--danger-50)',
                borderColor: 'rgb(239 68 68 / 0.3)',
                color: 'var(--danger-700)',
              }}
              role="alert"
            >
              <div className="font-medium">
                有 {scan.undecryptable} 条已加密条目无法解密
              </div>
              <div className="mt-1">
                当前 DEK 与这些条目不匹配（换浏览器 / 密钥被覆盖）。请勿清空站点数据，
                可尝试从服务端恢复 DEK 后刷新。
              </div>
              <div className="mt-1 break-all text-[10.5px]">
                {scan.keys.filter(k => k.encrypted).map(k => <span key={k.key} className="mr-2">{k.key}</span>)}
              </div>
            </div>
          )}

          {!!scan && scan.plaintext > 0 && (
            <div className="border-b border-line-subtle px-4 py-3 last:border-b-0">
              <div className="mb-1 text-[11.5px] text-subtle">仍为明文的条目（下次刷新会自动迁移）</div>
              <div className="mono flex flex-col gap-0.5 text-[11.5px] break-all text-muted">
                {scan.keys.filter(k => !k.encrypted).map(k => <span key={k.key}>{k.key}</span>)}
              </div>
            </div>
          )}
        </Card>

        <Button
          className="mt-3 w-full"
          icon="refresh"
          loading={scanning}
          disabled={scanning}
          onClick={() => void handleScan()}
        >
          {scanning ? '检测中…' : '重新检测'}
        </Button>

        <p className="mt-2 text-center text-[11.5px] text-subtle">
          IndexedDB 不可用（隐私模式等）时不会明文落盘，数据只保留在内存中
        </p>
        <div className="mt-2 rounded-md border border-line-subtle bg-surface px-3 py-2 text-[10.5px] leading-relaxed text-subtle">
          <div className="font-medium text-muted">安全边界（如实说明）</div>
          <div className="mt-1">
            本加密挡的是只扫 localStorage 的工具、其他源页面与同步工具的明文检索；
            <span className="text-danger-700">不挡</span>整份浏览器 profile 的离线分析
            —— DEK 与密文都在同一个 profile（DEK 在 IndexedDB，密文在 localStorage），
            拷贝 profile 后可同时取得。真机实测可解出 token / refresh token。
            真正的防线是不引入 XSS、短命 token 与 refresh 一次性轮换。
          </div>
        </div>
      </div>
    </div>
  );
}

function StatusRow({
  label,
  value,
  icon,
}: {
  label: string;
  value: React.ReactNode;
  icon?: IconName;
}) {
  return (
    <div className="flex items-center justify-between gap-3 border-b border-line-subtle px-4 py-3 last:border-b-0">
      <span className="flex shrink-0 items-center gap-2 text-[13px] text-muted">
        {icon && <Icon name={icon} size="sm" />}
        {label}
      </span>
      <span className="min-w-0 text-right text-[13px] break-words text-fg">{value}</span>
    </div>
  );
}
