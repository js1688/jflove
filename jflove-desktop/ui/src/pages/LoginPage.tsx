/**
 * 登录页（桌面端）
 *
 * 视觉与交互**逐字取自 Web 端** `jflove-web/src/pages/LoginPage.tsx`，
 * 只改了 4 处桌面端特有的语义（均已在下载代码中就地标注）：
 *   1. 桌面端不存在"同源"：服务端地址必须显式填写完整地址；
 *   2. 地址为空时直接禁用连接按钮（空串在桌面端不是合法输入）；
 *   3. 地址历史来自 Python（`%APPDATA%\JFLove\storage\server_history.json`）；
 *   4. **登录后的落点**由 `editor-landing.ts`（零依赖的叶子模块，落点判据的唯一真相）决定
 *      （Web 端没有"外部唤起文件"，因此永远回首页）：有挂起的外部唤起 ⇒ 落 `/editor`（AC-64 ②），
 *      否则回 `/`。取判据走叶子模块而不是 `editor-open-paths.ts`，是为了不形成
 *      `LoginPage → editor-open-paths → config/routes → LoginPage` 的模块环（缺陷 R2）。
 */

import { useState, useCallback, useEffect } from 'react';
import { useNavigate } from 'react-router';
import { useAuthStore } from '../stores/auth-store';
import { QrCode } from '../components/QrCode';
import type { SessionView } from '../services/auth-service';
import { authService } from '../services/auth-service';
import { serverHistoryService } from '../services/server-history-service';
import { APP_VERSION } from '../config/constants';
import { ErrorBanner } from '../components/ErrorBanner';
import { Icon, Button } from '../components/ui';
import { ServerUrlInput } from '../components/desktop/ServerUrlInput';
import { EDITOR_ROUTE, editorRevealPendingOnLogin } from '../utils/scratch/editor-landing';

type Step =
  | 'connect'
  | 'init-admin'
  | 'login'
  // v1.11.0 认证体系 v2.0：两步验证
  | 'totp-verify'
  | 'totp-setup';

