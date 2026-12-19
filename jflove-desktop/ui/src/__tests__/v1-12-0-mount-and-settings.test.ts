/**
 * v1.12.0 回归（静态断言，防止回退）：
 *  1. 挂载页：分页/目录/搜索/状态筛选 + 无全量 1s 轮询 + 传输中只一处汇总
 *  2. 本地存储加密卡片从设置页移入安全状态页
 *  3. 远程连接树新增「在线设备」根节点 + 设置页远程终端开关
 *  4. 远程终端 store 支持 remote_term 会话
 *  5. 开启 TOTP 后回登录页（桌面端 AccountSecurityCard）
 */
import { describe, expect, it } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

const root = path.resolve(__dirname, '..');

function read(rel: string): string {
  return fs.readFileSync(path.join(root, rel), 'utf-8');
}

describe('v1.12.0 挂载页重设计', () => {
  const src = read('pages/SyncPage.tsx');
  it('使用分页查询与搜索/状态筛选', () => {
    expect(src).toContain('filesPage(');
    expect(src).toContain('PAGE_SIZE = 100');
    expect(src).toContain('stateFilter');
    expect(src).toContain('搜索文件');
    expect(src).toContain('重试下载');
  });
  it('不再每 1 秒全量轮询、不再渲染前 500 条截断', () => {
    expect(src).not.toContain('const POLL_MS = 1000');
    expect(src).not.toContain('MAX_RENDER_FILES');
    expect(src).not.toContain('activeFiles.slice(0, 8)');
  });
  it('传输中只留一处汇总并跳转传输任务页', () => {
    expect(src).toContain('查看传输任务');
    expect(src).toContain("/transfer");
  });
});

describe('v1.12.0 设置/安全状态归位', () => {
  it('桌面端设置页不再有本地存储加密区块', () => {
    const settings = read('pages/SettingsPage.tsx');
    expect(settings).not.toContain('loadEncryptionStatus');
    expect(settings).not.toContain('security.localEncryptionStatus');
    expect(settings).not.toContain('<Section icon="locked" title="本地存储加密">');
  });
  it('安全状态页渲染本地存储加密卡片', () => {
    const security = read('pages/SecurityPage.tsx');
    expect(security).toContain('LocalStorageEncryptionCard');
    expect(security).toContain('本地存储加密');
  });
  it('设置页保留远程连接本机开关（默认开启）', () => {
    const settings = read('pages/SettingsPage.tsx');
    expect(settings).toContain('允许同账号设备远程打开本机终端');
    expect(settings).toContain('remoteTermService.allowSet');
  });
});

describe('v1.12.0 远程连接在线设备树', () => {
  it('RemotePage 有在线设备根节点并打开远程终端（单击即打开）', () => {
    const page = read('pages/remote/RemotePage.tsx');
    expect(page).toContain('label="在线设备"');
    expect(page).toContain('openOnlineDevice');
    expect(page).toContain('openRemoteTerminal');
    // 审查 L1：点击（onClick）即打开，不再要求双击
    const idx = page.indexOf('label={device.name');
    const seg = page.slice(idx, idx + 400);
    expect(seg).toContain('onClick={() => void openOnlineDevice(device)}');
  });
  it('remote-store 支持 remote_term 会话', () => {
    const store = read('stores/remote-store.ts');
    expect(store).toContain("'remote_term'");
    expect(store).toContain('openRemoteTerminal');
    expect(store).toContain('remoteTermService');
  });
  it('SessionPage 标签映射了 remote_term', () => {
    expect(read('pages/remote/SessionPage.tsx')).toContain('remote_term:');
  });
});

describe('v1.12.0 TOTP 开启后回登录页（桌面端）', () => {
  it('finishSetup 会结束会话', () => {
    const card = read('components/AccountSecurityCard.tsx');
    expect(card).toContain('全部设备已下线');
    expect(card).toContain('await endSession()');
  });
});
