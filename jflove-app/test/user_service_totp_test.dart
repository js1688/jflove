import 'package:flutter_test/flutter_test.dart';
import 'package:jflove_app/services/user_service.dart';
import 'package:jflove_app/utils/http_service.dart';
import 'package:jflove_app/utils/session.dart';

/// 记录型 HttpService：只记录「方法 + 路径 + 加密请求体」，永不出网。
///
/// 目的：锁死 `UserService` 的**接口契约**与
/// `文档记录/设计文档/v1.11.2.md §2.2` 的表格一致
/// （路径 / HTTP method / 请求字段名），避免后续改错一个 method 却没人发现。
class _RecordingHttp extends HttpService {
  _RecordingHttp() : super(SessionManager());

  final List<({String method, String path, Map<String, dynamic>? data})> calls =
      [];

  Map<String, dynamic> response = <String, dynamic>{};

  @override
  Future<Map<String, dynamic>> encryptedGet(
    String path,
    Map<String, dynamic>? data,
  ) async {
    calls.add((method: 'GET', path: path, data: data));
    return response;
  }

  @override
  Future<Map<String, dynamic>> encryptedPost(
    String path,
    Map<String, dynamic>? data,
  ) async {
    calls.add((method: 'POST', path: path, data: data));
    return response;
  }

  @override
  Future<Map<String, dynamic>> encryptedPut(
    String path,
    Map<String, dynamic>? data,
  ) async {
    calls.add((method: 'PUT', path: path, data: data));
    return response;
  }

  @override
  Future<Map<String, dynamic>> encryptedDelete(
    String path,
    Map<String, dynamic>? data,
  ) async {
    calls.add((method: 'DELETE', path: path, data: data));
    return response;
  }
}

void main() {
  late _RecordingHttp http;
  late UserService service;

  setUp(() {
    http = _RecordingHttp();
    service = UserService(http);
  });

  test('changeOwnPassword → POST /users/me/password（old/new 字段名固定）', () async {
    await service.changeOwnPassword('old-pwd', 'new-pwd');

    expect(http.calls, hasLength(1));
    final call = http.calls.single;
    expect(call.method, 'POST');
    expect(call.path, '/api/v1/users/me/password');
    expect(call.data?['old_password'], 'old-pwd');
    expect(call.data?['new_password'], 'new-pwd');
  });

  test('getMyTotpStatus → GET /users/me/totp 并解析 enabled/required/confirmed_at',
      () async {
    http.response = {
      'enabled': true,
      'required': true,
      'confirmed_at': '2026-12-07 18:00:00',
    };
    final status = await service.getMyTotpStatus();

    expect(http.calls.single.method, 'GET');
    expect(http.calls.single.path, '/api/v1/users/me/totp');
    expect(status.enabled, isTrue);
    expect(status.required, isTrue);
    expect(status.confirmedAt, '2026-12-07 18:00:00');
  });

  test('getMyTotpStatus 缺失字段按 false 解析（后端未升级也不报错）', () async {
    http.response = <String, dynamic>{};
    final status = await service.getMyTotpStatus();

    expect(status.enabled, isFalse);
    expect(status.required, isFalse);
    expect(status.confirmedAt, '');
  });

  test('beginTotpSetup → POST /users/me/totp/setup 并返回密钥/URI/challenge', () async {
    http.response = {
      'secret_base32': 'JBSWY3DPEHPK3PXP',
      'provisioning_uri': 'otpauth://totp/JFLove:alice?secret=JBSWY3DPEHPK3PXP',
      'challenge_token': 'challenge-1',
      'expires_in': 300,
    };
    final info = await service.beginTotpSetup();

    expect(http.calls.single.method, 'POST');
    expect(http.calls.single.path, '/api/v1/users/me/totp/setup');
    expect(info.secretBase32, 'JBSWY3DPEHPK3PXP');
    expect(info.provisioningUri, startsWith('otpauth://'));
    expect(info.challengeToken, 'challenge-1');
    expect(info.expiresIn, 300);
  });

  test('confirmTotpSetup → POST /users/me/totp/confirm，回传 challenge+code，取回恢复码',
      () async {
    http.response = {
      'message': '两步验证已启用',
      'recovery_codes': [
        'AAAA-BBBB',
        'CCCC-DDDD',
        'EEEE-FFFF',
        'GGGG-HHHH',
        'IIII-JJJJ',
        'KKKK-LLLL',
        'MMMM-NNNN',
        'OOOO-PPPP',
      ],
    };
    final codes = await service.confirmTotpSetup('challenge-1', '123456');

    expect(http.calls.single.method, 'POST');
    expect(http.calls.single.path, '/api/v1/users/me/totp/confirm');
    expect(http.calls.single.data?['challenge_token'], 'challenge-1');
    expect(http.calls.single.data?['code'], '123456');
    expect(codes, hasLength(8));
    expect(codes.first, 'AAAA-BBBB');
  });

  test('resetMyTotp → POST /users/me/totp/reset（必须带当前密码）', () async {
    await service.resetMyTotp('current-pwd');

    expect(http.calls.single.method, 'POST');
    expect(http.calls.single.path, '/api/v1/users/me/totp/reset');
    expect(http.calls.single.data?['password'], 'current-pwd');
  });

  test('setUserTotpRequired → PUT /users/{id}/totp/required（管理员）', () async {
    await service.setUserTotpRequired(7, true);
    await service.setUserTotpRequired(7, false);

    expect(http.calls.map((c) => '${c.method} ${c.path}'), [
      'PUT /api/v1/users/7/totp/required',
      'PUT /api/v1/users/7/totp/required',
    ]);
    expect(http.calls.first.data?['required'], isTrue);
    expect(http.calls.last.data?['required'], isFalse);
  });

  test('resetUserTotp → POST /users/{id}/totp/reset（管理员）', () async {
    await service.resetUserTotp(7);

    expect(http.calls.single.method, 'POST');
    expect(http.calls.single.path, '/api/v1/users/7/totp/reset');
  });
}
