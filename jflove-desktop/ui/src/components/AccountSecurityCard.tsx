/**
 * 账号安全卡片（v1.11.2，需求 FR-1 / 设计 §3.1）
 *
 * 挂载在 `SettingsPage` 的「账号」区域，提供：
 *   1. 两步验证状态（已启用 / 未启用 / 被管理员强制）；
 *   2. 自助修改密码（原密码 + 新密码 + 确认；两次不一致**本地拦截**）；
 *   3. 开启两步验证三步流程：二维码 + Base32 密钥 → 6 位验证码 → 8 个恢复码（只展示一次）；
 *   4. 重置两步验证（当前密码 + 红色警示「全部设备下线」）。
 *
 * 安全边界（AGENTS.md §9）：
 *   - 所有请求经 `user-service` → `http-client` → 桥 → Python（渲染层无网络出口）；
 *   - 令牌 / 密钥不进渲染层：`challenge_token` 只是服务端中间态句柄，不是长期密钥；
 *   - 恢复码只在此处展示一次，关闭弹窗即不可再查（丢失只能由管理员重置）。
 *
 * 改密 / 重置成功后：服务端已吊销全部令牌，客户端必须**清会话并回登录页**。
 */

import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router';
import { userService, type MyTotpStatus, type TotpSetupStart } from '../services/user-service';
import { useAuthStore } from '../stores/auth-store';
import { clearSession } from '../utils/session';
import { QrCode } from './QrCode';
import { Badge, Button, Icon, Modal, toast } from './ui';

/** 错误对象 → 可读文案（服务端 detail 已经过加密信封解密） */
function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** 两步验证状态徽标（「已启用 / 未启用 / 被强制」） */
function TotpBadge({ status }: { status: MyTotpStatus }) {
  if (status.enabled) {
    return <Badge tone="success" icon="checked">已启用</Badge>;
  }
  if (status.required) {
    return <Badge tone="warning" icon="warning">被强制</Badge>;
  }
  return <Badge tone="neutral" icon="close">未启用</Badge>;
}

