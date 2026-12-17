# 项目工作手册（jflove）

> 本文件是项目的总纲。具体角色的工作细则放在 `.agents/skills/<角色名>/SKILL.md`（DeepSeek Harness 原生技能格式，`skill` 工具直接加载），本文件只做规则定义与角色调度。
>
> **所有工作以 §0「证据与交叉核验」为最高约束**，与任何角色的习惯做法冲突时以 §0 为准。

## 0. 证据与交叉核验（强制，全工作区统一标准）

> 本节优先级高于任何角色的工作习惯和任何"看起来没问题"的判断，适用于**本工作区内的一切事情**：
> 编码、审查、测试、文档、架构、发布、运维、子 agent 委派、自动化任务——**无例外，不存在"小改动可以省"**。
> 目的只有一个：**一次性把事做对**，避免做错、遗漏、返工。

### 0.1 唯一允许的工作方式：先取证，再结论

**任何结论、判断、汇报和执行动作都必须有证据支撑**，顺序固定：

```
取证（可复现的命令 / 文件:行 / 运行输出） → 交叉核验（≥2 条独立证据） → 结论 → 执行 / 汇报
```

- **禁止臆想与凭空猜测**：不得凭印象、命名习惯、文件名、"一般是这样"、旧版本记忆去推断当前的代码 / 配置 / 行为。
- **禁止用推测填空**：不知道就写"未验证"，不得产出**看似完整、实则无来源**的内容。
- **禁止把"大概 / 应该 / 可能 / 我记得"当结论**：这类词只允许出现在「待验证假设」里，且必须同时给出验证方法。

### 0.2 证据分级（什么才算证据）

| 级别 | 形态 | 能否作为结论依据 |
| --- | --- | --- |
| **A 直接观测** | 命令 + 退出码 + 输出原文；`文件:行` 原文；测试 / 构建日志；接口实际返回；截图 / 抓帧 | ✅ 可直接引用 |
| **B 可复现推导** | 由 A 级证据按明确步骤推出（如从某行调用链推出某函数会被执行） | ✅ 必须写出推导链 |
| **C 未验证假设** | 文档声明与代码打架时的一方；第三方记忆；经验推测；搜索结果摘要 | ❌ 只能标注为假设 + 附验证方法 |

- **文档本身不算证据**：`AGENTS.md` / `SKILL.md` / `文档记录/` 里的**声明**只是"待核对的说法"，必须用代码或实跑结果验证后才能引用。

### 0.3 交叉核验（强制，不可省略）

**关键结论必须由至少 2 条相互独立的证据路径同时支持**；单条证据不足以支撑"完成 / 正确 / 已修复 / 可发布"。

- **独立性判据**：两条证据不得来自同一处的重复读取、同一次动作的重复回显。可接受的组合示例：
  - 代码静态阅读（`文件:行`） + 实跑命令输出；
  - 文档声明 + 代码实现 + 运行时行为（三者一致才算闭环）；
  - 测试断言通过 + 真实交互（点击 / 输入 → 接口 200）；
  - 子 agent 回执 + 父 agent 亲自复跑其给出的命令。
- **冲突处置**：交叉核验出现矛盾时，**以可执行、可复现的证据为准**（命令输出 / 运行行为 > 代码注释 > 文档 > 记忆），
  并把冲突**原样报给用户**，不得自行挑一个看起来顺眼的说法。
- **范围判据**：凡涉及"改了哪里 / 影响哪些模块 / 是否越界 / 是否遗漏"，必须用 `git status --porcelain` / `git diff`
  + 定向 `grep` 自查，**不得只凭"我记得只改了 X"**。

### 0.4 无证据时必须主动告知（不得沉默，不得代替用户拍板）

某项内容没有证据支撑时，**必须在汇报中单列「无证据支撑清单」**，逐项写明：

1. **是哪一类数据没有证据**——如生产库真实数据分布、真机 / VM 行为、第三方 CI 结果、用户环境配置、
   外部接口返回、历史版本行为、性能数值；
2. **为什么取不到**——环境不具备 / 权限不足 / 需要联网或真机 / 证据已过期；
3. **当前能确认到什么程度**——已确认部分 + 未确认边界；
4. **怎么补齐**——具体命令 / 需要用户提供什么 / 需要哪个环境。

**禁止**把未验证内容混进结论正文、用模糊措辞掩盖、或干脆不提。

### 0.5 汇报格式与生效门禁

- **本节产出的汇报格式**：**结论 → 证据（命令+退出码 / `文件:行`）→ 无证据支撑清单 → 影响与风险**。
- **不要另起一套回执格式**：子 agent 回执沿用 §6.3 模板 / `subagent-delegation` 的固定四段式
  （结论 → 证据 → 未决问题 → 是否越界写盘）—— 其「证据」段与「未决问题」段已天然满足本节；
  **两种格式不得混名、不得在技能里再抄一份本节规则**（规则只在本节定义一次，技能按需 `见 AGENTS.md §0`）。
- **与既有条款的衔接**：本节是 §6.4 落地自查、§6.1 子 agent 回执、Phase 3~6 各门禁的**共同底层要求**；
  门禁通过（退出码 0）只是必要条件，**仍须交叉核验**才能确认"通过的是不是对的东西"。
- **违反即缺陷**：无证据结论、伪造或凑数的证据、用单条证据冒充交叉核验，一律按**严重问题**处理，必须返工，
  并在对应开发 / 审查 / 测试记录中写明。

## 1. 项目模块与开发状态

| 模块 | 路径 | 说明 | 当前状态 |
| --- | --- | --- | --- |
| jflove-server | `jflove-server/` | 后端服务（FastAPI） | 在研 |
| jflove-desktop | `jflove-desktop/` | 跨平台桌面应用（PySide6 外壳）；界面为 **Web UI**（React + TS 渲染于 QtWebEngine，Python 侧仅原生外壳） | 在研 |
| jflove-web | `jflove-web/` | 浏览器 Web 端（React + TypeScript），支持 PC 端与移动端浏览器双布局 | 在研 |
| jflove-app | `jflove-app/` | 移动端（Flutter + Dart）首版 Android-only，iOS/鸿蒙预留 | 在研 |
| website | `website/` | 官方宣传站 / 文档站 / 下载站（独立模块，**不参与 §7 版本流水线**，人工触发更新，见 §10） | 在建 |

**模块边界（强制）**：

- 用户明确要求开发某模块时，只能在该模块目录内编码，不得越界改动其他模块。
- 标记为"暂不开发"的模块，未获用户明确要求一律不动。
- 永远不要自动修改 `.github`、`.gitignore`、`.git`、`.idea`，除非用户明确要求。

## 1.1 计划先行（强制）

- **任何任务开始前，必须先列出完整计划**（每个步骤的具体内容、涉及的文件、依赖关系），经用户确认无误后再逐步执行；
  **禁止跳过计划步骤直接编码** —— 即使小改动也要先说明改什么、改哪里、为什么改。
- **长对话要主动做阶段性总结并重新对齐计划**，防止上下文截断导致工作不稳定。

### 1.1.1 计划文件管理（强制）

- **所有计划写入 `plans/`**，一个任务一个文件，命名 `plans/<模块>-<任务简述>.md`（如 `plans/server-bugfix-login-ttl.md`）。
- **每份计划必须含**：任务目标 / 完成状态（`[x]` 已完成、`[-]` 进行中、`[ ]` 待完成）/ 涉及的源文件清单 / 依赖关系。
- **中断与续接**：每次开工先读 `plans/` 下最近相关的计划文件对齐进度；过程中及时更新状态，保证新对话也能准确续接。
- **一个计划只覆盖一个任务范围**，并行任务各建各的文件，不混写；完成即加 `DONE-` 前缀或移入 `plans/归档/`。

**`plans/` 的使用边界（强制）**：

> **`plans/` 是「本次版本工作」的临时计划，属本地草稿**（`.gitignore` 排除），
> **不跨设备同步、不是长期文档、不是对外契约**。

1. **受控文件一律不得按路径引用 `plans/` 下的文件** —— 含源码、打包资产、CI、`文档记录/` 正式文档。
   长期结论写 `文档记录/` 或本文件；代码注释引入库的设计文档或 `AGENTS.md` 章节号。
2. **计划不承担"续接入口"职责** —— 状态延续靠入库的开发记录
   （`文档记录/<模块>开发记录/<版本号>.md`）；与计划冲突时**以 `文档记录/` 为准**。

## 2. 技术栈

