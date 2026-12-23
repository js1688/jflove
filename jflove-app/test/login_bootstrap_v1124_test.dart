import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:jflove_app/models/user.dart';
import 'package:jflove_app/pages/login/login_page.dart';
import 'package:jflove_app/providers/session_provider.dart';
import 'package:jflove_app/services/auth_service.dart';
import 'package:jflove_app/utils/http_service.dart';
import 'package:jflove_app/utils/session.dart';

/// 假认证服务：按 `adminExistsValue` 控制「有无管理员」，记录 init-admin 调用。
class _FakeAuthService extends AuthService {
  _FakeAuthService() : super(HttpService(SessionManager()), SessionManager());

  bool adminExistsValue = true;
  final List<(String, String, String)> initAdminCalls = [];

  @override
  Future<void> keyExchange() async {}

  @override
  Future<bool> adminExists() async => adminExistsValue;

  @override
  Future<void> registerAdmin(
    String username,
    String password,
    String bootstrapToken,
  ) async {
    initAdminCalls.add((username, password, bootstrapToken));
  }

  @override
  Future<Object> login(String username, String password) async {
    // 返回 TOTP 配置中间态，避免测试里触发路由跳转
    return LoginStep.fromJson({
      'status': 'totp_setup_required',
      'challenge_token': 'challenge-1',
      'secret_base32': 'JBSWY3DPEHPK3PXP',
      'provisioning_uri': 'otpauth://totp/JFLove:a?secret=JBSWY3DPEHPK3PXP',
    });
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(
          const MethodChannel('plugins.it_nomads.com/flutter_secure_storage'),
          (call) async => null,
        );
  });

  Future<_FakeAuthService> pumpLogin(
    WidgetTester tester, {
    required bool adminExists,
  }) async {
    // 创建管理员表单 + 说明块较长，放宽测试视口，避免按钮落在屏幕外
    tester.view.physicalSize = const Size(1080, 2400);
    tester.view.devicePixelRatio = 2.0;
    addTearDown(tester.view.reset);
    final fake = _FakeAuthService()..adminExistsValue = adminExists;
    await tester.pumpWidget(
      ProviderScope(
        overrides: [authServiceProvider.overrideWithValue(fake)],
        child: const MaterialApp(home: LoginPage()),
      ),
    );
    await tester.pumpAndSettle();
    return fake;
  }

  Future<void> connect(WidgetTester tester) async {
    await tester.tap(find.text('连接服务端'));
    await tester.pumpAndSettle();
  }

  testWidgets('已存在管理员：连接后进入普通登录，不出现引导口令框', (tester) async {
    await pumpLogin(tester, adminExists: true);
    await connect(tester);

    expect(find.text('用户名'), findsOneWidget);
    expect(find.text('密码'), findsOneWidget);
    expect(find.text('引导口令'), findsNothing, reason: '普通登录不显示引导口令');
    expect(find.textContaining('仅首次创建管理员时需要'), findsNothing);
  });

  testWidgets('无管理员：连接后进入「创建管理员」，出现引导口令与完整说明', (tester) async {
    await pumpLogin(tester, adminExists: false);
    await connect(tester);

    expect(find.text('引导口令'), findsOneWidget);
    expect(find.text('确认密码'), findsOneWidget);
    expect(find.text('引导口令怎么填'), findsOneWidget);
    expect(find.textContaining('仅首次创建管理员时需要'), findsOneWidget);
    expect(find.textContaining('jflove-db/init-admin-token.txt'), findsOneWidget);
    expect(find.textContaining('/data/init-admin-token.txt'), findsOneWidget);
    expect(find.textContaining('JFLOVE_INIT_ADMIN_TOKEN'), findsOneWidget);
  });

  testWidgets('无管理员且引导口令未填：提示去服务端口令文件取值，且不发请求', (tester) async {
    final fake = await pumpLogin(tester, adminExists: false);
    await connect(tester);

    await tester.enterText(find.widgetWithText(TextField, '用户名'), 'admin');
    await tester.enterText(find.widgetWithText(TextField, '密码'), 'Str0ngPass@123');
    await tester.enterText(find.widgetWithText(TextField, '确认密码'), 'Str0ngPass@123');
    await tester.ensureVisible(find.text('创建管理员并登录'));
    await tester.ensureVisible(find.text('创建管理员并登录'));
    await tester.tap(find.text('创建管理员并登录'));
    await tester.pumpAndSettle();

    expect(find.textContaining('请填写引导口令'), findsOneWidget);
    expect(fake.initAdminCalls, isEmpty);
  });

  testWidgets('无管理员且填写引导口令：口令原样提交给 init-admin', (tester) async {
    final fake = await pumpLogin(tester, adminExists: false);
    await connect(tester);

    await tester.enterText(find.widgetWithText(TextField, '用户名'), 'admin');
    await tester.enterText(find.widgetWithText(TextField, '密码'), 'Str0ngPass@123');
    await tester.enterText(find.widgetWithText(TextField, '确认密码'), 'Str0ngPass@123');
    await tester.enterText(find.widgetWithText(TextField, '引导口令'), '  tok-123  ');
    await tester.ensureVisible(find.text('创建管理员并登录'));
    await tester.ensureVisible(find.text('创建管理员并登录'));
    await tester.tap(find.text('创建管理员并登录'));
    await tester.pumpAndSettle();

    expect(fake.initAdminCalls, [('admin', 'Str0ngPass@123', 'tok-123')]);
  });
}
