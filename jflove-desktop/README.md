# jflove-desktop

JFLove 桌面客户端：**原生外壳（PySide6）+ Web UI（QtWebEngine 渲染）** 的个人数字工作台桌面端，界面与 Web 端同一套，并额外提供托盘、本地解码的媒体预览、原生文件对话框、系统拖放上传、内置文本编辑器与云盘挂载。

> **当前版本：v1.8.2**（版本号**单一来源 = 仓库根 `version.json`**；`python scripts/sync_version.py` 同步全部位置 —— 桌面端有**三处**（**以 `scripts/sync_version.py::POSITIONS` 的 desktop scope 为准**）：`src/config/settings.py` 的 `APP_VERSION`、**`ui/src/config/constants.ts`** 的 `APP_VERSION`（界面上「登录页页脚 / 设置-关于」显示的值）与 **`ui/package.json`** 的 `version`。**不要手改任何一处版本号字段。**）

> **v1.9.0**：大文件上传改为「以服务端已收分片为准」的断点续传（`init` 带 `client_type`，
> 本地记录仅兜底）；分片默认 **512KB**；`complete` 强制异步（立即返回 `merging`，客户端每 2.5s
> 轮询 `upload/progress`，缺片自动补传一次）；下载支持字节 Range 续传（目标文件旁
> `.part` + `.jflove-part.json`，保留 7 天）；管理员「系统设置 → 存储与临时文件」新增清理策略
> 与「立即清理」。
>
> **v1.9.1**：该卡片精简为 3 项（自动清理开关 / 临时文件期限 / 清理检查间隔）+「立即清理」；
> 删除客户端类型白名单、孤儿保留期、会话上限、合并/分片并发与「弱服务端模式」预设；
> 关闭自动清理后「立即清理」仍可手动执行。
>
> **v1.8.2**：媒体播放浮层改为 `QWebEngineView` 的 native 子控件（随主窗移动/缩放/全屏/托盘恢复，
> Wayland 与 X11 均不再被主窗遮挡；`JFLOVE_MEDIA_OVERLAY=window` 可回退旧实现）；
> 管理员「系统设置 → 离线下载」新增解析 / 连接 / 读取三项超时；目录选择器截断文案改用服务端 `limit`。
>
> **v1.8.1**：修复「已完成的任务进度条不是 100%」（`taskPercent` 改为成功优先满格）；
> 磁盘管理新增「浏览…」服务器目录选择器（管理员只读接口 `GET /api/v1/virtual-disks/server-dirs`），
> 手输真实路径保留为兜底。
>
> **v1.8.0**：新增「离线下载」页（任务中心 + 新建任务 + 设置，服务端异步分析网页并抓取媒体到账号自己的磁盘目录）；
> 修复 issue #7（拖动主窗视频画面不跟随/黑屏：`QVideoWidget` 原生 surface 在几何变化后显式重绘）与
> issue #5（Linux FUSE 卸载后 `.fuse_hidden*` 残留：卸载后递归清理）。#3 并入 #7。
>
> **v1.5.1**：Web 端品牌标识与桌面端统一（猫猫 logo）；系统设置移除**已失效**的「允许重编码降级」开关（服务端自 v1.4.2 起已不读取该键）；
> 修复原生媒体浮层「关窗后残留」与「拖动主窗画面不跟随」；笔记页大纲改为**右侧可折叠竖栏**、打开笔记默认进入预览模式（有内容时）；
> 修复「200 响应是加密信封但解不开却被当明文成功」的静默降级；版本号同步补入界面侧常量（此前界面会显示旧版本号）。
>
> **v1.5.0**：界面由 Qt Widgets **整体迁移到 Web UI**（QtWebEngine 渲染 `ui/`），保留托盘、本地解码媒体预览、原生文件对话框与系统拖放上传；交付形态改为**安装包**（onedir + Inno Setup / RPM）。

---

## v1.6.0 / v1.6.1 / v1.6.2：内置文本编辑器（Scratch Editor，**纯本地**）

> **v1.6.2 可用性修复与能力扩展**：
> ① **修「工具箱点了没反应」**——关框委托原先挂在弹框容器的 `pointerup` **捕获**阶段，React 在
> `pointerup` 之后、`click` 之前同步提交，把被点的按钮卸载掉，Chromium 于是**不再派发**这次
> `click` ⇒ 白名单（`sql` / `font`）之外的 **10 项、约 29 个按钮全部失效**；现改挂 `click`
> **冒泡**（被点按钮的 `onClick` 先跑、随后关框）。真机判据：`poc/editor-probes/r22-real-gui-v162.py`
> 的 `M1`/`M2`（真 OS 鼠标点「工具箱」→ 点「排序」→ 正文真的变成 `a\nb`），机制探针
> `poc/editor-probes/r21-pointerup-close-semantics.py`。
> ② **动作结果可见**：改正文类动作后把**首个差异位置**滚进视口 + 定位光标，并给中文结果提示
> （如「已排序（3 行）」「已 Base64 编码（4 字符）」）；无变化时提示「无变化」且**不写回**。
> ③ **两段文本对比真的能用了**——覆盖层原先被工具栏自己的 `relative` 抢走定位祖先（只有一行高），
> 现把定位祖先归还 `EditorPanel` 根 ⇒ 铺满编辑面板（真机 `M3` 判据：高度 ≥ 面板 90%）。
> ④ **工具箱 12 项各有快捷键**（11 条新增 `toolbox.*` + 对比沿用 `view.diff`），作用域 =
> **编辑面板聚焦**（焦点不在面板内 ⇒ 不响应、也**不吞键**）。
> ⑤ **查找 / 替换新增「跨标签搜索」**：范围默认当前标签页，可切到「所有已打开的标签页」
> （只搜已挂载标签页并明示未挂载数量；结果按标签页分组、点一下跳过去并选中；替换走**就地二次确认**）。
> **零新增桥能力**（不读磁盘、不新增桥方法）。
> ⑥ **右击菜单**：**只有可编辑上下文**（编辑器正文 / 输入框）给**中文**菜单（撤销 / 重做 / 剪切 /
> 复制 / 粘贴 / 全选，可用性跟随 Chromium 的 `editFlags`），页面其它区域**一律不弹**
> （Chromium 那份带 `Back` / `Reload` / `Inspect` 的英文菜单不再出现）；菜单动作经
> `QWebEnginePage.triggerAction()` 转发给 Chromium 自己执行 ⇒ 渲染层**不需要**剪贴板权限。
> ⑦ **快捷键配置分两组**：「应用级（任意页面生效）」/「文本编辑器级（仅编辑面板聚焦时生效）」，
> 每行显示作用域；**组内同键拒绝保存**，跨组同键只给提示（作用域不同，不会同时触发）。

> **v1.6.1 形态变更**：编辑器由「应用内**浮动窗格**」改为「**左侧导航里的整页工作区** + **顶部固定标签条**」——
> 一个文档一个标签页、切换标签 = 切换编辑面板（非激活面板 `hidden` 但**保持挂载**，切回不丢内容 / 光标 / 滚动位置）；
> 浮动窗格的拖动 / 8 向缩放 / 最小化 / 最大化 / 平铺 / 层叠 / z 序 / 几何**整体退役**（配置界面不再出现「平铺 / 层叠」）。
> 同时编辑器**只在登录后可用**（准入判据单一真相 `ui/src/utils/scratch/editor-gate.ts`）。
> **与远端零交互**（不读/不写虚拟磁盘与笔记）—— 内容只落本机草稿库或用户指定的本地文件。

