import { useState, useCallback, useEffect } from 'react';
import { useNavigate } from 'react-router';
import { useAuthStore } from '../stores/auth-store';
import { authService } from '../services/auth-service';
import { QrCode } from '../components/QrCode';
import type { AuthResult } from '../types/models';
import { serverHistoryService } from '../services/server-history-service';
import { SESSION_TTL_OPTIONS, SESSION_TTL_DEFAULT, APP_VERSION } from '../config/constants';
import { ErrorBanner } from '../components/ErrorBanner';
import { Icon, IconButton, Button } from '../components/ui';

type Step =
  | 'connect'
  | 'init-admin'
  | 'login'
  // v1.11.0 认证体系 v2.0：两步验证
  | 'totp-verify'      // 已开启 TOTP，需输入验证码
  | 'totp-setup';      // 被强制启用但未配置，需先完成配置

/** 登录页 */
export function LoginPage() {
  const navigate = useNavigate();
  const { login, verifyTotp, confirmTotpSetup, applyAuthResult, keyExchange, isLoggedIn } = useAuthStore();

  const [step, setStep] = useState<Step>('connect');
  const [serverUrl, setServerUrl] = useState(serverHistoryService.getDefault());
  const [serverHistory, setServerHistory] = useState<string[]>([]);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [ttlSeconds, setTtlSeconds] = useState(SESSION_TTL_DEFAULT);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // ── 两步验证（v1.11.0）──
  /** 登录中间态令牌（第一/二步之间传递） */
  const [challengeToken, setChallengeToken] = useState('');
  /** 用户输入的 6 位验证码 */
  const [totpCode, setTotpCode] = useState('');
  /** 首次配置时的 Base32 密钥（手动输入用） */
  const [totpSecret, setTotpSecret] = useState('');
  /** 首次配置时的 otpauth:// URI（二维码用） */
  const [totpUri, setTotpUri] = useState('');
  /** 配置成功后的一次性恢复码（只展示这一次） */
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);
  /** 首次配置成功后的登录结果（等用户确认恢复码后再应用，避免被路由跳走） */
  const [pendingAuth, setPendingAuth] = useState<AuthResult | null>(null);

  // 加载地址历史
  useEffect(() => {
    setServerHistory(serverHistoryService.listHistory());
  }, []);

  // 已登录则跳转首页
  //
  // ⚠ 关键顺序：首次配置 TOTP 成功时，`confirmTotpSetup` 会把 store 置为已登录，
  // 但此时 `recoveryCodes` 刚被设置、**还没展示给用户**。若直接跳转，
  // 恢复码就永远看不到了 —— 管理员忘记 TOTP 时将彻底锁死账号。
  // 因此：只要还有未确认的恢复码，就**暂停自动跳转**。
  useEffect(() => {
    if (isLoggedIn && recoveryCodes.length === 0) {
      navigate('/', { replace: true });
    }
  }, [isLoggedIn, recoveryCodes.length, navigate]);

  // 密钥交换 + 检测管理员
  const handleConnect = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      // 空字符串是合法输入（= 同源）：keyExchange 会把它规范成同源再握手
      await keyExchange(serverUrl.trim());
      setServerHistory(serverHistoryService.listHistory());

      const adminExists = await authService.adminExists();
      if (adminExists) {
        setStep('login');
      } else {
        setStep('init-admin');
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : '连接失败，请检查服务器地址');
    } finally {
      setLoading(false);
    }
  }, [serverUrl, keyExchange]);

  // 初始化管理员
  const handleInitAdmin = useCallback(async () => {
    if (!username.trim() || !password) {
      setError('请填写用户名和密码');
      return;
    }
    if (password !== confirmPassword) {
      setError('两次输入的密码不一致');
      return;
    }
    setLoading(true);
    setError(null);
    try {
      await authService.initAdmin(username.trim(), password);
      // 初始化管理员成功后自动登录
      await login(username.trim(), password, ttlSeconds);
    } catch (e) {
      setError(e instanceof Error ? e.message : '创建管理员失败');
    } finally {
      setLoading(false);
    }
  }, [username, password, confirmPassword, ttlSeconds, login]);

  // 登录（第一步：用户名密码）
  //
  // 认证体系 v2.0 起登录是两步状态机：
  //   - status='ok'                 → 直接进入系统
  //   - status='totp_required'      → 切到验证码输入
  //   - status='totp_setup_required'→ 切到配置引导（显示密钥 + 二维码）
  const handleLogin = useCallback(async () => {
    if (!username.trim() || !password) {
      setError('请填写用户名和密码');
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const result = await login(username.trim(), password, ttlSeconds);

      if (result.status === 'totp_required') {
        setChallengeToken(result.challenge_token ?? '');
        setTotpCode('');
        setStep('totp-verify');
      } else if (result.status === 'totp_setup_required') {
        setChallengeToken(result.challenge_token ?? '');
        setTotpSecret(result.secret_base32 ?? '');
        setTotpUri(result.provisioning_uri ?? '');
        setTotpCode('');
        setStep('totp-setup');
      }
      // status='ok' 时 store 已置为已登录，路由会自动跳转
    } catch (e) {
      setError(e instanceof Error ? e.message : '登录失败');
    } finally {
      setLoading(false);
    }
  }, [username, password, ttlSeconds, login]);

  // 登录（第二步：提交验证码）
  const handleTotpVerify = useCallback(async () => {
    const code = totpCode.replace(/\s/g, '');
    if (!code) {
      setError('请输入验证码');
      return;
    }
    setLoading(true);
    setError(null);
    try {
      await verifyTotp(challengeToken, code);
      // 成功后 store 已登录，路由跳转
    } catch (e) {
      // 失败时**不清空** challengeToken（可重试，服务端允许 3 次）
      setError(e instanceof Error ? e.message : '验证码校验失败');
      setTotpCode('');
    } finally {
      setLoading(false);
    }
  }, [totpCode, challengeToken, verifyTotp]);

  // 登录（第二步另一分支：完成首次 TOTP 配置）
  const handleTotpSetup = useCallback(async () => {
    const code = totpCode.replace(/\s/g, '');
    if (!code) {
      setError('请输入认证器上显示的验证码');
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const { recoveryCodes: codes, auth } = await confirmTotpSetup(challengeToken, code);
      setRecoveryCodes(codes);
      // 注意：此处**不**应用登录态，否则路由立刻跳走、恢复码看不到。
      // 登录结果先暂存，等用户点「我已保存」再应用。
      setPendingAuth(auth);
    } catch (e) {
      setError(e instanceof Error ? e.message : '配置失败，请确认验证码正确');
      setTotpCode('');
    } finally {
      setLoading(false);
    }
  }, [totpCode, challengeToken, confirmTotpSetup]);

  // 删除历史
  const deleteHistory = (url: string) => {
    serverHistoryService.delete(url);
    setServerHistory(serverHistoryService.listHistory());
  };

  return (
    <div className="card w-full p-8" style={{ boxShadow: 'var(--e4)' }}>
      {error && <ErrorBanner message={error} onDismiss={() => setError(null)} />}

      {/* Header */}
      <div className="mb-6 text-center">
        {/* v1.5.1 #1：登录页品牌标识同样用猫猫 logo（逐属性对齐桌面端同一处） */}
        <img
          src="./logo-256.png"
          alt=""
          aria-hidden="true"
          className="mx-auto h-14 w-14 rounded-2xl object-cover"
        />
        <h1 className="grad-text mt-3 text-[22px] font-bold tracking-[-0.02em]">JFLove</h1>
        <p className="mt-1 text-[11.5px] text-subtle">
          所有通信均经过端到端加密，连接后自动交换临时会话密钥。
        </p>
      </div>

      {/* Step: connect */}
      {step === 'connect' && (
        <div className="flex flex-col gap-4">
          <div>
            <label className="mb-1 block text-[13px] font-medium text-muted">服务端地址</label>
            <div className="flex gap-1">
              <input
                type="text"
                list="server-history-list"
                value={serverUrl}
                onChange={e => setServerUrl(e.target.value)}
                placeholder="留空 = 使用当前站点（推荐）"
                className="input flex-1"
              />
              <datalist id="server-history-list">
                {serverHistory.map(url => (
                  <option key={url} value={url} />
                ))}
              </datalist>
            </div>
            {/* v1.5.0：默认留空 = 同源（走 /api 相对路径，由反代转发到后端）。
                这样不会产生跨源 CORS 预检 —— 否则每次调用都会多发一条 OPTIONS。 */}
            <p className="mt-1.5 text-[11.5px] text-subtle">
              {serverUrl.trim()
                ? '将直连该地址（非同源时会触发浏览器 CORS 预检，每次请求多一条往返）'
                : '留空即使用当前站点同源地址，由服务端反代转发到后端（推荐）'}
            </p>
            {/* 历史记录 */}
            {serverHistory.length > 0 && (
              <div className="mt-2 flex flex-col gap-1">
                {serverHistory.map(url => (
                  <div key={url} className="flex items-center gap-1 text-[12px]">
                    <button
                      type="button"
                      onClick={() => setServerUrl(url)}
                      className="flex-1 truncate rounded px-1 text-left text-fg-brand transition-colors hover:bg-hover"
                    >
                      {url}
                    </button>
                    <IconButton
                      icon="close"
                      label={`删除历史记录 ${url}`}
                      size="sm"
                      onClick={() => deleteHistory(url)}
                    />
                  </div>
                ))}
              </div>
            )}
          </div>
          <Button
            variant="primary"
            className="w-full"
            icon="link"
            loading={loading}
            /* 注意：空字符串是**合法**输入（= 同源），不能拿它做禁用条件 */
            disabled={loading}
            onClick={handleConnect}
          >
            {loading ? '连接中…' : '连接服务端'}
          </Button>
        </div>
      )}

      {/* Step: init-admin */}
      {step === 'init-admin' && (
        <div className="flex flex-col gap-4">
          <div
            className="flex items-start gap-2 rounded-lg border p-3 text-[12.5px]"
            style={{
              backgroundColor: 'var(--warning-50)',
              borderColor: 'rgb(245 158 11 / 0.28)',
              color: 'var(--warning-700)',
            }}
          >
            <Icon name="warning" size="sm" className="mt-px shrink-0" />
            <span>系统尚未配置管理员，请创建管理员账号。</span>
          </div>
          <div>
            <label className="mb-1 block text-[13px] font-medium text-muted">用户名</label>
            <input
              type="text"
              value={username}
              onChange={e => setUsername(e.target.value)}
              className="input"
            />
          </div>
          <div>
            <label className="mb-1 block text-[13px] font-medium text-muted">密码</label>
            <input
              type="password"
              value={password}
              onChange={e => setPassword(e.target.value)}
              className="input"
            />
          </div>
          <div>
            <label className="mb-1 block text-[13px] font-medium text-muted">确认密码</label>
            <input
              type="password"
              value={confirmPassword}
              onChange={e => setConfirmPassword(e.target.value)}
              className="input"
            />
          </div>
          <div className="flex gap-2">
            <Button variant="ghost" icon="back" onClick={() => setStep('connect')}>
              返回
            </Button>
            <Button
              variant="primary"
              className="flex-1"
              icon="userAdd"
              loading={loading}
              disabled={loading}
              onClick={handleInitAdmin}
            >
              {loading ? '创建中…' : '创建管理员并登录'}
            </Button>
          </div>
        </div>
      )}

      {/* Step: login */}
      {step === 'login' && (
        <div className="flex flex-col gap-4">
          <div>
            <label className="mb-1 block text-[13px] font-medium text-muted">用户名</label>
            <input
              type="text"
              value={username}
              onChange={e => setUsername(e.target.value)}
              onKeyDown={e => e.key === 'Enter' && handleLogin()}
              className="input"
            />
          </div>
          <div>
            <label className="mb-1 block text-[13px] font-medium text-muted">密码</label>
            <input
              type="password"
              value={password}
              onChange={e => setPassword(e.target.value)}
              onKeyDown={e => e.key === 'Enter' && handleLogin()}
              className="input"
            />
          </div>
          <div>
            <label className="mb-1 block text-[13px] font-medium text-muted">登录有效期</label>
            <select
              value={ttlSeconds}
              onChange={e => setTtlSeconds(Number(e.target.value))}
              className="input bg-surface"
            >
              {SESSION_TTL_OPTIONS.map(opt => (
                <option key={opt.value} value={opt.value}>{opt.label}</option>
              ))}
            </select>
          </div>
          <Button
            variant="primary"
            className="w-full"
            icon="logout"
            loading={loading}
            disabled={loading}
            onClick={handleLogin}
          >
            {loading ? '登录中…' : '登录'}
          </Button>
        </div>
      )}

      {/* Step: TOTP 验证码（已开启两步验证） */}
      {step === 'totp-verify' && (
        <div className="flex flex-col gap-4">
          <div className="rounded-md border border-line bg-surface-2 p-3">
            <p className="text-[13px] text-muted">
              该账号已启用两步验证，请输入认证器 App 中显示的 6 位验证码。
            </p>
          </div>
          <div>
            <label className="mb-1 block text-[13px] font-medium text-muted">验证码</label>
            <input
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={9}
              value={totpCode}
              onChange={e => setTotpCode(e.target.value)}
              onKeyDown={e => e.key === 'Enter' && handleTotpVerify()}
              className="input tabular tracking-[0.3em] text-center text-lg"
              placeholder="000000"
              autoFocus
            />
            <p className="mt-1 text-[11px] text-subtle">
              手机丢失时可用恢复码（格式 XXXX-XXXX）
            </p>
          </div>
          <Button
            variant="primary"
            className="w-full"
            loading={loading}
            disabled={loading}
            onClick={handleTotpVerify}
          >
            {loading ? '验证中…' : '验证并登录'}
          </Button>
          <button
            type="button"
            className="text-[12px] text-subtle hover:text-muted"
            onClick={() => {
              setStep('login');
              setChallengeToken('');
              setTotpCode('');
              setError(null);
            }}
          >
            返回重新登录
          </button>
        </div>
      )}

      {/* Step: TOTP 首次配置（管理员强制 / 用户首次启用） */}
      {step === 'totp-setup' && (
        <div className="flex flex-col gap-4">
          {recoveryCodes.length > 0 ? (
            <>
              <div className="rounded-md border border-warn/40 bg-warn/10 p-3">
                <p className="text-[13px] font-medium text-fg">
                  请立即保存以下恢复码
                </p>
                <p className="mt-1 text-[12px] text-muted">
                  手机丢失且无法接收验证码时，可用其中任意一个登录。
                  <strong>每个只能使用一次，此页面关闭后无法再次查看。</strong>
                </p>
              </div>
              <div className="grid grid-cols-2 gap-2 rounded-md border border-line bg-surface-2 p-3">
                {recoveryCodes.map(c => (
                  <code key={c} className="tabular text-[13px] text-fg">{c}</code>
                ))}
              </div>
              <Button
                variant="primary"
                className="w-full"
                onClick={async () => {
                  // 用户已确认保存恢复码 → 现在才真正进入系统。
                  // await 保证凭据加密落盘后才跳转（否则刷新会丢登录态）。
                  if (pendingAuth) {
                    await applyAuthResult(pendingAuth);
                  }
                  setRecoveryCodes([]);
                  setPendingAuth(null);
                  navigate('/', { replace: true });
                }}
              >
                我已保存，进入系统
              </Button>
            </>
          ) : (
            <>
              <div className="rounded-md border border-line bg-surface-2 p-3">
                <p className="text-[13px] text-muted">
                  管理员要求启用两步验证。请用认证器 App（如 Google Authenticator、
                  Microsoft Authenticator）扫描或手动输入以下密钥。
                </p>
              </div>

              {/* 二维码：用 otpauth:// URI 生成（不依赖第三方服务，纯前端渲染） */}
              {totpUri && (
                <div className="flex flex-col items-center gap-2 rounded-md border border-line bg-white p-3">
                  <QrCode value={totpUri} size={168} />
                  <p className="text-[11px] text-muted">用认证器扫码</p>
                </div>
              )}

              <div>
                <label className="mb-1 block text-[13px] font-medium text-muted">
                  密钥（手动输入用）
                </label>
                <code className="block select-all break-all rounded-md border border-line bg-surface-2 p-2 text-[12px] text-fg">
                  {totpSecret}
                </code>
              </div>

              <div>
                <label className="mb-1 block text-[13px] font-medium text-muted">
                  认证器显示的 6 位验证码
                </label>
                <input
                  type="text"
                  inputMode="numeric"
                  maxLength={6}
                  value={totpCode}
                  onChange={e => setTotpCode(e.target.value)}
                  onKeyDown={e => e.key === 'Enter' && handleTotpSetup()}
                  className="input tabular tracking-[0.3em] text-center text-lg"
                  placeholder="000000"
                />
              </div>

              <Button
                variant="primary"
                className="w-full"
                loading={loading}
                disabled={loading}
                onClick={handleTotpSetup}
              >
                {loading ? '配置中…' : '完成配置'}
              </Button>
            </>
          )}
        </div>
      )}

      {/* 版本号 */}
      <div className="mt-6 text-center">
        <span className="tabular text-[11px] text-subtle">v{APP_VERSION}</span>
      </div>
    </div>
  );
}