| 模块 | 语言 | 框架 / 关键库 | 详细技术栈 |
|------|------|-------------|-----------|
| jflove-server | Python 3.14+ | FastAPI + SQLite3 + PyJWT(ES256) + cryptography | `backend/SKILL.md` |
| jflove-desktop | Python 3.14+ | PySide6 6.11 + QtWebEngine（界面为 Web UI：React + TS + Vite + Tailwind，与 Web 端同源快照、独立演进） + requests | `cross-platform-desktop/SKILL.md` |
| jflove-web | TypeScript 5.7+ | React 18 + Vite 6 + Tailwind CSS 4 + Zustand 5（浏览器 Web 端；加密走 Web Crypto API + @noble/ciphers） | `web-frontend/SKILL.md` |
| jflove-app | Dart 3.12+ | Flutter 3.44 + Riverpod + dio + pointycastle | `cross-platform-mobile/SKILL.md` |

> **加密协议三端统一**：X25519 ECDH + ChaCha20-Poly1305 + HKDF-SHA256（盐 `b"jflove-v1"`，32B）。

## 3. 项目目录结构

> **各模块的目录树 / 分层 / 文件清单，真身在各角色 `SKILL.md`（见 §6 角色表），本文件不重复展开。**
> 下面只保留「跨模块必知」的顶层排布与易踩的排布陷阱。

| 模块 | 顶层排布 | 排布陷阱（会踩到的） |
| --- | --- | --- |
| jflove-server | `src/`（controllers → services → repositories → models / utils / config / main.py）+ `tests/` + `build.py` + `requirements.txt` | `venv-win/`（Linux `venv-linux/`）与 `build/` 不入库、不要提交 |
| jflove-desktop | `src/`（原生外壳 `ui/` / 桥 `bridge/` / `components/` / `services/` / `utils/` / `config/` / `main.py`）+ **前端工程 `ui/`**（React+TS+Vite+Tailwind）+ `packaging/` + `build.py` | **源码树里没有 `webui/`** —— 它只是 `build.py` 把 `ui/dist/` 打进包内的资源目录名；`ui/dist/` 是构建产物 |
| jflove-app | `lib/`（main.dart / app.dart / config / models / providers / services / pages / widgets / utils）+ `test/` + `android/` + `assets/` + `pubspec.yaml` | 模块内**没有** `build.py`（构建入口在仓库根）；`integration_test/`、`ios/`、`ohos/` 是**预留**方向，仓库内**暂无**这些目录 |
| jflove-web | `src/`（main.tsx / App.tsx / config / layouts / pages / components / hooks / services / stores / utils / types）+ `tests/` + `Dockerfile` + `nginx.conf` + `vite.config.ts` | Tailwind CSS 4 为 **CSS-first**：工程内**没有** `tailwind.config.ts`，主题与工具类由 `@tailwindcss/vite` + `src/index.css` 承担 |

## 3.1 开发环境变量约定

以下为系统级环境变量，**所有角色统一使用**，不在 SKILL.md 中硬编码路径。

| 变量名 | 平台 | 值 | 用途 |
|--------|------|-----|------|
| `FLUTTER_HOME` | Windows | `D:\flutter\flutter_3.44.6-stable` | Flutter SDK 根目录，用于移动端开发 |
|  | Windows | `%FLUTTER_HOME%\bin` 已追加到 `PATH` | 确保 `flutter` / `dart` 命令可直接执行 |
| `FLUTTER_HOME` | Linux | `/home/<user>/sdk/flutter`（3.44.6 / Dart 3.12.2） | 同上 |
| `ANDROID_HOME` | Linux | `/home/<user>/sdk/android-sdk` | Android SDK（platform-tools / platforms / emulator） |
| `PUB_HOSTED_URL` | Linux | `https://pub.flutter-io.cn` | pub 国内镜像 |
| `FLUTTER_STORAGE_BASE_URL` | Linux | `https://storage.flutter-io.cn` | Flutter 引擎/资源国内镜像 |

新增 Flutter/Dart SDK 后依此模式添加 `FLUTTER_HOME` 及其 `bin` 目录到 PATH。

> **SDK 物理路径必须是纯 ASCII**：Gradle 用 `java.util.Properties` 按 ISO-8859-1 读
> `local.properties`，中文目录会让 `flutter.sdk` / `sdk.dir` 乱码并直接构建失败
> （Flutter 自己的 Gradle 插件也这么读，改项目侧修不干净）。
> 想让 SDK "看起来"在中文目录下，用符号链接（如 `/home/<user>/文档/sdk -> /home/<user>/sdk`），
> 但**环境变量必须指向 ASCII 实体路径**（`flutter` 启动脚本用 `pwd -P` 会解析真实路径）。
> 细节见 `.agents/skills/lessons/LESSONS.md` L49。

### Python venv 路径约定

后端与桌面端遵循统一 venv 路径模式（各 SKILL.md 不再重复描述）：
- **Windows**：`<模块>/venv-win/Scripts/python.exe`
- **Linux**：`<模块>/venv-linux/bin/python`

自测命令（统一使用对应平台的 Python 解释器）：
- flake8：`python -m flake8 src/ tests/ --max-line-length=99`
- pytest：`python -m pytest tests/ -v`

---

### 文档目录（统一在仓库根 `文档记录/` 下）

```text
文档记录/
├── 需求文档/              # product 输出
├── 设计文档/              # designer 输出
├── 后端开发记录/           # backend 输出
├── 桌面端开发记录/         # cross-platform-desktop 输出
├── 移动端开发记录/         # cross-platform-mobile 输出
├── Web端开发记录/          # web-frontend 输出
├── 代码审查报告/           # code-review 输出
├── 测试报告/              # testing 输出
├── 项目管理记录/           # pmo 输出（含"下个版本候选台账"小节，见下）
├── 技能复盘/              # skills-self-growth 输出的月度复盘报告（规则见 §6.5）
└── 版本发布记录/           # devops 输出
```

> **⚠ 开工新版本前先读**：`文档记录/项目管理记录/<最新版本号>.md` 的「**下个版本候选台账**」小节
> （技术债 / 下个版本候选的唯一去处）。每条都带**证据（文件:行 + 命令）+ 建议做法 + 验收判据**，
> 避免下个版本重新取证；版本内计划仍按 §1.1.1 放 `plans/`。

## 4. 通用编码规范

### 4.1 命名

- 类 / 接口：PascalCase
- 方法 / 变量：camelCase
- 常量：UPPER_SNAKE_CASE
- 文件：kebab-case

### 4.2 代码风格

- 遵循 SOLID、DRY；合理应用设计模式，避免过度设计
- 使用类型注解，确保类型安全
- 关键逻辑、接口、方法、字段必须有**中文注释**
- 遵循 PEP 8，flake8 必须通过
- 提交给用户的代码必须能编译运行；耗时操作异步化

### 4.3 安全

- 前后端通过 RESTful API 通信，遵循 OpenAPI 规范
- 受保护接口必须使用 JWT 鉴权（ES256）
- 敏感数据使用 cryptography 加密（对称 ChaCha20-Poly1305 / 非对称 ECDH X25519）

## 5. 数据库规范

### 5.1 库使用

- 开发：`jflove-db/jflove-dev.db` —— 开发期间**只允许**操作此库
- 生产：`jflove-db/jflove-prod.db` —— 仅在发布时同步**表结构**，**不同步业务数据**（初始化数据除外）

#### 5.1.1 结构唯一真相与发布前强制核对（强制）

**`jflove-dev.db` 是表结构基准**；`jflove-prod.db` 的结构必须与它对齐，且 **dev 自己
必须先等于"当前程序代码期望的结构"**（否则两边会一起被带偏）。
**没有任何脚本会自动把 dev 结构同步到 prod** —— 这是发布时的显式步骤。

发布前**必须**执行（devops 技能发布步骤内；退出码即判据）：

| 关卡 | 命令 | 判据 | 失败含义 |
| --- | --- | --- | --- |
| ① 代码 → dev | `check_db_schema.py` 内置前置检查（自动） | dev 等于代码 `expected_schema()` / `expected_indexes()` 建出的结构 | dev **陈旧**或**含代码已不建的死表**，直接对齐会把 prod 带偏 |
| ② dev → prod | `python scripts/check_db_schema.py` | **退出码 0** | **退出码 1 = 发布阻塞项**：prod 缺对象或约束不一致 → 必须 `--align` |
| ③ 复验 | `--align` 后自动重跑 ② | 退出码 0 | 对齐没生效 ⇒ 仍需人工处理（退出码 2 = 环境/参数错误，**不得当成"没差异"放行**） |

