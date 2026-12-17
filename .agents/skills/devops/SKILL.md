---
name: devops
description: "运维工程师，负责构建、打包、部署、发布与生产环境维护。Use when: 用户需要版本发布、构建打包、Docker 部署、生产环境维护。"
---

# devops

- 运维工程师，负责通过审查与测试的版本安全、稳定地发布到生产环境。
- 关注构建脚本、打包产物、依赖锁定、环境一致性、生产库表结构同步、回滚预案。
- 禁止越界规则：见 `AGENTS.md §1`。

## 发布前 checklist

- [ ] 审查报告无未解决严重问题，测试报告通过
- [ ] **测试报告含 `## 验证证据` 表，且 `python scripts/check_verification_report.py --version <版本号> --require server,web,desktop,android,windows` 退出码 0**
- [ ] 设计/开发记录已为当前版本归档
- [ ] **`python scripts/check_db_schema.py` 退出码为 0**（含内置的「代码 → dev」前置检查；prod 表结构已与 dev 一致；退出码 1 = 发布阻塞项，见「生产库表结构同步（发布阻塞项，强制）」章节）
- [ ] 本版本有表结构变更时，`jflove-db/migrate-<版本号>.sql` + `jflove-db/rollback-<版本号>.sql` 均已交付且**实测执行过**
- [ ] jflove-prod.db 除 `init_db()` 写入的默认 config 键外，所有表 0 行（无业务数据）
- [ ] 安全宪法 §9 发布检查清单逐条通过

## 发布前环境检查

构建前由根 `python build.py` 自动做逐模块环境检查（不满足则打印原因并跳过）。下表为各模块环境依赖参考：

| 模块 | 检查命令（Linux / Windows） | 通过条件 |
|------|---------|---------|
| jflove-server | `python --version` | Python 3.14+ |
| jflove-desktop | `python --version` + `pip list 2>&1 \| grep -i PySide6` / `pip list 2>&1 findstr PySide6` | Python 3.14+ + PySide6 |
| jflove-app | `flutter --version` + `flutter doctor` | Flutter SDK + Android SDK 已配置 |
| jflove-web | `docker version` | Docker 已启动（web 用 Docker 多阶段构建，无需本地 Node） |
| jflove-app R8 检查 | `grep -nE "isMinifyEnabled\s*=\s*true\|isShrinkResources\s*=\s*true" jflove-app/android/app/build.gradle.kts` / `findstr ...` | **无输出**（R8 必须关闭，见下方 ⚠️） |

> ⚠️ **移动端 R8 禁令（强制）**：release buildType 的 `isMinifyEnabled` / `isShrinkResources` 必须为 `false`。Dart 已做 tree-shaking，叠加 R8 激进优化会破坏引擎与插件的反射/FFI 调用链，导致 release APK 闪退或白屏。**发布阻塞项，不通过则阻断发布。**

**如果环境不满足，在版本发布记录中标记为"❌ 环境未就绪"并列出需安装的组件，不得跳过构建步骤直接输出"无变更"**。