| 能力 | 说明 |
|------|------|
| 登录准入 | **未登录零存在、零响应**：导航项不渲染、快捷键不响应（**不吞键**）、`/editor` 路由被守卫送回登录页；外部唤起（「打开方式」/ 命令行 / 单实例转交）先在**内存队列**里挂起（同路径去重、不持久化），登录成功后自动切到「文本编辑器」并把原文件**打开为激活标签页**。会话失效 / 登出后入口消失、工作区不再渲染，但**本机草稿不清理**（重新登录仍可还原） |
| 工作区与标签条 | 整页工作区（`data-scratch-workspace`）+ 顶部单行标签条：切换 / 关闭 / **指针拖拽排序**（阈值 4 px、中点判定、`Escape` 取消）/ 溢出时**横向滚动 + 溢出下拉**（12 个标签也能定位到最后一个）/ 未保存脏点；关闭最后一个标签页后留在**空态**（含「新建标签页」「打开本地文件」入口），不会被踢到别的菜单 |
| 内核 | **CodeMirror 6**，以**单文件 IIFE 离线分包**在运行期从 `ui/public/vendor/editor.bundle.js` 懒加载（标签页首次成为激活项才加载；`npm` 侧**不**引 `@codemirror/*` 依赖） |
| 块选择 | 修饰键（默认 `Alt`）+ 拖拽 = **矩形块选择**；复制口径为 IDE 行为（逐行取列区间、短行右侧补空格到块宽、`\n` 连接） |
| 差异化体验 | 按类型提供 格式化 / 压缩 / JSON 树 / Markdown 预览与分屏 / CSV 表格视图 / 行级 diff / 折叠 / 括号匹配；SQL 美化可配（方言 / 关键字大小写 / 缩进） |
| 工具箱 | 12 项：查找替换（含正则）+ 跳转行 + **跨标签搜索 / 替换**、行操作（排序/去重/去空行/去首尾空格）、大小写转换、JSON·HTML·URL 转义、Base64、JSON 树 + 格式化/压缩、Markdown 预览/分屏、CSV 表格、SQL 美化、**XML 格式化/压缩（自研，保注释与 CDATA）**、两段文本对比、字号与行号/换行开关。**每一项都有快捷键**（见下表 19~29 行；对比项沿用 14 行），**只在编辑面板聚焦时生效**；动作执行后给中文结果提示并定位变化处 |
| 右击菜单 | **中文**（撤销 / 重做 / 剪切 / 复制 / 粘贴 / 全选）；**只在可编辑上下文弹**（编辑器正文、应用内输入框），其它区域**不弹任何菜单**；由外壳 `DropAwareWebView.contextMenuEvent` + 纯函数 `context_menu_spec()` 生成（`src/ui/web_shell.py`），动作走 `QWebEngineAction` ⇒ 不开渲染层剪贴板权限 |
| 类型校验先行 | 扩展名白名单 → `stat` 大小阈值（**> 50 MB 在读内容前拒绝**；> 5 MB 降级只读但内容完整）→ 一次有界读 64 KB → 前 8 KB 嗅探（BOM / NUL / **严格解码优先**）→ 编码判定（utf-8 / utf-8-bom / gbk / utf-16le / utf-16be） |
| 保存语义 | 新建首次保存**必须**选路径；之后 `Ctrl+S` 直接更新该文件；**自动保存 1500 ms** 仅对**有保存路径**的文档生效；从未保存过的文档**永不**被静默写入磁盘（只进草稿库） |
| 草稿与还原 | 草稿库 `USER_DATA_DIR/storage/scratch/`（`index.json` + `pane-<id>.txt`，各自原子写；索引自 v1.6.1 起多白名单字段 `view_mode` / `order` / `active`，旧索引仍可读）；**崩溃/被杀后下次启动、且登录成功时自动还原为标签页**（按 `order` 排序、`active` 决定激活项；懒挂载，几十份也不拖慢启动）；正常退出弹「保存 / 放弃 / 取消 + 是否保留下次恢复」 |
| 快捷键 | **29 项**默认键位（18 项基础 + **11 项工具箱**，第 12 项对比沿用基础项「两段文本对比」），全部可配置（设置页「文本编辑器」+ 配置对话框，含**中文功能说明**、**按作用域分两组**、冲突检测、一键恢复默认）；**不注册任何全局热键**（只在窗口激活时生效）。快捷键运行时**模块级常驻**（`ui/src/utils/scratch/shortcut-runtime.ts`，挂在 `App.tsx` 静态 import 上），首行判准入 ⇒ 未登录时按键原样交给宿主；工具箱 11 项另要求**编辑面板聚焦**（面板外不接管、不吞键） |
| 文件关联 | 安装包注册到系统「打开方式」候选（Windows 写 **HKCU**；Linux 装 `application/x-jflove-text` MIME）；**不抢占默认程序**；应用内勾选只声明 JFLove 自己支持的范围（勾选状态落 `USER_DATA_DIR/storage/file_assoc.json`） |
| 单实例 | 第二实例**不新开窗口/托盘**，把文件路径转交给已运行实例后退出（`QLocalServer` 行分隔 JSON 协议 + `ack` 确认；转交失败降级为本地启动，绝不静默丢弃） |
| 安全边界 | 渲染层**无网络出口**、编辑器的远端调用 **0 个**；文件字节与令牌不进渲染层；日志不记文档内容与完整路径（`AGENTS.md §9`） |

### 文本编辑器默认快捷键（29 项：18 项基础 + 11 项工具箱）

> **设置页按作用域分两组**（v1.6.2）：**应用级**（`scope: 'window'`，任意页面生效）/ **文本编辑器级**
> （`scope: 'pane'`，仅编辑面板聚焦时生效）。**组内同键 ⇒ 拒绝保存**；**跨组同键 ⇒ 只给中文提示**
> （作用域不同，不会同时触发）。分组与作用域文案的唯一真相 = `ui/src/config/shortcuts.ts::SHORTCUT_SCOPE_GROUPS`。

| # | 功能 | 默认键 | 作用域 |
|---|------|--------|--------|
| 1 | 新建标签页 | `Ctrl+N` | 应用（任意路由页按键都会切到工作区） |
| 2 | 关闭当前标签页 | **`Ctrl+W`** | 编辑面板聚焦 |
| 3 | 下一个标签页 | `Ctrl+PageDown` | 应用 |
| 4 | 上一个标签页 | `Ctrl+PageUp` | 应用 |
| 5 | 打开本地文件 | `Ctrl+O` | 应用 |
| 6 | 保存 | `Ctrl+S` | 编辑面板聚焦 |
| 7 | 另存为 | `Ctrl+Shift+S` | 编辑面板聚焦 |
| 8 | 切换预览 / 分屏 | `Ctrl+Shift+V` | 编辑面板聚焦 |
| 9 | 查找 / 替换 | `Ctrl+F` | 编辑面板聚焦 |
| 10 | 跳转到行 | `Ctrl+G` | 编辑面板聚焦 |
| 11 | 切换行注释 | `Ctrl+/` | 编辑面板聚焦 |
| 12 | 块选择修饰键 | `Alt`（可选 `Ctrl`） | 编辑面板聚焦 |
| 13 | 打开工具箱 | `Ctrl+K` | 应用 |
| 14 | 两段文本对比（= 工具箱第 11 项的首选动作） | `Ctrl+Shift+D` | 应用 |
| 15 | 增大字号 | `Ctrl+=` | 编辑面板聚焦 |
| 16 | 减小字号 | `Ctrl+-` | 编辑面板聚焦 |
| 17 | 重置字号 | `Ctrl+0` | 编辑面板聚焦 |
| 18 | 切换自动换行 | `Alt+Z` | 编辑面板聚焦 |
| 19 | 工具箱 · 查找 / 替换面板 | `Ctrl+Shift+F` | 编辑面板聚焦 |
| 20 | 工具箱 · 行排序 | `Ctrl+Shift+P` | 编辑面板聚焦 |
| 21 | 工具箱 · 转大写 | `Ctrl+Shift+U` | 编辑面板聚焦 |
| 22 | 工具箱 · JSON 转义 | `Ctrl+Shift+E` | 编辑面板聚焦 |
| 23 | 工具箱 · Base64 编码 | `Ctrl+Shift+B` | 编辑面板聚焦 |
| 24 | 工具箱 · JSON 格式化 | `Ctrl+Shift+J` | 编辑面板聚焦 |
| 25 | 工具箱 · Markdown 预览 | `Ctrl+Shift+M` | 编辑面板聚焦 |
| 26 | 工具箱 · 表格视图 | `Ctrl+Shift+T` | 编辑面板聚焦 |
| 27 | 工具箱 · SQL 美化 | `Ctrl+Shift+Q` | 编辑面板聚焦 |
| 28 | 工具箱 · XML 格式化 | `Ctrl+Shift+X` | 编辑面板聚焦 |
| 29 | 工具箱 · 放大字号 | `Ctrl+Shift+O` | 编辑面板聚焦 |