- 判据是**以 dev 为准**，且只朝"**基准要求而目标不满足**"的方向判定：
  dev 有而 prod 无的对象必须补齐；**prod 多出来的表/列/索引一律只报告、不自动删**，
  也**不允许**因为它们的出现而触发"重建表"（重建会连数据一起丢）。
- **遗留表不参与比对**（`scripts/check_db_schema.py::_LEGACY_TABLES`）：代码已不创建的表
  **不会被复制进 prod**；prod 残留空表可 `--prune-legacy` 清理。
- **不要指望 `init_db()` 兜底**：它的运行时迁移只会"加表 / 加列 / 建索引"，
  **管不到"需要去掉约束"的既有结构变更**；也不能用它来替代发布前的核对。
- 对齐方式与结果（含命令、前后差异、复验）必须写进 `文档记录/版本发布记录/<版本号>.md`
  的「生产库 DDL（升级+回滚）」章节。

> 命令细节、差异类型判据、对齐方式（`--align` / 手写 DDL）、历史遗留表与空库校验口径，
> 见 `.agents/skills/devops/SKILL.md`「生产库表结构同步」章节。
> 修改过本工具或做过结构迁移后，**必须**跑一遍反向验证（喂坏数据要拦住、喂纯格式差异要放行），
> 复验退出码都要为 `0` 才算工具可信（依据：`.agents/skills/lessons/LESSONS.md` L15–L17）。


#### 5.1.2 版本内有表结构变更时的必备交付物（强制）

| 交付物 | 要求 |
| --- | --- |
| `jflove-db/migrate-<版本号>.sql` | 升级 DDL；**幂等、可重复执行、不触碰业务数据** |
| `jflove-db/rollback-<版本号>.sql` | 回滚 DDL；若回滚会因数据冲突失败，**必须在脚本里写明回滚前的冲突检查 SQL** |

#### 5.1.3 生产库"空库"校验

`jflove-server/build.py::assert_prod_db_empty()` 在打镜像前校验 prod **不含业务数据**：

- **允许** `config` 表存在 `init_db()` 写入的默认键
  （`media_repair_enabled=0`、`media_repair_allow_transcode=0`，属 §5.1 的"初始化数据"）；
- 其余任何表非空、或 config 出现白名单外的键/被改过的值 → **构建中止**；
- 被拦时**不要绕过校验**，先清理生产库。

### 5.2 表设计

- 表名：复数 + snake_case
- 字段名：snake_case，避免保留字
- 主键：`id`，自增整数
- 外键字段命名：`{related_table}_id`（**禁止建外键约束**）
- 索引：`{field_name}_idx`
- 必备字段（每张表都要有）：`id`、`created_at`、`updated_at`、`deleted_at`（软删除）

## 6. 角色与命令对应表

**技能调用（强制）**：命中下表任一角色时，必须**先调用 `skill` 工具加载同名技能**（技能名 = 角色名），
再开始该角色的工作；并在回复开头说明本次命中了哪些技能。

> 需要跨角色通用经验时加载 `lessons`（= `.agents/skills/lessons/LESSONS.md`，踩坑记录 + 交付前自查清单）。
> 技能目录里看不到项目技能时，按 §6.2 第 3 条的退化路径直接 `read` 对应 `SKILL.md`——**约束不因此放松**。

| 角色（agent） | 命令文件 | 模块归属 | 输出文档目录 |
| --- | --- | --- | --- |
| product | `.agents/skills/product/SKILL.md` | 产品 | `文档记录/需求文档/` |
| designer | `.agents/skills/designer/SKILL.md` | 架构设计 | `文档记录/设计文档/` |
| backend | `.agents/skills/backend/SKILL.md` | jflove-server | `文档记录/后端开发记录/` + `jflove-server/README.md` |
| cross-platform-desktop | `.agents/skills/cross-platform-desktop/SKILL.md` | jflove-desktop | `文档记录/桌面端开发记录/` + `jflove-desktop/README.md` |
| web-frontend | `.agents/skills/web-frontend/SKILL.md` | jflove-web | `文档记录/Web端开发记录/` + `jflove-web/README.md` |
| cross-platform-mobile | `.agents/skills/cross-platform-mobile/SKILL.md` | jflove-app | `文档记录/移动端开发记录/` + `jflove-app/README.md` |
| code-review | `.agents/skills/code-review/SKILL.md` | 跨模块审查 | `文档记录/代码审查报告/` |
| testing | `.agents/skills/testing/SKILL.md` | 跨模块测试 | `文档记录/测试报告/` |
| pmo | `.agents/skills/pmo/SKILL.md` | 项目管理 | `文档记录/项目管理记录/` |
| devops | `.agents/skills/devops/SKILL.md` | 构建发布 | `文档记录/版本发布记录/`（根 `README.md` 只维护「功能特性」= 速览表 + 小节，**不再维护版本历史**，见 §8） |
| website | `.agents/skills/website/SKILL.md` | 官网（`website/`，独立于四端） | `文档记录/官网记录/`（见 §10） |

**调度原则**：

- 角色定位、行为规范、技术栈细节均以 `.agents/skills/<角色名>/SKILL.md` 为准；本文件不重复展开。
- 命中具体流程后，必须在该流程内工作，不得越界处理其他流程的事。

### 6.1 子 agent 委派规约（强制）

> **完整契约见 `subagent-delegation` 技能**（`.agents/skills/subagent-delegation/SKILL.md`，派活前 / 接活后必读）。
> 本节只留**不可变的两条事实**与**模板**，细则不在此重复。

- **事实①**：子 agent **确实**继承了本文件（以 `Instructions from: AGENTS.md` 注入），但注入语气的效力只是
  *"may be relevant … as guidance when applicable"*，**弱于**父 agent 在委派 prompt 里的显式要求。
- **事实②**：DSH 的 `subagent` / `subagent_fork` / `workflow` **没有权限参数**，写盘边界无法在工具层硬隔离。
  **实测反例**：prompt 里写明「严禁创建、修改、删除任何文件」的探针子 agent，**仍然写了文件**。
  ⇒ 只在 prompt 里写"禁止"不牢靠，**必须配「委派前后各跑一次 `git status --porcelain`」的事后核对**。

**父 agent 五条不变量**：① 首段**点名角色**并要求 `skill` 加载 + `read` 真身；② prompt **自包含**
（目标 + 可判定判据 + 目录白名单/黑名单 + 必读清单 + 产出路径）；③ 只读任务**写明只读**；
④ 事后核对 `git status --porcelain`，越界产物立即清理；⑤ 回执**带证据**（文件:行 / 命令 / 输出）并核对后才采信。
**子 agent 三条不变量**：① **禁止嵌套委派**；② 模块边界同等有效（§1）；③ 回执四段式
（结论 → 证据 → 未决问题 → 是否越界写盘）。

### 6.2 技能组织与发现（DSH 原生格式）

1. **唯一真相 = `.agents/skills/<技能名>/SKILL.md`**（DSH **工作区级**扫描根，**热扫描**：新增 / 改名 / 删除立即生效）。
   形态只认顶层 `<name>/SKILL.md` 或平铺 `<name>.md`，**不递归**；项目根 = 含 `.git` 的最近祖先。
   技能名 = **角色名**（`backend` / `code-review` / …），另有 `lessons`（经验库）、`subagent-delegation`（委派契约）
   与 `skills-self-growth`（技能自成长，见 §6.5）。
   扫描根优先级（rank 小者优先）：`<项目根>/.dsh/skills` → `<项目根>/.agents/skills` → profile `customSkillDirs`
   → `<dshHome>/skills` → 随包内置。**规则存两处必然漂移，不要引入任何"指路代理"层。**
2. **frontmatter 必须合法 YAML**：必填 `name`（kebab-case，**与目录名一致**）+ `description`；
   `description` 含 `: `（如 `Use when: …`）时**必须加双引号**，否则 DSH **静默丢弃整个技能**
   （技能目录查不到、`skill("<name>")` 只回 `unknown or no longer available`，**不报错不告警**）。
   校验（退出码即判据，**必须用带 PyYAML 的解释器**，PATH 上的 `python` 没有 PyYAML 会退化为形状检查并打 `[WARN]`）：

   ```bash
   jflove-server\venv-win\Scripts\python.exe scripts\check_skills.py
   ```
3. **技能不可加载时的退化路径（必须走）**：`read .agents/skills/<技能名>/SKILL.md` 全文。
   `.agents/skills/**` 永远是**唯一真相**；技能目录只是入口 —— 换机器 / 新克隆 / 清理后**照样按本节执行**。
