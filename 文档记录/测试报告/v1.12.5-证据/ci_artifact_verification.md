# v1.12.5 CI 产物回验记录（2026-12-30）

## 资产 SHA256（与 Release API digest 一致，本地 sha256sum 复核）
- JFLove-1.12.5-win64-setup.exe: 9c12f72b1473b912ad158e4fbacfb3bd2ec9150c9e8613a7eeaee89236cab92b
- JFLove-1.12.5-win64-portable.zip: 57df04c326700d9ab36b1cf8f6fdb556bc90a7c64f4f06deeaaa10982d4791ba
- jflove-desktop-1.12.5-1.fc43.x86_64.rpm: e3113876808efb3e479ae4c4fa32905ed2d377295295068b544a2ef92407b4f0
- app-release.apk: 7c0d197b2ccd3a20634468509b28d4a20231326641649aca77d7c9c603af3e71

## Windows（CI setup.exe）
- `VERSION=1.12.5 URL=http://10.0.2.2:8899/JFLove-1.12.5-win64-setup.exe scripts/verify/windows_vm_e2e.sh --keep` → exit 0；5/5 通过（静默安装 1.12.5 / 卸载项版本+快捷方式 / CDP 界面 / key-exchange 200 + login 200 进文件管理 / 上传 SHA256 8A3F4A36A896497D… 一致）。摘要：`windows_e2e/SUMMARY.md`，截图 `windows_e2e/01-login.png`、`02-main.png`、`03-uploaded.png`。
- 随后在 VM 保持运行期间与 CI Linux RPM 客户端做双向远程终端（均 vmtest 账号，本地验证服务端）：
  - Linux RPM 控制端 → Windows CI 主机：打开 JFTEST「已连接」，输入 `Write-Output CI_RPM_TO_WIN` 回显 80ms；关闭后审计 id=6 `ended_at` 有值；Linux 线程恒 1 host + 1 controller；Windows PowerShell 进程回收（仅剩查询用 PowerShell）。
  - Windows CI 控制端 → Linux RPM 主机：打开 fedora 出现 bash 提示符；`echo CI_WIN_TO_RPM` 回显 190ms；`seq 1 300; echo CI_BIG_$((12345*6789))` 309ms 输出完整；关闭后 Linux 主机 bash 消失、无僵尸/`local-term-reader` 线程、审计 id=7 `ended_at` 有值。
  - 结束后 `scripts/verify/vm-win.sh down` 三项自检全绿（域已关闭 / qemu 无残留 / qemu-img check 通过）。

## Linux 桌面（CI RPM）
- `rpm2cpio jflove-desktop-1.12.5-1.fc43.x86_64.rpm | cpio -idm` 解包 → `QT_QPA_PLATFORM=offscreen` + CDP 启动 `usr/lib/jflove/JFLove`：日志 `JFLove 桌面应用已启动（v1.12.5，Web UI）`。
- 登录页页脚 `v1.12.5`；连接 `http://127.0.0.1:8989` → 普通登录 rtuser（key-exchange 200 + login 200 + DEK）→ 进入文件管理；截图 `linux_rpm_login.png`，启动日志 `linux_rpm_app.log`。
- 同一 CI RPM 客户端随后作为主/控端完成上述双向远程终端验证。

## Android（CI release APK）
- `aapt dump badging app-release.apk` → `package: name='com.jflove.jflove_app' versionCode='1012005' versionName='1.12.5'`（见 `android_apk_badging.txt`）。
- 本版仅桌面端源码改动（Android 仅版本号同步），未在模拟器重跑 UI 安装；`dart analyze lib/` → No issues found!；`flutter test` 全量在既有 `note_diagram_insert_test.dart` 后无输出超时（420s，非本版改动），按未覆盖记录。

## Web（CI 镜像 ghcr.io/js1688/jflove-web:1.12.5 + CI 服务端 1.12.5）
- 网络内运行 server:1.12.5（alias jflove-server）与 web:1.12.5（18086）；Edge 无头 CDP 打开页面、填入服务端地址并点击「连接服务端」：
  - 页面页脚 `v1.12.5`；`/api/v1/auth/key-exchange` 200、`/api/v1/auth/admin-exists` 200；进入「创建管理员」页且含完整「引导口令怎么填」说明块；截图 `web_ci_connected.png`、`web_ci_login.png`。
- 截图保存于证据目录；服务端日志由容器运行输出确认。

## 服务端（CI 镜像 ghcr.io/js1688/jflove-server:1.12.5）
- 镜像拉取：本机 Docker 直拉受 GHCR 限速/卡顿，改用 registry API IPv4 并发下载 OCI 布局后 `skopeo copy oci:... docker-daemon:ghcr.io/js1688/jflove-server:1.12.5` 导入（SHA256 树与 manifest 校验通过）。
- `docker run`（命名卷 /data）：`/health` 200 `{"status":"ok"}`；`/docs` 404；`/api/v1/auth/admin-exists` → `{"exists":false}`；`/data/init-admin-token.txt` 权限 `-rw-------`（0600，root:root）；镜像 LABEL `version=1.12.5`；启动日志打印引导口令路径与首次启动密钥路径。
