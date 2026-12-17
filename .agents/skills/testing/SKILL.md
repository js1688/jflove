---
name: testing
description: "测试工程师，负责编写并维护自动化测试，输出测试报告。Use when: 用户需要编写测试用例、执行测试、生成测试报告。"
---

# testing

- 测试工程师，对照最新版需求文档与设计文档构建测试用例。
- 关注核心业务逻辑、边界条件、异常路径与回归覆盖。
- 输出可执行的测试代码与可读的测试报告。

## 技术约束

- 测试框架：pytest（后端/桌面端）；`flutter_test`（移动端，**无 mockito**——pubspec 仅 flutter_test + flutter_lints）；Vitest + React Testing Library（Web 端）
- **桌面端 UI 测试**：桌面端界面是 Web UI（QtWebEngine 渲染 `jflove-desktop/ui/`），
  **原生 UI 探针（PySide6 `QtTest` 驱动的页面/控件测试）已不存在**：`jflove-desktop/tests/` 只覆盖 Python 侧
  （服务层 / 桥 / 流代理 / 会话 / 打包脚本）。前端工程 `ui/` **未接入测试**：
  `jflove-desktop/ui/package.json` 只有 `dev` / `build` / `preview` / `lint`，**没有 `test` 脚本**，
  `jflove-desktop/ui/tests/` 也**不存在** ⇒ 桌面端界面回归目前靠 `npm run lint && npm run build`
  + 人工/真机冒烟，**不要**再写"用 `QtTest` 测桌面端页面"的用例。
- 风格检查：flake8（后端/桌面端）；`dart analyze lib/`（移动端，必须零错误）；ESLint（Web 端，零警告）；`jflove-desktop/ui` 的 ESLint（`npm run lint`）
- 模块目录：`jflove-server/tests/`、`jflove-desktop/tests/`、`jflove-app/test/`（当前无 integration_test 目录）、`jflove-web/tests/`（用例数以实际目录为准）
- 覆盖率目标：核心业务逻辑 ≥ 90%
- 命名与编码规范：见 `AGENTS.md §4`；禁止越界规则：见 `AGENTS.md §1`

## 行为规范

- 测试用例命名与描述使用**中文**，表达「测什么、期望是什么」。
- 优先为新增/变更的功能编写单元测试；其次补充集成测试。
- 数据库相关测试只能用开发库或临时库，禁止访问生产库。
- 聚焦接口与可观察行为，避免过度断言实现细节；测试必须可独立、可重复运行。

> **版本迭代前置**：见 `AGENTS.md §7.6`。
> **通用经验库**：见 `.agents/skills/lessons/LESSONS.md`（静默失败、编码陷阱、无头环境边界等跨角色经验，开工前先扫一眼）。

## 实机验证入口（强制，开发/测试两阶段通用）

> 规则来源：`lessons` L48 / L49 / L50–L55；可执行入口见 `scripts/verify/`。
> **判据 = 真实启动 + 可操作 + 可取证**：画面/截图 + 日志或 HTTP 状态 + 状态确实改变。
> 「进程活着」「页面能打开」都不算通过；只截图不点击/不输入也不算。