> 19~29 的语义 =「该项的**首选动作**」，唯一真相表 = `ui/src/utils/scratch/toolbox.ts::TOOLBOX_PRIMARY_ACTION`
> （与弹框里的按钮**同一个动作函数**，不可能两处漂移）；一项里的**其它**动作仍走工具箱弹框。
> 真机判据：`poc/editor-probes/r22-real-gui-v162.py` 的 `K-F` ~ `K-O`（11 条逐条真按键生效）
> 与 `K-OUT`（焦点移出面板 ⇒ 不接管、不吞键、正文不变）。
> **新增/修改任何快捷键前必须跑** `poc/editor-probes/r23-keymap-collision.py`（退出码 0 = 与 CM6
> 已装配的 8 张 keymap 全部 0 命中）。`toolbox.lines` 的默认键就因此从 `Ctrl+Shift+L` 改成了
> `Ctrl+Shift+P`：`Mod-Shift-l` 是 CM6 `searchKeymap` 的「选中所有相同项」，配成它会**静默抢掉**
> 编辑器那个功能（与 v1.6.1 把 `Ctrl+D` 让回 CM6 同一条纪律）。

> **已作废（v1.6.1）**：`pane.tile`（平铺 `Ctrl+Alt+T`）、`pane.cascade`（层叠 `Ctrl+Alt+C`）—— 容器已无几何与层级。
> 「功能」列的真相 = `ui/src/config/shortcuts.ts::SHORTCUT_DEFS[].label`（本表按代码原文逐字对齐）。
> `Ctrl+W` 是否被宿主动作占用有**真机判据**：`poc/editor-probes/r13-ctrlw-takeover.py`
> （渲染层确实收到 / 宿主零默认动作 / 干净标签被关闭；结论见 `文档记录/桌面端开发记录/v1.6.1.md` §4）。
> **已闭环（v1.6.1）**：`view.toolbox`（`Ctrl+K`）与 `view.diff`（`Ctrl+Shift+D`）**现在都有接管方**
> （`ui/src/utils/scratch/shortcut-runtime.ts` 接管面 7→9 + `ui/src/stores/scratch-ui-store.ts` 的一次性 `panelRequest`）⇒ 改键位会真实生效（原 BL-51 已闭环）。
> **已闭环（v1.6.2）**：接管面 9 → **20**（新增 11 条工具箱键）；`shortcuts.json` 仍为 `version: 1`
> —— 旧文件里**没有**这 11 条 ⇒ 一律取默认值（**不需要清配置**）。

> **工具箱可用性的历史缺陷（v1.6.2 修复，写在防复发）**：v1.6.0 / v1.6.1 的「选完即关」挂在
> `onPointerUpCapture` 上，真实浏览器里 `pointerup` 与 `click` 是两个 task ⇒ 关框先卸载按钮、
> 这次 `click` 被整个吞掉 ⇒ 除 `sql` / `font` 外的 **10 项全部"点了没反应"**。
> **两类判据都必须留在测试里**：① 工具箱点击类用例**必须**把 `pointerdown` / `pointerup` / `click`
> 放进**三个独立 `act` 边界**（`ui/src/components/scratch/__tests__/scratch-toolbox-actions-v162.test.tsx`；
> 塞进同一个 `act()` 的写法**测不出**它，会假通过）；② 真机判据 `r22` 的 `M1`/`M2`。

> 单一真相：类型/扩展名表只写在 [`ui/src/config/scratch-types.ts`](jflove-desktop/ui/src/config/scratch-types.ts)，
> `ui/public/file-assoc.manifest.json` 与三处打包资产（`packaging/linux/jflove.xml`、
> `.desktop` 的 `MimeType=` 行、`packaging/windows/file-assoc.iss`）**全部由脚本派生**，
> 一致性判据：`python jflove-desktop/scripts/gen_file_assoc_assets.py --check`（退出码 0 = 一致）。

> 构建注记：CM6 离线分包**不入库**，由 `build.py::ensure_editor_bundle()` 在缺失时**就地生成**
> （`scripts/editor-bundle` 装依赖 + 跑 `scripts/build-codemirror-bundle.mjs`），生成失败才响亮失败
> —— 这样无需改 CI 也能保证打包产物不缺内核。

---

## v1.10.0：远程连接（SSH / SFTP + 本机终端）

- **入口**：侧栏「远程连接」（`/remote`）；会话工作区 `/remote/session`；本机终端配置 `/remote/local`。
- **配置存服务端**：主机/端口/账号/密码/私钥/跳板/连接后执行命令；客户端每次使用时拉取，不落本地缓存。
- **SSH 会话**：`paramiko` 直连目标（不经过服务端）；跳板用 `direct-tcpip` 串链，任意级；主机指纹 TOFU。
- **终端通道**：Python 侧 `QWebSocketServer` 只绑 `127.0.0.1`，渲染层 xterm.js 连线；下行二进制、上行 JSON。
- **SFTP**：与终端共用一条连接；列出/上传/下载/删除/新建目录；传输队列可取消。
- **本机终端**：POSIX `pty` / Windows `pywinpty`（ConPTY）；配置只存本地 `jflove-local.db`。
- **Windows 打包硬约束**：pywinpty 自带两个运行时助手 exe（`OpenConsole.exe` / `winpty-agent.exe`），
  PyInstaller **不会自动收集**，必须显式 `--add-data <src>;winpty`，且构建后要能在
  `_internal/winpty/` 里找到（`build.py::assert_winpty_bundled()` 缺文件即失败）。
  缺了它们 `PTY.spawn()` 返回 `False`（不抛异常），表现为"终端打开全黑、日志无异常"。
- **凭据不进渲染层**：桥只回 `has_password` / `has_private_key` 与指纹；打开会话时 Python 直接用原文。
- **依赖**：`paramiko==4.0.0`（**不要升 5.x**：5.0 起移除 `ssh-rsa`/RSA-SHA1 与 SHA-1 KEX，
  旧企业 SFTP 网关会直接握手失败；4.0 仍保留现代算法 Ed25519/ECDSA/rsa-sha2 且默认优先现代）；
  Windows 额外 `pywinpty`；前端 `@xterm/xterm`。

### 终端底座（v1.10.8 重建）

- **DECRQM 兼容层**（`ui/src/utils/xterm-decrqm.ts`）：xterm 6.0.0 生产包的 DECRQM 处理会抛
  `ReferenceError`，而 TUI 每帧都探测终端能力 ⇒ 写队列永久卡死。该层在 `term.parser` 上**先注册**
  同标识 handler（xterm 派发是后注册者先执行）并按规范回 DECRPM，绕开坏路径。
- **会话级实例注册表**：xterm + WebSocket 存在模块级 `runtimes` 里，**生命周期跟标签走**；
  路由切换只把 DOM 摘下来再挂回去，不重建、不重连、不清屏。
  **不做历史回放**：回放原始输出会让终端重新应答 TUI 的能力查询（DA1/OSC10/OSC11），
  应答被 shell 回显成垃圾字符（真机踩过）。
- **写队列看门狗**：`write(data, cb)` 5s 未确认即认为卡死 → 丢弃旧 xterm、在同一容器里重建、
  发 `redraw` 让远端整屏重绘（WS 不动）。
- **本机终端环境**：`TERM` 缺省/`dumb` → `xterm-256color`，补 `COLORTERM=truecolor`、
  `TERM_PROGRAM=JFLove`；POSIX 子进程 `setsid + TIOCSCTTY`（有控制终端，Ctrl+C 才产生 SIGINT）。
- **输出管道**：Python 侧 16ms 合并成一条二进制帧（TUI 每帧几十个 chunk）；上行
  `input/resize/close/redraw`，下行 `exit` 控制帧（进程退出/链路断开）。
- **验收脚本**：`node scripts/verify/desktop_terminal_e2e.mjs --port <CDP 端口>`
  （本机终端 / 中文与输入法 / vim / 大输出 / 复制粘贴 / Ctrl+C / 尺寸 / 多标签 / dsh TUI / 矮窗行数）。
- **矮窗保证 TUI 行数**（v1.10.9）：dsh TUI 在 ≤21 行会画丢输入行（tmux 同样复现），
  终端侧从"用户字号 + 舒适行高"开始压行高、再缩字号（下限 10px），保证 ≥24 行；
  窗口拉高自动还原；最紧凑仍不足时显示明确提示。可在 设置 → 终端 关闭。