export function AccountSecurityCard() {
  const navigate = useNavigate();
  const isAdmin = useAuthStore((s) => s.isAdmin);

  // ── 状态 ──────────────────────────────────────────
  const [status, setStatus] = useState<MyTotpStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [statusLoading, setStatusLoading] = useState(true);

  const reloadStatus = async () => {
    setStatusLoading(true);
    setStatusError(null);
    try {
      setStatus(await userService.getMyTotpStatus());
    } catch (e) {
      setStatusError(errorText(e));
      setStatus(null);
    } finally {
      setStatusLoading(false);
    }
  };

  useEffect(() => {
    void reloadStatus();
  }, []);

  /**
   * 销毁本地会话并回登录页。
   *
   * 服务端在改密 / 重置 TOTP 后已吊销全部令牌，这里再调一次登出（可能 401，
   * store 内部会吞掉）并把渲染层快照清空 —— 双保险，避免残留"已登录"渲染态。
   */
  const endSession = async () => {
    try {
      await useAuthStore.getState().logout();
    } catch {
      // 令牌已被服务端吊销时登出会失败：本地清理仍然必须完成
    } finally {
      clearSession();
      navigate('/login', { replace: true });
    }
  };

  // ── 修改密码 ──────────────────────────────────────
  const [showPassword, setShowPassword] = useState(false);
  const [oldPassword, setOldPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [passwordBusy, setPasswordBusy] = useState(false);

  const openPassword = () => {
    setOldPassword('');
    setNewPassword('');
    setConfirmPassword('');
    setPasswordError(null);
    setPasswordBusy(false);
    setShowPassword(true);
  };

  const submitPassword = async () => {
    if (passwordBusy) return;
    if (!oldPassword || !newPassword) {
      setPasswordError('请填写原密码与新密码');
      return;
    }
    // 本地拦截：两次新密码不一致时**不发请求**
    if (newPassword !== confirmPassword) {
      setPasswordError('两次输入的新密码不一致');
      return;
    }
    setPasswordBusy(true);
    setPasswordError(null);
    try {
      await userService.changeOwnPassword(oldPassword, newPassword);
    } catch (e) {
      setPasswordError(errorText(e));
      setPasswordBusy(false);
      return;
    }
    setPasswordBusy(false);
    setShowPassword(false);
    toast.success('密码已修改', '全部设备已下线，请重新登录');
    await endSession();
  };

  // ── 开启两步验证 ──────────────────────────────────
  const [showSetup, setShowSetup] = useState(false);
  const [setupStep, setSetupStep] = useState<1 | 2 | 3>(1);
  const [setupData, setSetupData] = useState<TotpSetupStart | null>(null);
  const [setupCode, setSetupCode] = useState('');
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);
  const [setupError, setSetupError] = useState<string | null>(null);
  const [setupBusy, setSetupBusy] = useState(false);

  const openSetup = async () => {
    setShowSetup(true);
    setSetupStep(1);
    setSetupData(null);
    setSetupCode('');
    setRecoveryCodes([]);
    setSetupError(null);
    setSetupBusy(true);
    try {
      setSetupData(await userService.beginTotpSetup());
    } catch (e) {
      setSetupError(errorText(e));
    } finally {
      setSetupBusy(false);
    }
  };

  const confirmSetup = async () => {
    if (setupBusy || !setupData) return;
    const code = setupCode.replace(/\s/g, '');
    if (!/^\d{6}$/.test(code)) {
      setSetupError('请输入认证器显示的 6 位数字验证码');
      return;
    }
    setSetupBusy(true);
    setSetupError(null);
    try {
      const resp = await userService.confirmTotpSetup(setupData.challenge_token, code);
      setRecoveryCodes(resp.recovery_codes ?? []);
      setSetupStep(3);
    } catch (e) {
      setSetupError(errorText(e));
    } finally {
      setSetupBusy(false);
    }
  };

  const finishSetup = async () => {
    setShowSetup(false);
    toast.success('两步验证已启用', '全部设备已下线，请使用新方式重新登录');
    // v1.12.0：开启 TOTP 后服务端已吊销全部令牌（bump token_version + revoke refresh）
    // 当前设备也必须回到登录页重新登录（与改密 / 重置 TOTP 一致）。
    setSetupData(null);
    setSetupCode('');
    setRecoveryCodes([]);
    await endSession();
  };

  // ── 重置两步验证 ──────────────────────────────────
  const [showReset, setShowReset] = useState(false);
  const [resetPassword, setResetPassword] = useState('');
  const [resetError, setResetError] = useState<string | null>(null);
  const [resetBusy, setResetBusy] = useState(false);

  const openReset = () => {
    setResetPassword('');
    setResetError(null);
    setResetBusy(false);
    setShowReset(true);
  };

  const submitReset = async () => {
    if (resetBusy) return;
    if (!resetPassword) {
      setResetError('请输入当前密码');
      return;
    }
    setResetBusy(true);
    setResetError(null);
    try {
      await userService.resetMyTotp(resetPassword);
    } catch (e) {
      setResetError(errorText(e));
      setResetBusy(false);
      return;
    }
    setResetBusy(false);
    setShowReset(false);
    toast.success('两步验证已重置', '全部设备已下线，请重新登录并重新绑定认证器');
    await endSession();
  };

  // ── 文案 ──────────────────────────────────────────
  const statusNote = (() => {
    if (statusError) return null;
    if (!status) return '正在读取两步验证状态…';
    if (status.enabled) return '登录时需要认证器生成的 6 位验证码。';
    if (status.required) {
      return '由管理员强制启用：重置后仍需重新配置才能登录。';
    }
    return '未启用：建议开启以提升账号安全性。';
  })();

  return (
    <div className="flex flex-col gap-3">
      {/* 两步验证状态 + 操作 */}
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2 text-[13px] font-medium text-fg">
            两步验证
            {status && <TotpBadge status={status} />}
            {!status && statusLoading && (
              <span className="text-[11.5px] text-subtle">读取中…</span>
            )}
          </div>
          {statusError ? (
            <div className="mt-1 text-[11.5px] text-danger-700">
              状态读取失败：{statusError}{' '}
              <button
                type="button"
                className="text-fg-brand underline"
                onClick={() => void reloadStatus()}
              >
                重试
              </button>
            </div>
          ) : (
            <div className="mt-1 text-[11.5px] leading-relaxed text-subtle">
              {statusNote}
              {isAdmin && '（管理员账号恒强制启用，只提供重置）'}
            </div>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {status && !status.enabled && (
            <Button size="sm" icon="security" onClick={() => void openSetup()}>
              开启两步验证
            </Button>
          )}
          {status && status.enabled && (
            <Button
              size="sm"
              variant="ghost"
              className="btn-danger-ghost"
              icon="warning"
              onClick={openReset}
            >
              重置两步验证
            </Button>
          )}
        </div>
      </div>

      {/* 修改密码 */}
      <div className="flex items-center justify-between gap-4 border-t border-line-subtle pt-3">
        <div className="min-w-0">
          <div className="text-[13px] font-medium text-fg">修改密码</div>
          <div className="mt-0.5 text-[11.5px] leading-relaxed text-subtle">
            需要验证当前密码；修改成功后全部设备下线并要求重新登录。
          </div>
        </div>
        <Button size="sm" icon="permissions" onClick={openPassword}>
          修改密码
        </Button>
      </div>

      {/* 修改密码弹窗 */}
      <Modal
        open={showPassword}
        title="修改密码"
        icon="permissions"
        width={440}
        onClose={() => setShowPassword(false)}
        footer={
          <>
            <Button variant="ghost" onClick={() => setShowPassword(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={passwordBusy}
              disabled={!oldPassword || !newPassword || !confirmPassword}
              onClick={() => void submitPassword()}
            >
              确认修改
            </Button>
          </>
        }
      >
        <div className="flex flex-col gap-3">
          <label className="flex flex-col gap-1">
            <span className="text-[11.5px] text-muted">原密码</span>
            <input
              type="password"
              className="input"
              value={oldPassword}
              autoComplete="current-password"
              aria-label="原密码"
              onChange={(e) => setOldPassword(e.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-[11.5px] text-muted">新密码</span>
            <input
              type="password"
              className="input"
              value={newPassword}
              autoComplete="new-password"
              aria-label="新密码"
              onChange={(e) => setNewPassword(e.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-[11.5px] text-muted">确认新密码</span>
            <input
              type="password"
              className="input"
              value={confirmPassword}
              autoComplete="new-password"
              aria-label="确认新密码"
              onChange={(e) => setConfirmPassword(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && void submitPassword()}
            />
          </label>
          {passwordError && (
            <div className="text-[12px] leading-relaxed text-danger-700" role="alert">
              {passwordError}
            </div>
          )}
        </div>
      </Modal>

      {/* 开启两步验证弹窗（三步） */}
      <Modal
        open={showSetup}
        title="开启两步验证"
        icon="security"
        width={460}
        /* 展示一次性恢复码时禁止 Esc / 点遮罩关闭（审查 M-9） */
        closable={recoveryCodes.length === 0}
        onClose={() => {
          // 第 3 步（恢复码）关闭即视为已读；第 1/2 步可随时取消（服务端中间态会过期）
          setShowSetup(false);
        }}
        footer={
          setupStep === 1 ? (
            <>
              <Button variant="ghost" onClick={() => setShowSetup(false)}>
                取消
              </Button>
              <Button
                variant="primary"
                loading={setupBusy}
                disabled={!setupData}
                onClick={() => setSetupStep(2)}
              >
                我已扫码，下一步
              </Button>
            </>
          ) : setupStep === 2 ? (
            <>
              <Button variant="ghost" onClick={() => setSetupStep(1)}>
                上一步
              </Button>
              <Button
                variant="primary"
                loading={setupBusy}
                disabled={setupCode.replace(/\s/g, '').length !== 6}
                onClick={() => void confirmSetup()}
              >
                验证并启用
              </Button>
            </>
          ) : (
            <Button variant="primary" onClick={() => void finishSetup()}>
              我已保存恢复码
            </Button>
          )
        }
      >
        {setupStep === 1 && (
          <div className="flex flex-col gap-3">
            {setupError ? (
              <div className="text-[12px] leading-relaxed text-danger-700" role="alert">
                无法开始配置：{setupError}
              </div>
            ) : setupData ? (
              <>
                <div className="text-[12px] leading-relaxed text-muted">
                  用认证器 App（Google Authenticator / Microsoft Authenticator 等）
                  扫描下方二维码，或手动输入 Base32 密钥。
                </div>
                <div className="flex flex-col items-center gap-2 rounded-lg border border-line bg-white p-3">
                  <QrCode value={setupData.provisioning_uri} size={168} />
                  <span className="text-[11px] text-muted">用认证器扫码</span>
                </div>
                <div>
                  <div className="mb-1 text-[11.5px] text-muted">密钥（手动输入用）</div>
                  <code className="block select-all break-all rounded-md border border-line bg-surface-2 p-2 text-[12px] text-fg">
                    {setupData.secret_base32}
                  </code>
                </div>
              </>
            ) : (
              <div className="text-[12px] text-subtle">正在生成密钥…</div>
            )}
          </div>
        )}

        {setupStep === 2 && (
          <div className="flex flex-col gap-3">
            <div className="text-[12px] leading-relaxed text-muted">
              输入认证器当前显示的 6 位验证码，完成启用。
            </div>
            <input
              type="text"
              inputMode="numeric"
              maxLength={6}
              autoFocus
              value={setupCode}
              onChange={(e) => setSetupCode(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && void confirmSetup()}
              className="input tabular text-center text-lg tracking-[0.3em]"
              placeholder="000000"
              aria-label="6 位验证码"
            />
            {setupError && (
              <div className="text-[12px] leading-relaxed text-danger-700" role="alert">
                {setupError}
              </div>
            )}
          </div>
        )}

        {setupStep === 3 && (
          <div className="flex flex-col gap-3">
            <div className="rounded-md border border-warning-500/40 bg-warning-50 p-3">
              <div className="text-[13px] font-medium text-fg">请立即保存以下恢复码</div>
              <div className="mt-1 text-[11.5px] leading-relaxed text-muted">
                手机丢失且无法接收验证码时，可用其中任意一个登录。
                <strong>每个只能使用一次，关闭本弹窗后无法再次查看。</strong>
              </div>
            </div>
            <div className="grid grid-cols-2 gap-2 rounded-md border border-line bg-surface-2 p-3">
              {recoveryCodes.map((code) => (
                <code key={code} className="tabular text-[13px] text-fg">
                  {code}
                </code>
              ))}
            </div>
          </div>
        )}
      </Modal>

      {/* 重置两步验证弹窗 */}
      <Modal
        open={showReset}
        title="重置两步验证"
        icon="warning"
        width={440}
        onClose={() => setShowReset(false)}
        footer={
          <>
            <Button variant="ghost" onClick={() => setShowReset(false)}>
              取消
            </Button>
            <Button
              variant="danger"
              loading={resetBusy}
              disabled={!resetPassword}
              onClick={() => void submitReset()}
            >
              确认重置
            </Button>
          </>
        }
      >
        <div className="flex flex-col gap-3">
          <div className="rounded-md border border-danger-500/30 bg-danger-50 p-3 text-[12px] leading-relaxed text-danger-700">
            <div className="mb-1 flex items-center gap-1.5 font-medium">
              <Icon name="warning" size="sm" />
              全部设备下线
            </div>
            重置会清除当前账号的两步验证配置，并让全部设备的登录令牌失效；
            之后需要重新登录并重新绑定认证器。
            {status?.required && '该账号被管理员强制启用，重置后仍需重新配置。'}
          </div>
          <label className="flex flex-col gap-1">
            <span className="text-[11.5px] text-muted">当前密码</span>
            <input
              type="password"
              className="input"
              value={resetPassword}
              autoComplete="current-password"
              aria-label="当前密码"
              onChange={(e) => setResetPassword(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && void submitReset()}
            />
          </label>
          {resetError && (
            <div className="text-[12px] leading-relaxed text-danger-700" role="alert">
              {resetError}
            </div>
          )}
        </div>
      </Modal>
    </div>
  );
}