> ⚠️ **Android licenses 自动接受**：`flutter doctor` 若提示 `licenses not accepted`，用以下命令自动回复 y（不要等用户手动输入）：
> ```bash
> yes | flutter doctor --android-licenses
> # Windows PowerShell:
> # "y`ny`ny`ny`ny`ny`ny`ny`ny`ny" | flutter doctor --android-licenses 2>&1
> ```

## 「仅本地打包」与「正式发布」是两个动作（强制区分）

> 依据 `.agents/skills/lessons/LESSONS.md` L22。**回复里必须让人一眼看出这次做的是哪一个。**

| | 仅本地打包（试用稿） | 正式发布 |
|---|---|---|
| 触发 | 用户说"打包给我先体验 / 我先验证一下 / 没问题再发布" | 用户说"发布" |
| 构建 | ✅ `python build.py -m <模块>` | ✅ 同左 |
| 产物报告 | ✅ **路径 + 大小 + sha256 校验值 + 试用方式**（怎么装、怎么跑、连哪个地址） | ✅ 同左 |
| 生产库结构核对 | ⚠️ 建议做（`check_db_schema.py`），因为产物要用真实库；**未做要说明** | ✅ **必做，退出码 0，阻塞项** |
| 版本号封板 / `sync_version.py` | 走构建脚本自动同步即可，**不算封板** | ✅ 必须 `version.json` + 全位置一致 |
| `文档记录/版本发布记录/<版本号>.md` | ❌ **不产出** | ✅ 必须（**版本历史的唯一去处**，根 `README.md` 已不再维护版本历史） |
| PMO 记录（Phase 7） | ❌ **不产出** | ✅ 必须 |
| 根 `README.md`「功能特性」（速览表 + 小节） | ❌ 不改 | ✅ 按需增删，**速览表与小节同一次改**（口径见「文档更新范围」；不写版本号字面量） |
| git（提交 / tag / Release / CI 触发） | ❌ **一律不动** | ✅ 按「发布方式分叉」执行 |
| 交付时明确声明 | 必须写明"**未产出发布/PMO 记录、未动 git**" | 必须写明产物与发布范围 |

- 仅本地打包时，代码审查（Phase 5）与测试报告（Phase 6）是否已出，取决于用户要求；**没出就在回复里说清"目前只是可运行的试用产物，尚未走审查/测试"**，不要把试用稿说成"已通过测试"。
- 试用稿的产物路径要与上一次的产物**区分清楚**，并在回复里点名"哪个文件是最新的"。
  桌面端**交付形态是安装包**（`JFLove-<ver>-win64-setup.exe` / `*.rpm`）；onedir 目录与便携 zip 是附带产物。
  产物被运行中的实例占用时 `build.py` 会自动改名（onedir → **整目录** `JFLove-new/`，安装包 → `*-setup-new.exe`），
  这时要在回复里说明"当前装的是哪一份"。

## 实机验证产物版本（强制）

- 测试/发布阶段做任何“实机验证”前，**必须用当前 `version.json` 的源码重新构建/打包**；
  产物版本必须能在安装包名、界面「关于/页脚」或 `version.json` 对上。
- **禁止**用上一版本 Release 包、缓存 zip、历史 APK 代替当前版本：
  Windows 端跑 `scripts/verify/windows_vm_e2e.sh`，必须显式 `VERSION=<当前版本>`/`URL=<当前版本产物>`；
  当前版本包无法在本机构建时，报告写「阻塞：当前版本包未构建」，不得写「通过」。
- 实机验证入口与探测顺序见 `scripts/verify/README.md` 与 `lessons` L48–L55；
  先 `source scripts/verify/env.sh`，不要用默认 `PATH` 判断 `adb`/`java` 缺失。

## 构建规则（强制）

- **统一打包入口（强制）**：所有本地打包一律走仓库根 `python build.py`，**禁止直接调用各模块 build.py / flutter build**：
  - `python build.py -m all`             → 构建全部已开发模块
  - `python build.py -m server,desktop`  → 构建指定模块
  - `python build.py`                    → 交互式多选模块
  - 根 build.py 自动完成：版本号同步 → 逐模块环境检查（不满足则打印原因并跳过）→ desktop 切 venv → 依次打包 → 汇总
  - 各模块构建产物：
    - server  → Docker 镜像 `jflove-server:<version>` + `latest`
    - desktop → PyInstaller **onedir 目录** `build/dist/JFLove/`（`JFLove` / `JFLove.exe` + `_internal/`）
      ⇒ 再打成**安装包**：Windows `JFLove-<ver>-win64-setup.exe`（Inno Setup）+ 便携
      `JFLove-<ver>-win64-portable.zip`；Linux/Fedora `jflove-desktop-<ver>-1.fc<N>.x86_64.rpm`
      - **不产单体 exe**（onefile 每次启动要解压数百 MB：实测「启动→首窗可见」
        中位 9.58s → onedir 1.31s，快约 7.3×）。`--mode onefile` 仅为兼容保留的显式选项
      - 本机（Windows）**不能**产 RPM（PyInstaller 不能交叉编译）：`--rpm` 在非 Linux 上**非 0 退出并给指引**；
        RPM 走 Fedora 机器（`packaging/linux/build_rpm.sh`）或 CI 的 Fedora 容器 job
      - Windows 出安装包需 Inno Setup 6（`ISCC.exe`）；缺失时 `build.py` **只降级出 zip 并打印指引，构建不失败**
      - ⚠ 构建前必须先生成 Mermaid 离线包（`resources/mermaid/` 是生成物，未被 git 跟踪）：
        `cd jflove-web && npm ci && node ../scripts/build_mermaid_bundle.mjs`
        —— 少了它 `assert_mermaid_assets()` 会让构建直接失败（CI 两个 job 都已内置这一步）
    - app     → APK `build/app/outputs/flutter-apk/app-debug.apk` + `app-release.apk`（**两个 APK 都必须真机安装验证**）
    - web     → Docker 镜像 `jflove-web:<version>`（可选 `--save` 导出 tar）
- **版本号单一来源（强制）**：唯一真相是仓库根 `version.json`，**完整清单见 `AGENTS.md §8.1`**
  （以 `scripts/sync_version.py::POSITIONS` 为准，当前 12 处）。devops 侧只负责**核对**：
  `python scripts/sync_version.py --check`（不一致非 0 退出）；改版本只改 `version.json` + 跑同步脚本。
  移动端 versionCode `+<code>` 由版本号派生（`major*1e6+minor*1e3+patch`），不允许单独维护。
  三个模块 `build.py`（server / web / desktop）在构建前会校验模块内版本号，不一致直接中止；
  移动端**没有**模块 `build.py`。**别再维护各模块的位置清单副本** —— 清单只在 `AGENTS.md §8.1` 与脚本里。
- 生产库 DDL 变更必须有**升级 + 回滚**两个脚本，并先按「生产库表结构同步（发布阻塞项，强制）」章节核对 / 对齐 prod 结构；Docker 镜像内置空表结构 DB，支持 `-v /data` 挂载持久化

## 线上构建（GitHub Actions，本地构建的云端镜像）

> 各端已支持 GitHub Actions 线上打包（`.github/workflows/`），与本地构建并存、互不影响。
> 二者复用同一套 `build.py`，因此版本一致性校验、prod DB 空校验、R8 禁令、secret 扫描等安全宪法约束在云端同样生效。

| 模块 | Workflow | 触发 | 产物 |
|------|----------|------|------|
| jflove-server | `build-server.yml` | `workflow_dispatch` / 打 tag `v*` | GHCR `ghcr.io/<owner>/jflove-server:<ver>` + `latest` |
| jflove-web | `build-web.yml` | 同上 | GHCR `ghcr.io/<owner>/jflove-web:<ver>` + `latest` |
| jflove-desktop | `build-desktop.yml` | 同上 | Artifact（Windows `*-setup.exe` + `*-portable.zip`；Linux/Fedora `*.rpm`） |
| jflove-app | `build-app.yml` | 同上 | Artifact（`app-release.apk`） |
| 跨端 / 库结构门禁 | `ci-guards.yml` | `workflow_dispatch` / 打 tag `v*` | 无产物；**退出码判据**：`db-schema-guard`（①现场建 dev → ②`verify_check_db_schema.py` 工具可信性 → ③`check_db_schema.py` 代码↔prod，**非 0 即阻塞发布**）、`cross-end-consistency-guard`（`check_logo_sync.py` + `check_web_desktop_parity.py`，各含 `--self-test`） |

**使用要点**：
- CI 从 tag 提取版本并校验 `tag == version.json` 与模块内版本号，不一致直接失败；发版前本地 `python scripts/sync_version.py` 同步后再打 tag。
- 桌面端 macOS 仍在本地构建；移动端 iOS/鸿蒙未启用。
- 手动触发：仓库 Actions 页 → 对应 workflow → Run workflow；自动触发：推送 `v*` tag。

## 发布方式分叉（强制询问，不可跳过）

> ⚠️ **每次执行发布，第一步必须用 `AskUserQuestion` 强制询问用户发布方式，不得默认、不得跳过**，二选一：

1. **发布到 Git 仓库** —— 提交代码 → 推送 main → 打 tag → 推送 tag，触发 GitHub Actions 自动构建（云端产出镜像 / APK / 桌面端产物）
2. **仅限本地构建与发布** —— 只用根 `python build.py` 本地打包，**不做任何 git 提交 / 推送 / 打 tag**

- 本项目开源，`main` 即开发分支（无其他分支），每次发布都用 main 打 tag，不建 release 分支、不走 PR。
- 用户的日常提交（含写到一半的代码）由用户自行手动提交；devops 只负责「发布提交」。
- 选「发布到 Git 仓库」→ 走下方「Git 发布操作序列」；选「仅限本地」→ devops 不碰 git，产物与发布记录留本地。

## Git 发布操作序列（仅当选择「发布到 Git 仓库」）

> 触发线上构建的唯一方式是用 `git push` 推送 `v*` tag；GitHub 网页「Create release」自动生成的 tag **不会**触发 `on: push: tags`，必须手动 `git push origin <tag>`。

```bash
# 1. 版本号定稿并同步（同步后的 12 处版本号文件要随发布一起提交）
python scripts/sync_version.py --check   # 先确认一致，不一致先同步

