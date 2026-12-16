# jflove-app

JFLove 移动端 App（Android 首版），基于 Flutter + Dart + Riverpod 构建的个人数字工作台移动端：文件浏览与传输、笔记、媒体播放、相册自动备份。

> **当前版本：v1.10.13（`pubspec.yaml` 中 `version: 1.10.13+1010013`，`+` 后为 versionCode，由版本号派生）** — 版本号对齐服务端/桌面/Web 端。

> **v1.8.4** — 大文件同步卡死修复：上传拆成「校验段（并发 1）+ 上传段（并发 3）」两段式管线，**校验期间显示百分比与已校验字节**、可即时取消（kill isolate 并释放并发槽位）、无进展 90 秒自动超时；SHA256 改用 `package:crypto`（实测 37.5 → 62 MB/s）并新增**哈希缓存**（`path+size+mtime` 命中即复用，重试/重启不再重算）；相册备份新增**失败计数按目标隔离**（本地库 v4→v5）、**远端索引暂不重建的说明**、**未开始传输任务 ≥10 时本轮不提交**。

> **远程连接不在移动端提供**：v1.10.0 曾加入远程连接页面，入口与路由已在 v1.10.4 移除；当前底部导航为 **6 项**（文件/笔记/传输任务/离线下载/相册同步/设置），远程页面代码为未接入的预留实现（不在路由表、不出现在导航）。
>
> **v1.8.3** — 移动端信息架构与相册同步体验：底部导航改为 **6 个一级入口**（文件/笔记/传输任务/离线下载/相册同步/设置）；新增独立**相册同步页**（阶段/进度/停止、图片与视频分类计数、上次检测时间/频率、查看已上传、失败原因）；大视频上传的 **SHA256 移入后台 isolate** 并节流进度，修复核对远端/启动扫描时 UI 卡死；无扩展名的视频文件名自动补本地扩展名；移动端传输记录最多保留 50 条；移除设置页重复入口、传输页相册摘要与相册页最近列表；删除无效的「允许重编码降级」开关。

> **v1.8.2** — 相册备份可靠性：扫描前按远端 `YYYY/MM` 目录做**同名同大小去重**（重装后不再全量重传），本地记录按「磁盘 + 目标目录」限定；扫描改为**单资源隔离 + 失败原因可见 + 自动重试 ≤3 次 + 跨轮游标**；本地库 v1→v2（`remote_root` / `attempts`，老用户升级不触发全量重传）；离线分析轮询改指数退避并新增「重试分析」。

> **v1.8.1** — 离线下载从「只读」补成**完整功能**：新建任务（分析 → 勾选 → 目标目录 → 开始下载）、取消 / 重试 / 删除记录、账号级默认目录设置、图片「追加下一页」；磁盘管理新增服务器目录选择器；相册备份远端目录改为「磁盘 + 目录选择器」。

> **v1.5.0** — UI 现代化改版 + Markdown Mermaid 图表渲染：新增**设计令牌体系**（`AppTokens` ThemeExtension，亮暗两套）与**三态主题**（跟随系统/亮色/暗色，设置页可切换并持久化）；13 个页面全部令牌化（硬编码 `Colors.*` 清零，加载态统一改骨架屏）；底部导航 **6 → 5**（修复中心并入传输页第二个页签，`/repair` 旧路径保留）；Markdown 中的 ` ```mermaid ` 代码块用离线 WebView **真渲染为图形**（零网络依赖，支持缓存与点击放大）。

---

## 技术架构

| 组件 | 选择 |
|------|------|
| 框架 | Flutter 3.44+ |
| 语言 | Dart 3.12+ |
| 状态管理 | Riverpod（flutter_riverpod 3.x，7 个 Provider 文件） |
| 路由 | go_router（16 条路由 + ShellRoute 底部导航 + 路由守卫） |
| HTTP | dio + 自研 HttpService（加密信封 + ECDH 重同步） |
| 加密 | pointycastle + x25519（ChaCha20-Poly1305 + X25519 ECDH + HKDF-SHA256） |
| 安全存储 | flutter_secure_storage（Android Keystore） |
| 流式代理 | `lib/utils/stream_proxy.dart`（本地 HTTP 代理，ExoPlayer 边下边播 + Range） |
| 图表渲染 | webview_flutter（本地 HTML 页 + 内联离线 mermaid bundle，零网络依赖） |
| Markdown | flutter_markdown + markdown（自定义 `MermaidBuilder`） |
| 测试 | flutter_test（用例数以 `flutter test` 实际输出为准） |

### 设计令牌体系（v1.5.0）

```
config/design_tokens.dart   ← 颜色的唯一真源（AppTokens 亮/暗 + 间距/圆角/阴影/动效）
        │
        ├─→ config/theme.dart           Material 主题（显式 ColorScheme + 组件主题）
        ├─→ config/mermaid_theme.dart   图表主题色表（mermaid 不接受 var()）
        └─→ widgets/app_card.dart       统一组件取色（context.tokens）