### 会话生命周期与「会话」节点（v1.10.10）

- **分组入口移除**：远程/本机配置表单不再有「分组」字段（旧数据与后端字段保留，编辑不会清空）。
  左侧树展示全部条目，不再只列 `group_id = 0`。
- **断开自动关标签**：只有**真正就绪过**的会话在 `exit` / 链路断开 / 本机进程退出后自动关闭并 toast；
  认证/指纹/跳板失败保留标签显示原因，不自动关。
- **事件常驻**：`ui/src/utils/remote-session-sync.ts` 挂在 `AppLayout`，离开会话页（如停留在文件页）时
  会话结束同样会关标签；终端运行时由同一订阅回收（`disposeOrphanTerminals`）。
- **左侧「会话」节点**：`RemotePage` 树的第一位，计数 + 状态点 + 悬停关闭；单击直达对应会话面板。
  会话页空态提供「返回连接列表」按钮。
- **验收脚本**新增 `session-auto-close` / `session-tree` / `session-exit-away` 三条用例。

### 私钥内容入库、双因素认证与窗口缩放（v1.10.11）

- **私钥输入**：可粘贴 OpenSSH/PEM 文本，也可点「选择文件…」——由 Python 侧读取文件内容、
  预校验后暂存，保存连接时把**内容**写入服务端数据库（不保存本地路径，换设备可用）。
  粘贴文本会做规范化：兼容 BOM、整体缩进、单行/字面量 `\n`、CRLF。
- **格式**：OpenSSH / PEM（PKCS#1）/ PKCS#8（`BEGIN PRIVATE KEY`、加密的
  `BEGIN ENCRYPTED PRIVATE KEY`），RSA / ECDSA / Ed25519。
  PuTTY `.ppk` 不支持，提示改用原始 PEM 或 PuTTYgen「Conversions → Export OpenSSH key」转换。
- **「密码 + 密钥」双因素**：新增 `auth_type=password_publickey`（登录密码 + 私钥 + 私钥口令），
  客户端兼容 `publickey,password` 与 `password,publickey` 两种服务器顺序。
  只配密钥而服务器还要密码时，会明确提示切换该认证方式。
- **窗口边缘缩放**：修正 `Qt.Edge` 位值（Top=1 / Left=2 / Right=4 / Bottom=8）；
  缩放在捕获阶段优先于标题栏拖拽，拖边缘不会再变成拖窗口。

### 多因素认证、SFTP 加载边界与表单清空（v1.10.13）

- **多步认证**：按 paramiko 真实语义处理 `auth_publickey` / `auth_password` / `auth_interactive`
  的**剩余方式列表**（部分认证不抛异常）；支持 `密钥 → 账号密码`、`密钥 → keyboard-interactive`、
  `密码 → 密钥` 等顺序。结束前硬校验 `transport.is_authenticated()`，未完成绝不显示「已连接」。
- **两个密码的语义**：`密码` = 服务器账号登录密码（按 `password` 方法提交）；
  `私钥口令` = 解锁私钥文件的本机口令（不发给服务器）。表单内已就地标注。
- **SFTP 有界等待**：打开子系统 15s、单次操作 45s（`JFLOVE_SFTP_OPEN_TIMEOUT` /
  `JFLOVE_SFTP_OP_TIMEOUT` 可调）；超时给中文原因并丢弃坏 client；列表记录耗时。
  UI 显示「加载中…（已用 N 秒）」并提供「取消加载」/「重试」。
- **凭据清空**：密码 / 私钥 / 私钥口令右上角可「清空」，保存时发送 `clear_password` /
  `clear_private_key` / `clear_passphrase`，服务端把对应列写为空串（不是「留空 = 不修改」）。
- **跳板连接下拉**：去掉原生 `<select>`（Windows 多显示器混合 DPI 下弹层会持续变大），
  改页内列表：按 id 去重、排除成环下游连接、最大高度滚动、外部点击/Esc 关闭。
- **主机指纹 / 继续认证提示**：事件由 `AppLayout` 常驻 hook 收进 store 排队，
  页面晚挂载也不会丢事件（避免 30s/60s 等超时）。

### 旧服务器 SSH 算法兼容（v1.10.14）

- **新旧兼容**：`paramiko` 固定 4.0.0。现代服务器仍优先 Ed25519 / ECDSA / `rsa-sha2-512`
  （默认算法顺序不变）；只有服务器**只提供旧算法**时才协商 `ssh-rsa` / `diffie-hellman-group14-sha1`。
- **旧公钥签名回退**：RSA 私钥首轮 `publickey` 未完成认证（被拒或服务器要求继续认证）时，
  自动临时改用 `ssh-rsa`（RSA-SHA1）重试一次；回退期间同时临时摘掉 `server-sig-algs`，
  避免 paramiko 因「扩展与本端清单无交集」直接放弃。现代服务器首次成功，不会走回退路径。
- **诊断文案**：`no acceptable host key` / `no acceptable kex algorithm` 翻成中文并说明旧服务器限制；
  「服务器只接受密钥认证」会区分「认证方式选错」与「私钥被拒」，提示改认证方式或核对
  `authorized_keys` / 私钥口令 / 密钥类型。
- **日志**：记录远端版本、主机密钥类型、KEX 与认证方法（不含密码/私钥）。
- **已知边界**：只支持 `ssh-dss`（DSA）主机密钥的服务器仍不支持（paramiko 4.0 已移除 DSA；
  需服务器升级到 RSA/Ed25519）。

### 旧服务器 SSH 认证残余失败（v1.10.15）

- **回退门槛解除**：`server-sig-algs` 不再作为是否回退 `ssh-rsa` 的条件（旧网关常把扩展写成
  `rsa-sha2-*` 却只认 RSA-SHA1）；回退时摘掉该扩展，否则 paramiko 会抛
  `Unable to agree on a pubkey algorithm`。
- **ssh-rsa 模式贯穿本轮认证**：回退后不再立刻恢复 `rsa-sha2`；服务器「部分认证」后要求补一轮
  `publickey`（`Maverick_SSHD` 一类 Java SSH 服务端：第 1 次算法不匹配算失败、第 2 次才验签）时，
  补的这一轮仍用 `ssh-rsa`（`publickey` 最多 3 次：首轮 + 回退 + 补一轮）。
- **诊断行**：认证失败信息末尾附带一行 `诊断：远端=…；主机密钥=…；KEX=…；服务器签名算法=…；
  本次签名算法=…；私钥=…；首轮结果=…`（不含密码/私钥/口令），并写 INFO 日志，便于下一轮定位。
  会话失败条改为**完整换行显示 + 「复制详情」**（原单行截断会把诊断行吃掉）。
- **二次密钥文案**：服务器接受密钥后仍要求再一次 `publickey`（常见于两把私钥的网关）时明确说明，
  不再误导去查 `authorized_keys`。**已知边界**：每条连接只支持一把私钥，两把私钥的服务器仍不支持。
- **多跳定位**：认证 / 主机指纹失败统一带 `跳板 N / 目标 + host:port` 前缀。

### SSH 认证流程（一条 userauth 会话内推进，v1.10.21）

**整次认证只开一条 `ssh-userauth` 会话**（RFC 4252 §4 的「服务器驱动、会话内多步推进」）。

这是 v1.10.21 修的根因：`paramiko` 的 `Transport.auth_publickey` / `auth_password` /
`auth_interactive` **每调用一次就新建 `AuthHandler` 并重发一次
`SSH_MSG_SERVICE_REQUEST("ssh-userauth")`**。部分网关（如 `SSH-2.0-UNLAWFUL ENTRY…` 那台）
把「新的服务请求」当作**认证进度重置**，于是：

```text
publickey    → partial：允许 password     （公钥这一步过了）
重发服务请求 → 网关把「公钥已通过」清掉
password     → 网关认为公钥还没过 ⇒ 拒绝，只列 publickey
```

表现就是「密码明明正确却被拒，服务器仍要求 `publickey`」。标准客户端
（OpenSSH / JSch / WinSCP）全程只发一次服务请求，所以它们能连。
实现见 `src/services/ssh_session.py::_AuthChannel`：首步正常开服务，
后续只发 `SSH_MSG_USERAUTH_REQUEST`，报文序列与标准客户端一致。