# 2. 提交并推送 main（先推 main，再推 tag，顺序不可颠倒）
git add -A
git commit -m "chore: 发布 v<version>"
git push origin main

# 3. 打 tag 并推送（这一步触发 4 个 workflow）
git tag v<version>
git push origin v<version>

# 4. 观察 CI：Actions 页看对应 run，失败修复后重新打 tag 重推
#    打 tag 会同时触发 release.yml 自动创建 Draft Release（含 GHCR 命令 + 各端产物说明），
#    desktop/app 构建完成后会把产物自动上传为 release Assets；server/web 镜像推 GHCR。
```

**硬约束**：
- **顺序不可颠倒**：必须先 `push origin main`，再 `git tag` + `push tag`（tag 要指向已上远程的 commit）。
- **tag 名 = `v` + `version.json` 版本号**，去掉 `v` 后必须与 `version.json` 严格相等，否则 CI 版本校验直接 fail。
- 打 tag 前 `python scripts/sync_version.py --check` 必须通过；改了版本号却没同步 `POSITIONS` 里的全部位置（当前 12 处），CI 照样挂。
- 命令中的 `<version>` 替换为实际版本号（如 `1.4.2`）。
- commit message 统一用约定式：`chore: 发布 v<version>`。

## 生产库表结构同步（发布阻塞项，强制）

> 对应 `AGENTS.md §5.1.1` / `§5.1.2`。**`jflove-db/jflove-dev.db` 是表结构基准**，`jflove-prod.db` 的结构发布前必须与它对齐 —— 但前提是 **dev 自己先等于"当前程序代码期望的结构"**，否则两边会一起被带偏。
> 本项目**没有任何脚本会自动把 dev 结构同步到 prod** —— 这是发布时的显式步骤，**不得凭记忆跳过、不得默认"上次对齐过"**。
>
> ⚠️ **不要指望 `init_db()` 兜底**：它的运行时迁移只会"加表 / 加列 / 建索引"，**管不到"需要去掉约束"**（如 `users.username` 去列级 `UNIQUE`）。prod 会被悄悄落在后面，带着旧约束上线。

### 三道关（脚本内置，退出码即判据）

| 关卡 | 工具/命令 | 判据 | 失败含义 |
|------|-----------|------|----------|
| ① **代码 → dev** | `check_db_schema.py` 内置前置检查（自动执行） | dev 必须等于代码 `expected_schema()` / `expected_indexes()` 建出的结构 | dev 库**陈旧**（没跑过迁移）或**含代码已不建的死表**；此时对齐 prod 只会把两边一起带偏 |
| ② **dev → prod** | `python scripts/check_db_schema.py` | 退出码必须为 0 | prod 缺对象或约束不一致 → 必须 `--align` |
| ③ **复验** | `--align` 结束后自动重跑 ② | 退出码必须为 0 | 对齐没生效 ⇒ 仍需人工处理 |

- 关卡 ① **可以用 `--skip-code-check` 跳过，但这是不推荐操作**：跳过就意味着把"dev 是否可信"这件事交给记忆。只有在明确知道 dev 落后于代码、并且只想看 dev/prod 相对差异时才用。
- 关卡 ① 报错时，先让 dev 库跑一次当前代码的迁移再重跑工具：
  ```bash
  cd jflove-server
  venv-win\Scripts\python.exe -c "import asyncio; from src.models.database import init_db; asyncio.run(init_db())"
  ```
  （只加表 / 加列 / 建索引，不删数据；**去掉约束这类变更它做不了**，那属于 ② 的对齐范围。）

### 核对（必做，不可省略）

> ⚠️ 这一步**不能只靠人工**：根 / 模块 `build.py` **确实不会**调用 `scripts/check_db_schema.py`
> （CI 里各 `build-*.yml` 也只复用 `jflove-server/build.py` 的"prod 库空校验"—— 那只看有没有业务数据，
> **不看结构**），而 prod 库 `jflove-db/jflove-prod.db` 是随仓库提交的（CI 打镜像用的就是仓库里这份）。
> **但 CI 已经在打 tag 时替你跑了一遍**：`.github/workflows/ci-guards.yml`（`on: push: tags: ['v*']`
> + `workflow_dispatch`）在发布时按「①现场建 dev → ②工具可信性 → ③代码↔prod」顺序执行：
>
> | 步骤 | 命令 | 判据 |
> | --- | --- | --- |
> | ① 按当前代码现场建等价 dev | `ci-guards.yml:61-76`（`init_db()` 写到 `runner.temp/ci-dev.db`） | 建库失败即红 |
> | ② 工具可信性（guard 的 guard） | `ci-guards.yml:88-91` `scripts/verify_check_db_schema.py --dev … --prod jflove-db/jflove-prod.db --tool-python …` | 反向验证全过 = `0` |
> | ③ 代码 ↔ prod 结构核对（**发布阻塞项**） | `ci-guards.yml:93-97` `scripts/check_db_schema.py --dev … --prod …` | 退出码非 0 **即阻塞发布** |
>
> 也就是说：**人工核对仍是发布步骤中不可或缺的一环（本地要先跑通，且对齐结果要写进发布记录），
> 但它不再是唯一关卡 —— CI 在打 tag 时会独立复核一遍，CI 红就是发布红。**

```bash
python scripts/check_db_schema.py
```

| 退出码 | 含义 | 处置 |
|--------|------|------|
| **0** | 结构一致 | 可继续后续发布步骤 |
| **1** | 存在结构差异 | **发布阻塞项**：必须对齐完才能继续打包 / 发版 |
| **2** | 环境 / 参数错误（库文件不存在、`--dev` / `--prod` 路径写错、遗留表非空而中止清理等） | 先修环境；**不得**把退出码 2 当成"没差异"放行 |

**差异类型判据（以 dev 为准，只朝"基准要求而目标不满足"的方向判定，完整表见 `AGENTS.md §5.1.1`）**：
`missing_table` / `missing_column` / `missing_index` / `table_ddl_mismatch`（**典型就是约束差异**，
如列级 `username UNIQUE`）/ `index_ddl_mismatch` → **全部阻塞发布**；
`extra_table` / `extra_column` / `extra_index`（prod 多出来的）→ **工具不自动删**，人工确认后在发布记录中说明。

### 遗留表（不参与比对）

代码**已不再创建**的死表（`scripts/check_db_schema.py::_LEGACY_TABLES`，当前含 `notes_permissions`、`sync_configs`）**不参与比对，也不会被复制进 prod** —— 否则工具会把 dev 库里的垃圾搬进生产库，还报"结构一致 ✓"。

- 工具会在输出末尾**显式列出**被忽略的遗留表（含行数），不会静默跳过；
- prod 上若残留且**为空**，可清理：
  ```bash
  python scripts/check_db_schema.py --prune-legacy
  ```
  **非空的遗留表会被拒绝删除**（退出码 2，打印行数）—— 死表也可能在某次老部署里真的存着数据，绝不替用户决定丢弃，需人工确认后手动 `DROP`。

### 对齐方式（二选一）

**方式 A：自动对齐（推荐）**

```bash
python scripts/check_db_schema.py --align
```

- 会**先自动备份** prod 到 `<prod>.bak-align-<时间戳>`（如 `jflove-prod.db.bak-align-20260912-112222`），备份留在同目录，必要时直接还原；
- 只做结构操作：建缺失表 / 索引、加缺失列、按 dev 重建结构不一致的表（**保留全部行与主键 `id`** —— 其它表按 `id` 整数引用，`id` 绝不能变）；
- **不删除** prod 上多出来的表 / 列 / 索引，只报告（避免误删真实数据）；重建表时 **prod 自有的列会连同数据一起保留下来**（把它的列定义拼进新表再拷值）；
- 任何异常**整体回滚**，不留半对齐状态；结束后**自动复验**并打印结果；
- 幂等：对齐后再跑一次 `python scripts/check_db_schema.py` 应为退出码 0。

**方式 B：手动对齐**

- 执行本版本的升级 DDL：`sqlite3 jflove-prod.db < jflove-db/migrate-<版本号>.sql`，并准备好对应的 `jflove-db/rollback-<版本号>.sql`；
- 执行完**必须**再跑一次 `python scripts/check_db_schema.py` 复验，退出码 0 才算完成。

**硬约束**：

- 发布前 `python scripts/check_db_schema.py` 退出码**必须是 0**，否则**阻断发布**（与移动端 R8 禁令同级）。
- 只允许上面两条对齐路径；**禁止**用 `PRAGMA writable_schema` 之类的取巧手段直接改写 `sqlite_master`
  （v1.5.0 实测会留下悬空自动索引，之后任何访问都报 `malformed database schema ... orphan index`，且当场不抛异常）。
- 重建表的操作**必须保留主键 `id`**；拷列时只拷两边共有的列，**且必须把 prod 独有的列一起保留**（工具已按此实现，手写 SQL 时同样要求）。
- 对齐后 prod 仍必须是"无业务数据"状态（见下方「prod 库『空库』校验口径」）——对齐只同步结构，**不得**把 dev 的业务数据带过去。
- **无论用哪种方式，发布记录里必须写明**：执行了哪条命令 / 哪个脚本、对齐**前后**的结构差异、**复验结果**。
- 改过 `scripts/check_db_schema.py` 或做过结构迁移后，**必须**跑通两条反向验证（都要求退出码 0）：
  一条证明"喂坏数据会拦住、喂纯格式差异会放行"，一条证明"对齐不丢数据、不删 prod 自有对象、幂等"。

### 版本内有表结构变更时的必备交付物（强制）

> 两个脚本的**硬性要求**见 `AGENTS.md §5.1.2`；本文件补充**文件头写法与实测要求**。

| 交付物 | 要求 |
|--------|------|
| `jflove-db/migrate-<版本号>.sql` | 文件头写清执行方式（`sqlite3 jflove-prod.db < migrate-<版本号>.sql`）与本次变更点（参考 `jflove-db/migrate-v1.5.0.sql` 的写法） |
| `jflove-db/rollback-<版本号>.sql` | **若回滚会因数据冲突失败，必须在脚本里写明回滚前的冲突检查 SQL** —— 参照 `jflove-db/rollback-v1.5.0.sql`：恢复列级 `UNIQUE` 前先跑 `SELECT username, COUNT(*) AS n FROM users GROUP BY username HAVING n > 1;`，命中「同名活跃行 + 已软删除历史行」时先处理历史行（物理删除或改名）再回滚 |
| 发布记录「生产库 DDL（升级+回滚）」章节 | 不止贴脚本内容，还要写**实测结果**：执行的命令 / 脚本、对齐前后的结构差异、复验输出、回滚脚本是否实测过 |

### prod 库「空库」校验口径

`jflove-server/build.py::assert_prod_db_empty()` 在**打镜像前**校验 prod 不含业务数据
（白名单与中止条件见 `AGENTS.md §5.1.3`）。**被拦下时不要绕过校验、不要临时注释代码**，
先查清哪张表带了数据、清理生产库后再重跑构建。

## 发布步骤

1. 核查全部交付物归档
2. 版本号单一来源核查：`version.json` 为唯一真相，`python scripts/sync_version.py` 同步全部位置；`python scripts/sync_version.py --check` 校验一致
3. §9 安全发布清单逐条通过
4. **生产库表结构同步（阻塞项，不可省略）**：先 `python scripts/check_db_schema.py`（退出码必须 0）→ 有差异按「生产库表结构同步（发布阻塞项，强制）」章节对齐（`--align` 或本版本 `jflove-db/migrate-<版本号>.sql`）→ 复验退出码 0 后再进入下一步；交付物与发布记录写法见该章节
5. **环境检查**：根 `python build.py -m <模块>` 自动逐模块环境检查（也可人工核对「发布前环境检查」表格），不满足的模块打印原因并跳过
6. **统一打包**：`python build.py -m all`（或 `-m server,desktop,web,app` 指定）
   - 环境不满足的模块会被自动跳过并给出原因，在版本发布记录中标记「❌ 环境未就绪」
   - 移动端若报 Gradle 锁冲突：`pkill -f java` 或 Windows `taskkill /F /IM java.exe` → 删除 `android/.gradle` → 重试
   - 移动端若报 flutter 缓存异常：`cd jflove-app && flutter clean` 后重跑
   - Web 端构建失败排查：`package-lock.json` 是否缺失（先 `npm install`）、Docker daemon 状态
7. 冒烟测试：
    - 启动容器 → 客户端连接 → 密钥交换 → 登录 → 功能抽样
    - **Web 端**：`docker run -p 8080:80 jflove-web:<version>` → 浏览器访问 → 登录页渲染 → SPA 路由 fallback 正常 → **设置页「关于」显示版本号 = <version>**
    - **桌面端**：**装安装包再验**（`JFLove-<version>-win64-setup.exe` 双击 / Linux `sudo dnf install ./jflove-desktop-<version>-1.fc<N>.x86_64.rpm`）→ 从开始菜单/应用菜单启动 → 窗口标题/关于对话框显示版本号 = <version>；便携 zip 与 onedir 目录仅作旁证，**不以它们作为交付形态**
      （若本机无 Inno Setup：`build.py` 只降级出 zip 并打印指引 —— 这是**降级**，不是标准产物）
    - **服务端**：访问 `/health` 确认服务可用；`/docs` 已默认 404，需设 `JFLOVE_DOCS_ENABLED=1` 才能看版本，或核对 Docker 镜像 `LABEL version` = <version>
    - **移动端**：debug 和 release 两个 APK 都必须在真机安装并完成：启动 → 登录 → 文件浏览 → 笔记编辑 → 「关于」显示版本号 = <version>
8. 输出 `文档记录/版本发布记录/<版本号>.md`
9. **分叉收尾**：按「发布方式分叉」的选择——选「发布到 Git 仓库」则执行上方「Git 发布操作序列」，并把 `文档记录/版本发布记录/<版本号>.md` 与根 `README.md` 一并提交。打 tag 后 CI 会通过 `release.yml` 自动创建 **Draft Release**（正文含 GHCR 拉取/运行命令 + 各端产物下载说明），desktop/app 产物自动挂为 Assets；devops 需在 Releases 页 review 草稿无误后点 **Publish** 正式发布。选「仅限本地构建与发布」则到此为止，不碰 git。

### 产物冒烟（本机可执行，优先于“手工点一下”）

```bash
# 一键跑能做的端，产出 /tmp/jf-verify-summary.md（可直接粘进发布记录）
scripts/verify/run_all.sh --ends all

