import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'app.dart';
import 'providers/album_backup_provider.dart';
import 'providers/theme_provider.dart';
import 'utils/crypto.dart';
import 'utils/http_service.dart';
import 'utils/logger.dart';
import 'utils/session.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  initLogger();

  // 锁定竖屏
  SystemChrome.setPreferredOrientations([
    DeviceOrientation.portraitUp,
    DeviceOrientation.portraitDown,
  ]);

  // 0. 主题偏好（v1.5.0）：在 runApp 之前恢复，保证首帧就是正确主题，
  //    不会出现「先亮后暗」的闪烁
  //
  //    同时关闭 Riverpod 3 的默认自动重试（`ProviderContainer.defaultRetry`：
  //    最多 10 次、指数退避到 6.4s）。它会让一个失败请求在约 30 秒内处于
  //    「loading + 已有 error」状态，`AsyncValue.when` 于是持续走 loading 分支，
  //    用户看到的是骨架屏而不是错误提示 —— 网络不通时体验极差。
  //    改为：失败立即呈现 `ErrorState`，由用户点「重试」再发起请求。
  final container = ProviderContainer(retry: (_, _) => null);
  await container.read(themeModeProvider.notifier).load();

  // 1. 从安全存储恢复持久化字段（token / serverUrl / TTL 偏好等）
  final session = SessionManager();
  await session.loadFromStorage();

  // 2. 尝试自动登录（对标桌面端 try_restore_session）
  //    恢复条件：token 存在且距过期 ≥ 60 秒
  if (session.token.isNotEmpty && session.serverUrl.isNotEmpty) {
    final nowSec = DateTime.now().millisecondsSinceEpoch / 1000;
    // v1.11.3：Access Token 过期时不再直接放弃 —— 只要还有 refresh token，
    // 就先重建加密通道再静默续约（服务端 30 天滚动），避免 1 小时后就要求重登。
    final tokenExpired =
        session.tokenExpiresAt > 0 && session.tokenExpiresAt - nowSec < 60;
    if (!tokenExpired || session.refreshToken.isNotEmpty) {
      try {
        final httpService = HttpService(session);

        // 重新执行 ECDH 密钥交换，恢复 sessionKey/sessionId
        final kp = CryptoUtils.generateKeyPair();
        final resp = await httpService.plainPost('/api/v1/auth/key-exchange', {
          'client_public_key': kp.publicKeyB64,
        });
        session.sessionKey = CryptoUtils.deriveSessionKey(
          kp.privateKeyRaw,
          resp['server_public_key'] as String,
        );
        session.sessionId = resp['session_id'] as String;
        session.keyExchangeTime = nowSec;

        if (tokenExpired) {
          final ok = await httpService.renewSessionOnRecover();
          if (!ok) {
            // refresh token 也已失效：清掉凭据（保留服务器地址等偏好）
            session.token = '';
            session.refreshToken = '';
            await session.saveToStorage();
          }
        }
      } catch (_) {
        // 恢复失败（网络不通、服务器不可达等），静默回退到登录页
        // token 依然保留在内存中，只是本次没有恢复加密通道
      }
    }
  }

  // 3. 相册备份服务初始化（v1.7.0）
  //    只读取本地开关与目标配置；未开启时**不产生任何网络请求**。
  //    开关已开启时由服务自己按 60 秒周期扫描，无需页面在场。
  try {
    await container.read(albumBackupServiceProvider).init();
  } catch (_) {
    // 本地配置损坏 / 权限异常时静默跳过，不阻塞启动
  }

  runApp(UncontrolledProviderScope(
    container: container,
    child: const JFLoveApp(),
  ));
}