认证方法**只由服务器返回的 authlist 决定**，客户端不猜测、不试探、不发送未列出的方法：

1. **首轮按本地凭据直接发送**（有私钥发 `publickey`，否则发 `password`）——
   不发送 `none` 探测：部分网关限制认证尝试次数（如 `MaxAuthTries=2`），
   多一次探测就会吃掉最后一次密码机会；
2. 每轮取「服务器列出的方法」∩「本地能提供的能力」发一个：
   - `publickey`：有私钥且未用完尝试上限；已被接受的钥不再重发
     （除非服务器当前只列 `publickey` 且尚未试过其它因子 —— 旧网关要求同一把钥补签一次）
   - `password`：有已存密码，或**弹框向用户索取**
   - `keyboard-interactive`：**仅当服务器列出时**才使用，按 prompt 应答 / 弹框
3. 服务器回 `partial success` 时继续下一轮，直到真正认证通过。

**本地缺凭据时的标准做法**：服务器列出 `password` 而连接未存密码 → 弹框索取 →
用 `password` 方法发送（不是改用别的方法）。这与所有标准客户端一致。

其他约定：

- `ssh-rsa`（RSA-SHA1）回退依 `server-sig-algs` 与密钥类型判断，仅在服务器确实只接受旧算法时启用；
  `rejected` 与「服务器已给出下一步」时都不回退。
- 诊断行带 `认证序列=`（只含方法名），失败文案据此说明卡在哪一步、服务器当前列了什么。
- 同一凭据不原地重复打：存储的密码被拒一次后不再重打（改由弹框重填）。
- **「密码 + 密钥」允许密码留空**（前端与服务端同口径）：这类网关在保存时拿不到账号密码，
  连上后弹框再输入即可。

### SFTP 传输通道回退（受限会话服务器，v1.10.24）

- **背景**：v1.10.13 起每笔传输新开一条 SFTP subsystem 通道（避免大文件传输阻塞目录浏览）。
  部分服务器 / 堡垒机限制单连接并发会话（OpenSSH `MaxSessions 1` 一类），第二条通道被拒：
  `ChannelException(2, 'Connect failed')`。
- **行为**：独立通道打开失败时自动**回退复用会话级 SFTP client**，整笔传输期间持有
  `_sftp_lock`（paramiko client 不支持并发同步请求）；传输结束不关闭该共享 client。
  日志记录 `传输专用 SFTP 通道打开失败…退回复用会话级 client`（含异常类型）。
- **代价**：受限服务器上传输期间刷新目录会等待锁（UI 显示加载中）；标准服务器仍走独立通道。
- **失败可见**：通道两条路都失败 / 保存路径出错时，传输队列会建**失败行**并显示中文原因，
  不再出现「点下载无反应」；批量下载单笔失败不中断整批，结束时给「已发起 / 启动失败」汇总。
- **取消覆盖窗口期**：`sftp_cancel` 推进「取消代次」，开通道 / 排队等锁中的传输也会在读写前中止
  （失败行显示「已取消传输」），不会出现「点了取消还在继续传」。
- **多标签隔离**：传输事件带 `session_id`，每个 `SftpView` 只处理本会话事件（避免在别的标签里建行/刷新）。
- **目录等待有界**：共享传输持锁时，目录加载最多等 45s 后给「有文件正在传输…」提示，不再无限转圈。

## v1.12.0：云盘挂载统一传输 · 同账号远程终端

### 云盘挂载

- **下载统一进传输任务**：FUSE 水合 / 手动预取 / 重试都经 `transfer_manager.submit_download`
  （`_ensure_download_task` 按 `mount_id + rel_path` 单飞；并发同文件复用同一任务）。
- **失败态**：下载失败写 `_download_failed` → 列表显示「失败（下载）+ 原因」并可「重试下载」，
  不再回落「在线」；`cached=false`。
- **Windows CfAPI 水合（v1.12.3）**：同样走 `transfer_manager` 下载任务（任务页可见 / 可取消 / 可重试），
  整文件下载到独立暂存缓存 `<USER_DATA_DIR>/mount_cache/<mount_id>/<rel>`（不能放 storage：
  启动加密迁移会改 `*.json`），`FETCH_DATA` 按区间从缓存写回占位；等待期间用
  `CfReportProviderProgress` 重置平台 60s 回调超时，不设固定总超时；大文件不再回落「在线」。
- **挂载页重设计**：左侧挂载点列表；右侧目录式文件浏览（进入目录 / 返回上级）+ 搜索 +
  状态筛选 + 分页（每页 100）；15s 低频兜底；传输中只留一处汇总入口跳「传输任务」页。
- **桥**：`mount.files` 支持分页参数（`dir_path/query/state/offset/limit`），旧调用保持兼容；
  新增 `mount.retry`；`bridge/transfer.py` 改为绑定全局 `transfer_manager` 单例。

### 同账号设备远程终端

- **在线设备**：`RemotePage` 左侧树新增「在线设备」根节点；单击一台设备即打开其终端
  （新标签会话，类型 `remote_term`）。
- **默认允许、无人值守**：设置 → 远程连接 的开关「允许同账号设备远程打开本机终端」默认开启
  （本地配置 `storage/remote_terminal.json`，经 `local_crypto` 加密）。关闭后立即断开主机 WS
  并让服务端结束其会话；本机可查看活跃远控会话并「断开」。
- **协议**：`/api/v1/remote/ws`，握手 `X-Session-ID` + 首帧加密 hello；帧用既有 ECDH 会话密钥
  ChaCha20-Poly1305 加密（服务端解密后按目标连接重新加密转发，路线 A，不新增算法/长期密钥）。
  控制端 20s 加密 ping 保活（服务端 60s 超时）。
- **会话续期**：Python 心跳每 60s 检查 → Access 到期续约 + 会话密钥 20h 主动刷新（带 `refresh=true`
  与旧会话 `proof`）；HTTP 401 带 `X-JFLove-Session-Expired` 头时静默重新 key-exchange 重发。
- **设置归位**：本地存储加密卡片从设置页移入「安全状态」页；开启 TOTP 成功后清会话回登录页。

## 技术架构

### 框架与组件

| 组件 | 用途 |
|------|------|
| **PySide6 6.11.0** | Qt 绑定；原生外壳（窗口 / 托盘 / 媒体浮层）与 QtWebEngine 宿主 |
| **QtWebEngine** | 渲染前端工程 `ui/`（React + TS + Vite + Tailwind） |
| **Markdown 预览** | 渲染层 React 组件 [`ui/src/components/markdown/MarkdownRenderer.tsx`](jflove-desktop/ui/src/components/markdown/MarkdownRenderer.tsx)（marked + DOMPurify + highlight.js + Mermaid）；Qt 侧旧的 `src/components/markdown_view.py` 已随 Qt Widgets 界面删除 |

### 架构模式

采用 **Redux 模式**（基于信号槽实现）：

```
UI (Page) → Signal → Service (业务逻辑) → http_client → 后端 API
    ↑                      ↓
    └── Signal ←─── Response ────┘
```

| 层 | 目录 | 职责 |
|----|------|------|
| **UI 前端工程** | [`ui/`](jflove-desktop/ui/) | 全部业务界面（React + TS + Vite + Tailwind），与 Web 端同源快照、独立演进 |
| **原生外壳** | [`src/ui/`](jflove-desktop/src/ui/) | `web_shell.py`（无边框窗口 / 桥注入 / 关闭=最小化到托盘）、`tray.py`、`media_overlay.py`（原生媒体浮层，默认 `QWebEngineView` native 子控件） |
| **渲染层桥** | [`src/bridge/`](jflove-desktop/src/bridge/) | 白名单桥（`bridge.py` + `api_gateway.py` / `files.py` / `media.py` / `sync.py` / `transfer.py`）；JS **无网络出口** |
| **组件（原生能力）** | [`src/components/`](jflove-desktop/src/components/) | `stream_proxy.py`（本地解密 + Range 206 流代理，媒体预览的唯一通路） |
| **服务** | [`src/services/`](jflove-desktop/src/services/) | 与后端 API 交互的业务服务层 |
| **工具** | [`src/utils/`](jflove-desktop/src/utils/) | 加密、HTTP 客户端、会话管理、工作线程 |

### 原生媒体浮层（QWebEngineView 子控件）