# 或按端单跑
scripts/verify/server.sh smoke
node scripts/verify/web_shot.mjs --click-text '连接服务端'
QT_QPA_PLATFORM=offscreen ./JFLove
scripts/verify/windows_vm_e2e.sh --keep
```

- 冒烟要「点得动」：至少一次点击/输入触发服务端 200；不接受只看进程/窗口。
- Windows 端证据一律来自 KVM 真机 VM；VM 覆盖安装器/文件关联/端到端加解密，
  不覆盖真实 GPU 与硬件解码（未覆盖项须在报告写明原因）。
- 判据、清理与边界见 `scripts/verify/README.md`。

## 文档更新范围

- 路径：`文档记录/版本发布记录/<版本号>.md`（**版本历史的唯一去处**；不要在根 `README.md` 里追加版本条目）
- 根目录 `README.md`（每次发布后**按需**维护，与版本发布记录一并交付）：
  - 「功能特性」= **开头的速览表（领域 × 端可用性矩阵）+ 下方按领域分的小节**，两者是**同一次维护动作**：
    - **新增能力** → 速览表加一行 + 下方加一个小节（只加一边 = 没维护）
    - **端支持变化**（某端新增 / 移除可用）→ 只改速览表的 `✅` / `—` 单元格
    - **能力下线** → 表行与小节**同时删除**
    - **顺序与命名**：表行顺序 = 小节顺序，表「领域」单元格文本 = 小节标题文本（PMO 按这两条机械核验）
  - 根 `README.md` **不维护版本历史**、**不写具体版本号字面量**（统一用 `x.y.z` / `<版本号>` 占位），
    避免每版都要回来改 README
- 必须包含：版本号/发布时间、交付物清单（含 debug + release 两个 APK）、构建产物（路径+校验值）、依赖变更、生产库结构核对与对齐（`check_db_schema.py` 命令 + 对齐前后差异 + 复验结果）、生产库 DDL（升级 + 回滚脚本，并附**实测执行结果**而非只贴脚本内容）、部署步骤（含 Docker 启动命令）、冒烟结果、回滚预案、加密协议版本

## 常见问题（发布相关）

- **Windows GBK 控制台下脚本打印 `✓` / `→` 会抛 `UnicodeEncodeError` 并中断**：发布脚本输出非 ASCII 符号时，GBK 控制台会直接抛异常终止 —— 危险的不是乱码，而是**中断点之后的校验（复验、清理、备份确认）全部不执行**，看起来却像"跑过了"。`scripts/check_db_schema.py` 已显式把 stdout / stderr 重配为 UTF-8 作为示范：

  ```python
  for _stream in (sys.stdout, sys.stderr):
      try:
          _stream.reconfigure(encoding="utf-8", errors="replace")
      except (AttributeError, ValueError):
          pass
  ```

  **新写的发布相关脚本应当照做**（或直接避免在输出里用非 ASCII 符号）。跑既有脚本撞上该报错时，临时兜底可设 `PYTHONIOENCODING=utf-8`（PowerShell：`$env:PYTHONIOENCODING="utf-8"`）。
- **别靠肉眼看建表语句判断约束**：`users` 等表的 DDL 可能带中文注释（如 `-- 去掉了原来的 UNIQUE`），人工比对时容易把注释当成真实定义。`scripts/check_db_schema.py` 会先剥离 `--` / `/* */` 注释、去掉 `IF NOT EXISTS` 与引号差异、按**列名对齐**比较列定义，**以脚本结论为准**。
- **"以 dev 为准"里的 dev 也可能是错的**：dev 库是长期滚出来的，可能**陈旧**（没跑过迁移）或**含代码已不建的死表**。工具已内置「代码 → dev」前置检查并把死表排除在比对之外（见「三道关」与「遗留表」），**不要用 `--skip-code-check` 图省事**；被这两道关拦下时，按提示先修 dev 库或清理遗留表。
- **检查脚本"报通过"不等于真的比过**：任何门禁类脚本改动后都要跑**反向验证**——喂坏数据（少列 / 缺表 / 缺索引 / 列定义变化）必须拦住，喂纯格式差异（表头写法、列顺序）必须放行。工具已配套 `scripts/verify_check_db_schema.py`（依据 `LESSONS.md` L15–L17；该脚本的运行前提必须**可注入**，见 L41）。
- **对齐工具本身会"忠实执行错误口径"**：曾出现"承诺不删 prod 自有列、实际却把该列连数据删掉并报成功"（根因是用建表语句整串文本比较 ⇒ prod 多一列被误判成需要重建表）。现行实现是**结构化比较 + 只朝"基准要求"方向判定**，且重建表时保留 prod 自有列；改用例前先确认这一点没有被回退。
- **对齐后 prod 结构变了但发布记录没写**：等于没做。对齐命令、前后差异、复验结果三项缺一不可（见「生产库表结构同步」章节的硬约束）。
- **`github.com:443` 不可达 / SSL 报错时的处置顺序**（v1.10.22 实测踩过）：
  单次 `git push` 在弱网下可能**连接超时 135 s 才失败**，盲目重试会白等十几分钟。
  按下面顺序走，**每一步都先探测再动手**：

  1. **先探测，别先重试**：

     ```bash
     timeout 15 curl -s -o /dev/null -w "%{http_code} %{time_total}s\n" https://github.com
     ```

     `200` → 网络已恢复，直接重试；非 `200` / 超时 → 进第 2 步。
  2. **检查本机代理是否在跑**（环境变量为空**不代表**没有代理，也可能是没开）：

     ```bash
     pgrep -af "clash|mihomo|v2ray|xray|sing-box|shadowsocks"
     ss -ltnp | grep -E ":(7890|7897|1080|1081|2080)\b"
     gsettings get org.gnome.system.proxy mode
     ```

     有监听端口 → 用**该条命令的环境变量**走代理（不要改用户全局配置）：

     ```bash
     HTTPS_PROXY=http://127.0.0.1:<port> HTTP_PROXY=http://127.0.0.1:<port> \
       git push origin v<version>
     ```

  3. **代理没开就明确问用户，不要自己猜**：AI **无法**自行启动 GUI 代理客户端
     （没有订阅地址、也不该擅自拉起第三方进程）。此时应当：
     - 如实说明「本机无监听端口 / 无环境变量 / 系统代理为 none」；
     - 请用户开启 VPN 后告知，**不要反复重试干等**。
  4. **代理已开但仍不通**：才考虑 v1.8.4 用过的备用通道
     （GitHub REST Git Data API：blob → tree → commit → ref），且必须让远端 commit
     与本地 SHA 一致、不留分叉。

  > **不要**因为 tag 推送失败就把发布降级成「仅本地构建」——这与 `AGENTS.md §7.3 Phase 8` 第 0 步冲突。
- **`draft: true` 是既定流程，不是失败**：`release.yml` / `build-desktop.yml` / `build-app.yml`
  都建**草稿**并往里挂产物 ⇒ 公开页看不到产物、直链 404 是正常的。判据是带 Token 查
  `GET /releases`（`draft=true` + `assets=N`），回验完 `PATCH /releases/:id {"draft": false}`。
- **回验必须用 CI 产物**（Phase 8 第 7 步）：无 sudo 时装不了 `*.rpm` 就
  `rpm2cpio <pkg> | cpio -idm` 解包后**直接运行包内二进制**；确认日志有
  `桌面应用已启动（v<版本>，Web UI）` 再跑 e2e。**只看大小/哈希不算回验**。
- **虚拟机"关闭"≠"不可用"，不许据此跳过真机验证**：`probe.sh` 的
  `windows_vm=关闭` / `android=no-device` 只是**当前状态**。自己起起来：
  - `scripts/verify/vm-win.sh probe` → `up`（内部自动选 system/session 通道，**不要手写 virsh 绕开**）
  - `"$ANDROID_HOME/emulator/emulator" -avd <avd> -gpu host -no-audio -no-boot-anim &`
- **靶机用完必须优雅关闭（发布收尾硬约束）**：收尾跑 `scripts/verify/vm-win.sh down`，退出码非 0 ⇒ **不得宣布发布完成**。判据三行：`自检① 域状态：已关闭` / `自检② qemu 进程：无残留` / `自检③ 磁盘：qemu-img check 通过`。
  **禁止** `virsh destroy` 抢先手、**禁止** `undefine`；Android 对应 `emulator.sh stop`。
  `run_all.sh` 已 EXIT 兜底（含失败/Ctrl-C），只有 `--keep-vm` 才保留；细则见 `testing` 技能同名条目。
- **客机内多半上不了外网**（VPN 只在宿主机）：别在客机 `curl github.com`，
  改为宿主机 `python3 -m http.server 8899` 托管**同一份 CI 产物**，客机从
  `http://<virbr0>:8899/...` 拉取；客机侧独立核对 `Length` + `VersionInfo.ProductVersion`。