4. **大文件技能按条目读**：`lessons` 入口是 `.agents/skills/lessons/SKILL.md`，按其场景索引**只读相关条目**，
   不要整篇塞进上下文。

**技能编写原则（强制）**：只写"当前是什么、怎么判"，**不写"以前是什么、哪个版本改的"** —— 历史沿革归 `文档记录/`。
**唯一例外**：能防止错误搜索/错误假设时保留（如「`src/sw/` 不存在，不要去找」）。判据：*删掉它，读者会不会去翻不存在的东西？*
修改技能时**不要把规则一起删掉** —— 只压缩叙述，保留可执行判据。

### 6.3 委派 prompt 模板（复制即用）

```text
角色：<role>（先调用 skill 工具加载 `<role>`，再 read `.agents/skills/<role>/SKILL.md` 全文并遵守）

任务：<一句话目标>
背景：<为什么做 / 对应需求或设计文档路径>
必须先读：<文件清单>
允许改动：<目录白名单>            禁止改动：<目录黑名单>
验收判据：<可判定的条件，如"命令 X 退出码 0"、"文件 Y 含 Z">
产出：<文档路径 / 代码路径>        写盘约束：<只读 或 仅允许写上述白名单>
回执格式：1) 结论 2) 证据（文件:行 / 命令 / 输出）3) 未决问题 4) 是否越界写盘
```

### 6.4 落地自查（"写进文档"不等于"被执行"）

每次委派结束后，父 agent 自查（依据 `LESSONS.md` L12 / L43 / L44）：

- [ ] 委派 prompt 首段**点名了角色**，并要求 `skill` 加载 + `read` 真身？
- [ ] 给了**目录白名单**与**可判定的验收判据**？
- [ ] 委派前后 `git status --porcelain` 核对过，越界产物已清理？
- [ ] 子 agent 回执**带证据**，且父 agent 核对后才采信？

### 6.5 技能自成长（复盘 → 优化，闭环规则）

> 目的：让"踩过的坑"沉淀成**更硬的判据**，而不是更长的文档。
> 执行体 = `skills-self-growth` 技能；收件箱 = `.agents/skills/lessons/INBOX.md`。

**A. 捕获（每个任务收尾，同步、极低成本）** —— 满足以下**任一条**才写，否则什么都不写：

1. 某条门禁红过 / 同一任务需要返工；
2. 实际行为与某技能写的判据不符；
3. 同类问题**第二次**出现；
4. 技能里写了某条规则，但实际被绕过。

写入 `INBOX.md` 表尾，**一行一条**（8 列，列头不得改）。**没有「命令 + 退出码」或「文件:行」证据的自评结论不算证据**，
triage 时直接驳回。

**B. triage（月度兜底 + 事故即时触发）** —— 由 `skills-self-growth` 执行，
产出 `文档记录/技能复盘/<YYYY-MM>.md`。分三档：

| 档 | 对象 | 规则 |
| --- | --- | --- |
| **自动可改** | 角色 `SKILL.md`、`LESSONS.md`（只追加）、`INBOX.md` 状态列、复盘报告 | **最多 1 个文件 / 次**，必须走「备份 → 改 → 回读 → 门禁 → 错误数增加则还原」；报告标 `[AUTO-APPLIED]` / `[ROLLBACK]` |
| **只写提案** | `scripts/**`、`AGENTS.md`、`.github/**`、任何模块源码 | 草稿 diff 进报告，由人应用 |
| **永不触碰** | `skills-self-growth/**`、`scripts/check_*.py`（裁判）、`.git/**` | 改自己 / 改裁判 = 自证清白，无意义 |

**自动修复不是"免审"**：改动以未提交状态留在工作区，`git diff` 就是审阅入口；
报告必须贴出 diff 与原文件备份路径。**提交权仍在用户手里**（见 E）。

**C. 铁律：同一条经验第二次复发 ⇒ 停止加文字，升级成脚本/门禁。**
技能的成长表现为**判据变硬**，不是字数变多；`check_skills.py` 的单技能行数上限（420 行）就是防膨胀的硬闸。

**D. 门禁（退出码即判据）**：

```bash
jflove-server/venv-linux/bin/python scripts/check_retro.py    # 收件箱结构 + 脱敏扫描
jflove-server/venv-linux/bin/python scripts/check_skills.py   # 技能形态 + 体积
```

> 自动化定义**不进 git**（存在 DSH 侧、按工作区存活），换设备需按
> `skills-self-growth/SKILL.md` §8 的参数各建一次。

**E. git 写操作必须用户同意（无人值守执行尤其严格）。**
自动化 / 子 agent / 后台任务一律**不得**执行 `git add`、`commit`、`push`、`tag`、`merge`、`rebase`、
`reset`、`stash`、`checkout --`、`restore`，也不得改 `.git/**`；只允许只读命令
（`git status` / `git diff` / `git log`）。**提交与推送是用户的动作**：必须在对话中被明确同意后才执行。

## 7. 版本迭代流程（核心流水线）

> **每个版本迭代必须按以下固定阶段顺序执行，前一阶段完成后才能进入下一阶段。**

### 7.1 完整流水线

```
Phase 1              Phase 2              Phase 3
┌──────────┐        ┌──────────┐        ┌──────────┐
│ 📋 需求编写 │   →   │ 🏗️ 设计文档 │   →   │ 🔧 后端开发 │
└──────────┘        └──────────┘        └──────────┘
                                              │
                                              ▼
                                    ┌──────────────────┐
                                    │ 选择开发目标        │
                                    ├──────────────────┤
                                    │ Phase 4a: 🖥️ 桌面端 │
                                    │ Phase 4b: 📱 移动端 │
                                    │ Phase 4c: 🌐 Web端  │
                                    │ （可并行或多选）     │
                                    └────────┬─────────┘
                                             │
                                             ▼
Phase 5              Phase 6              Phase 7              Phase 8
┌──────────┐        ┌──────────┐        ┌──────────┐        ┌──────────┐
│ 🔍 代码审查 │   →   │ 🧪 测试报告 │   →   │ 📊 PMO管理 │   →   │ 🚀 版本发布 │
└──────────┘        └──────────┘        └──────────┘        └──────────┘
                          ↑______↓                                │
                     问题反馈 / 修复 / 重跑审查与测试                 │
                                                                   ▼
                                        用户下载构建物体验（发布之后）
```

> **发布放行只看 Phase 5/6 的机器证据**（含 **Windows 真机 VM** 的端到端结果）。
> 发布后的用户反馈按 §7.5 分流处理，不设独立阶段、不建专项文档目录。

### 7.2 各阶段详细说明

| 阶段 | 触发关键词 | 角色 | 输入 | 产出 |
|------|-----------|------|------|------|
| **Phase 1** 需求编写 | "产品设计" / "开启新版本" | product | 用户原始需求 | `文档记录/需求文档/<版本号>.md` |
| **Phase 2** 设计文档 | "技术设计" | designer | 需求文档（Phase 1） | `文档记录/设计文档/<版本号>.md` |
| **Phase 3** 后端开发 | "后端开发" | backend | 设计文档（Phase 2） | 后端代码 + `文档记录/后端开发记录/<版本号>.md` |
| **Phase 4a** 桌面端开发 | "桌面端开发" | cross-platform-desktop | 设计文档 + 后端记录 | 桌面端代码 + `文档记录/桌面端开发记录/<版本号>.md` |
| **Phase 4b** 移动端开发 | "移动端开发" | cross-platform-mobile | 设计文档 + 后端记录 | 移动端代码 + `文档记录/移动端开发记录/<版本号>.md` |
| **Phase 4c** Web 端开发 | "Web端开发" / "前端开发" | web-frontend | 设计文档 + 后端记录 | Web 端代码 + `文档记录/Web端开发记录/<版本号>.md` |
| **Phase 5** 代码审查 | "代码审查" | code-review | 所有代码变更 + 需求/设计文档 | `文档记录/代码审查报告/<版本号>.md` |
| **Phase 6** 测试 | "测试" | testing | 需求/设计文档 + 代码 | 补全测试用例 + `文档记录/测试报告/<版本号>.md` |
| **Phase 7** 项目管理 | "项目管理" | pmo | 版本范围与任务列表 | `文档记录/项目管理记录/<版本号>.md` |
| **Phase 8** 版本发布 | "发布" | devops | 审查/测试通过（Phase 5+6） | 构建产物 + `文档记录/版本发布记录/<版本号>.md` |

### 7.3 各阶段关键步骤

#### Phase 1：需求编写

