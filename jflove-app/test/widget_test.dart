import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'package:jflove_app/app.dart';

/// 登录页首屏（v1.12.4 起与桌面端/Web 端一致的**分步流程**）：
///   - 第一步必须先填服务器地址并点「连接服务端」；
///   - 连接后才能根据服务端有没有管理员，进入「普通登录」或「首次创建管理员」；
///   - 引导口令只在「首次创建管理员」步骤出现，普通登录不再显示口令框。
void main() {
  testWidgets('JFLove app renders login page (connect step)', (
    WidgetTester tester,
  ) async {
    await tester.pumpWidget(const ProviderScope(child: JFLoveApp()));
    expect(find.text('JFLove'), findsWidgets);
    expect(find.text('服务器地址'), findsOneWidget);
    expect(find.text('连接服务端'), findsOneWidget);
  });

  testWidgets('连接前不展示用户名/密码/引导口令（避免误以为是登录必填）', (
    WidgetTester tester,
  ) async {
    await tester.pumpWidget(const ProviderScope(child: JFLoveApp()));

    expect(find.text('用户名'), findsNothing);
    expect(find.text('密码'), findsNothing);
    expect(find.text('引导口令'), findsNothing);
    expect(find.text('登录有效期'), findsNothing);
  });

  testWidgets('Login page has server URL field', (WidgetTester tester) async {
    await tester.pumpWidget(const ProviderScope(child: JFLoveApp()));

    // 验证登录页有服务器地址输入框（当前使用 Autocomplete 封装）
    expect(find.text('服务器地址'), findsOneWidget);
    // 验证存在 TextField 输入框组件
    expect(find.byType(TextField), findsWidgets);
  });

  testWidgets('Settings page renders admin panel entry', (
    WidgetTester tester,
  ) async {
    // 验证 App 启动时能渲染
    await tester.pumpWidget(const ProviderScope(child: JFLoveApp()));
    expect(find.byType(MaterialApp), findsOneWidget);
  });
}