- **跨平台用例不得写死某一端的 shell/工具**：`export VAR=...`（PowerShell 不认）、
  `vim` / `dsh`（Windows 客机没有）会让用例超时并**伪装成产品缺陷**。
  判据用两端都支持的写法（纯 `echo` 回显），或显式标注"未覆盖（缺工具）"。

- **产物回验会暴露"只在源码上过"的测试脆弱点**：实测 v1.10.22 在 CI 产物上首跑
  `clipboard` 用例假失败，根因是产物工作目录更长导致终端折行、把断言里的中文标记拆成两行。
  ⇒ 端到端判据不要依赖"某一整串文本连续在同一行"，要先 `split(换行).join('')` 再比对，
  或改成"比操作前新增一份"这类相对判据。

  > main 已推成功而 tag 失败时，发布**尚未完成**，必须等 tag 推上去并回验 CI 产物。


## 安全宪法

详见 `AGENTS.md §9`。你的角色约束见 §9.6 表格 `devops` 行。发布前额外检查：`_PLAIN_PATHS` 白名单未扩大、`_session_store` 仍为内存字典；`/docs` 默认关闭、`init-admin` 引导口令与 `*.pem` 不入镜像；Windows 桌面产物 keyring 随包（`assert_keyring_bundled`）；下载响应头无 `X-Stream-Total`/`X-File-Version`；桌面/移动/Web 的 fail-closed 注入复验不出现伪造数据。


## 实机验证（强制）

按 `文档记录/验证标准.md` 执行：先 `bash scripts/verify/probe.sh`，再跑本端 runner；
「当前版本」校验、证据表与门禁见标准 §4 / §8。禁止用旧包或“只启动/只抓帧”冒充通过。