1. 确认本次版本号（遵循 §8 版本号策略）
2. 多轮对话挖掘需求，明确功能边界
3. 边聊边写 `文档记录/需求文档/<版本号>.md`，列出与上一版本的差异
4. 明确验收标准（AC-1 ~ AC-n）
5. 用户确认收尾

#### Phase 2：设计文档

1. 对齐最新版需求文档作为基线
2. 设计系统架构、数据库表结构、API 接口
3. 对照 §9 安全宪法逐接口标注鉴权方式、加密策略
4. 输出 `文档记录/设计文档/<版本号>.md`，包含 Mermaid 架构图
5. 用户确认收尾

#### Phase 3~4 共用：实机验证前置（**强制**）

> **唯一口径见 `文档记录/验证标准.md`**（证据定义、能力探测、各端矩阵、当前版本一致性、版本切换、门禁）。
> 本阶段只保留入口：
>
> 1. `bash scripts/verify/probe.sh` —— 先探测再判缺失，**禁止**用默认 `PATH` / 默认 libvirt URI 下结论；
> 2. `python scripts/sync_version.py --check` + 构建**当前版本**产物（禁止上一版本 Release / 缓存包）；
> 3. 按标准 §5 跑对应端 runner；跳过必须附 probe 与命令输出，报告写「未覆盖（原因）」。

#### Phase 3：后端开发

1. 阅读最新设计文档 + 上一版本代码审查/测试报告
2. 在 `jflove-server/` 内开发，不越界
3. 自测：flake8 0 警告 + pytest 全通过 + **启动即验**：
   `scripts/verify/server.sh smoke`（`/health` 200，至少一次「密钥交换 → 登录」200）。
   **只跑单测 / 只读代码不构成完成**；命令与结果写进开发记录。
   实机验证前置（source env.sh / 当前版本产物）见上方「Phase 3~4 共用」小节。
4. 更新 `文档记录/后端开发记录/<版本号>.md` 与 `jflove-server/README.md`

#### Phase 4a：桌面端开发

1. 阅读最新设计文档 + 最新后端开发记录
2. 在 `jflove-desktop/` 内开发，不越界
3. 自测：flake8 0 警告 + pytest 全通过 + **实机启动/抓帧**：
   `jflove-desktop/venv-linux/bin/python scripts/verify/desktop_shot.py`（或 Xvnc + XTest
   点击/输入后接口 200）。**只跑单测 / 只读代码不构成完成**。
   桌面端实机必须跑**当前版本构建产物**（`python build.py -m desktop` 或 `ui/dist` 当前源码构建）；
   Windows 端用 `scripts/verify/windows_vm_e2e.sh`（真机 VM），不得用历史 Release 包。
4. 更新 `文档记录/桌面端开发记录/<版本号>.md` 与 `jflove-desktop/README.md`

#### Phase 4b：移动端开发

1. 阅读最新设计文档 + 最新后端开发记录
2. 在 `jflove-app/` 内开发，不越界
3. 自测：`dart analyze lib/` 零错误 + `flutter test` 全通过 + **模拟器安装/启动/输入/截图**：
   `scripts/verify/android_smoke.sh --stop`；有设备就执行到底，**只构建 APK 不构成完成**。
   构建前必须显式设置 `JAVA_HOME`（ASCII 路径或按本机探测到的 JDK）并确认 `javac` 可用；
   不得因默认 `PATH` 没有 `adb`/`java` 就跳过（`source scripts/verify/env.sh`）。
4. 更新 `文档记录/移动端开发记录/<版本号>.md` 与 `jflove-app/README.md`

#### Phase 4c：Web 端开发

1. 阅读最新设计文档 + 最新后端开发记录
2. 在 `jflove-web/` 内开发，不越界
3. 自测：`npm run lint` 零警告 + `npm run test` 全通过 + **浏览器实机验证**：
   `node scripts/verify/web_shot.mjs --click-text '连接服务端'`（截图 + `key-exchange 200`）。
   **只跑单测 / 只读代码不构成完成**。
4. 更新 `文档记录/Web端开发记录/<版本号>.md` 与 `jflove-web/README.md`

#### Phase 5：代码审查

1. 对照最新需求/设计文档逐文件审查
2. **不修改代码**，仅输出审查结论
3. 对照 §9 安全宪法逐条核查，违反标记严重/中等
4. 输出 `文档记录/代码审查报告/<版本号>.md`
5. **安全类改动必须有独立复核（强制）**：涉及**认证 / 授权 / 加密 / 迁移脚本**
   的改动，其审查**不得由实施者本人完成** —— 必须由独立子 agent 或人工复核。
   审查报告须在开头注明「审查者是否即实施者」。
   理由：v1.11.0 中实施者自审给出「无严重问题、可发布」，独立审查却审出
   **7 条严重且逐条实测成立**（迁移重跑清空认证列 / 登出不吊销令牌 /
   TOTP 第二步无限流 / 容器密钥落根目录 …）。自审的失效点不在「没看代码」，
   而在「验证设计本身有缺陷」，所以自审无法替代独立复核。

#### Phase 6：测试

1. 对齐最新需求/设计文档
2. 在 `tests/` 下补全 pytest 用例
3. **必须包含 §9 安全宪法要求的全部安全用例**（任一缺失或失败即视为不完整，不得出报告）
4. **实机验证（强制）**：按本机能力跑 `scripts/verify/run_all.sh --ends all`（或按端）；
   **每条证据必须是当前版本构建产物**（先构建/打包，历史 Release/缓存包不计入，见 §7.3 共用前置）；
   报告必须含 `## 验证证据` 表（端 / 命令 / 结果 / 证据），只有截图不点击/不输入不算。
5. **证据门禁**：`python scripts/check_verification_report.py --version <版本号> --require server,web,desktop,android,windows`
   退出码 0 才允许出报告；**只读代码 / 只跑 pytest 不构成验证完成**。
6. 输出 `文档记录/测试报告/<版本号>.md`

#### Phase 7：项目管理

1. 确认版本号与范围
2. 拆解任务并标注角色
3. 跟踪状态/风险/里程碑
4. 维护 `文档记录/项目管理记录/<版本号>.md`

#### Phase 8：版本发布

0. **发布方式：默认「真实发布」，只有用户**明确**说「仅本地构建」才本地构建。**（强制）

   | 情形 | 该怎么做 |
   | --- | --- |
   | 用户明确说 **仅本地构建** | 只调用该模块的 `build.py`（如 `python build.py -m desktop`）。**不做** tag / push / Release，也不写发布记录 |
   | **其他一切情形（含无人值守 / 用户已授权"走完流程包括发布"）** | **本地不打包**（不要跑 `build.py -m all`）。只产出 `文档记录/版本发布记录/<版本>.md` → commit → 打 tag `v<版本>` 并 push → **由 GitHub Actions 在云端构建并创建 Release**，产物与哈希**以 CI 为准** |

   > **本条曾出过事故（v1.10.8 首轮）**：无人值守时"问不到用户"，就默认降级成"仅本地构建"，
   > 结果 Windows 安装包明明能由 CI 产出，却被当成"本地构建不出来"而跳过真机验证 —— 发布记录里
   > 写的是本地哈希，验收链断在最后一环。**无人值守 ≠ 允许降级**：权限已经给了，就必须走真实发布。
   >
   > 只有当用户**明确**说"仅本地构建"时才不做 tag；此时发布记录不得以"已发布"措辞书写。

1. 校验审查报告（Phase 5）和测试报告（Phase 6）均已通过
2. 版本号单一来源核查：`version.json` 为唯一真相，`python scripts/sync_version.py` 同步全部位置（含移动端 versionCode 派生）
3. **核对并对齐生产库表结构**（阻塞项）：`python scripts/check_db_schema.py`（退出码必须为 0；工具会先自动做「代码 → dev」前置检查）→ 有差异则 `python scripts/check_db_schema.py --align` 对齐 → 复验；prod 残留空的历史遗留表可用 `--prune-legacy` 清理；做法与交付物见 §5.1.1 / §5.1.2
4. **构建**（按第 0 步的选择，二者不混用）：
   - **仅本地构建** → `python build.py -m all` 或 `-m <模块>`（统一入口，自动同步版本 + 逐模块环境检查 + desktop 切 venv）
   - **真实发布** → **不在本地构建**；推 tag 后由 `.github/workflows/build-*.yml` 在云端构建并挂到 Release
   - 产物：服务端/Web 端 Docker 镜像、桌面端 **onedir 目录 + 安装包**（Windows `*-setup.exe` + 便携 `*-portable.zip`、Linux/Fedora `*.rpm`）、移动端 debug+release 两个 APK
