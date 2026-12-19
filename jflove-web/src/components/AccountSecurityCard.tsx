/**
 * 账号安全卡片（v1.11.2 需求 FR-1 / 设计文档 v1.11.2 §4.2）
 *
 * 挂载位置：设置页「账号」区域（`SettingsPage.tsx`），管理员与普通用户都可见。
 *
 * 提供三件事：
 *   1. **修改密码**（原密码 + 新密码 + 确认新密码；两次不一致本地拦截）。
 *   2. **开启两步验证**（二维码 / Base32 → 6 位验证码 → 8 个恢复码只显示一次）。
 *   3. **重置两步验证**（必须输入当前密码 + 红色警示：全部设备下线）。
 *
 * 安全 / 交互约束（Web 端硬约束 §1）：
 *   - 每个会发请求的 handler 都用 try/catch 包住，失败用 `toast.error` 展示
 *     `e.message`，并**保持弹窗打开**（保留已填内容便于修正重试）。
 *   - 改密 / 重置成功后服务端已吊销全部令牌 ⇒ 这里清本地会话并回登录页。
 *   - TOTP 密钥 / 恢复码只在本组件内存里渲染，不走第三方服务（`QrCode` 本地绘制）。
 */

import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router';
import { userService } from '../services/user-service';
import { useAuthStore } from '../stores/auth-store';
import { QrCode } from './QrCode';
import { Badge, Button, Icon, Modal, toast } from './ui';
import type { TotpSetupBegin, TotpStatus } from '../types/models';