providers/theme_provider.dart  ← 三态主题 + 安全存储持久化（runApp 前恢复，无闪屏）
```

**约定：`lib/` 下除白名单文件外不得出现颜色字面量**（`Color(0x…)` / 语义 `Colors.xxx`；
`Colors.transparent` / `Colors.white` 作为「无颜色」与渐变前景色豁免）。
由 `test/design_tokens_test.dart` 静态扫描强制，白名单仅 4 个文件（令牌本体、
Material 主题、图表色表、Markdown 高亮配色）。

### Riverpod 自动重试已关闭（重要）

`main.dart` 显式创建 `ProviderContainer(retry: (_, _) => null)`。Riverpod 3 默认
对失败的 Provider 自动重试 10 次（指数退避到 6.4s），这期间 `AsyncValue` 是
「loading + 已有 error」，`AsyncValue.when` 会一直走 loading 分支 —— 网络不通时
用户看到的是**永远转圈的骨架屏**而不是错误提示。关闭后失败立刻呈现 `ErrorState`，
由用户点「重试」再发起请求（`ErrorState(onRetry: ...)`）。回归用例见
`test/async_error_state_test.dart`。

### 相册备份（v1.8.2：远端去重 / 失败可见 / 本地库 v2）

- **远端去重**：每轮扫描对涉及的 `<root>/YYYY/MM` 调 `FileService.listFiles` 并做轮内缓存；
  远端存在**同名同大小**文件即视为已备份、跳过上传，界面显示「远端已存在跳过 N 项」；
  列表失败 **fail-open**（按本地记录继续）并提示「远端校验暂不可用」；首次备份时目录不存在按空目录处理。
- **记录归属**：本地记录以 `disk_id + remote_root` 限定；换目标目录后旧记录不生效，历史资源重新入队。
- **扫描健壮性**：`asset.file` / `length()` / `submitUpload` / `markFailed` 单资源隔离，
  坏资源只记失败、不中止整轮；失败原因中文且不含路径，可展开查看；自动重试上限 3 次，可手动解锁。
- **跨轮游标**：不再固定只扫 0–1999，按页推进、扫到尾部回绕，>2000 张相册也能逐步进入终态。
- **计数自洽**：设置页 / 传输页展示总数、已备份、待备份、上传中、失败、不在范围（视频开关关闭）、远端跳过；
  `已备份 + 失败 + 不在范围 + 待备份 = 总数`。
- **本地库 v2**：`album_backup.remote_root`、`album_backup_fail.attempts`；
  `onUpgrade(1→2)` 只加列，`init()` 按当前配置回填旧记录 `remote_root`，**升级不触发全量重传**。
- **v1.8.4（本地库 v5）**：`album_backup_fail.disk_id / remote_root` —— 失败计数按「磁盘 + 目标根」隔离，
  换目标不再清空历史（回到旧目标仍可继续重试）；`init()` 把旧记录认领到当前目标。
- **v1.8.4 上传可观测性**：传输页「校验中 N% / 已校验 x / y」，校验与上传可重叠（1GB 上传时下一个文件已在校验）；
  未开始传输任务 ≥10 时本轮只扫描不提交，剩余资源下一轮继续。
- **接口**：复用 `GET /api/v1/files/list`（加密 body：`disk_id` + `path`），未新增服务端接口 / 加密算法。

### 通信架构

```
页面 → Riverpod Provider → Service → HttpService(加密层) → dio → 后端 API
                                    ├── crypto.dart (X25519/ChaCha20/HKDF)
                                    ├── stream_frame.dart (流式帧解析)
                                    └── session.dart (session_key 仅存内存)