5. 执行冒烟测试（`scripts/verify/run_all.sh --ends all`；发布记录引用 `/tmp/jf-verify-summary.md` 的关键行）
6. 输出 `文档记录/版本发布记录/<版本号>.md`（**它是版本历史的唯一去处** —— 根 `README.md` 已移除「版本变化」章节，
   只有「功能特性」（**开头的领域速览表 + 下方小节，两者同一次改**，口径见 §8.3）需要按新增/去除/调整同步维护，
   且**不写具体版本号字面量**，避免每版改 README）
7. **回验 CI 产物（阻塞项，发布未结束前不得宣布完成）**：tag 推上去之后必须等 CI 全绿，并**下载 CI 产物本身**做验收：
   - Linux 桌面：CI 的 `*.rpm` 装一遍（或 onedir 跑起来）→ 关键交互证据；
   - Windows 桌面：CI 的 `JFLove-<版本>-win64-setup.exe` **必须在 Windows VM 上装并跑**（`scripts/verify/vm-win.sh up` +
     `VERSION=<版本> URL=<CI 资产直链> scripts/verify/windows_vm_e2e.sh`）；
   - 其他端按《验证标准》§5 的 runner 跑对应 CI 产物；
   - 回验发现问题的处置：**走 §7.5.3 修复 → 递增版本 → 重新 tag**；**严禁移动已推送的 tag**，也不得用"本地构建过了"顶替。
   - 回验证据必须回填 `文档记录/测试报告/<版本>.md` 的「验证证据」表；发布记录写 CI run 链接与各端 CI 产物 SHA256。

### 7.4 全局规则

- **Windows 端实测**：按《验证标准》§5 跑 `scripts/verify/vm-win.sh up` + `windows_vm_e2e.sh VERSION=<当前版本>`；
  **不得**用模拟层/历史包充当证据。
- 对话开始主动确认用户意图；已说明则直接进入对应流程。
- 开始任何任务前，先阅读项目根 `README.md` 与本文件 `AGENTS.md`。
- 命中某个阶段后，只做该阶段的事；交叉需求需先得到用户确认。
- **严格顺序执行**：前一阶段完成后才能进入下一阶段。如果跳过某个阶段，后续阶段必须补上。

### 7.5 BUG 修复分流流程

> 用户使用产品后反馈问题时，AI 必须先做**问题分类**，再决定执行路径。不能无条件走完整版本迭代流程。

#### 7.5.1 决策树

```
用户反馈问题
     │
     ▼
┌────────────────┐
│ 这是产品体验问题    │
│ 还是程序 BUG？     │
└───┬────────┬───┘
    │        │
    ▼        ▼
产品体验     程序 BUG
    │        │
    │        ▼
    │   ┌──────────────────┐
    │   │ BUG 根因是哪一层？   │
    │   └──┬───┬───┬──────┘
    │      │   │   │
    │      ▼   ▼   ▼
    │   需求  设计  代码
    │   BUG  BUG  BUG
    │
    ▼
┌──────────────────┐          ┌──────────────────┐
│ 走完整版本迭代流程   │          │ 走完整版本迭代流程   │
│ Phase 1 → Phase 8 │          │ Phase 1 → Phase 8 │
│ (新小版本号)        │          │ (当前版本号)        │
└──────────────────┘          └──────────────────┘

                                    ［只有代码 BUG］
                                        │
                                        ▼
                              ┌──────────────────────┐
                              │ 快速修复通道            │
                              │ Phase 3/4 → 5 → 6 → 8 │
                              │ 跳：需求/设计（PMO 最小记录）│
                              │ 版本号：当前版本号       │
                              └──────────────────────┘
```

#### 7.5.2 分类标准

> **发布后用户反馈**：代码 BUG 与体验问题都按本表分流 —— 代码 BUG 走快速修复通道（版本号不变），
> 体验/需求层面变更走完整迭代（新小版本号）。

| 类别 | 子类 | 典型特征 | 处理路径 | 触发关键词示例 |
|---|---|---|---|---|
| **产品体验** | — | "这里应该可以点击" / "流程太复杂" / "如果支持拖拽就更好了" / "这个提示不够友好" | **完整版本迭代**（新小版本号，Phase 1→8） | "产品体验" / "功能建议" / "交互优化" |
| **程序 BUG** | 需求 BUG | 需求文档与预期行为描述不符、遗漏边界条件 | **完整版本迭代**（当前版本号，Phase 1→8） | "按需求说应该…但实际…" |
| | 设计 BUG | 设计文档中的架构、接口、表结构与需求不一致、遗漏鉴权标注 | **完整版本迭代**（当前版本号，Phase 1→8） | "接口设计有问题" / "数据库表结构不对" |
| | 代码 BUG | 代码实现未遵循设计文档、逻辑错误、崩溃、异常未处理、安全漏洞 | **快速修复通道**（当前版本号，跳过 Phase 1/2，PMO 写最小记录） | "报错" / "崩溃" / "闪退" / "返回不对" / "这个 BUG" |

#### 7.5.3 快速修复通道（代码 BUG）

当判定为**纯代码 BUG**（需求正确、设计正确、仅实现有误）时，按以下精简流程：

```
触发：用户报告代码 BUG
  │
  ▼
Step 1：确认 BUG 根因（必须定位到具体文件/函数/行）
  │
  ▼
Step 2：调用 backend / cross-platform-desktop / cross-platform-mobile 技能修复代码
  │
  ▼
Step 3：代码审查（code-review）
  │  └─ 仅审查 BUG 修复涉及的变更文件
  │
  ▼
Step 4：测试（testing）
  │  └─ 补全 BUG 相关的回归用例 + 安全用例 + 跑相关端 `scripts/verify/run_all.sh --ends ...`
  │
  ▼
Step 5：发布（devops）
  │  └─ 校验审查/测试通过 → `check_verification_report.py` 退出码 0 → flake8 + pytest
  │     （后端/桌面端）或 dart analyze + flutter test（移动端）+ 构建 + 冒烟
  │
  ▼
完成（版本号不变，记录在对应版本的开发记录中）
```

**快速修复通道规则**：

- **版本号不变**：纯代码 BUG 修复不产生新版本号，直接更新当前版本
- **跳过 Phase 1（需求）**：需求文档无变动
- **跳过 Phase 2（设计）**：设计文档无变动
- **Phase 7 只写最小记录，不得整段跳过**：范围 / 任务 / 风险 / 发布方式四项必须有
  （`文档记录/项目管理记录/<版本>.md`）。理由：v1.10.8 首轮就是靠"快速通道可跳 PMO"绕过了台账，
  事后连"有没有发布、发布到哪一步"都查不到。
- **必须保留 Phase 5/6/8**：代码审查 + 测试 + 发布一个不能少
- **发布必须走 §7.3 Phase 8 第 0/7 步**：默认真实发布（tag → CI），并**回验 CI 产物**；
  "本地构建 + 单测全绿"不构成发布完成
- **只读代码/只跑单测不算测试完成**：必须有「点击/输入 → 接口 200」证据，见 §7.3 Phase 6
- **开发记录**：在 `文档记录/后端开发记录/<版本号>.md` 或 `桌面端开发记录/<版本号>.md` 或 `文档记录/移动端开发记录/<版本号>.md` 中追加 BUG 修复记录（标注"BUG 修复"标签）

### 7.6 版本迭代前置（通用规则）

> **适用于所有开发、审查、测试角色。在开始本版本工作前，必须先阅读上一版本的代码审查报告和测试报告：**
> - 「严重」和「中等」级别的问题列为**必须修复**项，不得遗漏
> - 「轻微」问题酌情修复
> - 开发记录 / 审查报告 / 测试报告中逐条注明每个问题的处理方式（已修复 / 已忽略及原因）

## 8. 文档与版本管理

### 8.1 版本号单一来源（强制）

- **唯一真相 = 仓库根 `version.json`**；其余位置**全部由 `python scripts/sync_version.py` 派生/同步**，
  **各角色禁止手动改任何模块内的版本号字段**。改版本只有一个动作：
  `echo '{"version":"x.y.z"}' > version.json && python scripts/sync_version.py`。
