#!/usr/bin/env node
// 真实产品截图器（仅供官网操作指引使用）
//
// 为什么单独写：官方 web_shot.mjs 每次调用都新建浏览器进程，登录态不保留；
// 本脚本在**同一个浏览器会话**里登录一次，然后逐路由截图。
//
// 依赖：Microsoft Edge（Chromium 内核）+ 一个把 /api 反代到后端的静态服务。
//
// 用法：
//   node website/tools/shoot-product.mjs --base http://127.0.0.1:8099 \
//        --user admin --pass xxx --out website/design/v2/screenshots/product

import { spawn } from 'node:child_process';
import fs from 'node:fs';
import crypto from 'node:crypto';
import path from 'node:path';

function arg(name, fallback) {
  const i = process.argv.indexOf(`--${name}`);
  return i >= 0 && process.argv[i + 1] ? process.argv[i + 1] : fallback;
}

const BASE = arg('base', 'http://127.0.0.1:8099');
const USER = arg('user', 'admin');

/**
 * RFC 6238 TOTP（SHA-1 / 6 位 / 30 秒），纯 Node 实现，无第三方依赖。
 *
 * 为什么截图工具需要它：管理员账号在服务端是**恒强制**两步验证的
 * （`role == "admin"` 时 `required` 恒为 True，这是安全设计，不允许为了截图绕过）。
 * 早期工具不认识 `totp_setup_required` / `totp_required` 中间态，
 * 于是在登录页反复失败；若改用普通账号截图，又没有「管理」菜单，
 * 拍出来的 admin-* 全是同一个文件管理页（4 张图字节数完全相同 = 没翻页）。
 *
 * @param {string} b32 Base32 密钥（页面上的明文密钥或 otpauth URI 里的 secret）
 * @returns {string} 6 位验证码
 */
function totpCode(b32) {
    const A = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
    const c = b32.toUpperCase().replace(/[^A-Z2-7]/g, '');
    let bits = '';
    for (const ch of c) bits += A.indexOf(ch).toString(2).padStart(5, '0');
    const bytes = [];
    for (let i = 0; i + 8 <= bits.length; i += 8) bytes.push(parseInt(bits.slice(i, i + 8), 2));
    const key = Buffer.from(bytes);
    const n = Math.floor(Date.now() / 1000 / 30);
    const buf = Buffer.alloc(8);
    buf.writeUInt32BE(Math.floor(n / 2 ** 32), 0);
    buf.writeUInt32BE(n >>> 0, 4);
    const h = crypto.createHmac('sha1', key).update(buf).digest();
    const o = h[h.length - 1] & 0x0f;
    const v = ((h[o] & 0x7f) << 24) | (h[o + 1] << 16) | (h[o + 2] << 8) | h[o + 3];
    return String(v % 1000000).padStart(6, '0');
}
const PASS = arg('pass', '');
const OUT = arg('out', 'website/design/v2/screenshots/product');
const WIDTH = Number(arg('width', '1440'));
const HEIGHT = Number(arg('height', '900'));
const PORT = Number(arg('port', '9600'));

// 要截的页面：路径 → 文件名
const PAGES = [
    ['/login', 'login'],
    ['/files', 'files-disks'],
    ['/files/1', 'files-browser'],
    ['/notes', 'notes'],
    ['/transfer', 'transfer'],
    ['/offline', 'offline'],
    ['/security', 'security'],
    ['/settings', 'settings'],
    ['/admin/users', 'admin-users'],
    ['/admin/disks', 'admin-disks'],
    ['/admin/permissions', 'admin-permissions'],
    ['/admin/system', 'admin-system'],
];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(OUT, { recursive: true });

const edge = process.env.EDGE_BIN || 'microsoft-edge';
const profile = `/tmp/jf-shoot-${PORT}-${Date.now()}`;
const child = spawn(edge, [
    '--headless=new', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
    `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`,
    `--window-size=${WIDTH},${HEIGHT}`, 'about:blank',
], { stdio: 'ignore' });

