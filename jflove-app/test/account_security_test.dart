import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:jflove_app/models/user.dart';
import 'package:jflove_app/pages/settings/settings_page.dart';
import 'package:jflove_app/providers/admin_provider.dart';
import 'package:jflove_app/services/user_service.dart';
import 'package:jflove_app/utils/http_service.dart';
import 'package:jflove_app/utils/session.dart';
import 'package:qr_flutter/qr_flutter.dart';

/// 假用户服务：记录调用、永不出网。
///
/// `HttpService` 只是为了满足 `UserService` 的构造参数，所有网络方法都被覆盖。
class _FakeUserService extends UserService {
  _FakeUserService() : super(HttpService(SessionManager()));

  bool enabled = false;
  bool required = false;

  final List<(String, String)> passwordChanges = [];
  final List<String> resetPasswords = [];
  bool setupBegan = false;
  String? confirmedCode;

  /// 固定 8 个恢复码（需求 FR-1：8 个一次性恢复码只展示一次）
  static const recoveryCodes = <String>[
    'AAAA-BBBB',
    'CCCC-DDDD',
    'EEEE-FFFF',
    'GGGG-HHHH',
    'IIII-JJJJ',
    'KKKK-LLLL',
    'MMMM-NNNN',
    'OOOO-PPPP',
  ];

  @override
  Future<({bool enabled, bool required, String confirmedAt})>
  getMyTotpStatus() async => (
    enabled: enabled,
    required: required,
    confirmedAt: enabled ? '2026-12-07 18:00:00' : '',
  );

  @override
  Future<
    ({
      String secretBase32,
      String provisioningUri,
      String challengeToken,
      int expiresIn,
    })
  >
  beginTotpSetup() async {
    setupBegan = true;
    return (
      secretBase32: 'JBSWY3DPEHPK3PXP',
      provisioningUri:
          'otpauth://totp/JFLove:alice?secret=JBSWY3DPEHPK3PXP&issuer=JFLove',
      challengeToken: 'challenge-1',
      expiresIn: 300,
    );
  }

  @override
  Future<List<String>> confirmTotpSetup(
    String challengeToken,
    String code,
  ) async {
    confirmedCode = code;
    enabled = true;
    return recoveryCodes;
  }

  @override
  Future<void> changeOwnPassword(
    String oldPassword,
    String newPassword,
  ) async {
    passwordChanges.add((oldPassword, newPassword));
  }

  @override
  Future<void> resetMyTotp(String password) async {
    resetPasswords.add(password);
    enabled = false;
  }
}

/// 把会话置为「已登录」状态（用于验证改密 / 重置后的清理）
void _seedSession() {
  final session = SessionManager();
  session.token = 'token-1';
  session.refreshToken = 'refresh-1';
  session.userId = 1;
  session.username = 'alice';
  session.role = 'user';
  session.tokenExpiresAt = 0;
  session.sessionId = 'sid-1';
  session.sessionKey = Uint8List(32);
}

Widget _cardHarness(UserService service) {
  return ProviderScope(
    overrides: [userServiceProvider.overrideWithValue(service)],
    child: const MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(child: AccountSecurityCard()),
      ),
    ),
  );
}

/// 带真实 go_router 的壳：用于验证「清会话 → 回登录页」
Widget _routerHarness(UserService service) {
  final router = GoRouter(
    initialLocation: '/settings',
    routes: [
      GoRoute(
        path: '/settings',
        builder: (_, _) => const Scaffold(
          body: SingleChildScrollView(child: AccountSecurityCard()),
        ),
      ),
      GoRoute(
        path: '/login',
        builder: (_, _) => const Scaffold(
          body: Center(child: Text('登录页')),
        ),
      ),
    ],
  );
  return ProviderScope(
    overrides: [userServiceProvider.overrideWithValue(service)],
    child: MaterialApp.router(routerConfig: router),
  );
}