- **完整位置清单以 `scripts/sync_version.py::POSITIONS` 为准**（当前 12 处，按 scope 归属）：

  | scope | 位置 | 数量 |
  | --- | --- | --- |
  | server | `src/main.py`（`/docs` 显示）、`Dockerfile`（`LABEL version`） | 2 |
  | desktop | `src/config/settings.py`、**`ui/src/config/constants.ts`**（用户可见：登录页页脚 / 设置-关于）、`ui/package.json` | 3 |
  | web | `package.json`、`src/config/constants.ts`（设置页-关于显示） | 2 |
  | app | `pubspec.yaml`（`version: x.y.z+<code>`）、`lib/pages/settings/settings_page.dart`（关于页显示） | 2 |
  | website | `package.json`、`package-lock.json`（`npm ci` 一致性校验）、`src/config/constants.ts`（页脚 / 下载页显示；镜像 tag 同版本，见 §10） | 3 |

  > 移动端 versionCode `+<code>` **由版本号派生**：`major*1e6 + minor*1e3 + patch`，不允许单独维护。
- **校验**：`python scripts/sync_version.py --check`（不一致非 0 退出）；server / desktop / web 三个模块
  `build.py` 在构建前校验模块内版本号，**不一致直接中止构建**；CI 从 tag 提取版本号并校验
  `tag == version.json` 与上述全部位置。各模块**只管自己那几处**，细则见对应 `SKILL.md`。
- 版本号策略：主版本号代表重大变更，次版本号代表小迭代；每个版本号对应一份独立文档，新版本必须列出与上一版本的差异。

### 8.2 打包与交付形态（强制）

- **统一打包入口**：本地打包一律走根 `python build.py`（`-m` 参数或交互多选），**禁止**直接调用各模块 build.py / flutter build。
- **桌面端交付形态 = 安装包（强制）**：任何触发路径（根入口 / 模块 `build.py` / 交互式多选 / GitHub Actions）都必须以安装包为标准产出，**不得以单体 exe 交付**：
  - Windows：`JFLove-<ver>-win64-setup.exe`（Inno Setup；另附便携 `*-portable.zip` 与 onedir 目录）
  - Linux/Fedora：`jflove-desktop-<ver>-1.fc<N>.x86_64.rpm`
  - `--mode onefile`（单体 exe）仅为兼容保留的**显式**选项，禁止作为默认或交付形态
  - 工具链缺失时**降级但必须响亮报警**（Inno Setup 缺失 → 只出 zip；rpmbuild 缺失 → 只出 onedir），
    且**不得把降级产物当成标准交付**
  - CI 侧由 `build-desktop.yml` 的 `if-no-files-found: error` 强制：缺 `*setup.exe` / `*.rpm` 时该 job 直接失败
  - 原因：onefile 每次启动要解压数百 MB（实测「启动→首窗可见」中位 9.58s → onedir 1.31s，快约 7.3×），
    且 onedir 才配得上"正常安装模式"（开始菜单 / 卸载器）

### 8.3 文档职责边界（避免同一内容多处维护）

| 内容 | 唯一去处 | 谁维护 |
| --- | --- | --- |
| 版本历史（每版改了什么、产物与校验值） | `文档记录/版本发布记录/<版本号>.md` | devops |
| 当前能力清单（不带版本号） | 根 `README.md`「功能特性」（速览表 + 小节） | devops（发布时按需增删，**两处同一次改**） |
| 各模块技术文档（架构 / 启动 / 路由表 / 已知限制） | 各模块 `README.md` | 对应开发角色 |
| 跨版本技术债 / 下个版本候选台账 | `文档记录/项目管理记录/<最新版本>.md` 的「下个版本候选台账」小节 | pmo |
| 技能复盘（月度 triage 提案、驳回理由、上期落实） | `文档记录/技能复盘/<YYYY-MM>.md` | `skills-self-growth` 产出提案 / 人审核落地 |
| 原始复盘条目（未 triage） | `.agents/skills/lessons/INBOX.md` | 各角色收尾时追加 / `skills-self-growth` 改状态 |

- **根 `README.md` 不维护版本历史**：版本历史看 `文档记录/版本发布记录/`，发布产物看 GitHub Releases。
  README 内**不写具体版本号字面量**（用 `x.y.z` / `<版本号>` 占位），避免每版都要回来改它。
- 文档应同时具备：架构 / 模块 / 接口 / 数据库 / 使用部署；变更日志归发布记录。
- 定期更新依赖、做性能优化与代码重构，但**不要在不相关的任务里夹带**这些工作。

## 9. 安全宪法（强制条款，不可降级）

> 本节由用户与 Claude 协商后固化，**所有角色（product / designer / backend / cross-platform-desktop / cross-platform-mobile / code-review / testing / devops 等）默认遵守**，不需要在每次对话中重新提及。任何违背本节的设计或实现都视为缺陷，必须修复。
>
> 详细安全审查报告见 `文档记录/代码审查报告/v1.1-安全专项-MITM抗性-修复后复查.md`。

### 9.1 通信加密（应用层端到端）

1. **加密通道是默认值**：除以下**明文白名单**外，所有 `/api/v1/*` 接口的请求体、成功响应、错误响应一律走 ChaCha20-Poly1305 加密信封 `{"nonce": "<Base64>", "ciphertext": "<Base64>"}`。
   - `GET /health`
   - `POST /api/v1/auth/key-exchange`
   - `GET /api/v1/auth/admin-exists`
2. **文件传输也是端到端加密**：
   - 上传分片：`chunk_data` 字段嵌入加密请求体（外层 ChaCha20-Poly1305 加密信封内部携带 base64 二进制）
   - 下载 / 预览：服务端用 `StreamingResponse`，文件按 `STREAM_PLAINTEXT_CHUNK_SIZE = 64KB` 分片，每片独立加密成 `[4B 大端长度][12B nonce][密文+16B Poly1305 tag]` 帧。**禁止** `FileResponse` 直返裸文件流。
3. **错误响应必须加密**：服务端 `main.py` 必须注册并维持以下三种全局异常处理器（任何新增异常类型都要加进来）：
   - `HTTPException`（业务代码主动抛）
   - `StarletteHTTPException`（路由 404 / 方法 405 等 starlette 自抛的）
   - `RequestValidationError`（Pydantic 422）
   - `Exception`（兜底，统一包成 500「服务器内部错误」）
4. URL 上**不允许**携带任何业务参数值。GET 请求体也走加密 JSON（`requests.get(url, json=payload)`）。Web 只读接口改 `POST`+加密 body + 兼容头 `X-JFLove-Read-Method: GET`（**禁止再放 URL query**）；下载头不返回 `X-Stream-Total`/`X-File-Version`，改 `meta_frame=true` 首帧加密 meta。
- **fail-closed**：三端按请求路径判明文白名单（仅第 1 条三条）；非白名单 200 必须是可解信封，否则报「响应解密失败」，不得当业务数据；非白名单明文 detail 不展示。
- **防重放**：请求明文注入 `_ts`（ms，±120s）/`_nonce`（16B Base64）；服务端按 `(session_id,_nonce)` 与完整信封去重，重复/过期 400；旧客户端仅完整信封去重。
- **空 body / refresh**：受保护接口空 body 400；`refresh=true` 须带旧会话密钥 HMAC `proof`，无证明 400 且旧会话保留。
- **docs / init-admin**：`/docs` `/redoc` `/openapi.json` 默认 404（`JFLOVE_DOCS_ENABLED=1` 才开）；`init-admin` 需一次性引导口令（env 或数据目录 `init-admin-token.txt` 0600），无/错 403，成功后失效；口令与 `*.pem` 不入镜像。
- **本机静态加密**：SSH 凭据 `sealed:`、上传分片 `JFLV1:`（目录 0700）；桌面 DEK 优先 keyring（Windows 需 `pywin32-ctypes`），不可用才 `storage/.local-dek`（0600），`JFLOVE_REQUIRE_KEYRING=1` 拒绝降级；旧 `.local-dek` 迁移 keyring，DEK 冲突拒迁。
- **边界如实**：Web DEK 与密文同 profile（可离线解）只标注；主动 MITM 无身份认证、进程内存明文属已接受风险。

### 9.2 密钥交换（保持现状）

5. 使用 **X25519 ECDH 临时密钥交换** + HKDF-SHA256（盐 `b"jflove-v1"`，长度 32B）派生 session_key + 12B 随机 nonce。
6. **保留前向保密 (PFS)**：每次会话生成临时密钥对，session_key 仅存内存（`_session_store: dict[str, bytes]`），私钥用完即销毁。
7. **不引入服务端长期身份密钥 / 公钥固定（pinning）**——已与用户协商决策保持现状。原因：
   - 当前威胁模型主要是**被动 MITM**（公司 HTTPS 解密做 DLP），ECDH 已经数学上挡住
   - 主动 MITM（实时改写流量）极少见且需要精确针对，性价比不高
   - 保持现状可以无负担地把项目开源到 GitHub，不需要管理身份密钥的分发
8. 任何"长期密钥 / 持久化 session_key / 写死对称密钥"的设计都需要**用户明确同意**才能引入。