/** 把未知异常转成可展示文案 */
function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export function AccountSecurityCard() {
  const navigate = useNavigate();

  // ── 状态 ──
  const [status, setStatus] = useState<TotpStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [statusError, setStatusError] = useState<string | null>(null);

  const loadStatus = useCallback(async () => {
    setLoading(true);
    setStatusError(null);
    try {
      setStatus(await userService.getMyTotpStatus());
    } catch (e) {
      // 失败必须可见：否则用户看到的是「状态一直是未启用」
      setStatusError(errText(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  /**
   * 清本地会话并回登录页。
   *
   * 服务端在改密 / 重置 TOTP 成功后已吊销全部令牌，因此本地必须清干净
   * （`logout()` 会尝试通知服务端，失败也照常清理）。
   */
  const leaveToLogin = async () => {
    try {
      await useAuthStore.getState().logout();
    } catch (e) {
      console.warn('[account-security] 清理本地会话时出错（仍会跳登录页）：', e);
    }
    navigate('/login', { replace: true });
  };

  // ── 修改密码 ──
  const [pwOpen, setPwOpen] = useState(false);
  const [oldPwd, setOldPwd] = useState('');
  const [newPwd, setNewPwd] = useState('');
  const [confirmPwd, setConfirmPwd] = useState('');
  const [pwBusy, setPwBusy] = useState(false);

  const handleChangePassword = async () => {
    if (!oldPwd || !newPwd) {
      toast.error('请填写完整', '原密码与新密码都不能为空');
      return;
    }
    // 本地拦截：两次新密码不一致时不发请求（需求 FR-1.1）
    if (newPwd !== confirmPwd) {
      toast.error('两次输入的新密码不一致', '请重新确认新密码');
      return;
    }
    setPwBusy(true);
    try {
      await userService.changeOwnPassword(oldPwd, newPwd);
    } catch (e) {
      toast.error('修改密码失败', errText(e));
      setPwBusy(false);
      return; // 保持弹窗与已填内容
    }
    setPwBusy(false);
    setPwOpen(false);
    setOldPwd('');
    setNewPwd('');
    setConfirmPwd('');
    toast.success('密码已修改', '全部设备已下线，请使用新密码重新登录');
    await leaveToLogin();
  };

  // ── 开启两步验证 ──
  const [setupOpen, setSetupOpen] = useState(false);
  const [setup, setSetup] = useState<TotpSetupBegin | null>(null);
  const [setupCode, setSetupCode] = useState('');
  const [setupBusy, setSetupBusy] = useState(false);
  const [setupError, setSetupError] = useState<string | null>(null);
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);

  const handleBeginSetup = async () => {
    setSetupOpen(true);
    setSetupBusy(true);
    setSetup(null);
    setSetupCode('');
    setSetupError(null);
    setRecoveryCodes([]);
    try {
      setSetup(await userService.beginTotpSetup());
    } catch (e) {
      setSetupError(errText(e));
      toast.error('无法开启两步验证', errText(e));
    } finally {
      setSetupBusy(false);
    }
  };

  const handleConfirmSetup = async () => {
    if (!setup) return;
    const code = setupCode.replace(/\s/g, '');
    if (!/^\d{6}$/.test(code)) {
      toast.error('验证码格式不正确', '请输入认证器显示的 6 位数字');
      return;
    }
    setSetupBusy(true);
    try {
      const res = await userService.confirmTotpSetup(setup.challenge_token, code);
      setRecoveryCodes(res.recovery_codes);
      toast.success('两步验证已启用', '请立即保存恢复码（关闭后无法再次查看）');
    } catch (e) {
      toast.error('验证码校验失败', errText(e));
    } finally {
      setSetupBusy(false);
    }
  };

  /** 用户确认「我已保存」→ 关闭弹窗并回登录页（v1.12.0：开启 TOTP 后全部令牌已吊销） */
  const handleFinishSetup = async () => {
    setSetupOpen(false);
    setSetup(null);
    setSetupCode('');
    setRecoveryCodes([]);
    toast.success('两步验证已启用', '全部设备已下线，请使用新方式重新登录');
    await leaveToLogin();
  };

  // ── 重置两步验证 ──
  const [resetOpen, setResetOpen] = useState(false);
  const [resetPwd, setResetPwd] = useState('');
  const [resetBusy, setResetBusy] = useState(false);

  const handleResetTotp = async () => {
    if (!resetPwd) {
      toast.error('请输入当前密码', '重置两步验证需要验证当前密码');
      return;
    }
    setResetBusy(true);
    try {
      await userService.resetMyTotp(resetPwd);
    } catch (e) {
      toast.error('重置两步验证失败', errText(e));
      setResetBusy(false);
      return; // 保持弹窗
    }
    setResetBusy(false);
    setResetOpen(false);
    setResetPwd('');
    toast.success('两步验证已重置', '全部设备已下线，请重新登录后重新配置');
    await leaveToLogin();
  };

  // ── 状态展示 ──
  let stateLabel = '检测中…';
  let stateTone: 'success' | 'warning' | 'neutral' = 'neutral';
  let stateIcon: 'checked' | 'warning' | 'locked' = 'locked';
  if (status) {
    if (status.enabled) {
      stateLabel = status.required ? '已启用（管理员强制）' : '已启用';
      stateTone = 'success';
      stateIcon = 'checked';
    } else if (status.required) {
      stateLabel = '被强制（未配置）';
      stateTone = 'warning';
      stateIcon = 'warning';
    } else {
      stateLabel = '未启用';
      stateTone = 'neutral';
      stateIcon = 'locked';
    }
  }

  return (
    <div className="flex flex-col gap-3">
      {/* 状态行 */}
      <div className="flex items-center justify-between gap-3">
        <span className="text-[13px] text-muted">两步验证</span>
        {statusError ? (
          <button
            type="button"
            className="text-[12px] text-fg-brand underline"
            onClick={() => void loadStatus()}
          >
            状态读取失败，点击重试
          </button>
        ) : (
          <Badge tone={stateTone} icon={stateIcon}>
            {loading && !status ? '检测中…' : stateLabel}
          </Badge>
        )}
      </div>

      {status?.required && !status.enabled && (
        <div className="rounded-md border border-warn/40 bg-warn/10 p-2.5 text-[11.5px] text-muted">
          管理员要求启用两步验证。请点击「开启两步验证」完成配置，否则下次登录会被强制引导。
        </div>
      )}
      {status?.enabled && status.required && (
        <div className="rounded-md border border-line-subtle bg-surface-2 p-2.5 text-[11.5px] text-muted">
          管理员强制启用：重置后仍需重新配置，不能直接关闭。
        </div>
      )}

      {loading && !status && (
        <div className="text-[11.5px] text-subtle">正在读取两步验证状态…</div>
      )}

      {/* 操作按钮 */}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" icon="permissions" onClick={() => setPwOpen(true)}>
          修改密码
        </Button>
        {!status?.enabled && (
          <Button size="sm" variant="primary" icon="locked" onClick={() => void handleBeginSetup()}>
            开启两步验证
          </Button>
        )}
        {status?.enabled && (
          <Button
            size="sm"
            variant="ghost"
            icon="warning"
            className="btn-danger-ghost"
            onClick={() => { setResetPwd(''); setResetOpen(true); }}
          >
            重置两步验证
          </Button>
        )}
      </div>

      {/* 修改密码弹窗 */}
      {pwOpen && (
        <Modal
          open
          title="修改密码"
          icon="permissions"
          width={440}
          onClose={() => setPwOpen(false)}
          footer={
            <>
              <Button variant="ghost" onClick={() => setPwOpen(false)}>
                取消
              </Button>
              <Button variant="primary" loading={pwBusy} disabled={pwBusy} onClick={() => void handleChangePassword()}>
                确认修改
              </Button>
            </>
          }
        >
          <div className="mb-2 rounded-md border border-warn/40 bg-warn/10 p-2.5 text-[11.5px] text-muted">
            修改成功后全部设备下线，需要重新登录。
          </div>
          <label className="mb-1 block text-[13px] font-medium text-muted" htmlFor="acct-old-pwd">
            原密码
          </label>
          <input
            id="acct-old-pwd"
            type="password"
            className="input mb-3"
            value={oldPwd}
            onChange={e => setOldPwd(e.target.value)}
            autoComplete="current-password"
          />
          <label className="mb-1 block text-[13px] font-medium text-muted" htmlFor="acct-new-pwd">
            新密码
          </label>
          <input
            id="acct-new-pwd"
            type="password"
            className="input mb-3"
            value={newPwd}
            onChange={e => setNewPwd(e.target.value)}
            autoComplete="new-password"
          />
          <label className="mb-1 block text-[13px] font-medium text-muted" htmlFor="acct-confirm-pwd">
            确认新密码
          </label>
          <input
            id="acct-confirm-pwd"
            type="password"
            className="input"
            value={confirmPwd}
            onChange={e => setConfirmPwd(e.target.value)}
            autoComplete="new-password"
          />
          <p className="mt-2 text-[11.5px] text-subtle">
            密码策略由服务端校验（至少 8 字节、非弱口令、不含用户名）。
          </p>
        </Modal>
      )}

      {/* 开启两步验证弹窗 */}
      {setupOpen && (
        <Modal
          open
          title="开启两步验证"
          // 展示一次性恢复码时禁止 Esc / 点遮罩关闭（审查 M-9）：
          // 误关即永久丢失，只能请管理员重置
          closable={recoveryCodes.length === 0}
          icon="locked"
          width={520}
          onClose={() => setSetupOpen(false)}
          footer={
            recoveryCodes.length > 0 ? (
              <Button variant="primary" icon="checked" onClick={() => void handleFinishSetup()}>
                我已保存，完成
              </Button>
            ) : (
              <>
                <Button variant="ghost" onClick={() => setSetupOpen(false)}>
                  取消
                </Button>
                <Button
                  variant="primary"
                  loading={setupBusy}
                  disabled={setupBusy || !setup}
                  onClick={() => void handleConfirmSetup()}
                >
                  确认启用
                </Button>
              </>
            )
          }
        >
          {recoveryCodes.length > 0 ? (
            <>
              <div className="mb-3 rounded-md border border-warn/40 bg-warn/10 p-3">
                <p className="m-0 text-[13px] font-medium text-fg">请立即保存以下恢复码</p>
                <p className="mt-1 mb-0 text-[12px] text-muted">
                  手机丢失且无法接收验证码时，可用其中任意一个登录。
                  <strong>每个只能使用一次，关闭本弹窗后无法再次查看。</strong>
                </p>
              </div>
              <div className="grid grid-cols-2 gap-2 rounded-md border border-line bg-surface-2 p-3">
                {recoveryCodes.map(c => (
                  <code key={c} className="tabular select-all text-[13px] text-fg">{c}</code>
                ))}
              </div>
            </>
          ) : (
            <>
              {setupBusy && !setup ? (
                <div className="py-6 text-center text-[13px] text-subtle">正在生成密钥…</div>
              ) : setup ? (
                <>
                  <div className="mb-3 rounded-md border border-line bg-surface-2 p-3 text-[13px] text-muted">
                    用认证器 App（如 Google Authenticator、Microsoft Authenticator）扫描下方二维码或手动输入密钥。
                  </div>
                  {setup.provisioning_uri && (
                    <div className="mb-3 flex flex-col items-center gap-2 rounded-md border border-line bg-white p-3">
                      <QrCode value={setup.provisioning_uri} size={168} />
                      <p className="m-0 text-[11px] text-muted">用认证器扫码</p>
                    </div>
                  )}
                  <label className="mb-1 block text-[13px] font-medium text-muted">
                    密钥（手动输入用）
                  </label>
                  <code className="mb-3 block select-all break-all rounded-md border border-line bg-surface-2 p-2 text-[12px] text-fg">
                    {setup.secret_base32}
                  </code>
                  <label className="mb-1 block text-[13px] font-medium text-muted" htmlFor="acct-totp-code">
                    认证器显示的 6 位验证码
                  </label>
                  <input
                    id="acct-totp-code"
                    type="text"
                    inputMode="numeric"
                    maxLength={6}
                    value={setupCode}
                    onChange={e => setSetupCode(e.target.value)}
                    onKeyDown={e => e.key === 'Enter' && void handleConfirmSetup()}
                    className="input tabular text-center tracking-[0.3em] text-lg"
                    placeholder="000000"
                  />
                </>
              ) : (
                <div className="rounded-md border border-line bg-surface-2 p-3 text-[13px] text-muted">
                  {setupError
                    ? `获取密钥失败：${setupError}`
                    : '正在准备两步验证配置…'}
                  <Button className="mt-3" size="sm" icon="refresh" onClick={() => void handleBeginSetup()}>
                    重试
                  </Button>
                </div>
              )}
            </>
          )}
        </Modal>
      )}

      {/* 重置两步验证弹窗 */}
      {resetOpen && (
        <Modal
          open
          title="重置两步验证"
          icon="warning"
          width={440}
          onClose={() => setResetOpen(false)}
          footer={
            <>
              <Button variant="ghost" onClick={() => setResetOpen(false)}>
                取消
              </Button>
              <Button
                variant="danger"
                loading={resetBusy}
                disabled={resetBusy}
                onClick={() => void handleResetTotp()}
              >
                确认重置
              </Button>
            </>
          }
        >
          <div
            className="mb-3 rounded-md border p-3 text-[12.5px]"
            style={{ borderColor: 'var(--danger-500)', color: 'var(--danger-700)', backgroundColor: 'var(--danger-50)' }}
          >
            <div className="mb-1 flex items-center gap-1.5 font-semibold">
              <Icon name="warning" size="sm" />
              重置后全部设备立即下线
            </div>
            当前认证器将被解绑，需要用当前密码确认身份，之后重新登录并重新扫码配置。
          </div>
          <label className="mb-1 block text-[13px] font-medium text-muted" htmlFor="acct-reset-pwd">
            当前密码
          </label>
          <input
            id="acct-reset-pwd"
            type="password"
            className="input"
            value={resetPwd}
            onChange={e => setResetPwd(e.target.value)}
            onKeyDown={e => e.key === 'Enter' && void handleResetTotp()}
            autoComplete="current-password"
          />
        </Modal>
      )}
    </div>
  );
}