/// 让 SnackBar 的 3 秒计时器走完，避免测试收尾时留下 pending timer
Future<void> _drainSnackBar(WidgetTester tester) async {
  await tester.pump(const Duration(seconds: 3));
  await tester.pumpAndSettle();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    // SessionManager 走 flutter_secure_storage 的方法通道；
    // 测试里给它一个空实现（read → null / write / delete → null），
    // 否则清理会话时会抛 MissingPluginException。
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(
          const MethodChannel('plugins.it_nomads.com/flutter_secure_storage'),
          (call) async => null,
        );
  });

  group('User.fromJson（v1.11.2 TOTP 字段）', () {
    test('totp 字段缺省时按 false 解析（后端未升级也不报错）', () {
      final user = User.fromJson({
        'id': 1,
        'username': 'alice',
        'role': 'user',
        'enabled': true,
      });
      expect(user.totpEnabled, isFalse);
      expect(user.totpRequired, isFalse);
    });

    test('支持 bool 与 SQLite 的 0/1 两种表示', () {
      final enabled = User.fromJson({
        'id': 2,
        'username': 'bob',
        'role': 'user',
        'enabled': true,
        'totp_enabled': true,
        'totp_required': 1,
      });
      expect(enabled.totpEnabled, isTrue);
      expect(enabled.totpRequired, isTrue);

      final disabled = User.fromJson({
        'id': 3,
        'username': 'carol',
        'role': 'user',
        'enabled': true,
        'totp_enabled': 0,
        'totp_required': false,
      });
      expect(disabled.totpEnabled, isFalse);
      expect(disabled.totpRequired, isFalse);
    });
  });

  group('AccountSecurityCard（设置页「账号安全」）', () {
    testWidgets('未启用：展示状态 + 修改密码 / 开启两步验证入口', (tester) async {
      final fake = _FakeUserService();
      await tester.pumpWidget(_cardHarness(fake));
      await tester.pumpAndSettle();

      expect(find.text('账号安全'), findsOneWidget);
      expect(find.text('两步验证'), findsOneWidget);
      expect(find.text('未启用'), findsOneWidget);
      expect(find.text('修改密码'), findsOneWidget);
      expect(find.text('开启两步验证'), findsOneWidget);
      // 未启用时不应该出现「重置」语义
      expect(find.text('重置两步验证'), findsNothing);
    });

    testWidgets('已启用：展示「已启用」+ 重置入口', (tester) async {
      final fake = _FakeUserService()..enabled = true;
      await tester.pumpWidget(_cardHarness(fake));
      await tester.pumpAndSettle();

      expect(find.text('已启用'), findsOneWidget);
      expect(find.text('重置两步验证'), findsOneWidget);
      expect(find.text('开启两步验证'), findsNothing);
      expect(find.text('配置时间'), findsOneWidget);
    });

    testWidgets('被管理员强制但未配置：展示强制状态与警示文案', (tester) async {
      final fake = _FakeUserService()..required = true;
      await tester.pumpWidget(_cardHarness(fake));
      await tester.pumpAndSettle();

      expect(find.text('强制启用（未配置）'), findsOneWidget);
      expect(find.textContaining('管理员已强制启用'), findsOneWidget);
      expect(find.text('开启两步验证'), findsOneWidget);
    });

    testWidgets('开启向导：二维码 → 6 位验证码 → 8 个恢复码只展示一次', (tester) async {
      _seedSession();
      final fake = _FakeUserService();
      await tester.pumpWidget(_routerHarness(fake));
      await tester.pumpAndSettle();

      await tester.tap(find.text('开启两步验证'));
      await tester.pumpAndSettle();

      // 步骤 1：二维码 + Base32 + 验证码输入
      expect(fake.setupBegan, isTrue);
      expect(find.byType(QrImageView), findsOneWidget);
      expect(find.text('JBSWY3DPEHPK3PXP'), findsOneWidget);

      await tester.enterText(find.byType(TextField), '123456');
      await tester.tap(find.text('确认开启'));
      await tester.pumpAndSettle();

      // 步骤 2：恢复码（8 个，只此一次）
      expect(fake.confirmedCode, '123456');
      expect(find.text('请保存恢复码'), findsOneWidget);
      expect(find.byType(SelectableText), findsNWidgets(8));
      for (final code in _FakeUserService.recoveryCodes) {
        expect(find.text(code), findsOneWidget);
      }

      await tester.tap(find.text('我已保存，完成'));
      await tester.pumpAndSettle();

      // v1.12.0：开启 TOTP 后服务端吊销全部令牌 → 当前设备清会话回登录页
      final session = SessionManager();
      expect(session.token, '');
      expect(session.refreshToken, '');
      expect(find.text('登录页'), findsOneWidget);
      await _drainSnackBar(tester);
    });

    testWidgets('改密：两次输入不一致 → 本地报错且不调用服务端', (tester) async {
      final fake = _FakeUserService();
      await tester.pumpWidget(_cardHarness(fake));
      await tester.pumpAndSettle();

      await tester.tap(find.text('修改密码'));
      await tester.pumpAndSettle();

      await tester.enterText(
        find.widgetWithText(TextField, '原密码'),
        'old-pwd-123',
      );
      await tester.enterText(
        find.widgetWithText(TextField, '新密码'),
        'new-pwd-123',
      );
      await tester.enterText(
        find.widgetWithText(TextField, '确认新密码'),
        'other-pwd-123',
      );
      await tester.tap(find.text('确认修改'));
      await tester.pumpAndSettle();

      expect(find.text('两次输入的新密码不一致'), findsOneWidget);
      expect(fake.passwordChanges, isEmpty);
      // 对话框仍然打开，等用户修正
      expect(find.text('确认修改'), findsOneWidget);
    });

    testWidgets('改密成功 → 清空会话（含 refreshToken）并回登录页', (tester) async {
      _seedSession();
      final fake = _FakeUserService();
      await tester.pumpWidget(_routerHarness(fake));
      await tester.pumpAndSettle();

      await tester.tap(find.text('修改密码'));
      await tester.pumpAndSettle();

      await tester.enterText(
        find.widgetWithText(TextField, '原密码'),
        'old-pwd-123',
      );
      await tester.enterText(
        find.widgetWithText(TextField, '新密码'),
        'new-pwd-123',
      );
      await tester.enterText(
        find.widgetWithText(TextField, '确认新密码'),
        'new-pwd-123',
      );
      await tester.tap(find.text('确认修改'));
      await tester.pumpAndSettle();

      expect(fake.passwordChanges.single.$1, 'old-pwd-123');
      expect(fake.passwordChanges.single.$2, 'new-pwd-123');

      final session = SessionManager();
      expect(session.token, '');
      // refresh token 也是凭据：改密后服务端已吊销，本地必须一并清掉
      expect(session.refreshToken, '');
      expect(session.sessionKey, isNull);
      expect(find.text('登录页'), findsOneWidget);
      await _drainSnackBar(tester);
    });

    testWidgets('重置两步验证：输入当前密码 → 清会话并回登录页', (tester) async {
      _seedSession();
      final fake = _FakeUserService()..enabled = true;
      await tester.pumpWidget(_routerHarness(fake));
      await tester.pumpAndSettle();

      await tester.tap(find.text('重置两步验证'));
      await tester.pumpAndSettle();

      // 警示文案：重置后全部设备下线
      expect(find.textContaining('全部设备立即下线'), findsOneWidget);

      await tester.enterText(
        find.widgetWithText(TextField, '当前密码'),
        'current-pwd',
      );
      await tester.tap(find.text('确认重置'));
      await tester.pumpAndSettle();

      expect(fake.resetPasswords.single, 'current-pwd');
      final session = SessionManager();
      expect(session.token, '');
      expect(session.refreshToken, '');
      expect(find.text('登录页'), findsOneWidget);
      await _drainSnackBar(tester);
    });
  });

  group('SettingsPage（账号安全入口可达）', () {
    testWidgets('设置页挂载「账号安全」卡片并展示修改密码入口', (tester) async {
      // 放大逻辑视口，让 ListView 真正构建出靠后的「账号安全」卡片
      //（默认 800x600 只会构建首屏，断言会假阴性）
      tester.view.physicalSize = const Size(420, 1800);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);

      final fake = _FakeUserService();
      await tester.pumpWidget(
        ProviderScope(
          overrides: [userServiceProvider.overrideWithValue(fake)],
          child: const MaterialApp(home: SettingsPage()),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('账号安全'), findsOneWidget);
      expect(find.text('修改密码'), findsOneWidget);
      expect(find.text('开启两步验证'), findsOneWidget);
    });
  });

  group('ResetTotpDialog（被强制用户的文案）', () {
    testWidgets('被强制时提示「重置后仍需重新配置」', (tester) async {
      final fake = _FakeUserService()..enabled = true;
      await tester.pumpWidget(
        ProviderScope(
          overrides: [userServiceProvider.overrideWithValue(fake)],
          child: MaterialApp(
            home: Scaffold(
              body: ResetTotpDialog(service: fake, required: true),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.textContaining('仍需重新配置'), findsOneWidget);
    });
  });
}
