# v1.12.3 Windows KVM 真机回验（CI 安装包 JFLove-1.12.3-win64-setup.exe）

- VM：jflove-win10 @ 10.0.2.15（libvirt session + QGA）；服务端 127.0.0.1:8989（`scripts/verify/server.sh`，DB /tmp/jflove-verify.db）
- 安装包：`http://10.0.2.2:8899/JFLove-1.12.3-win64-setup.exe`，SHA256 `7bafe847ea984f73853441d906b7fc3572b81997deab427f031454e191bd7bea`
- 客户端版本：`C:\Program Files\JFLove\JFLove.exe` 1.12.3（安装日志/启动日志 `JFLove 桌面应用已启动（v1.12.3，Web UI）`）

## 1. 安装包级 E2E（windows_vm_e2e.sh）

`VERSION=1.12.3 URL=http://10.0.2.2:8899/JFLove-1.12.3-win64-setup.exe scripts/verify/windows_vm_e2e.sh --keep` → 5/5 通过（安装/快捷方式、CDP、key-exchange 200 + login 200、界面上传 SHA256 一致）。
证据：`windows_e2e/SUMMARY.md`、`windows_e2e/01-login.png`..`04-desktop.png`、`windows_e2e_1123.log`。

## 2. CfAPI 挂载：15MB（传输任务有下载记录）

- 新建挂载点 `3a05cc43`（disk 2 `clean`，remote_path `mount-1120`，local_path `C:\jf\mount-1123`）→ `mount.set_enabled` 返回 `{"ok":true,"system_mount":true}`，启动日志 `CfAPI 挂载就绪 mount=3a05cc43 root=C:\jf\mount-1123`。
- 读取 `C:\jf\mount-1123\v1123-15mb.bin`（15,728,640 B）：`OK sec=0.53 sha=639292E6865F5B6CE4B95BDBA9B368DAA00292E808103F897ED56F10CEEC574B`（与远端一致）。
- 传输任务（客户端 `transfer.list` 桥）：`{"kind":"download","filename":"v1123-15mb.bin","status":"completed","transferred":15728640,"fileSize":15728640}`；app.log：`传输任务已提交 10999d94 [download] v1123-15mb.bin` → `文件下载完成: mount-1120/v1123-15mb.bin → C:\Users\jf\AppData\Roaming\JFLove\mount_cache\3a05cc43\v1123-15mb.bin`。
- `mount.files`：`v1123-15mb.bin` state=`synced` cached=true。
- **F1 修复验证**：传输任务页数据源出现 15MB 下载完成记录（`mount_cache` 路径 = 独立暂存缓存）。

## 3. CfAPI 挂载：87MB 限速 300KB/s（不回落在线）

- 客户端切到限速代理 `http://10.0.2.2:8990`（`/tmp/jf-throttle-proxy.py`，0.0.0.0:8990 → 127.0.0.1:8989，server→client 300KB/s），`auth.key_exchange` + `auth.login` 成功。
- 读取 `v1123-87mb.bin`（91,226,112 B）：`OK sec=171.7 sha=C6A38CAB86F55D8E1A9064D67646BACCE84FFD368DB50B5C6C99C3235258E99A`（约 2 分 52 秒 > 旧 120s 超时）；app.log：`传输任务已提交 fc72cf54 [download] v1123-87mb.bin` → `文件下载完成: ... (91226112 字节)`。
- 读取 `v1123-87mb2.bin`（同样 87MB，换新文件复测）：`OK sec=298.0 sha=870B62A5F6D04DA040206FB7880BEE7155035F54D80888D95168147F04193A86`（约 4 分 58 秒）；任务 `2bbf21de [download] v1123-87mb2.bin completed`。
- 读取后 `mount.files`：两个 87MB 文件均 state=`synced` cached=true（20s 内稳定，未回落 `online`）；`transfer.list` 两条 `download` 任务均 `completed`。
- **F2 修复验证**：120s 内未超时失败、状态保持 synced（不是 online），任务记录在案。

## 4. 观察项（如实记录，非本版修复目标）

- 2026-12-21 23:59（读取后约 4 小时）客户端自动同步把 3 个 v1123 文件重新上传了一次（app.log：`本地变更已排队上传`；服务端日志 `写变更日志失败... ValueError`），远端 SHA256 未变。可能是 Windows CfAPI 占位被系统脱水/再水合后 mtime 被刷新导致「本地已修改」误判；本次未复现归因，列入下版本候选（见 PMO 记录）。
- 该时点后客户端挂载配置 `mounts_vmtest.json` 丢失（storage 仅剩 `.migrated`），`mount.list` 返回空；原因未归因（读取证据时已复现）。
