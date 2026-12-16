# 内存攻击补充证据（2026-12-15，允许读取进程内存后）

本目录是「不考虑『不破解本机内存』限制」后的补充攻击证据。脚本与提取产物均在临时测试库/测试账号上运行。

| 端 | 脚本 | 结果 |
| --- | --- | --- |
| Linux 桌面 | `linux_memscan.py` 扫 `/proc/<pid>/mem` 可写映射，穷举 32B 窗口试解抓包信封 | 在 `0x7f8d104d32a0` 找到 32B `session_key`（`linux_session_key_hex.txt`）；用它解密被动抓包：login 密码、`/users/me/dek`、JWT 全部解出；另字符串搜索命中 JWT×2、`Vm@Test1234`×1、`refresh_token` 字段×34 |
| Web (Edge) | 扫 renderer 进程内存（`/proc/<pid>/mem`） | JWT×9、密码×1；页面 DOM 与 localStorage 密文同在内存 |
| Android | `android_memscan.sh`（root，读 `/proc/<pid>/mem`） | 在 `[anon:dalvik-main space]` 找到 6 个 JWT；提取 240B token（`android_mem_jwt.txt`），用其伪造 `mkdir` 成功 → `/home/tanjun/jf-clean/remote/FROM-ANDROID-MEMORY` |
| Windows | `win_memscan.ps1`（ReadProcessMemory，`OpenProcess` 0x0410） | JWT×5（`win_mem_jwt.txt` 240B），用其伪造 `mkdir` 成功 → `/home/tanjun/jf-clean/remote/FROM-WIN-MEMORY` |
| 服务端 | 同用户/同机读 `/proc/<server pid>/mem` | 内存包含客户端那份 32B `session_key`（客户端与服务端同一 key） |

关键结论：
- 进程内存里**必然**有 `session_key` 明文与 JWT / 密码 / DEK 明文；「仅存内存」不能阻止本机能读该进程内存的攻击者。
- 用内存里的 `session_key` 可以**解密所有被动抓到的历史/当前信封**（已在 Linux 桌面验证逐条解出）。
- 用内存里的 JWT 可以**伪造请求**（Android/Windows 均已验证 mkdir 落盘）。
- 因此「不读内存」这一限制若解除，前面报告 §3.1「被动监听看不到内容」的结论**只在攻击者读不到客户端/服务端进程内存时成立**。