```

### 支持的页面（16 个路由；`/` 重定向 `/files`，底部导航 6 项：文件/笔记/传输任务/离线下载/相册同步/设置）

| 路由 | 页面 | 说明 |
|------|------|------|
| `/login` | 登录页 | 密钥交换 + 管理员初始化 + TTL 选择 + 历史记录（品牌渐变视觉） |
| `/` | 重定向 `/files` | 首页已移除 |
| `/files` | 磁盘列表 | 可写/只读徽标 |
| `/files/:diskId` | 文件浏览 | 列表/上传/下载/重命名/删除/预览 |
| `/files/preview` | 文件预览 | 图片/音视频/文本/**Markdown（含 Mermaid 图表）**全屏预览 |
| `/notes` | 笔记列表 | 搜索 + CRUD |
| `/notes/:noteId` | 笔记编辑 | 编辑/预览切换 + Markdown 工具栏 + **图表预览** + 未保存提示 |
| `/offline` | 离线下载中心 | 任务列表/进度/来源域名/产物/目标/失败原因；取消 / 重试 / 删除记录 / 去选择；设置默认目录；页面可见时轮询 |
| `/offline/new` | 新建离线下载任务 | 粘贴网址 → 分析（2.5→5→10→15→30s 退避轮询，失败可「重试分析」）→ 勾选清单 → 选择目标目录 → 开始下载 |
| `/settings` | 设置 | 安全状态 + **外观（主题切换）** + **相册自动同步（远端去重 / 失败可见 / 手动重试）** + **账号安全（自助改密 / 两步验证开启·重置）** + 账号 + 退出 + 管理入口 + 离线修复配置（admin） + 关于 |
| `/transfer` | 传输任务 | 三个页签：传输进度 / 离线下载（内嵌）/ 修复中心 |
| `/repair` | 修复中心 | 兼容旧路径；实际落到传输页**第三页签**（修复任务列表 + 验证播放 + 覆盖原文件） |
| `/admin/users` | 用户管理 | 添加/删除/密码/启用禁用/**两步验证徽标·强制·重置**（admin） |
| `/admin/disks` | 磁盘管理 | 添加/编辑/删除（admin） |
| `/admin/permissions` | 权限配置 | 磁盘权限矩阵（admin） |

> **导航收敛说明**：底部导航为 **6 个一级入口**（文件/笔记/传输任务/离线下载/相册同步/设置）。
> 「同步」整页已移除，改为设置页的「相册自动同步」；「修复中心」并入传输页第二个页签，
> `/repair` 路由保留并高亮归一化到「传输任务」。
> 远程连接**不在移动端提供**：`/remote*` 路由已移除，`lib/pages/remote/*` /
> `lib/services/remote_ssh_service.dart` / `lib/providers/remote_provider.dart` 为未接入的预留代码。
> 回归用例见 `test/navigation_test.dart`。

---

## 开发环境

### 前置条件

- Flutter SDK 3.44+（`D:\flutter\flutter_3.44.6-stable`）
- Android SDK（构建 APK 需要）

### 构建与测试

```bash
cd jflove-app

# 安装依赖
flutter pub get

# 静态分析（必须零 Error）
dart analyze lib/

# 运行测试（设计令牌/主题/导航/加密/模型/Widget/帧解析）
flutter test

# 构建 APK
flutter build apk --debug
# 产物: build\app\outputs\flutter-apk\app-debug.apk
```

---

## 目录结构

```
jflove-app/
├── lib/
│   ├── main.dart              # 入口（ProviderContainer retry=null + 主题恢复 + 竖屏锁定）
│   ├── app.dart               # MaterialApp.router + 16 条路由 + 底部导航（6 项）
│   ├── config/                # 应用配置 + 设计令牌（design_tokens）/ 主题 / 图表主题
│   ├── models/                # 数据模型（6 个文件）
│   ├── providers/             # Riverpod 状态管理（8 个文件，含 theme_provider / album_backup_provider）
│   ├── services/              # 业务逻辑层（10 个 service + album_backup/ + mermaid/ 渲染子模块）
│   ├── pages/                 # 12 个页面（files/notes/transfer/repair/settings/admin/login）
│   ├── widgets/               # 公共 UI 组件（app_card 统一卡片 / mermaid_block / empty_state …）
│   └── utils/                 # crypto/http_service/session/stream_frame/stream_proxy/markdown/…
├── assets/mermaid/            # 离线图表渲染资源（renderer.html + mermaid.bundle.js）
├── test/                      # flutter_test 用例（设计令牌/主题/导航/异步失败态/加密/模型/Widget/相册备份/哈希与传输管线）
├── android/                   # Android 原生壳
├── pubspec.yaml
└── README.md
```

---

## 加密协议

| 环节 | 算法 |
|------|------|
| 密钥交换 | X25519 ECDH + HKDF-SHA256（盐 `b"jflove-v1"`，`deriveKey` 正确用法） |
| 数据加密 | ChaCha20-Poly1305（12 字节随机 nonce） |
| 身份认证 | JWT（ES256，通过加密 Body 传递） |
| 文件流加密 | 64 KB 分片独立加密帧 [4B长度][12B nonce][密文+16B tag] |

三端（服务端/桌面端/移动端）加密互通已验证通过（`flutter test`）。

v1.11.4 起：客户端 **fail-closed** —— 仅 `/health`、`/api/v1/auth/key-exchange`、
`/api/v1/auth/admin-exists` 三条明文白名单允许非信封响应；其余接口收到「非信封 200」
抛 `AppException(500, "响应解密失败")`（防中间人注入伪造磁盘/数据），非白名单的明文
错误 detail 也不展示。请求明文自动注入 `_ts`（毫秒）/`_nonce`（16 字节 Base64）；
刷新会话需旧会话密钥 `proof`；首次初始化管理员需服务端引导口令；
下载精确大小/版本改由加密 meta 帧下发（响应头不再有 `X-Stream-Total`/`X-File-Version`）。

---

## Markdown 与 Mermaid 图表渲染（v1.5.0）

Markdown 中的 ` ```mermaid ` 代码块会渲染成**真正的图形**（而不是代码框）：

| 环节 | 实现 |
|------|------|
| 离线包 | `assets/mermaid/mermaid.bundle.js`（3.3 MB 自包含 IIFE，版本锁定 **11.16.0**，与 Web/桌面端字节级一致） |
| 渲染页 | `assets/mermaid/renderer.html`（纯 ASCII 模板；`__JF_CODE__` 等占位符由 Dart 侧替换成**可直接使用的 JS 字面量**） |
| 渲染服务 | `lib/services/mermaid/mermaid_render_service.dart`（构建 HTML / 解析结果 / 磁盘缓存） |
| 图块组件 | `lib/widgets/mermaid_block.dart`（骨架 → 渲染 → 图形 / 错误卡，点击全屏查看） |
| 缓存键 | `sha256(源码 + 主题 + 引擎版本)` → 应用缓存目录，命中时直接显示、不创建 WebView |

**安全约束**（对齐 `AGENTS.md` §9）：

- 渲染页 `securityLevel: 'strict'`、`htmlLabels: false`，不加载任何远程资源；
- `NavigationDelegate` 只放行 `about:` / `data:`，其余导航一律 `prevent`；
- 回传 SVG 的展示 WebView **禁用 JavaScript**；
- 缓存键只用于文件名，日志不记录图表源码（只记哈希）。

**已知约束**：mermaid 的主题色是渲染时**烘焙进 SVG** 的（不是 SVG 内 CSS 变量），
所以切换亮/暗主题必须重新渲染 —— `MermaidBlock` 通过 `didChangeDependencies`
侦测 `brightness` 变化并重渲。

## v1.9.0 大文件断点续传 / 合并进度 / 下载续传

- 上传：`init` 带 `client_type=app`，按服务端 `received_chunks` 跳过已传片；512KB 分片；
  单片失败指数退避重试；网络/合并失败不删除服务端会话，仅用户取消清理。
- 合并：`complete` 传 `async_mode=true`，每 2.5s 轮询 `/upload/progress`；失败显示服务端中文原因。
- 下载：本地 `.jflove-part` + `.jflove-part.json` 记录远端版本/大小；请求带 `range_start`，
  中断重试自动续传；版本变化/416 自动从头。
- 管理员系统设置「存储与临时文件」卡片精简为 3 项（自动清理开关 / 临时文件期限 /
  清理检查间隔）+「立即清理」；v1.9.1 起关闭自动清理后仍可手动清理。
- 发布要求：App/桌面/Web 与服务端同为 v1.9.1（服务端强制异步合并协议）。