/** 登录页 */
export function LoginPage() {
  const navigate = useNavigate();
  const { login, totpVerify, totpSetup, applySession, keyExchange, isLoggedIn } = useAuthStore();

  const [step, setStep] = useState<Step>('connect');
  const [serverUrl, setServerUrl] = useState(serverHistoryService.getDefault());
  const [serverHistory, setServerHistory] = useState<string[]>([]);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  // v1.11.4：初始化管理员需要服务端一次性引导口令（防空库首个调用者接管）
  const [bootstrapToken, setBootstrapToken] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // ── 两步验证（v1.11.0）──
  const [challengeToken, setChallengeToken] = useState('');
  const [totpCode, setTotpCode] = useState('');
  const [totpSecret, setTotpSecret] = useState('');
  const [totpUri, setTotpUri] = useState('');
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);
  /** 首次配置成功后待应用的会话快照（等用户确认恢复码后再应用） */
  const [pendingView, setPendingView] = useState<SessionView | null>(null);

  // 加载地址历史
  useEffect(() => {
    setServerHistory(serverHistoryService.listHistory());
  }, []);

  // 已登录则跳转：有「外部唤起」在等 ⇒ 落点定在编辑器（AC-64 ②），否则回首页。
  //
  // ⚠ 判据来自 `utils/scratch/editor-landing.ts` 的**唯一落点判据**（缺陷 R1 的回修 / R2 的搬家）：
  //    本页**不能**自己去读 `pendingOpenPaths()` —— zustand 的登录订阅回调是**同步**的，
  //    它已经先一步 `flushOpenPaths()` 把队列清空；本 effect 跑在它之后，读到的永远是 0。
  //    落点只允许有一个所有者：接线方写下判据，本页只消费。
  useEffect(() => {
    // ⚠ 首次配置 TOTP 成功后 store 已置为登录态，但恢复码还没展示给用户。
    // 若此时直接跳转，恢复码就永远看不到了 —— 管理员忘记 TOTP 时会彻底锁死。
    // 因此：只要还有未确认的恢复码，就暂停自动跳转（与 Web 端同一约定）。
    if (isLoggedIn && recoveryCodes.length === 0) {
      navigate(editorRevealPendingOnLogin() ? EDITOR_ROUTE : '/', { replace: true });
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
    if (!bootstrapToken.trim()) {
      setError(
        '请填写引导口令：服务端启动日志会打印口令文件路径'
        + '（本地 jflove-db/init-admin-token.txt，Docker 为 /data/init-admin-token.txt），'
        + '也可用部署时设置的 JFLOVE_INIT_ADMIN_TOKEN',
      );
      return;
    }
    setLoading(true);
    setError(null);
    try {
      await authService.initAdmin(username.trim(), password, bootstrapToken.trim());
      // 初始化管理员成功后自动登录
      await login(username.trim(), password);
    } catch (e) {
      setError(e instanceof Error ? e.message : '创建管理员失败');
    } finally {
      setLoading(false);
    }
  }, [username, password, confirmPassword, bootstrapToken, login]);

  // 登录
  const handleLogin = useCallback(async () => {
    if (!username.trim() || !password) {
      setError('请填写用户名和密码');
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const step = await login(username.trim(), password);
      if (step?.status === 'totp_required') {
        setChallengeToken(step.challenge_token);
        setTotpCode('');
        setStep('totp-verify');
      } else if (step?.status === 'totp_setup_required') {
        setChallengeToken(step.challenge_token);
        setTotpSecret(step.secret_base32);
        setTotpUri(step.provisioning_uri);
        setTotpCode('');
        setStep('totp-setup');
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : '登录失败');
    } finally {
      setLoading(false);
    }
  }, [username, password, login]);

  // 登录第二步：提交验证码
  const handleTotpVerify = useCallback(async () => {
    const code = totpCode.replace(/\s/g, '');
    if (!code) { setError('请输入验证码'); return; }
    setLoading(true); setError(null);
    try {
      await totpVerify(challengeToken, code);
    } catch (e) {
      setError(e instanceof Error ? e.message : '验证码校验失败');
      setTotpCode('');
    } finally { setLoading(false); }
  }, [totpCode, challengeToken, totpVerify]);

  // 登录第二步（另一分支）：完成首次配置
  const handleTotpSetup = useCallback(async () => {
    const code = totpCode.replace(/\s/g, '');
    if (!code) { setError('请输入认证器上显示的验证码'); return; }
    setLoading(true); setError(null);
    try {
      const { recoveryCodes: codes, view } = await totpSetup(challengeToken, code);
      setRecoveryCodes(codes);
      setPendingView(view);
    } catch (e) {
      setError(e instanceof Error ? e.message : '配置失败，请确认验证码正确');
      setTotpCode('');
    } finally { setLoading(false); }
  }, [totpCode, challengeToken, totpSetup]);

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
            {/*
              桌面端与 Web 端的两点差异：
              1. 用自绘下拉替代原生 `<datalist>`（后者的弹层在 shadow DOM 里、
                 CSS 无法美化，观感与设计系统不符）；
              2. 因此下方那条「历史记录」列表被下拉面板取代（含删除按钮），
                 避免同一份历史在页面上出现两次。
            */}
            <ServerUrlInput
              value={serverUrl}
              onChange={setServerUrl}
              suggestions={serverHistory}
              onDeleteSuggestion={deleteHistory}
              placeholder="例如 http://127.0.0.1:8989"
              onEnter={() => void handleConnect()}
            />
            {/* 桌面端与 Web 端的差异：桌面端没有"同源"这回事
                （页面是 file:// 加载的，没有站点根），必须填写完整地址。 */}
            <p className="mt-1.5 text-[11.5px] text-subtle">
              需填写完整的服务端地址（含协议与端口），例如 http://127.0.0.1:8989
            </p>
          </div>
          <Button
            variant="primary"
            className="w-full"
            icon="link"
            loading={loading}
            /* 桌面端与 Web 端的差异：空地址在桌面端无从连接，直接禁用 */
            disabled={loading || !serverUrl.trim()}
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
          <div>
            <label className="mb-1 block text-[13px] font-medium text-muted">引导口令</label>
            <input
              type="password"
              value={bootstrapToken}
              onChange={e => setBootstrapToken(e.target.value)}
              placeholder="粘贴服务端生成的一次性口令"
              className="input"
            />
            <div className="mt-2 rounded-md border border-line bg-surface-2 p-3 text-[11.5px] leading-relaxed text-muted">
              <p className="mb-1 text-[12px] font-medium text-fg">引导口令怎么填</p>
              <p>
                · 仅首次创建管理员时需要，创建成功后立即失效；普通登录不用填。
              </p>
              <p>
                · 在哪里找：服务端启动日志会打印口令文件的完整路径。本地部署是{' '}
                <code>jflove-db/init-admin-token.txt</code>，Docker 部署是挂载卷里的{' '}
                <code>/data/init-admin-token.txt</code>。
              </p>
              <p>
                · 若部署时设置了 <code>JFLOVE_INIT_ADMIN_TOKEN</code>{' '}
                环境变量，则直接填它的值。
              </p>
              <p>· 打开文件复制整行内容（去掉首尾空白）粘贴到上面的输入框。</p>
            </div>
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

      {/* Step: TOTP 验证码（v1.11.0） */}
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
              setStep('login'); setChallengeToken('');
              setTotpCode(''); setError(null);
            }}
          >
            返回重新登录
          </button>
        </div>
      )}

      {/* Step: TOTP 首次配置（v1.11.0） */}
      {step === 'totp-setup' && (
        <div className="flex flex-col gap-4">
          {recoveryCodes.length > 0 ? (
            <>
              <div className="rounded-md border border-warn/40 bg-warn/10 p-3">
                <p className="text-[13px] font-medium text-fg">请立即保存以下恢复码</p>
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
                onClick={() => {
                  if (pendingView) applySession(pendingView);
                  setRecoveryCodes([]);
                  setPendingView(null);
                  navigate(editorRevealPendingOnLogin() ? EDITOR_ROUTE : '/', { replace: true });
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