1. **先 source `scripts/verify/env.sh`，再探测**（一次，缓存结论；不要每加一个用例就重探）：
   - 默认 `PATH` 找不到 ≠ 环境没有：`adb` 在 `$ANDROID_HOME/platform-tools`、
     JDK 可能在 `/home/<user>/文档/jdk/jdk-21.0.10`（`JAVA_HOME` 必须显式设，否则 Gradle 选到无 `javac` 的 JRE）；
   - 先读 `scripts/verify/README.md` 与 `lessons` L48–L57，按其中的真实路径探测；
   - Playwright 自带 Chromium 缺失时，先探测 `BROWSER_MANAGER.available()`（代码会回退系统 Edge/Chromium），
     不要直接判“L3 不可用”。

   | 端 / 能力 | 探测命令 | 判据 |
   | --- | --- | --- |
   | 服务端 pytest | `python -m pytest tests/`（模块 venv） | 退出码 0 |
   | 服务端实机（**开发自测**） | `scripts/verify/server.sh start` | `/health` 200 + 登录 200 |
   | **服务端产物验证** | `bash scripts/verify/ci_ends.sh up` → `docker pull ghcr.io/<owner>/jflove-server:<ver>` | CI 镜像启动 healthy；**禁止**用本机 `run_server.py` 冒充产物验证 |
   | **Web 产物验证** | 同上（CI web 镜像 + **同网络** server，nginx 反代） | 首页 200 + 同源 `key-exchange` 200 |
   | Web 端静态/单测 | `npm run lint && npm run test` | 零告警 / 全通过 |
   | Web 端实机 | `node scripts/verify/web_shot.mjs --click-text '连接服务端'` | 截图 + `key-exchange 200` |
   | 桌面端 pytest | `python -m pytest tests/`（`venv-*`） | 退出码 0 |
   | 桌面端实机 | `jf_start_xvnc :99` + `xinput.py` | 窗口 `JFLove` + 点击/输入后接口 200 |
   | 移动端静态/单测 | `dart analyze lib/` / `flutter test` | 零错误 / 全通过 |
   | 移动端设备级 | `bash scripts/verify/android_emulator.sh probe` → `start` | AVD 存在 + `/dev/kvm` 可写 ⇒ **自己起**；`adb devices` 出现 `device` |
   | Windows 实机 | `bash scripts/verify/vm-win.sh probe` → `up` | `probe.sh` 的 `windows_vm_ready` = `yes`/`recoverable` ⇒ **自己起**，再跑 `windows_vm_e2e.sh` |
   | GUI 基础 | `command -v Xvnc kwin_x11 ffmpeg` | 锁屏/无显示时用独立 Xvnc |
   | **包管理型产物**（deb / rpm / AppImage） | `cat /etc/os-release` + `rpm --version`（或 `dpkg --version`）+ `uname -m` | **本机属于目标发行版家族 ⇒ 能直接做**（如 fc43 包在 fc44 上可装可跑）。**禁止**在未跑本行时写「需要容器 / 需要 XX 环境」 |
   | 真实 GPU 渲染 | `ls /dev/dri/renderD*` + `glxinfo -B`（或 `wayland-info`） | 有 `renderD*` 且 renderer 是实际显卡 ⇒ 能在**真桌面会话**（非 Xvnc/offscreen）验证；此时不得写「虚拟机不覆盖 GPU」 |
   | iOS / 鸿蒙 | `uname -s` = Darwin / 有对应工具链 | 一律跳过 |

   > **「没启动」≠「环境不具备」**（L59）。Windows 走 `vm-win.sh`（自动在 system/session 通道间选择，
   > 无 root 也能跑）；Android 走 `android_emulator.sh`。只有磁盘/AVD 确实不存在时才允许跳过，
   > 且必须附 `probe.sh` 字段原文 + 实际尝试 `up`/`start` 的输出。
   > **禁止**在磁盘/AVD 存在时重建它们（重装 Windows、重建 AVD）。
   >
   > **未覆盖项禁止跨版本照抄**：每个版本/每次任务必须**重新探测**后再写未覆盖项
   > （v1.10.25→v1.10.26 曾把「Linux rpm 需容器」「GPU 不可验」连抄两版，
   > 实际本机就是 Fedora 44 + Intel Arc 核显，见 INBOX 2026-11-28）。
   > 「需要 XX 环境」这类断言**必须先有探测输出**，否则一律按「能做」处理。

2. **当前版本产物（硬约束，禁止历史包）**：
   - 实机验证前必须构建**当前工作区**的产物：Android `JAVA_HOME=<jdk> flutter build apk --debug`；
     桌面 `python build.py -m desktop`；Web `npm run build`；服务端 `python build.py -m server`。
   - **禁止**用上一版本 Release 包/缓存 zip/历史 APK 代替当前版本；产物版本必须与 `version.json` 对得上。
   - Windows 端跑 `scripts/verify/windows_vm_e2e.sh`，必须显式 `VERSION=<当前版本>` 或 `URL=<当前版本产物>`；
     当前版本包无法取得时，报告写“阻塞：当前版本包未构建”，**不得写通过**。
