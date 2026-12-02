import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../config/design_tokens.dart';
import '../../models/user.dart' show LoginStep;
import 'package:qr_flutter/qr_flutter.dart';
import '../../providers/session_provider.dart';
import '../../services/server_history_service.dart';
import '../../widgets/app_card.dart';

/// 登录页
///
/// 对标桌面端 `jflove-desktop/ui/src/pages/LoginPage.tsx`。
/// 功能：服务器地址 + 历史记录 + 密钥交换 + 管理员初始化 + 用户登录 + TTL 选择。
///
/// v1.5.0：唯一的「品牌时刻」页面 —— 背景改品牌光晕 + 极淡网格
/// （对标 Web 端 `AuthLayout` 的多层径向渐变），表单主体收进统一 `AppCard`，
/// Logo 用 `t.gradBrand` 渐变块，标题用渐变字，主按钮用 `PrimaryGradientButton`。
/// **登录逻辑（服务器地址历史、密钥交换、管理员初始化、错误文案）与 v1.4.2 完全一致。**
class LoginPage extends ConsumerStatefulWidget {
  const LoginPage({super.key});

  @override
  ConsumerState<LoginPage> createState() => _LoginPageState();
}

class _LoginPageState extends ConsumerState<LoginPage> {
  final _serverController = TextEditingController();
  final _usernameController = TextEditingController();
  final _passwordController = TextEditingController();
  int _selectedTtl = 2592000; // 默认 30 天（与桌面端一致）
  bool _isLoading = false;
  String? _errorMsg;

  // ── 两步验证（v1.11.0 认证体系 v2.0）──
  /// 当前登录步骤：`credentials` 凭据 / `totp-verify` 验证码 / `totp-setup` 首次配置
  String _loginStep = 'credentials';
  /// 中间态令牌（第一/二步之间传递）
  String _challengeToken = '';
  /// 首次配置时的 Base32 密钥（手动输入用）
  String _totpSecret = '';
  /// 首次配置时的 otpauth:// URI（生成二维码）
  String _totpUri = '';
  /// 用户输入的验证码
  final TextEditingController _totpController = TextEditingController();
  /// 配置成功后的一次性恢复码（只展示这一次）
  List<String> _recoveryCodes = const [];
  List<String> _serverHistory = [];

  static const _ttlOptions = {'1 天': 86400, '7 天': 604800, '30 天': 2592000};

  @override
  void initState() {
    super.initState();
    _restoreUserPreferences();
  }