媒体预览的画面由 **OS 解码器**渲染（`QMediaPlayer` / Qt 图像解码），渲染层只画播放器外壳并上报
预留矩形；它**不是独立顶层窗口**，而是 `QWebEngineView` 的 **native 子控件**：

```
QMainWindow
└── QWebEngineView（页面）
    └── MediaOverlay.window = QWidget(view)   ← WA_NativeWindow，坐标相对父控件
        ├── QVideoWidget
        └── QLabel（图片）
```

- 坐标：渲染层 `getBoundingClientRect()` 上报的就是**相对视口**的 CSS 像素，
  子控件直接 `setGeometry(rect)`（CSS 像素 == Qt 逻辑像素，**无 dpr 换算**）；
- 跟随：主窗移动/缩放/全屏/托盘恢复都由 Qt 父子关系自动完成，不再 `mapToGlobal` 反算；
- 全屏：`setGeometry(0, 0, view.width(), view.height())`（子控件不调用 `showFullScreen()`）；
- 层级：`show()` / 全屏切换 / 视口尺寸变化后 `raise_()`（`web_shell` 把 `view` 的 resize
  转发给同一条合帧重贴合链路）；
- **回退开关**：`JFLOVE_MEDIA_OVERLAY=window` 恢复 v1.8.1 的「独立无边框顶层窗口 + 全局坐标」
  实现（排障用）；`get_view()` 尚不可用时自动回退并记 warning；
- 几何取证脚本：[`scripts/verify/media_overlay_probe.py`](scripts/verify/media_overlay_probe.py)
  （X11 判像素 + 全局跟随；Wayland 用结构性判据，`Xvfb`/`kwin_wayland` 用法见脚本 docstring）。

> 安全口径不变：媒体仍由 Python 侧 `StreamProxy` 解密后交给 OS 解码器，渲染层不接触媒体字节/密钥。

### 窗口最小化 / 托盘恢复后的画面唤醒

最小化/隐藏会让 Chromium 把页面判为不可见并**停止出帧**，恢复时表现为两类症状：

- **整片空白**（DOM 正常、没有像素）；
- **能显示但之后点击不刷新**（逻辑已生效，画面停在旧帧，要再最小化一次才刷）。

外壳在三条恢复路径（`showEvent` 非首次、`restore_from_tray`、`changeEvent` 的
「最小化 → 恢复」边沿）上排队一次唤醒（合帧、幂等）：

1. **可见性契约**：`QWebEnginePage.setVisible(True)`（隐藏时置 `False`）——这是"出不出帧"的总开关；
2. 页面生命周期拉回 `Active`；
3. **强制 re-expose**：`view.hide()/show()` 重建 surface（只 `update()` 不够）；
4. **主窗** 1px 尺寸抖动（不动布局里的 `view`，避免 surface 尺寸错配）+ `update()/repaint()`。

窗口还没 map 时按 80ms × 12 次重试而不是放弃；恢复后 120/400/900ms 再补帧，
且本轮若还没做成硬唤醒会**补做**。**不执行任何 JS**，外壳"零 `runJavaScript`"能力面不变。

`src/utils/webengine_flags.py` 在创建 `QApplication` 之前把以下开关**合并**进
`QTWEBENGINE_CHROMIUM_FLAGS`（合并而非覆盖，保留用户既有参数）：

- `--disable-features=CalculateNativeWinOcclusion`（Windows 原生遮挡判定）
- `--disable-backgrounding-occluded-windows` / `--disable-renderer-backgrounding`（真正让渲染进程停帧的开关）

**排障逃生开关**：仍不出帧时设 `JFLOVE_WEBENGINE_SOFTWARE_GPU=1` 启动，走软件合成
（`--disable-gpu-compositing --disable-gpu`），可绕开 D3D 设备丢失路径。

> 唤醒的 `view.hide()/show()` 会连带影响「媒体浮层」这个原生子控件，所以浮层在构造时就
> `hide()` 自己（显式隐藏），只由 `_show_overlay()` 显示 —— 避免页面左上角冒出 100×30 幽灵黑框。
> F40 的 child 模式 / 相对坐标 / 随主窗跟随 / 全屏铺满**全部保留**（X11 22 项 + Wayland 15 项探针全过）。

### 通信层

```
Service Layer → http_client.py → 加密请求 → 后端 API
                    ↑
              crypto.py (X25519 + ChaCha20-Poly1305)
```

- 所有 HTTP 调用必须通过 [`src/utils/http_client.py`](jflove-desktop/src/utils/http_client.py)，禁止在 services/ui 层直接 `import requests`
- 自动处理：密钥交换 → 会话维护 → 请求加密 → 响应解密 → 错误响应解密（`_decrypt_envelope_or_none`）
- 服务端重启后自动重新交换密钥并透明重发请求（用户无感知）

### 运行环境

- **语言**：Python 3.14+
- **UI 框架**：PySide6 6.11.0
- **界面**：Web UI（`ui/`，与 Web 端同源快照、独立演进）
- **HTTP**：requests
- **加密**：cryptography（X25519 / HKDF-SHA256 / ChaCha20-Poly1305）
- **构建**：PyInstaller（**onedir**；交付形态为**安装包**，见「构建与打包」）

> **Python 版本口径（BACKLOG BL-5 留痕，2026-10-14 实测）**
>
> - **要求侧**：Python **3.14+** —— 本文件上方「语言」、`AGENTS.md §2`、根 `README.md` badge、
>   `jflove-server/Dockerfile:5`（`FROM python:3.14-slim`）、CI workflow 均为 3.14。
> - **本地实测侧**：`venv-win/` 实际为 **3.13.14**（本机 `Programs\Python` 下**只有 `Python313`**，
>   无 3.14、无 `py` launcher）。**v1.6.0 的全部用例在该版本下全绿**：
>   `flake8 src/ tests/ --max-line-length=99` → 0 警告；`pytest tests/` → **133 passed**（v1.5.1 基线）。
> - **本次决定（D14）：不升级本地环境**。差异的性质是「**本地环境低于项目要求**」，
>   **不是文档写错**；CI 与镜像继续使用 3.14。
> - 「把本地 venv 升到 3.14」已留在 `文档记录/项目管理记录/BACKLOG.md`，不在 v1.6.0 内做。

---

## 环境要求与依赖安装

> **多平台共存**：项目源码在 Linux / Windows / macOS 之间通过同步盘共享时，**必须为每个平台单独建一个 venv**（虚拟环境内含 absolute path、平台二进制，跨平台无法复用）。本项目约定按平台后缀命名：

| 平台 | 虚拟环境目录 |
|------|------------|
| Linux | `venv-linux/` |
| Windows | `venv-win/` |
| macOS | `venv-mac/` |

### Linux

```bash
cd jflove-desktop
python3 -m venv venv-linux
source venv-linux/bin/activate
pip install -r requirements.txt
```

> **云盘挂载（FUSE）额外要求**：Linux 的系统级挂载由 `fusepy` + 系统的 FUSE 2 运行库实现。
> 需要 `fuse`（提供 `/usr/lib*/libfuse.so.2` 与 `fusermount`）和可访问的 `/dev/fuse`：
>
> ```bash
> sudo dnf install fuse fuse-libs          # Fedora
> # Debian/Ubuntu: sudo apt install fuse libfuse2
> ```
>
> 缺任一条件时 `mount_vfs.is_available()` 返回 False，自动同步照常运行（只是没有系统级挂载）。
> 进程被强杀后可能残留「传输端点尚未连接」的死挂载点：应用启动时会自动清理并重新挂载
> （检测走 `/proc/self/mounts`，不依赖 stat —— 死挂载点 stat 会 ENOTCONN）。

