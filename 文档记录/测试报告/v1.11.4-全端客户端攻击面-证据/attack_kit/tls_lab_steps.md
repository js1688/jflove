# TLS 终止实验复现步骤（mitmproxy 反向代理 + 测试 CA）

> 目的：验证「TLS 已被信任 CA 终止」时四端内容是否仍为信封、未信任 CA 时客户端是否拒绝。
> 依赖：`mitmdump`（12.x）、本机 CA 文件 `~/.mitmproxy/mitmproxy-ca-cert.pem`。

1. 启动 TLS 终止反向代理（抓到 /tmp/jfattack/tls_capture.jsonl）：
   ```bash
   mitmdump -q --mode reverse:http://127.0.0.1:8989 --listen-port 18443 -s mitm_tls_addon.py &
   ```
   `mitm_tls_addon.py` 每条记录带 `tls` 字段（`client_conn.tls_established`）。
2. 各端信任测试 CA：
   - Linux 桌面：`REQUESTS_CA_BUNDLE=/home/<user>/.mitmproxy/mitmproxy-ca-cert.pem` 启动 `src/main.py`；服务器地址填 `https://127.0.0.1:18443`。
   - Windows 桌面：`certutil -addstore -f Root C:\jf\mitm-ca.cer`，再在启动命令里 `set REQUESTS_CA_BUNDLE=C:\jf\mitm-ca.pem`；目录证书 SAN 需匹配，故 hosts 加 `<host>→10.0.2.2`（示例 `jfwin.test`），地址填 `https://jfwin.test:18443`。
   - Web/Edge：用独立 HOME 建 NSS DB：`certutil -N -d sql:$HOME/.pki/nssdb --empty-password`；`certutil -A -d sql:$HOME/.pki/nssdb -n mitm -t "C,," -i mitmproxy-ca-cert.pem`；Edge 以该 HOME 启动，地址填 `https://localhost:18443`（叶子证书含 localhost SAN）。
   - Android：AVD 用 `-writable-system` 重启 → `adb root; adb remount; adb reboot` → 把 CA 按 `openssl x509 -subject_hash_old` 的 `<hash>.0` 放到 `/system/etc/security/cacerts/`（chmod 644）→ 重启；地址填 `https://10.0.2.2:18443`（叶子证书含 10.0.2.2 SAN）。
3. 负向对照：`openssl s_server -accept 18444 -cert selfsigned.crt -key selfsigned.key -www`（SAN=10.0.2.2，**未**信任），Android 登录应报 `CERTIFICATE_VERIFY_FAILED: self signed certificate`。
4. 判据：
   - 未信任 CA：客户端必须拒绝连接（SSLError / HandshakeException / TLS 错误）。
   - 信任 CA：TLS 层抓到的是 **HTTP 明文请求**（代理眼里是 TLS 解密后内容），但其中只有 `{"nonce","ciphertext"}` 信封；password/JWT 命中 **0**。
   - 若代理看到密码明文 → 说明是应用层握手被 MITM（§3.2 的 F1），不是 TLS 失效（TLS 握手成功与否看 `tls` 字段）。