  /// 恢复用户偏好：服务器地址、登录有效期
  Future<void> _restoreUserPreferences() async {
    final session = ref.read(sessionManagerProvider);
    final historyService = ServerHistoryService(session);

    // 1. 预填充上次成功连接的服务器地址（对标桌面端 get_default）
    if (session.serverUrl.isNotEmpty) {
      _serverController.text = session.serverUrl;
    } else {
      _serverController.text = 'http://localhost:8989';
    }

    // 2. 恢复登录有效期偏好（对标桌面端 load_local_session_max_seconds）
    if (session.localSessionMaxSeconds > 0) {
      _selectedTtl = session.localSessionMaxSeconds;
    }

    // 3. 预填充用户名（方便用户，安全：密码不预填充）
    if (session.username.isNotEmpty) {
      _usernameController.text = session.username;
    }

    // 4. 加载服务器历史
    if (mounted) {
      setState(() => _serverHistory = historyService.history);
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    // 品牌渐变上的文字 / 图标统一取 `onPrimary`（主题里即白色），
    // 保证亮暗两种主题下都能在渐变底上保持对比度。
    final onBrand = Theme.of(context).colorScheme.onPrimary;

    return Scaffold(
      // 无 AppBar：品牌光晕直接铺满整屏，与 Web 端登录页的居中卡片一致
      body: _BrandBackdrop(
        child: SafeArea(
          child: Center(
            child: SingleChildScrollView(
              padding: EdgeInsets.all(t.s4),
              child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 420),
                // 外阴影层（卡片自身是描边 + 极浅阴影，这里补一层品牌时刻的浮起感）
                child: Container(
                  decoration: BoxDecoration(
                    borderRadius: BorderRadius.circular(t.rLg),
                    boxShadow: t.e3,
                  ),
                  child: AppCard(
                    padding: EdgeInsets.all(t.s6),
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        // ── 品牌区：渐变 Logo + 渐变字标题 ──
                        Container(
                          width: 64,
                          height: 64,
                          alignment: Alignment.center,
                          decoration: BoxDecoration(
                            gradient: t.gradBrand,
                            borderRadius: BorderRadius.circular(t.rXl),
                            boxShadow: t.e2,
                          ),
                          child: Icon(
                            Icons.shield_outlined,
                            size: 30,
                            color: onBrand,
                          ),
                        ),
                        SizedBox(height: t.s3),
                        ShaderMask(
                          blendMode: BlendMode.srcIn,
                          shaderCallback: (bounds) =>
                              t.gradBrand.createShader(bounds),
                          child: const Text(
                            'JFLove',
                            style: TextStyle(
                              fontSize: 24,
                              fontWeight: FontWeight.w700,
                              letterSpacing: -0.4,
                            ),
                          ),
                        ),
                        SizedBox(height: t.s1),
                        Text(
                          '私有文档 & 笔记管理',
                          style: TextStyle(fontSize: 11.5, color: t.fgSubtle),
                        ),
                        SizedBox(height: t.s6),

                        // 服务器地址（带历史下拉建议）
                        Autocomplete<String>(
                          optionsBuilder: (textEditingValue) {
                            if (textEditingValue.text.isEmpty) {
                              return _serverHistory;
                            }
                            return _serverHistory.where(
                              (addr) => addr.contains(textEditingValue.text),
                            );
                          },
                          onSelected: (value) => _serverController.text = value,
                          fieldViewBuilder:
                              (
                                context,
                                textEditingController,
                                focusNode,
                                onSubmitted,
                              ) {
                                // 同步 Autocomplete 的 controller 到 _serverController
                                _serverController.text =
                                    textEditingController.text;
                                return TextField(
                                  controller: textEditingController,
                                  focusNode: focusNode,
                                  decoration: const InputDecoration(
                                    labelText: '服务器地址',
                                    hintText: 'http://192.168.1.100:8989',
                                    prefixIcon: Icon(Icons.dns_outlined),
                                  ),
                                  onSubmitted: (_) => onSubmitted(),
                                  onChanged: (v) =>
                                      _serverController.text = v,
                                );
                              },
                        ),
                        SizedBox(height: t.s3),

                        // 用户名
                        TextField(
                          controller: _usernameController,
                          decoration: const InputDecoration(
                            labelText: '用户名',
                            prefixIcon: Icon(Icons.person_outline),
                          ),
                        ),
                        SizedBox(height: t.s3),

                        // ── 步骤分支（v1.11.0 认证体系 v2.0）──
                        if (_loginStep == 'credentials') ...[
                          // 密码
                          TextField(
                            controller: _passwordController,
                            obscureText: true,
                            decoration: const InputDecoration(
                              labelText: '密码',
                              prefixIcon: Icon(Icons.lock_outline),
                            ),
                          ),
                          SizedBox(height: t.s3),

                          // Token 有效期
                          DropdownButtonFormField<int>(
                            initialValue: _selectedTtl,
                            decoration: const InputDecoration(
                              labelText: '登录有效期',
                              prefixIcon: Icon(Icons.timer_outlined),
                            ),
                            items: _ttlOptions.entries
                                .map(
                                  (e) => DropdownMenuItem(
                                    value: e.value,
                                    child: Text(e.key),
                                  ),
                                )
                                .toList(),
                            onChanged: (v) {
                              if (v != null) setState(() => _selectedTtl = v);
                            },
                          ),
                        ] else if (_loginStep == 'totp-verify') ...[
                          // 两步验证：输入验证码
                          Text(
                            '该账号已启用两步验证，请输入认证器 App 中显示的 6 位验证码。',
                            style: TextStyle(fontSize: 13, color: t.fgMuted),
                          ),
                          SizedBox(height: t.s3),
                          TextField(
                            controller: _totpController,
                            keyboardType: TextInputType.number,
                            autofocus: true,
                            maxLength: 9,
                            decoration: const InputDecoration(
                              labelText: '验证码',
                              prefixIcon: Icon(Icons.pin_outlined),
                              counterText: '',
                            ),
                          ),
                          Text(
                            '手机丢失时可用恢复码（格式 XXXX-XXXX）',
                            style: TextStyle(fontSize: 11, color: t.fgSubtle),
                          ),
                        ] else if (_loginStep == 'totp-setup') ...[
                          // 首次配置：显示密钥 + 二维码引导
                          Text(
                            '管理员要求启用两步验证。请用认证器 App 扫描下方二维码，'
                            '或手动输入密钥。',
                            style: TextStyle(fontSize: 13, color: t.fgMuted),
                          ),
                          SizedBox(height: t.s3),
                          if (_totpUri.isNotEmpty)
                            Center(
                              child: Container(
                                padding: EdgeInsets.all(t.s2),
                                color: Colors.white,
                                child: QrImageView(
                                  data: _totpUri,
                                  size: 168,
                                  backgroundColor: Colors.white,
                                ),
                              ),
                            ),
                          SizedBox(height: t.s3),
                          Container(
                            width: double.infinity,
                            padding: EdgeInsets.all(t.s2),
                            decoration: BoxDecoration(
                              color: t.bgSunken,
                              borderRadius: BorderRadius.circular(t.rMd),
                              border: Border.all(color: t.borderDefault),
                            ),
                            child: SelectableText(
                              _totpSecret,
                              style: TextStyle(
                                fontSize: 12, letterSpacing: 1.2,
                                color: t.fgDefault,
                              ),
                            ),
                          ),
                          SizedBox(height: t.s3),
                          TextField(
                            controller: _totpController,
                            keyboardType: TextInputType.number,
                            maxLength: 6,
                            autofocus: true,
                            decoration: const InputDecoration(
                              labelText: '认证器显示的 6 位验证码',
                              prefixIcon: Icon(Icons.pin_outlined),
                              counterText: '',
                            ),
                          ),
                        ] else ...[
                          // 恢复码展示（**只此一次**，必须让用户确认已保存）
                          Container(
                            padding: EdgeInsets.all(t.s3),
                            decoration: BoxDecoration(
                              color: AppTokens.warning500.withValues(
                                alpha: 0.10,
                              ),
                              borderRadius: BorderRadius.circular(t.rMd),
                              border: Border.all(
                                color: AppTokens.warning500.withValues(
                                  alpha: 0.35,
                                ),
                              ),
                            ),
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  '请立即保存以下恢复码',
                                  style: TextStyle(
                                    fontSize: 13, fontWeight: FontWeight.w600,
                                    color: t.fgDefault,
                                  ),
                                ),
                                SizedBox(height: t.s1),
                                Text(
                                  '手机丢失且无法接收验证码时可用。'
                                  '每个只能使用一次，离开此页后无法再次查看。',
                                  style: TextStyle(
                                    fontSize: 12, color: t.fgMuted,
                                  ),
                                ),
                              ],
                            ),
                          ),
                          SizedBox(height: t.s3),
                          Container(
                            width: double.infinity,
                            padding: EdgeInsets.all(t.s3),
                            decoration: BoxDecoration(
                              color: t.bgSunken,
                              borderRadius: BorderRadius.circular(t.rMd),
                              border: Border.all(color: t.borderDefault),
                            ),
                            child: Wrap(
                              spacing: t.s4,
                              runSpacing: t.s2,
                              children: _recoveryCodes
                                  .map((c) => SelectableText(
                                        c,
                                        style: TextStyle(
                                          fontSize: 13,
                                          fontFamily: 'monospace',
                                          color: t.fgDefault,
                                        ),
                                      ))
                                  .toList(),
                            ),
                          ),
                        ],

                        // 错误提示（文案与 v1.4.2 一致，仅换成语义色令牌）
                        if (_errorMsg != null) ...[
                          SizedBox(height: t.s3),
                          Container(
                            padding: EdgeInsets.all(t.s3),
                            decoration: BoxDecoration(
                              color: AppTokens.danger500.withValues(
                                alpha: 0.10,
                              ),
                              borderRadius: BorderRadius.circular(t.rMd),
                              border: Border.all(
                                color: AppTokens.danger500.withValues(
                                  alpha: 0.28,
                                ),
                              ),
                            ),
                            child: Row(
                              children: [
                                const Icon(
                                  Icons.error_outline_rounded,
                                  size: 18,
                                  color: AppTokens.danger500,
                                ),
                                SizedBox(width: t.s2),
                                Expanded(
                                  child: Text(
                                    _errorMsg!,
                                    style: const TextStyle(
                                      fontSize: 12.5,
                                      height: 1.5,
                                      color: AppTokens.danger500,
                                    ),
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ],

                        SizedBox(height: t.s6),

                        // 主操作按钮（按步骤切换）
                        PrimaryGradientButton(
                          label: _loginStep == 'totp-verify'
                              ? '验证并登录'
                              : _loginStep == 'totp-setup'
                                  ? '完成配置'
                                  : _loginStep == 'recovery-show'
                                      ? '我已保存，进入系统'
                                      : '登录',
                          icon: _loginStep == 'credentials'
                              ? Icons.login_rounded
                              : Icons.verified_user_outlined,
                          loading: _isLoading,
                          expand: true,
                          onPressed: _isLoading
                              ? null
                              : _loginStep == 'totp-verify'
                                  ? _handleTotpVerify
                                  : _loginStep == 'totp-setup'
                                      ? _handleTotpSetup
                                      : _loginStep == 'recovery-show'
                                          ? _finishSetup
                                          : _handleLogin,
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  /// 归一化服务器地址（v1.10.26，P5）
  ///
  /// 用户常直接填 `127.0.0.1:8989` 或 `server.example.com:8989`（漏了协议）。
  /// 原实现直接把它交给 Dio，Dio 抛 `FormatException: Scheme not starting with
  /// alphabetic character`，界面上就是一坨英文堆栈 —— 普通用户根本不知道
  /// 要补 `http://`。这里**自动补协议**，并把结果回写到输入框让用户看见。
  ///
  /// 规则：
  ///   - 已带 `http://` / `https://`（大小写不敏感）→ 原样返回
  ///   - 其它（含 `ftp://` 之类非 HTTP 协议）→ 统一补 `http://`
  ///     （本产品只支持 HTTP(S)，保留用户原样的非法协议没有意义）
  static String normalizeServerUrl(String raw) {
    final v = raw.trim();
    if (v.isEmpty) return v;
    final lower = v.toLowerCase();
    if (lower.startsWith('http://') || lower.startsWith('https://')) return v;
    // 去掉用户可能误填的前导斜杠，再补协议
    return 'http://${v.replaceFirst(RegExp(r'^/+'), '')}';
  }

  Future<void> _handleLogin() async {
    final serverUrl = normalizeServerUrl(_serverController.text);
    final username = _usernameController.text.trim();
    final password = _passwordController.text;

    if (serverUrl.isEmpty) {
      setState(() => _errorMsg = '请输入服务器地址');
      return;
    }
    // 把归一化结果回写，让用户看到实际用于连接的地址（避免"我明明填了"的困惑）
    if (_serverController.text != serverUrl) {
      _serverController.text = serverUrl;
    }
    if (username.isEmpty || password.isEmpty) {
      setState(() => _errorMsg = '请输入用户名和密码');
      return;
    }

    setState(() {
      _isLoading = true;
      _errorMsg = null;
    });

    try {
      final session = ref.read(sessionManagerProvider);
      session.serverUrl = serverUrl;

      final authService = ref.read(authServiceProvider);

      // 1. 密钥交换
      await authService.keyExchange();

      // 2. 检查管理员是否存在
      final exists = await authService.adminExists();

      if (!exists) {
        // 首次使用，注册管理员
        await authService.registerAdmin(username, password);
      }

      // 3. 登录（带 TTL）
      //
      // v1.11.0 认证体系 v2.0：登录可能是**两步的**。
      // 返回 LoginStep 表示需要继续（验证码 / 首次配置），此时**不能**跳转。
      final result = await authService.login(
        username, password, maxSeconds: _selectedTtl,
      );

      if (result is LoginStep) {
        if (mounted) {
          setState(() {
            _challengeToken = result.challengeToken;
            _totpSecret = result.secretBase32;
            _totpUri = result.provisioningUri;
            _loginStep = result.needsSetup ? 'totp-setup' : 'totp-verify';
            _totpController.clear();
          });
        }
        return;  // 停在 TOTP 步骤，不跳转
      }

      // 4. 保存服务器地址到历史
      final historyService = ServerHistoryService(session);
      await historyService.addServer(serverUrl);

      if (mounted) context.go('/');
    } catch (e) {
      setState(
        () => _errorMsg = e.toString().replaceAll(RegExp(r'^Exception: '), ''),
      );
    } finally {
      if (mounted) setState(() => _isLoading = false);
    }
  }

  /// 登录第二步：提交 TOTP 验证码。
  Future<void> _handleTotpVerify() async {
    final code = _totpController.text.replaceAll(RegExp(r'\s'), '');
    if (code.isEmpty) {
      setState(() => _errorMsg = '请输入验证码');
      return;
    }
    setState(() { _isLoading = true; _errorMsg = null; });
    try {
      final authService = ref.read(authServiceProvider);
      await authService.verifyTotp(
        challengeToken: _challengeToken, code: code,
        maxSeconds: _selectedTtl,
      );
      final session = ref.read(sessionManagerProvider);
      final historyService = ServerHistoryService(session);
      await historyService.addServer(session.serverUrl);
      if (mounted) context.go('/');
    } catch (e) {
      // 失败不清空 challengeToken（服务端允许 3 次重试）
      setState(() {
        _errorMsg = e.toString().replaceAll(RegExp(r'^Exception: '), '');
        _totpController.clear();
      });
    } finally {
      if (mounted) setState(() => _isLoading = false);
    }
  }

  /// 登录第二步（另一分支）：完成 TOTP 首次配置。
  Future<void> _handleTotpSetup() async {
    final code = _totpController.text.replaceAll(RegExp(r'\s'), '');
    if (code.isEmpty) {
      setState(() => _errorMsg = '请输入认证器上显示的验证码');
      return;
    }
    setState(() { _isLoading = true; _errorMsg = null; });
    try {
      final authService = ref.read(authServiceProvider);
      final (_, codes) = await authService.confirmTotpSetup(
        challengeToken: _challengeToken, code: code,
        maxSeconds: _selectedTtl,
      );
      // 恢复码只此一次，必须先展示给用户保存 —— 不立即跳转
      if (mounted) {
        setState(() { _recoveryCodes = codes; _loginStep = 'recovery-show'; });
      }
    } catch (e) {
      setState(() {
        _errorMsg = e.toString().replaceAll(RegExp(r'^Exception: '), '');
        _totpController.clear();
      });
    } finally {
      if (mounted) setState(() => _isLoading = false);
    }
  }

  /// 用户确认已保存恢复码 → 进入系统。
  Future<void> _finishSetup() async {
    final session = ref.read(sessionManagerProvider);
    final historyService = ServerHistoryService(session);
    await historyService.addServer(session.serverUrl);
    if (mounted) context.go('/');
  }

  @override
  void dispose() {
    _serverController.dispose();
    _usernameController.dispose();
    _passwordController.dispose();
    _totpController.dispose();
    super.dispose();
  }
}

/// 品牌背景（对标 Web 端 `AuthLayout` 的多层径向渐变光晕 + 极淡网格）
///
/// 三层径向光晕全部取令牌语义色（品牌 / 强调 / 信息），透明度压到很低，
/// 避免抢走表单卡片的注意力；网格只用 `borderSubtle`，亮暗主题自动跟随。
class _BrandBackdrop extends StatelessWidget {
  const _BrandBackdrop({required this.child});

  final Widget child;

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    // 渐变的收尾色：画布色的完全透明版，避免引入颜色字面量
    final fade = t.bgCanvas.withValues(alpha: 0);

    return Stack(
      fit: StackFit.expand,
      children: [
        DecoratedBox(
          decoration: BoxDecoration(
            color: t.bgCanvas,
            gradient: RadialGradient(
              center: const Alignment(-0.85, -1),
              radius: 1.3,
              colors: [AppTokens.brand500.withValues(alpha: 0.18), fade],
              stops: const [0, 0.62],
            ),
          ),
        ),
        DecoratedBox(
          decoration: BoxDecoration(
            gradient: RadialGradient(
              center: const Alignment(1, -0.9),
              radius: 1.1,
              colors: [AppTokens.accent500.withValues(alpha: 0.13), fade],
              stops: const [0, 0.58],
            ),
          ),
        ),
        DecoratedBox(
          decoration: BoxDecoration(
            gradient: RadialGradient(
              center: const Alignment(0.1, 1.15),
              radius: 1,
              colors: [AppTokens.info500.withValues(alpha: 0.10), fade],
              stops: const [0, 0.6],
            ),
          ),
        ),
        // 极淡网格（28pt 栅格），给品牌光晕一层秩序感
        CustomPaint(painter: _GridPainter(color: t.borderSubtle)),
        child,
      ],
    );
  }
}

/// 背景网格线（只画线，不填充，保证内容区域干净）
class _GridPainter extends CustomPainter {
  const _GridPainter({required this.color});

  final Color color;

  /// 网格步长（28pt）
  static const double step = 28;

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = color
      ..strokeWidth = 1;
    for (var x = 0.0; x <= size.width; x += step) {
      canvas.drawLine(Offset(x, 0), Offset(x, size.height), paint);
    }
    for (var y = 0.0; y <= size.height; y += step) {
      canvas.drawLine(Offset(0, y), Offset(size.width, y), paint);
    }
  }

  @override
  bool shouldRepaint(_GridPainter oldDelegate) => oldDelegate.color != color;
}