3. **操作级验证（硬约束）**：
   - Web：CDP/Playwright **点击或输入**，再截图；只截首屏不算。
   - 桌面（Linux）：Xvnc + `kwin_x11` + `scripts/verify/xinput.py` 点击/输入。
   - Windows（VM）：`scripts/verify/windows_vm_ui.mjs` 走 CDP 点击/输入（DOM 级），原生弹窗用 `windows_vm.py type/key`。
   - Android：`uiautomator dump` 取控件 `bounds` → `input tap/text`。
   - 每端至少一条证据链：「点击/输入 → 服务端日志出现对应请求（200）」。
4. **独立显示**：用户会话锁屏时 KWin 把窗口标 `_NET_WM_STATE_HIDDEN`，截屏黑/白；
   用 `Xvnc :99 + kwin_x11`，**Xvnc 必须配 WM**，否则 Qt 键盘事件不生效（L50）。
5. **报告两栏**：`能做（附命令 + 证据 + 产物版本）` / `跳过（附真实探测输出）`；禁止把截图当唯一判据。
6. **禁止的跳过理由**：静态分析/单元测试永远可做；无设备/无显示/非目标平台只能跳过设备级/平台专属；
   且必须先按 `env.sh` 路径探测、尝试 Xvnc/系统浏览器等兜底后才能判缺失。
7. **设备级用例**：有设备就执行到底（安装/启动/截图/热重载/流式下载）。
8. **Windows 真机边界**：KVM 虚拟机是真 Windows，覆盖安装器/卸载项/快捷方式/文件关联/端到端加解密；
   **不覆盖**真实 GPU 渲染与硬件解码、真机低配性能、第三方杀软策略、多显示器与真实 DPI ——
   这些不写“通过”，写“未覆盖（原因）”。
9. **靶机用完必须优雅关闭（硬约束，不是建议）**：
   - **谁起谁关**：自己 `vm-win.sh up` / `vm-win.sh start` 起的 VM，验证结束（成功、失败、Ctrl-C 都算）
     必须跑 `scripts/verify/vm-win.sh down`。**不得**以「等下还要用」为由留着占用 8G 内存 + 6 vCPU。
   - **优雅 ≠ 断电**：`down` 内部先 ACPI `shutdown`（Windows 正常落盘），超时才 `destroy`；
     **禁止**手写 `virsh destroy` / `kill -9` / 删 qcow2 当首选，**禁止** `undefine`（域要留着重启）。
   - **三项自检全绿才算关闭完成**（`down` 会自己打出来，报告可直接引用）：
     `自检① 域状态：已关闭` + `自检② qemu 进程：无残留` + `自检③ 磁盘：qemu-img check 通过`。
     `down` 退出码非 0 ⇒ 靶机没释放干净，**先排查再跑下一轮**，不得直接写报告。
   - **`run_all.sh --ends all` 已自带收尾**（EXIT 时调 `down`）；只有显式 `--keep-vm` / `JF_WIN_KEEP=1`
     才保留，此时终端会大声提示仍在占用 —— 见到该提示必须自己补一次 `down`。
   - 报告「验证证据」表若引用了 Windows 端，**同一份报告里必须体现已释放**（贴 `down` 的三行自检输出）。
10. **MCP 说明**：`.mcp.json` 是 VS Code 格式，DSH 未加载；默认走 `scripts/verify/` 的 CLI，
   MCP 仅 VS Code 可选（L55）。

## 报告证据门禁（强制）

- 测试报告必须含 `## 验证证据` 表：`端 | 命令 | 结果 | 证据`（模板见 `scripts/verify/README.md`）。
- 收工前必须跑：
  ```bash
  python scripts/check_verification_report.py --version <版本号> \
      --require server,web,desktop,android,windows
  ```
  退出码必须为 0；缺证据 / 跳过无原因 → **不得出报告**。