> **云盘挂载 = 自动双向一致**：本地新增 / 修改自动上传，远端新增 / 修改自动落到本地，
> 读取「在线」文件时按需下载。**本地删除只删本地缓存，不会删除远端文件**
> （远端删除请到文件管理页操作）。因此界面上没有「下载 / 释放」按钮 —— 一切自动完成。
>
> 页面上可直接看到同步进度：汇总行（已同步 / 待上传 / 上传中 / 下载中 / 失败 / 在线），
> 以及「正在同步 N 项」面板逐条列出**文件名 + 上传/下载方向 + 百分比**。
> 每 15 分钟还会自动做一次全量核对，清理远端已被绕过 API 删除的残留条目。
>
> **v1.11.4 起**：Windows 挂载**根目录**可直接新建文件/目录（不再报「系统无法识别文件名」）；
> 读取远端文件按平台要求的**区间**取数，慢链路下大文件也不会因「整文件 + 8 秒超时」打不开。
> Linux 侧支持 `ln -s` / `ln`（只落本地缓存、不参与远端同步），普通用户也能在挂载页选择磁盘。
>
> **大文件上传**：断点续传以**服务端 `init.received_chunks` 为准**（`storage/upload_resume.json`
> 仅在旧服务端未返回该字段时兜底），应用重启 / 断网后只补缺失分片；分片级重试（**512KB**
> 分片失败只重发该片，指数退避 5 次）。`complete` 强制异步：立即返回「合并已受理」，
> 客户端每 2.5 秒轮询 `POST /api/v1/files/upload/progress`，按 `queued / merging / done / failed`
> 收尾；合并期间界面显示服务端真实百分比。网络 / 合并失败**不删除**服务端会话（只有用户取消才清理），
> 合并超时仍会核验远端文件是否其实已落盘，**不会整文件重传**。单文件失败后 30 秒自动重试。
>
> **上传期间远端目录为什么看不到文件**：分片先写到服务端的 `build/upload_tmp/<upload_id>/`，
> 传完后服务端合并、校验，最后原子替换进磁盘目录。界面上的「校验中 / 上传中 / 服务端合并校验中」
> 分别对应「算哈希 / 传分片 / 合并」，三者都到 100% 且变成「已同步」才算真正落盘。
> 合并阶段会显示**服务端真实合并进度**（`服务端合并校验中 N% · 已 X 秒`），
> 该百分比来自 `POST /api/v1/files/upload/progress`；服务端未升级时降级为只显示「已 X 秒」。

> **Windows 与 Linux 的差异**：Windows 走 CfAPI（无写回调，**10 秒轮询**发现本地改动），
> Linux 走 FUSE（写回调即时同步 + 30 秒兜底扫描）；两者的状态判定、删除语义完全一致。

> **CfAPI 陈旧注册**：上次运行遗留的 sync root 注册（如异常退出 / 挂载点被删后重建）会让
> 新挂载点连接失败（`CfConnectSyncRoot` → 0x8007017A）。此时会先核对注册归属
> （`CfGetSyncRootInfoByPath` 的 ProviderName 必须是 `JFLove`），确认属于本应用才注销并重试；
> 属于其它云盘的同步根绝不注销（`CfUnregisterSyncRoot` 会删除未水合占位文件）。

> **中文输入（Linux）**：Wayland 会话且检测到 Wayland 输入法前端（fcitx5 / ibus）时使用
> `wayland` 平台 + `QT_IM_MODULE=wayland`（xcb 下 PySide6 没有可加载的 fcitx 插件）。
> 若遇到 Wayland 显示异常，可用 `JFLOVE_QPA_PLATFORM=xcb` 启动回退（回退后输入法依赖 ibus）。

### Windows (PowerShell)

```powershell
cd jflove-desktop
python -m venv venv-win
.\venv-win\Scripts\Activate.ps1
pip install -r requirements.txt
```

### macOS

```bash
cd jflove-desktop
python3 -m venv venv-mac
source venv-mac/bin/activate
pip install -r requirements.txt
```

> **同步盘提醒**：使用云盘 / Samba 同步代码时，请把 `venv-*/` 目录加入同步软件的排除列表，否则跨平台同步来的 venv 会因 absolute path 与平台二进制不兼容而失效。

---

## 运行

确保 `jflove-server` 已启动并可访问：

```bash
cd jflove-desktop
python src/main.py
```

### 首次引导流程

1. 输入服务端地址（默认 `http://localhost:8989`）
2. 若系统尚无管理员，创建管理员账号
3. 登录进入主界面

---

## 构建与打包

> **统一入口在仓库根**（`AGENTS.md §8`）：本地打包一律走根目录 `python build.py -m desktop`（自动同步版本号 + 逐模块环境检查 + 切换到本模块 venv）。
> 直接调用本模块 `build.py` 只用于单步调试，**不作为交付路径**。

```bash
# 仓库根目录执行（唯一对外入口）
python build.py -m desktop      # Windows：onedir + 安装包 + 便携 zip；Linux：onedir + RPM
python build.py -m all          # 四端统一入口（缺 docker 时 server/web 会响亮跳过）
```

### 构建产物（桌面端交付形态 = **安装包**）

| 平台 | 产物 | 说明 |
|------|------|------|
| Windows | `build/dist/JFLove-<ver>-win64-setup.exe`、`JFLove-<ver>-win64-portable.zip`、`build/dist/JFLove/` | Inno Setup 安装包（含开始菜单/卸载器）；缺 Inno Setup 时**降级只出 zip 并响亮报警**（需 Windows 主机构建） |
| Linux / Fedora | `jflove-desktop-<ver>-1.fc<N>.x86_64.rpm`、`build/dist/JFLove/` | 由 `packaging/linux/build_rpm.sh` / CI 产出 |
| 其他 | `build/dist/JFLove/` | 只出 onedir（PyInstaller 不能交叉编译） |

> `--mode onefile`（单体 exe）仅为**兼容保留的显式选项**，**禁止**作为默认或交付形态：onefile 每次启动要解压数百 MB（实测「启动→首窗可见」中位 9.58s → onedir 1.31s，快约 7.3×），且 onedir 才配得上正常安装模式。

---

## 项目结构

```
jflove-desktop/
├── src/
│   ├── main.py                     # 应用入口（构造 WebShell + 原生浮层 + 桥装配）
│   ├── bridge/                     # JS↔Python 白名单桥（渲染层无网络出口）
│   │   ├── bridge.py               # 分发入口 + 向渲染层推事件
│   │   ├── api_gateway.py          # api.request 路径白名单（拒绝会话管理类路径）
│   │   ├── files.py                # 原生文件对话框 / 拖放 / 下载保存
│   │   ├── media.py                # 媒体打开/几何上报/播放控制的桥接
│   │   ├── sync.py                 # 旧同步引擎信号 → 桥事件（过渡期兼容）
│   │   ├── mount.py                # 云盘挂载：挂载点 / 增量 / 按需下载 / 释放
│   │   └── transfer.py             # 传输任务信号 → 桥事件
│   ├── components/
│   │   └── stream_proxy.py         # 本地解密 + Range 206 流代理（媒体预览唯一通路）
│   ├── config/settings.py          # 全局配置（APP_VERSION 由 version.json 同步）
│   ├── services/                   # 业务服务层（唯一 HTTP 出口在 utils/http_client.py）
│   │   ├── auth_service.py / file_service.py / note_service.py / user_service.py
│   │   ├── disk_service.py / permission_service.py / repair_service.py
│   │   ├── mount_service.py        # 挂载点配置（本地 JSON）+ 旧同步配置迁移
│   │   ├── mount_sync_service.py   # 增量拉取 / 全量对账 / 下载 / 释放 / 状态
│   │   └── config_service.py / sync_service.py / server_history_service.py
│   ├── ui/                         # 原生外壳（无边框窗口 / 托盘 / 媒体浮层）
│   │   ├── web_shell.py            # 承载 QtWebEngine、注入桥、关闭=最小化到托盘
│   │   ├── tray.py                 # 系统托盘（显示窗口 / 主题 / 退出）
│   │   └── media_overlay.py        # 原生媒体浮层（native 子控件贴预留矩形，OS 解码器渲染）
│   └── utils/
│       ├── crypto.py               # X25519 + HKDF + ChaCha20-Poly1305
│       ├── http_client.py          # 加密 HTTP 客户端（含信封形状判定）
│       ├── session.py              # 会话状态单例
│       ├── sync_engine.py          # 旧同步引擎（定时器 + 工作线程，过渡期保留）
│       ├── mount_index.py          # 挂载点本地索引（SQLite：文件清单 + rev 游标）
│       ├── mount_vfs.py            # 系统级挂载门面（按平台选实现 + is_available）
│       ├── mount_cfapi.py          # Windows 实现：Cloud Filter API 占位 + 水合
│       ├── mount_fuse.py           # Linux 实现：FUSE 视图 + 读取时按需下载
│       ├── transfer_manager.py     # 传输任务管理器
│       ├── worker.py               # QThread 异步工作线程
│       └── icon.py / input_method.py / logger.py
├── ui/                             # 前端工程（React + TS + Vite + Tailwind，与 Web 端同源快照）
│   ├── src/                        # pages / components / layouts / stores / services / styles / hooks / types
│   ├── public/                     # logo-64/128/256.png 等静态资源
│   └── dist/                       # 前端产物（构建生成；打包时作为 webui/ 进包）
├── packaging/                      # 打包资产（Windows Inno Setup / Linux RPM / spec / 桌面项）
├── tests/                          # pytest（含浮层生命周期/子控件几何与信封用例）
├── poc/                            # 一次性验证脚本（非交付物）
├── images/                         # 应用图标 icon.ico / icon.png
├── build.py                        # 模块构建脚本（onedir + 安装包；交付走仓库根 build.py）
├── requirements.txt                # 运行时 + 打包依赖（pytest / flake8 为开发依赖，不入此文件）
└── README.md                       # 本文件
```