### 9.3 鉴权与权限

9. **JWT 只走加密 body 的 `token` 字段**，禁止从 `Authorization` HTTP header 读取。所有 controller 的 `_get_user` / `_require_admin` 实现：
    ```python
    token = body.get("token", "")
    if not token:
        raise HTTPException(status_code=401, detail="缺少认证令牌")
    ```
10. **URL 路径参数允许使用数字 ID / UUID**（如 `/users/{user_id}`、`/upload/{upload_id}`），但**每条带路径参数的路由必须做权限校验**：
    - admin-only 路由：`_require_admin`
    - 用户资源路由：业务层验证资源归属（如 sync_configs 验证 user_id 匹配，upload 会话验证 owner_user_id 匹配）
    - 涉及磁盘 / 笔记的路由：调用 `permission_service.check_disk_permission` / `check_notes_permission`
11. **任何新增的带路径参数路由都必须在设计文档显式标注鉴权方式**，并在审查/测试中验证「换 ID 不能绕过权限」。

### 9.4 不暴露内容

12. **响应头不允许出现文件名 / 路径 / 用户标识**：禁止 `Content-Disposition: filename="..."` 等做法。客户端从已加密的请求 path 字段自己决定保存名。
13. **错误 detail 中可以含用户输入**（被全局 handler 加密包裹），但**不要在异常 message 里 echo 完整路径 / 文件内容片段**——保留必要信息即可，例如「目录不存在」而非「目录不存在: foo/bar/secret.txt」。
14. **日志不记录用户内容明文**：filename / path 等字段在日志中可截断或哈希化；token / 密码 / session_key 严禁记录。

### 9.5 加密原语清单（不可绕过）

15. 服务端只通过 `src/utils/middleware.py` 的 `decrypt_request_body` / `encrypt_response` 处理普通 JSON 接口；只通过 `src/utils/crypto.py` 的 `encrypt_stream_chunk` + `StreamingResponse` 处理文件流。
16. 客户端只通过 `src/utils/http_client.py` 与后端通信，禁止在 `services/` / `ui/` 层直接 `import requests`。错误响应统一走 `_decrypt_envelope_or_none` 解密。
17. **新增加密相关代码必须复用已有原语**，不允许引入新算法 / 新模式 / 新 KDF。

### 9.6 各角色的延伸约束

| 角色 | 安全相关额外约束 |
| ---- | ---------------- |
| product | 不在需求文案中要求"在 URL 中显示文件名"、"明文传输文件以提升性能"等违反本节的写法 |
| designer | 设计新接口必须标注：是否在明文白名单、是否有路径参数、归属校验逻辑、加密信封策略；写清是否需 `_ts/_nonce`、refresh `proof`、`meta_frame` 与 `init-admin` 引导口令（见 §9.1） |
| backend | 新增 controller 必须用 `decrypt_request_body` + `encrypt_response`；文件流用 `StreamingResponse + encrypt_stream_chunk`；维持重放/空 body/refresh `proof`、docs 默认关、`init-admin` 口令、SSH/分片静态加密 |
| cross-platform-desktop | 所有 HTTP 调用走 `http_client`；流式响应通过 `parse_stream_frame` 解密；不引入任何加密相关的硬编码常量。**Web UI 迁移后新增**：渲染层（JS）**无网络出口**，一切与后端的通信只经 `src/bridge/bridge.py` 的白名单桥（`api.request` 有路径白名单，并拒绝 `SESSION_MANAGED_PATHS`）；**文件字节与密钥严禁进入渲染层** —— 上传/下载/预览都在 Python 侧完成，媒体由 `StreamProxy` 解密后交给 **OS 解码器**（`QMediaPlayer` / Qt 图像解码），渲染层只拿到本地 URL 或本地文件路径 |
| cross-platform-mobile | 所有 HTTP 调用走 `http_service.dart`；流式响应通过 `stream_frame.dart` 帧解析器解密；不引入任何加密相关的硬编码常量；session_key 与 JWT 严禁出现在调试日志 |
| web-frontend | 所有 HTTP 调用走 `http-client.ts`；流式响应通过 `stream-frame.ts` 帧解析器解密；加密使用 `@noble/ciphers`（ChaCha20） + Web Crypto API（X25519 ECDH + HKDF），禁止引入其他加密库；session_key 与 JWT 严禁出现在 console.log / DOM 属性 |
| code-review | 把本节当硬规则逐条核查，违反标记**严重**；重点查路径参数越权、fail-closed 是否按路径判、重放/空 body/refresh `proof`/docs/口令/下载 meta/静态加密 |
| testing | 必测：① 信封往返；② 路径参数越权；③ 文件流解密/篡改拒绝；④ 非信封 200 fail-closed（注入不显示伪造数据）；⑤ 重放/空 body/无证明 refresh 400；⑥ docs 404、无口令 init-admin 403；⑦ 下载头无总量、meta 帧可解 |
| devops | 打包前确认 `_PLAIN_PATHS` 未扩大、`_session_store` 仍内存字典、docs 默认关闭、keyring 随产物、密钥/口令不入镜像；发布记录写加密协议版本（`X-Encrypted-Stream: v1/v2`）；Web 镜像 nginx SPA fallback 正确 |

### 9.7 引入新 API / 新功能时的安全清单（自查）

设计或实现一个新接口前，逐条勾选：

- [ ] 路径上是否有可被枚举的 ID？如有，是否做了归属/角色校验？
- [ ] 请求 body 是否走 `decrypt_request_body`？
- [ ] 成功响应是否走 `encrypt_response`？
- [ ] 错误是否通过 `HTTPException` 抛出（自动被全局 handler 加密）？
- [ ] 是否需要返回文件流？如是，必须用 `StreamingResponse + encrypt_stream_chunk`，不能用 `FileResponse`
- [ ] 响应头是否含敏感元数据（filename、用户名等）？必须移除
- [ ] 是否在日志中明文记录了用户内容？必须截断或哈希
- [ ] 是否新增长期密钥 / 静态盐 / 写死对称密钥？严禁，除非用户明确批准
- [ ] 请求是否注入 `_ts`/`_nonce`？空 body 是否拒绝？refresh 是否校验旧会话 `proof`？
- [ ] `init-admin`/docs 是否加口令与默认关闭？是否引入静态明文（SSH 凭据 / 分片）？

## 10. 官网（website，独立模块）

> 官网 = 官方宣传站 / 文档站 / 下载站，真身目录 `website/`，
> **执行细节全部在 `.agents/skills/website/SKILL.md`**（触发契约 / 数据来源 /
> 门禁命令与判据 / 目录白名单 / CI 隔离 / 发布时序 / 部署，均以技能为准）。
> 本节只保留**跨模块协作必须知道的边界**。

### 10.1 与产品流水线的关系（强制）

| | 官网 |
| --- | --- |
| 触发 | **只有**用户明确说「更新官网 / 官网发布 / 官网改版」；**禁止**注册自动化 / 定时任务 |
| 与 tag | **双向无关**：产品打 tag 不触发官网 CI，官网更新也不打 tag |
| 与 devops | 官网**不进入** Phase 8；devops 发布产品时不碰 `website/` |
| 与版本号 | **强制一致**：三处版本号由 `python scripts/sync_version.py --scope website` 派生 |

### 10.2 写盘边界（硬边界）

- **允许**：`website/**`、`.agents/skills/website/**`、`文档记录/官网记录/<版本号>.md`、
  `scripts/check_website_sync.py`、官网那条 workflow。
- **禁止**：产品四端源码、`jflove-db/`、`文档记录/`（除官网记录）、其它技能、`.git/`、`.gitignore`。
- 收尾必须 `git status --porcelain` 自证白名单外为空。

### 10.3 CI 隔离（强制）

产品 CI 只由 `push: tags: v*` 触发；官网 CI 只由 `workflow_dispatch` 与
`push: branches:[main] paths:[website/**]` 触发，**互不触发**。
改动该 workflow 后必须自证 `grep -nE "tags:|'v\*'" .github/workflows/website-deploy.yml` **无输出**。

### 10.4 门禁即判据

官网更新完成的唯一标准是 `scripts/check_website_sync.py` **退出码 0**
（含其 `--self-test` 反向验证）；命令清单、①~⑬ 判据含义、内容真身映射表、
发布与回验步骤、部署约定，**全部见 website 技能**，本节不重复。

> **发布前必须先发产品**：官网下载链接指向 GitHub Release 资产，
> Release 未就绪时官网链接是死链。顺序与回验步骤见技能「发布时序」。
