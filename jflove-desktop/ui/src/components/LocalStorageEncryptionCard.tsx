/**
 * 本地存储加密状态卡片（v1.12.0：从设置页移到「安全状态」页）
 *
 * 数据源：Python 桥 `security.localEncryptionStatus`（只读磁盘扫描，不碰 /api/v1）。
 * 展示算法 / 密钥来源 / 已加密与明文文件数 / 存储路径 + 重新检测。
 */
import { useEffect, useState } from 'react';
import { callBridge } from '../utils/desktop-bridge';
import { Button } from './ui';

/** 本地存储加密报告（Python 侧 `local_crypto.storage_encryption_report()` 的投影） */
interface LocalEncryptionFile {
  name: string;
  encrypted: boolean;
  bytes: number;
}

interface LocalEncryptionReport {
  ok: boolean;
  dek_source: string;
  files: LocalEncryptionFile[];
  plaintext_files: string[];
  /** 信封形态但无法解密（密钥不匹配/文件损坏） */
  undecryptable_files?: string[];
  excluded: string[];
  storage_dir: string;
  checked_at: string;
}

/** DEK 来源 → 界面文案 */
function dekSourceLabel(source: string): string {
  switch (source) {
    case 'keyring':
      return '操作系统密钥库（keyring）';
    case 'local-file':
      return '本地密钥文件（storage/.local-dek，权限 0600）';
    case 'none':
      return '不可用（请检查系统密钥库）';
    default:
      return source;
  }
}

export function LocalStorageEncryptionCard() {
  const [encReport, setEncReport] = useState<LocalEncryptionReport | null>(null);
  const [encLoading, setEncLoading] = useState(false);
  const [encError, setEncError] = useState<string | null>(null);

  const loadEncryptionStatus = async () => {
    setEncLoading(true);
    setEncError(null);
    try {
      setEncReport(await callBridge<LocalEncryptionReport>(
        'security', 'localEncryptionStatus', {},
      ));
    } catch (e) {
      setEncError(e instanceof Error ? e.message : String(e));
    } finally {
      setEncLoading(false);
    }
  };

  useEffect(() => {
    void loadEncryptionStatus();
  }, []);

  return (
    <div>
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0 text-[11.5px] leading-relaxed text-subtle">
          {encReport
            ? encReport.ok
              ? '全部配置文件均为密文信封且可正常解密'
              : (encReport.undecryptable_files?.length ?? 0) > 0
                ? `${encReport.undecryptable_files?.length} 个文件无法解密（密钥不匹配或文件损坏）`
                : `${encReport.plaintext_files.length} 个配置文件仍是明文，建议重新启动以触发迁移`
            : encLoading
              ? '正在检测…'
              : '尚未检测'}
        </div>
        <Button size="sm" icon="refresh" loading={encLoading} onClick={() => void loadEncryptionStatus()}>
          重新检测
        </Button>
      </div>

      {encError && (
        <div className="mt-2 text-[11.5px] text-danger-700" role="alert">
          检测失败：{encError}
        </div>
      )}

      {encReport && (
        <>
          <div className="mt-3 grid grid-cols-2 gap-x-4 gap-y-1.5 text-[11.5px]">
            <div className="text-subtle">加密算法</div>
            <div className="text-fg">AES-256-GCM</div>
            <div className="text-subtle">密钥来源</div>
            <div className="text-fg">{dekSourceLabel(encReport.dek_source)}</div>
            <div className="text-subtle">已加密文件</div>
            <div className="text-fg">{encReport.files.filter(f => f.encrypted).length} 个</div>
            <div className="text-subtle">明文文件</div>
            <div className={encReport.ok ? 'text-fg' : 'text-danger-700'}>
              {encReport.plaintext_files.length} 个
            </div>
            <div className="text-subtle">存储路径</div>
            <div className="break-all text-fg">{encReport.storage_dir}</div>
          </div>
          {encReport.plaintext_files.length > 0 && (
            <div className="mt-2 break-all rounded-md border border-danger-500/25 bg-danger-50 px-3 py-2 text-[11px] text-danger-700">
              明文文件：{encReport.plaintext_files.join('、')}
            </div>
          )}
          {(encReport.undecryptable_files?.length ?? 0) > 0 && (
            <div className="mt-2 break-all rounded-md border border-danger-500/25 bg-danger-50 px-3 py-2 text-[11px] text-danger-700" role="alert">
              <div className="font-medium">以下文件无法解密（数据可能不可恢复）</div>
              <div className="mt-1">{encReport.undecryptable_files?.join('、')}</div>
              <div className="mt-1">请勿清空密钥；可尝试从服务端恢复 DEK 后重新检测。</div>
            </div>
          )}
          <div className="mt-2 text-[10.5px] leading-relaxed text-subtle">
            草稿目录（scratch）与本地 SQLite 索引不参与加密（需求 §5 决策）。
            检测时间：{new Date(encReport.checked_at).toLocaleString('zh-CN')}
          </div>
        </>
      )}
    </div>
  );
}