---

## 加密协议

所有 API 请求（除明文白名单外）均采用端到端加密：

| 环节 | 算法 |
|------|------|
| 密钥交换 | X25519 ECDH + HKDF-SHA256（盐 `b"jflove-v1"`，32B 派生密钥） |
| 数据加密 | ChaCha20-Poly1305（12 字节随机 nonce） |
| 身份认证 | JWT（ES256，通过加密 Body 传递） |
| 文件流加密 | 64 KB 分片独立加密帧 `[4B 长度][12B nonce][密文+16B tag]` |

会话密钥仅保存在内存中，程序重启后需重新进行密钥交换。

客户端 **fail-closed**：`http_client` 按**请求路径**判断明文白名单
（仅 `/health`、`/api/v1/auth/key-exchange`、`/api/v1/auth/admin-exists`）；
其余接口的成功响应必须是可解开的信封，否则抛 `ApiError(502, "响应解密失败…")`，
非白名单路径的明文错误 detail 也不展示（防中间人注入伪造数据）。
请求明文自动注入 `_ts`/`_nonce` 防重放；密钥刷新需带旧会话密钥 `proof`；
首次初始化管理员需引导口令（仅「创建管理员」页出现，普通登录不显示）；口令位置见服务端启动日志（本地 `jflove-db/init-admin-token.txt` / Docker `/data/init-admin-token.txt`）或 `JFLOVE_INIT_ADMIN_TOKEN`；下载总大小与版本改由加密 meta 帧下发。

---

## 本地存储加密与账号安全（v1.11.2）

- **本地存储全量加密**：`storage/**/*.json` 配置统一经 `src/utils/local_crypto.py` 读写，
  以 AES-256-GCM 信封落盘（`{"v":1,"nonce":...,"ciphertext":...}`，敏感文件权限 0600）。
  工作区与排除项：`storage/scratch/**`（草稿，v1.6 需求明确明文；设置页有「草稿（明文）」说明与「清空全部草稿」入口）、
  `storage/jflove-local.db`（SQLite 索引）、`*.migrated` 标记。
- **密钥来源**：优先操作系统密钥库（`keyring`：DPAPI / Keychain / Secret Service）；
  不可用时用 `storage/.local-dek`（0600）兜底 —— **仍然加密，不退化明文**。
  解密时依次尝试 keyring 与本地密钥文件（兼容历史数据与换机恢复）。
- **Windows keyring 打包修复**：`requirements.txt` 显式声明
  `pywin32-ctypes`（Windows 后端），`build.py` 收集 `keyring` 子模块与数据，
  并在产物里断言 `_internal/keyring/backends/Windows.py` / `win32ctypes` 存在
  （上一版全新安装只带 dist-info，写不进凭据管理器 → 静默落 `.local-dek`）。
  启动时 `migrate_local_dek_to_keyring()` 会把升级用户的旧 `.local-dek` 迁入
  keyring 后删除（keyring 读回不一致则保留旧文件，不丢密钥）。
  设置 `JFLOVE_REQUIRE_KEYRING=1` 时 keyring 不可用**拒绝降级**到本地密钥文件
  （状态报告标 `keyring_required=true` 且 `ok=false`）。
- **启动自动迁移**：`src/main.py` 在旧数据迁移后调用
  `migrate_storage_files(LOCAL_STORAGE_DIR)`，把遗留明文 JSON 就地转密文（幂等，失败只告警）。
- **状态可验证**：安全状态页「本地存储加密」展示算法 / 密钥来源 / 已加密文件数 /
  明文数 / 存储路径，并可「重新检测」；数据源是桥 `security.localEncryptionStatus`，
  另有 `security.localEncryptionSelfTest` 做临时文件加解密自检。
- **账号安全**：设置页「账号」内提供自助修改密码、开启两步验证（二维码 + Base32 密钥 →
  6 位验证码 → 8 个一次性恢复码）与重置（当前密码 + 全部设备下线警示）；
  改密 / 重置成功后客户端清会话并回登录页。管理员在「用户管理」页可查看每个普通用户的
  两步验证状态、切换「强制两步验证」、重置目标用户 TOTP。

---

## 用户数据目录

v1.1.5+，所有持久化数据统一保存在用户数据目录：

| 平台 | 路径 |
|------|------|
| Windows | `%APPDATA%/JFLove/` → `C:\Users\<用户名>\AppData\Roaming\JFLove\` |
| Linux | `~/.local/share/JFLove/`（或 `$XDG_DATA_HOME/JFLove`） |
| macOS | `~/Library/Application Support/JFLove/` |

### 目录结构

```
JFLove/
├── storage/
│   ├── session.json            # 会话信息（token、refresh token、server_url…，AES-256-GCM 密文）
│   ├── server_history.json     # 服务端地址历史（最近 10 条，密文）
│   ├── sync_configs_*.json     # 同步配置（按账号隔离，密文）
│   ├── mounts_*.json           # 挂载点配置（按账号隔离，密文）
│   ├── upload_resume.json      # 上传断点续传记录（密文）
│   ├── file_assoc.json         # 文件关联勾选偏好（密文）
│   ├── shortcuts.json          # 编辑器快捷键偏好（密文）
│   ├── .local-dek              # keyring 不可用时的兜底 DEK（0600，仅密文密钥）
│   ├── mounts_*.json.migrated  # 挂载迁移标记（空文件，不参与加密）
│   ├── mount_index.db          # 挂载点本地索引（SQLite，不参与加密）
│   ├── jflove-local.db         # 本地索引（SQLite，不参与加密）
│   └── scratch/                # 编辑器草稿（明文，v1.6 需求；不参与加密）
└── logs/
    ├── app.log                 # INFO 及以上级别日志
    └── error.log               # ERROR 级别日志
```

> **安全说明**：`storage/**/*.json` 自 v1.11.2 起整体以 AES-256-GCM 信封落盘，磁盘上不出现
> JWT / refresh token / 密码明文；`session.json` 仍不存储 session_key 或密码。
> `scratch/**`（草稿）与本地 SQLite 索引按需求决策**不加密**，界面「本地存储加密」卡片有显式说明。

---

## 依赖清单

核心依赖（详见 [`requirements.txt`](jflove-desktop/requirements.txt)，仅运行时 + 打包依赖；`pytest`/`flake8` 为开发依赖，不入 requirements.txt）：

| 依赖 | 用途 |
|------|------|
| `PySide6==6.11.0`（含 QtWebEngine / QtMultimedia） | Qt 绑定；原生外壳 + 界面渲染引擎 + 本地解码播放 |
| `cryptography==47.0.0` | X25519 / HKDF-SHA256 / ChaCha20-Poly1305 加密 |
| `requests==2.33.1` | HTTP 客户端（仅 `src/utils/http_client.py` 使用） |
| `pyinstaller==6.20.0` | 应用打包 |
| `fusepy==3.0.1`（仅非 Windows） | Linux 系统级挂载驱动（FUSE 2；Windows 用系统自带 Cloud Filter API） |

> **更正（v1.5.1）**：本表此前还列了 `markdown` 与 `pygments` —— 那是 Qt Widgets 版 Markdown 预览的遗留依赖，
> 界面迁移到 Web UI 后已从 `requirements.txt` 移除。
> **v1.7.0**：新增 `fusepy`（带 `sys_platform != "win32"` 标记，Windows 侧不安装）。
