/// 用户数据模型
class User {
  final int id;
  final String username;
  final String role;
  final bool enabled;

  /// v1.11.2：两步验证（TOTP）是否已启用
  final bool totpEnabled;

  /// v1.11.2：是否被管理员强制启用两步验证（管理员账号恒为强制）
  final bool totpRequired;

  const User({
    required this.id,
    required this.username,
    required this.role,
    required this.enabled,
    this.totpEnabled = false,
    this.totpRequired = false,
  });

  factory User.fromJson(Map<String, dynamic> json) => User(
    id: json['id'] as int,
    username: json['username'] as String,
    role: json['role'] as String? ?? 'user',
    enabled: json['enabled'] as bool? ?? true,
    // v1.11.2：`GET /users` 新增 `totp_enabled` / `totp_required`。
    // 服务端尚未升级时这两个字段不存在 —— **缺省按 false 解析**，
    // 否则管理页会因为一个 bool 强转而整页报错。
    totpEnabled: _asBool(json['totp_enabled']),
    totpRequired: _asBool(json['totp_required']),
  );
}

/// 把 `true/false`、SQLite 的 `0/1` 以及 `null/缺失` 统一解析为布尔。
///
/// 缺省一律 **false**（未启用 / 未强制），与需求「解析缺省 false」一致。
bool _asBool(Object? value) {
  if (value is bool) return value;
  if (value is num) return value != 0;
  if (value is String) return value == '1' || value.toLowerCase() == 'true';
  return false;
}

/// 登录结果
class AuthResult {
  final String token;
  final int userId;
  final String username;
  final String role;
  final double expiresAt;
  /// v1.11.0 认证体系 v2.0：一次性刷新令牌（用于无感主动续约）
  final String refreshToken;

  const AuthResult({
    required this.token,
    required this.userId,
    required this.username,
    required this.role,
    required this.expiresAt,
    this.refreshToken = '',
  });

  factory AuthResult.fromJson(Map<String, dynamic> json) {
    final expiresIn = (json['expires_in'] as num?)?.toDouble() ?? 3600;
    return AuthResult(
      token: json['token'] as String,
      userId: json['user_id'] as int,
      username: json['username'] as String,
      role: json['role'] as String? ?? 'user',
      expiresAt: DateTime.now().millisecondsSinceEpoch / 1000 + expiresIn,
      refreshToken: json['refresh_token'] as String? ?? '',
    );
  }
}

/// 登录两步验证的中间态（v1.11.0）。
///
/// **不是错误**：表示服务端要求继续第二步（输入验证码 / 完成配置）。
class LoginStep {
  /// `totp_required`：需输入验证码；`totp_setup_required`：需先完成配置
  final String status;
  /// 中间态令牌（第二步回传）
  final String challengeToken;
  /// 仅 totp_setup_required：Base32 密钥（手动输入用）
  final String secretBase32;
  /// 仅 totp_setup_required：otpauth:// URI（二维码用）
  final String provisioningUri;
  /// 中间态有效期（秒）
  final int expiresIn;
  final String message;

  const LoginStep({
    required this.status,
    required this.challengeToken,
    this.secretBase32 = '',
    this.provisioningUri = '',
    this.expiresIn = 300,
    this.message = '',
  });

  factory LoginStep.fromJson(Map<String, dynamic> json) => LoginStep(
        status: json['status'] as String? ?? '',
        challengeToken: json['challenge_token'] as String? ?? '',
        secretBase32: json['secret_base32'] as String? ?? '',
        provisioningUri: json['provisioning_uri'] as String? ?? '',
        expiresIn: (json['expires_in'] as num?)?.toInt() ?? 300,
        message: json['message'] as String? ?? '',
      );

  bool get needsSetup => status == 'totp_setup_required';
}