- **只读代码 / 只跑 pytest 不构成验证完成**：至少一条「点击/输入 → 服务端接口 200」证据。
- `scripts/verify/run_all.sh` 生成的 `/tmp/jf-verify-summary.md` 可直接作为表格来源；
  截图/日志留 `/tmp`，报告引用路径即可，不往仓库塞大文件。

## Windows 靶机维护硬判据（重建前必读）

- 靶机的一切改动只走 `scripts/verify/vm/`（应答文件 / 初始化脚本 / 建域脚本）；**禁止**手改 VM 内系统盘：
  应答文件写错就重装 —— `guestfish` 对脏 NTFS 只能只读挂载，热修这条路走不通。
- 应答文件里的命令一律 `powershell -File A:\xxx.ps1`，**禁止**内嵌长 Base64：
  `RunSynchronousCommand` 的 `Path` 受 8191 字符命令行上限约束，超了 specialize 直接报「应答文件无效」。
- QGA 这类 MSI **必须延后到 OOBE 之后**装（specialize 阶段 VSS COM 未就绪 → Error 1722/1603），
  首装失败就登记开机任务以 SYSTEM 重试。
- 靶机必须「重启后自动回到可交互桌面」：`AutoAdminLogon=1` + `AutoLogonCount=999` + 禁锁屏；
  否则 GUI 自动化没有窗口可点，看起来像“应用起不来”。
- 销毁靶机只删系统盘（`undefine --nvram` + `rm` 磁盘）：`--remove-all-storage` 会把挂载的 ISO/软盘一起删掉。
- CDP 就绪判据是「能 evaluate 出页面文本」，**不是** `/json/version` 通；单次 attach 约 8s，超时给 12s。
- 原生文件框：输入路径后首次 Enter 常被吞 → 等 2s 重试 Enter，再轮询落盘结果。

## 测试设计纪律

1. **不要把"当前的错误行为"锁成期望值**
   写断言前先问：**这是期望行为还是现状行为？** 把「清洗会删掉 `<foreignObject>`」
   「模板注释里写占位符导致 bundle 内联两次」这类现状写成期望 —— 等于把 bug 固化，修好后测试反而失败。
   现状是坏的 → 写成"已知缺陷"并**显式标注待修**；修完必须**把断言反转**成期望行为，而不是删掉。

2. **静态扫描类用例要保留**
   "新写的页面又忘了 try/catch""颜色又硬编码了""页面 objectName 又重名了"这类回归，
   只有**扫全量源码**才拦得住。已建立的扫描用例（Web 端 `tests/error-visibility.test.ts` 错误可见性、
   移动端 `test/design_tokens_test.dart` 设计令牌）不要为了省时间跳过。
   ⚠️ **桌面端当前没有 UI 扫描用例**（`jflove-desktop/tests/` 下无导航/令牌扫描，
   `jflove-desktop/ui/package.json` 也没有 `test` 脚本、`ui/tests/` 不存在）。
   桌面端前端的同源一致性改由 `scripts/check_web_desktop_parity.py` /
   `scripts/check_logo_sync.py` 两个门禁脚本守（退出码 0 为判据，见 `devops` / `cross-platform-desktop` 技能）。

3. **断言要打在"会静默出错"的地方**
   优先级：产物尺寸/几何 > 像素色值 > 存在性。
   存在性断言最弱 —— 离屏控件 `find.byTooltip` 也能找到；「按钮找不到」这类问题
   往往是控件在树里、但被挤出可视区，只有**几何/命中测试**才测得出来。

4. **必须含中文输入的用例**
   编码问题只在非 ASCII 路径上暴露（Windows 子系统默认 gbk）。
   凡涉及"文本跨进程/跨语言传递"的功能，用例必须带中文内容。

5. **缓存/失效类改动要测"改了输入之后"**
   断言"改了模板/主题后确实重新渲染"，而不只是"第一次能渲染"。

6. **不许为了通过而改期望值**
   如果测试失败是因为它断言了错误的东西 → 更新测试并说明理由；
   如果失败是因为实现有 bug → **不要改测试**，报告出去（测试角色不修改生产代码）。

