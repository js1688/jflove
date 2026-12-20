# Windows VM 端到端验收（1.12.1）

| # | 检查 | 结果 |
| --- | --- | --- |
| 1 | 安装包静默安装 + 程序目录/卸载项/快捷方式 | 通过 |
| 2 | 客户端启动 + QtWebEngine 界面（CDP attach） | 通过 |
| 3 | 密钥交换（key-exchange 200） | 通过 |
| 4 | 密钥交换（本次运行 key-exchange 200）+ 进入文件管理 | 通过 |
| 5 | 界面上传 + 宿主机落盘 SHA256 一致 | 通过（8A3F4A36A896497DA21E93B313D72CD4F40E25EC0D01FA508AD6D0510075AAF5） |

- VM：`jflove-win10` @ `10.0.2.15`，安装包：`https://github.com/js1688/jflove/releases/download/v1.12.1/JFLove-1.12.1-win64-setup.exe`
- 服务端：`127.0.0.1:8989`，客机侧 `http://10.0.2.2:8989`
- 截图：01-login / 02-main / 03-uploaded / 04-desktop（本目录）
- 结束后默认关机，宿主机零占用（qemu 进程 0）