let ws;
try {
    async function httpJson(p) {
        const res = await fetch(`http://127.0.0.1:${PORT}${p}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
    }

    let version;
    for (let i = 0; i < 60; i++) {
        try { version = await httpJson('/json/version'); break; } catch { await sleep(200); }
    }
    if (!version) throw new Error('Edge CDP 未就绪');

    const targets = await httpJson('/json');
    const page = targets.find((t) => t.type === 'page');
    if (!page) throw new Error('没有可用的 page target');

    ws = new WebSocket(page.webSocketDebuggerUrl);
    let seq = 0;
    const pending = new Map();
    ws.addEventListener('message', (ev) => {
        const msg = JSON.parse(ev.data);
        if (msg.id && pending.has(msg.id)) {
            pending.get(msg.id)(msg);
            pending.delete(msg.id);
        }
    });
    await new Promise((res, rej) => {
        ws.addEventListener('open', res);
        ws.addEventListener('error', rej);
    });
    const send = (method, params = {}) => new Promise((res) => {
        const id = ++seq;
        pending.set(id, res);
        ws.send(JSON.stringify({ id, method, params }));
    });
    const evaluate = async (expression) => {
        const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
        return r.result?.result?.value;
    };

    await send('Page.enable');
    await send('Runtime.enable');
    await send('Emulation.setDeviceMetricsOverride', {
        width: WIDTH, height: HEIGHT, deviceScaleFactor: 1, mobile: false,
    });

    // 截图前等页面内图片解码完成：Logo 曾因「图还没 decode 就截」被拍成破图，
    // 而图本身存在且 HTTP 200，属渲染竞态，不是资源缺失。
    const waitForImages = async () => {
        for (let i = 0; i < 20; i++) {
            const done = await evaluate(
                'Array.from(document.images).every((img) => img.complete && img.naturalWidth > 0)',
            );
            if (done) return true;
            await sleep(150);
        }
        return false;
    };

    const shoot = async (name) => {
        const imagesReady = await waitForImages();
        if (!imagesReady) console.log(`  ⚠ ${name}: 仍有图片未加载完成`);
        await sleep(300);
        const shot = await send('Page.captureScreenshot', { format: 'png' });
        if (!shot.result?.data) throw new Error(`截图失败：${name}`);
        const file = path.join(OUT, `${name}.png`);
        fs.writeFileSync(file, Buffer.from(shot.result.data, 'base64'));
        console.log(`saved: ${file}`);
    };

    // ── 第一步：登录页（未登录状态） ──
    // 先落到同源页面并清空 Web 存储：浏览器 profile 虽每次新建，但站点会从
    // localStorage 恢复旧会话/旧令牌 ⇒ 直接进 /login 会被重定向到 /files 并报
    // 「[401] 令牌无效或已过期」（实测踩过）。清空后才拿得到真正的登录页。
    await send('Page.navigate', { url: `${BASE}/login` });
    await sleep(1500);
    await evaluate('(() => { try { localStorage.clear(); sessionStorage.clear(); } catch (e) {} return 1; })()');
    await send('Page.navigate', { url: `${BASE}/login` });
    await sleep(3000);
    await shoot('login');

    // ── 第二步：走完登录流程 ──
    // 点「连接服务端」→ 等服务端给出会话 → 填账号密码 → 点登录
    const clickByText = async (text, tags = 'button, a, [role="button"]') => {
        const expr = `(() => {
            const t = ${JSON.stringify(text)};
            const nodes = [...document.querySelectorAll(${JSON.stringify(tags)})];
            const el = nodes.find((n) => (n.textContent || '').trim().includes(t));
            if (!el) return 'not-found';
            el.click();
            return 'clicked';
        })()`;
        const r = await evaluate(expr);
        console.log(`  click "${text}": ${r}`);
        return r;
    };

    const fill = async (selector, value) => {
        const expr = `(() => {
            const el = document.querySelector(${JSON.stringify(selector)});
            if (!el) return 'not-found';
            const proto = el.tagName === 'SELECT' ? HTMLSelectElement : HTMLInputElement;
            const setter = Object.getOwnPropertyDescriptor(proto.prototype, 'value').set;
            setter.call(el, ${JSON.stringify(value)});
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
            return 'ok';
        })()`;
        const r = await evaluate(expr);
        console.log(`  fill ${selector}: ${r}`);
    };

    console.log('开始登录流程…');
    // v1.11.3 起 Web 端服务端地址为**必填完整地址**（不再默认同源），
    // 不填直接点「连接服务端」会停在 connect 步骤，后续拿不到账号密码输入框。
    await fill('input[type="text"]', BASE);
    await clickByText('连接服务端');
    await sleep(3000);

    // 登录表单：第一个 input 是用户名，第二个是密码
    const fillResult = await evaluate(`(() => {
        const inputs = [...document.querySelectorAll('input')];
        if (inputs.length < 2) return 'no-login-form:' + inputs.length;
        const setVal = (el, v) => {
            const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
            setter.call(el, v);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
        };
        const typeAttr = (el) => (el.getAttribute('type') || 'text').toLowerCase();
        const pwdInput = inputs.find((el) => typeAttr(el) === 'password');
        const userInput = inputs.find((el) => typeAttr(el) !== 'password');
        if (!userInput || !pwdInput) return 'inputs-not-paired';
        setVal(userInput, ${JSON.stringify(USER)});
        setVal(pwdInput, ${JSON.stringify(PASS)});
        return 'filled';
    })()`);
    console.log('  填表:', fillResult);
    await sleep(500);

    // 点登录按钮（文案随版本可能为「登录」）
    for (const label of ['登录', '登 录', '立即登录']) {
        const r = await clickByText(label);
        if (r === 'clicked') break;
    }
    await sleep(4000);

    // ── TOTP 中间态处理（管理员恒强制，普通用户可能被管理员要求开启）──
    // 两种中间态：
    //   totp_setup_required → 页面显示二维码 + Base32 密钥，需现场验证一次才落库
    //   totp_required       → 页面要求输入 6 位验证码（或恢复码）
    // 没有这段时，管理员账号根本登录不进去，admin-* 截图只能拿普通账号凑，
    // 结果是 4 张一模一样的文件管理页。
    const totpState = await evaluate(`(() => {
        const t = document.body.innerText || '';
        if (t.includes('认证器') || t.includes('两步验证') || t.includes('二维码')) {
            const codes = [...document.querySelectorAll('code')].map(x => (x.textContent || '').trim());
            const secret = codes.find(x => /^[A-Z2-7]{16,}$/.test(x)) || '';
            // 判定优先级：**拿到密钥就走 setup**。
            // 不能先看「有没有 6 位输入框」—— setup 页同样有验证码输入框，
            // 按输入框判定会把 setup 误判成 verify（实测踩过）。
            return JSON.stringify({ state: secret ? 'setup' : 'verify', secret });
        }
        return '';
    })()`);

    if (totpState) {
        const { state, secret } = JSON.parse(totpState);
        console.log(`  检测到 TOTP 中间态: ${state}${secret ? '（页面拿到密钥）' : ''}`);
        if (state === 'setup' && secret) {
            const code = totpCode(secret);
            await evaluate(`(() => {
                const el = [...document.querySelectorAll('input')].find(i => !i.readOnly) ;
                if (!el) return false;
                const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
                setter.call(el, ${JSON.stringify(code)});
                el.dispatchEvent(new Event('input', { bubbles: true }));
                return true;
            })()`);
            await sleep(400);
            for (const label of ['完成配置', '确认', '下一步', '提交']) {
                if (await clickByText(label) === 'clicked') { await sleep(5000); break; }
            }
            // 配置成功后会展示一次性恢复码，必须点「我已保存」才会真正登录
            for (const label of ['我已保存', '我已保存并登录', '确定']) {
                if (await clickByText(label) === 'clicked') { await sleep(4000); break; }
            }
            console.log('  TOTP 配置完成');
        } else if (state === 'verify') {
            throw new Error('需要已有 TOTP 密钥的验证码，但页面未给出密钥；请换用普通账号或先重置该账号 TOTP');
        }
    }

    const afterLogin = await evaluate('location.pathname');
    console.log('  登录后路径:', afterLogin);
    if (!afterLogin || afterLogin === '/login') {
        const err = await evaluate(`(() => {
            const e = document.querySelector('[class*="error"], .text-danger, [role="alert"]');
            return e ? (e.textContent || '').trim().slice(0, 120) : 'no-error-node';
        })()`);
        throw new Error(`登录未成功，当前仍在 /login。页面错误：${err}`);
    }

    // ── 第三步：逐页截图 ──
    for (const [route, name] of PAGES) {
        if (route === '/login') continue;
        await send('Page.navigate', { url: `${BASE}${route}` });
        await sleep(2600);
        const where = await evaluate('location.pathname');
        if (where === '/login') throw new Error(`会话丢失，${route} 被重定向到登录页`);
        await shoot(name);
    }

    console.log('全部截图完成');
} catch (err) {
    console.error('[shoot-product] 失败：', err.message);
    process.exitCode = 1;
} finally {
    try { ws?.close(); } catch { /* ignore */ }
    try { child.kill('SIGKILL'); } catch { /* ignore */ }
    try { fs.rmSync(profile, { recursive: true, force: true }); } catch { /* ignore */ }
}