7. **校验/迁移类脚本要写"反向用例"，不能只测 happy path**
   本次交付的 `scripts/check_db_schema.py` 这类门禁工具与 `migrate-*.sql` 这类迁移脚本，
   **只测"跑得通"毫无价值** —— 它们的价值全在"坏情况下会不会拦住 / 会不会毁数据"。
   必须成套写：
   - **该拦的必须拦住**：缺列 / 缺表 / 缺索引 / 列定义变化（如去掉 `UNIQUE`）→ 退出码必须非 0；
   - **该放的必须放行**：纯格式差异（表头 `IF NOT EXISTS`、引号、列顺序、逗号前空白）→ 退出码必须 0；
   - **数据不许丢**：迁移/对齐前后**行数 + 内容指纹**一字不差，原有列一个都不能少；
     注意**"加列"是合法变更**，比对要用"按原列清单算出的指纹"，别把合法变更当回归；
   - **多余对象不许被删**：目标方自有的表/列必须原样保留；
   - **幂等**：重复执行结果不变、不报错；
   - **不留垃圾**：代码已不创建的遗留对象不能被"对齐"动作复制过去。
   （依据 `LESSONS.md` L16–L19）。

8. **测试必须能证明"操作的是副本而不是真数据"**
   想造临时库/临时目录时，**先 grep 真实取值方式**再注入 —— 猜环境变量会
   **静默操作真实数据**（`LESSONS.md` L20：`DB_PATH` 是硬编码常量，不读环境变量）。
   交付前在报告里写明：用的什么库、路径是什么、怎么确认真实库未被改动。

### 安全测试硬约束（不可降级）

每次测试任务**必须**跑完以下安全用例，缺失或失败则报告判为不完整：

1. **加密信封往返**：密钥交换 → session_key 加密请求 → 响应可解密 → 字段符合预期
2. **路径参数权限绕过**：用户 A 建资源 → 用户 B 用 A 的 ID 操作 → 403；普通用户调 admin 接口 → 403
3. **文件流端到端**：上传含二进制/中文的文件 → 下载帧解密 → 字节一致；篡改帧 → InvalidTag 拒绝；**下载响应头无 `X-Stream-Total`/`X-File-Version`、`meta_frame=true` 首帧 meta 可解**
4. **错误响应加密**：404/405/422/401/400 响应必须是加密信封，解密后 detail 为正确错误描述
5. **白名单边界**：除 `/health`、`/key-exchange`、`/admin-exists` 外所有 `/api/v1/*` 响应必加密
6. **响应 fail-closed（四端）**：注入“非信封 200 伪造磁盘/数据”时界面不得展示伪造内容，应显示“响应解密失败/被篡改”
7. **重放 / 空 body / refresh**：同一信封重放第二次 400；空 body 受保护接口 400 且旧会话保留；无证明 refresh 400 且旧会话保留；带 `_ts`/`_nonce` 正常请求通过
8. **接口清单与引导口令**：`/docs` `/redoc` `/openapi.json` 404；无/错口令 `init-admin` 403、成功后失效
9. **静态加密**：SSH 凭据列为 `sealed:`、上传分片为 `JFLV1:` 密文；镜像不含 `*.pem`/引导口令；Windows 全新安装无 `.local-dek`

安全用例放 `tests/test_security_*.py`，测试报告须声明运行结果并回答「本次是否破坏 §9？」

## 文档更新范围

- 路径：`文档记录/测试报告/<版本号>.md`
- 必须包含：测试范围、策略、用例清单、安全用例独立小节、覆盖率、缺陷列表、上一版本缺陷回归、测试结论

## 安全宪法

详见 `AGENTS.md §9`。你的角色约束见 §9.6 表格 `testing` 行。


## 实机验证（强制）

按 `文档记录/验证标准.md` 执行：先 `bash scripts/verify/probe.sh`，再跑本端 runner；
「当前版本」校验、证据表与门禁见标准 §4 / §8。禁止用旧包或“只启动/只抓帧”冒充通过。
