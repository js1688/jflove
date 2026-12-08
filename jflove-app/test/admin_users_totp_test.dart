import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:jflove_app/models/user.dart';
import 'package:jflove_app/pages/admin/admin_users_page.dart';
import 'package:jflove_app/providers/admin_provider.dart';
import 'package:jflove_app/services/user_service.dart';
import 'package:jflove_app/utils/http_service.dart';
import 'package:jflove_app/utils/session.dart';

/// 假用户服务：列表来自内存、写操作只记录，永不出网。
class _FakeUserService extends UserService {
  _FakeUserService(this.users) : super(HttpService(SessionManager()));

  final List<User> users;
  final List<(int, bool)> requiredCalls = [];
  final List<int> resetCalls = [];

  @override
  Future<List<User>> listUsers() async => users;

  @override
  Future<void> setUserTotpRequired(int userId, bool required) async {
    requiredCalls.add((userId, required));
  }

  @override
  Future<void> resetUserTotp(int userId) async {
    resetCalls.add(userId);
  }
}

/// 让 SnackBar 的 3 秒计时器走完，避免测试收尾时留下 pending timer
Future<void> _drainSnackBar(WidgetTester tester) async {
  await tester.pump(const Duration(seconds: 3));
  await tester.pumpAndSettle();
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

  // 三种状态：已启用 / 被强制未配置 / 未启用
  const users = <User>[
    User(
      id: 1,
      username: 'alice',
      role: 'user',
      enabled: true,
      totpEnabled: true,
      totpRequired: true,
    ),
    User(id: 2, username: 'bob', role: 'user', enabled: true, totpRequired: true),
    User(id: 3, username: 'carol', role: 'user', enabled: true),
  ];

  Widget harness(UserService service) {
    return ProviderScope(
      overrides: [
        userServiceProvider.overrideWithValue(service),
        userListProvider.overrideWith(
          (ref) => ref.watch(userServiceProvider).listUsers(),
        ),
      ],
      child: const MaterialApp(home: AdminUsersPage()),
    );
  }

  testWidgets('用户卡片展示 TOTP 三态徽标（已启用 / 强制·未配置 / 未启用）', (tester) async {
    final fake = _FakeUserService(users);
    await tester.pumpWidget(harness(fake));
    await tester.pumpAndSettle();

    expect(find.text('两步验证已启用'), findsOneWidget);
    expect(find.text('强制·未配置'), findsOneWidget);
    expect(find.text('未启用两步验证'), findsOneWidget);
  });

  testWidgets('菜单「强制两步验证」→ 调用服务端并刷新列表 + 提示', (tester) async {
    final fake = _FakeUserService(users);
    await tester.pumpWidget(harness(fake));
    await tester.pumpAndSettle();

    // 第 3 个卡片（carol，未强制）：打开菜单 → 强制两步验证
    await tester.tap(find.byType(PopupMenuButton<String>).at(2));
    await tester.pumpAndSettle();
    await tester.tap(find.text('强制两步验证'));
    await tester.pumpAndSettle();

    expect(fake.requiredCalls.single, (3, true));
    expect(find.textContaining('已强制「carol」启用两步验证'), findsOneWidget);
    await _drainSnackBar(tester);
  });

  testWidgets('菜单「取消强制两步验证」→ required=false', (tester) async {
    final fake = _FakeUserService(users);
    await tester.pumpWidget(harness(fake));
    await tester.pumpAndSettle();

    // 第 1 个卡片（alice，已被强制）
    await tester.tap(find.byType(PopupMenuButton<String>).at(0));
    await tester.pumpAndSettle();
    await tester.tap(find.text('取消强制两步验证'));
    await tester.pumpAndSettle();

    expect(fake.requiredCalls.single, (1, false));
    expect(find.textContaining('已取消「alice」的两步验证强制'), findsOneWidget);
    await _drainSnackBar(tester);
  });

  testWidgets('菜单「重置两步验证」→ 二次确认后调用并提示全部设备下线', (tester) async {
    final fake = _FakeUserService(users);
    await tester.pumpWidget(harness(fake));
    await tester.pumpAndSettle();

    // 第 2 个卡片（bob，被强制但未配置）
    await tester.tap(find.byType(PopupMenuButton<String>).at(1));
    await tester.pumpAndSettle();
    await tester.tap(find.text('重置两步验证'));
    await tester.pumpAndSettle();

    // 二次确认：被强制用户需要提示「重新配置」
    expect(find.textContaining('全部设备会立即下线'), findsOneWidget);
    expect(find.textContaining('并重新配置两步验证'), findsOneWidget);

    await tester.tap(find.text('确认重置'));
    await tester.pumpAndSettle();

    expect(fake.resetCalls.single, 2);
    expect(find.textContaining('已重置「bob」的两步验证，其全部设备已下线'), findsOneWidget);
    await _drainSnackBar(tester);
  });

  testWidgets('取消重置不产生任何调用', (tester) async {
    final fake = _FakeUserService(users);
    await tester.pumpWidget(harness(fake));
    await tester.pumpAndSettle();

    await tester.tap(find.byType(PopupMenuButton<String>).at(1));
    await tester.pumpAndSettle();
    await tester.tap(find.text('重置两步验证'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();

    expect(fake.resetCalls, isEmpty);
  });
}
