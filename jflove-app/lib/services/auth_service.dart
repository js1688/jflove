import 'dart:convert';

import 'package:crypto/crypto.dart';

import '../models/user.dart';
import '../utils/crypto.dart';
import '../utils/http_service.dart';
import '../utils/session.dart';

/// 认证服务
/// 对标 jflove-desktop/src/services/auth_service.py
class AuthService {
  final HttpService _http;
  final SessionManager _session;

  AuthService(this._http, this._session);

  /// 密钥交换
  Future<void> keyExchange() async {
    final kp = CryptoUtils.generateKeyPair();
    final resp = await _http.plainPost('/api/v1/auth/key-exchange', {
      'client_public_key': kp.publicKeyB64,
    });

    _session.sessionKey = CryptoUtils.deriveSessionKey(
      kp.privateKeyRaw,
      resp['server_public_key'] as String,
    );
    _session.sessionId = resp['session_id'] as String;
    _session.keyExchangeTime = DateTime.now().millisecondsSinceEpoch / 1000;
  }

  /// 计算刷新会话所需的旧会话密钥证明（v1.11.4，与服务端算法对齐）。
  ///
  /// `HMAC-SHA256(sessionKey, sessionId + "|" + clientPublicKey)` 的
  /// URL-safe Base64（去 padding）。没有证明无法顶掉他人会话。
  String _refreshProof(String sessionKeyB64, String sessionId, String pubB64) {
    final key = base64Decode(sessionKeyB64);
    final mac = Hmac(sha256, key);
    final digest = mac.convert(utf8.encode('$sessionId|$pubB64')).bytes;
    return base64Url.encode(digest).replaceAll('=', '');
  }

  /// 使用旧会话密钥刷新密钥交换（v1.11.4 需旧会话证明）
  Future<void> refreshKeyExchange() async {
    final oldSessionId = _session.sessionId;
    final oldSessionKey = _session.sessionKey;
    final kp = CryptoUtils.generateKeyPair();
    final proof = oldSessionId.isNotEmpty && oldSessionKey != null
        ? _refreshProof(
            base64Encode(oldSessionKey),
            oldSessionId,
            kp.publicKeyB64,
          )
        : '';
    final resp = await _http.plainPostWithHeaders(
      '/api/v1/auth/key-exchange',
      {
        'client_public_key': kp.publicKeyB64,
        'refresh': true,
        'proof': proof,
      },
      headers: oldSessionId.isNotEmpty
          ? {'X-Session-ID': oldSessionId}
          : null,
    );
    _session.sessionKey = CryptoUtils.deriveSessionKey(
      kp.privateKeyRaw,
      resp['server_public_key'] as String,
    );
    _session.sessionId = resp['session_id'] as String;
    _session.keyExchangeTime = DateTime.now().millisecondsSinceEpoch / 1000;
  }

  /// 检查管理员是否存在
  Future<bool> adminExists() async {
    final resp = await _http.plainGet('/api/v1/auth/admin-exists');
    return resp['exists'] as bool? ?? false;
  }

  /// 注册管理员（首次初始化；v1.11.4 需服务端一次性引导口令）
  Future<void> registerAdmin(
    String username,
    String password,
    String bootstrapToken,
  ) async {
    await _http.encryptedPost('/api/v1/auth/init-admin', {
      'username': username,
      'password': password,
      'bootstrap_token': bootstrapToken,
    });
  }

  /// 登录第一步（用户名 + 密码）。
  ///
  /// v1.11.0 认证体系 v2.0：登录是**两步状态机**。
  /// 返回 `LoginStep` 表示需要继续第二步；返回 `AuthResult` 表示已登录完成。
  Future<Object> login(String username, String password) async {
    // v1.11.3：登录有效期下拉已移除，不再上传 requested_ttl_seconds
    final resp = await _http.encryptedPost('/api/v1/auth/login', {
      'username': username,
      'password': password,
    });

    final status = resp['status'] as String? ?? 'ok';
    if (status != 'ok') {
      // 两步验证中间态：不下发令牌，交由 UI 引导
      return LoginStep.fromJson(resp);
    }

    final result = AuthResult.fromJson(resp);
    await _applyAuth(result);
    return result;
  }

  /// 登录第二步：提交 TOTP 验证码。
  Future<AuthResult> verifyTotp({
    required String challengeToken,
    required String code,
  }) async {
    final resp = await _http.encryptedPost('/api/v1/auth/totp/verify', {
      'challenge_token': challengeToken,
      'code': code,
    });
    final result = AuthResult.fromJson(resp);
    await _applyAuth(result);
    return result;
  }

  /// 登录第二步（另一分支）：完成 TOTP 首次配置。
  ///
  /// 返回 `(auth, recoveryCodes)` —— 恢复码**只此一次**，必须提示用户保存。
  Future<(AuthResult, List<String>)> confirmTotpSetup({
    required String challengeToken,
    required String code,
  }) async {
    final resp = await _http.encryptedPost('/api/v1/auth/totp/setup', {
      'challenge_token': challengeToken,
      'code': code,
    });
    final result = AuthResult.fromJson(resp);
    await _applyAuth(result);
    final codes = (resp['recovery_codes'] as List<dynamic>?)
            ?.map((e) => e.toString())
            .toList() ??
        <String>[];
    return (result, codes);
  }

  /// 把一次登录结果写入会话并持久化。
  Future<void> _applyAuth(AuthResult result) async {
    _session.token = result.token;
    _session.refreshToken = result.refreshToken;
    _session.userId = result.userId;
    _session.username = result.username;
    _session.role = result.role;
    _session.tokenExpiresAt = result.expiresAt;
    await _session.saveToStorage();
  }

  /// 登出（通知服务端清理，再清本地）
  Future<void> logout() async {
    try {
      // v1.11.0：后端已提供 logout 接口；失败不影响本地清理
      await _http.encryptedPost('/api/v1/auth/logout', const {});
    } catch (_) {
      // 忽略：服务端可能已不可达
    }
    await _session.clear();
  }
}
