import '../models/user.dart';
import '../utils/http_service.dart';

/// 用户管理服务
/// 对标 jflove-desktop/src/services/user_service.py
class UserService {
  final HttpService _http;

  UserService(this._http);

  /// 用户列表
  /// 对应服务端：GET /api/v1/users（需 admin 权限）
  Future<List<User>> listUsers() async {
    final resp = await _http.encryptedGet('/api/v1/users', {});
    final items = resp['users'] as List<dynamic>;
    return items.map((e) => User.fromJson(e as Map<String, dynamic>)).toList();
  }

  /// 创建用户
  /// 对应服务端：POST /api/v1/users（需 admin 权限）
  Future<void> createUser(String username, String password) async {
    await _http.encryptedPost('/api/v1/users', {
      'username': username,
      'password': password,
    });
  }

  /// 修改密码
  Future<void> changePassword(int userId, String newPassword) async {
    await _http.encryptedPut('/api/v1/users/$userId/password', {
      'password': newPassword,
    });
  }

  /// 启用/禁用用户
  Future<void> setEnabled(int userId, bool enabled) async {
    await _http.encryptedPut('/api/v1/users/$userId/enabled', {
      'enabled': enabled,
    });
  }

  /// 删除用户
  Future<void> deleteUser(int userId) async {
    await _http.encryptedDelete('/api/v1/users/$userId', null);
  }

  // ── 认证体系 v2.0 账号自助（v1.11.2）────────────────────────────
  //
  // 以下 `/users/me/*` 接口只能用**当前登录令牌**操作自己；
  // 管理员接口 `/{id}/totp/*` 由服务端 `_require_admin` 校验。
  // 全部走加密信封（非明文白名单），与 `AGENTS.md §9.1` 一致。

  /// 修改自己的密码（需原密码，防会话劫持后改密锁死账号）。
  ///
  /// 成功后服务端递增 `token_version` 并吊销全部 refresh token，
  /// 所有设备必须重新登录 —— 调用方负责清理本地会话。
  /// 对应服务端：`POST /api/v1/users/me/password`
  Future<void> changeOwnPassword(
    String oldPassword,
    String newPassword,
  ) async {
    await _http.encryptedPost('/api/v1/users/me/password', {
      'old_password': oldPassword,
      'new_password': newPassword,
    });
  }

  /// 查询自己的两步验证状态。
  ///
  /// 对应服务端：`GET /api/v1/users/me/totp`
  /// :returns: `enabled` 是否已启用；`required` 是否被强制（管理员恒 true）；
  ///           `confirmedAt` 首次配置完成时间（未配置为空串）
  Future<({bool enabled, bool required, String confirmedAt})>
  getMyTotpStatus() async {
    final resp = await _http.encryptedGet('/api/v1/users/me/totp', const {});
    return (
      enabled: resp['enabled'] as bool? ?? false,
      required: resp['required'] as bool? ?? false,
      confirmedAt: resp['confirmed_at'] as String? ?? '',
    );
  }

  /// 开启两步验证第一步：获取密钥与 otpauth:// URI（供客户端渲染二维码）。
  ///
  /// 对应服务端：`POST /api/v1/users/me/totp/setup`
  Future<
    ({
      String secretBase32,
      String provisioningUri,
      String challengeToken,
      int expiresIn,
    })
  >
  beginTotpSetup() async {
    final resp = await _http.encryptedPost(
      '/api/v1/users/me/totp/setup',
      const {},
    );
    return (
      secretBase32: resp['secret_base32'] as String? ?? '',
      provisioningUri: resp['provisioning_uri'] as String? ?? '',
      challengeToken: resp['challenge_token'] as String? ?? '',
      expiresIn: (resp['expires_in'] as num?)?.toInt() ?? 300,
    );
  }

  /// 开启两步验证第二步：提交 6 位验证码，落库并返回一次性恢复码。
  ///
  /// **恢复码只返回这一次**，调用方必须展示并要求用户确认已保存。
  /// 对应服务端：`POST /api/v1/users/me/totp/confirm`
  Future<List<String>> confirmTotpSetup(
    String challengeToken,
    String code,
  ) async {
    final resp = await _http.encryptedPost('/api/v1/users/me/totp/confirm', {
      'challenge_token': challengeToken,
      'code': code,
    });
    return (resp['recovery_codes'] as List<dynamic>?)
            ?.map((e) => e.toString())
            .toList() ??
        const <String>[];
  }

  /// 重置自己的两步验证（**必须验证当前密码**）。
  ///
  /// 重置后服务端吊销全部令牌，调用方负责清理本地会话并引导重新配置。
  /// 对应服务端：`POST /api/v1/users/me/totp/reset`
  Future<void> resetMyTotp(String password) async {
    await _http.encryptedPost('/api/v1/users/me/totp/reset', {
      'password': password,
    });
  }

  /// 管理员：设置是否强制某个用户启用两步验证。
  ///
  /// 对应服务端：`PUT /api/v1/users/{id}/totp/required`
  Future<void> setUserTotpRequired(int userId, bool required) async {
    await _http.encryptedPut('/api/v1/users/$userId/totp/required', {
      'required': required,
    });
  }

  /// 管理员：重置某个用户的两步验证配置（其全部设备下线）。
  ///
  /// 对应服务端：`POST /api/v1/users/{id}/totp/reset`
  Future<void> resetUserTotp(int userId) async {
    await _http.encryptedPost('/api/v1/users/$userId/totp/reset', const {});
  }
}
