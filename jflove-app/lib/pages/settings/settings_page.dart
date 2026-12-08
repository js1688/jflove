import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:qr_flutter/qr_flutter.dart';

import '../../config/design_tokens.dart';
import '../../providers/admin_provider.dart';
import '../../providers/note_provider.dart';
import '../../providers/session_provider.dart';
import '../../providers/theme_provider.dart';
import '../../services/auth_service.dart';
import '../../services/note_service.dart';
import '../../services/disk_service.dart';
import '../../services/user_service.dart';
import '../../utils/exception.dart';
import '../../utils/http_service.dart';
import '../../widgets/app_card.dart';
import '../../widgets/empty_state.dart';

/// 设置页
class SettingsPage extends ConsumerWidget {
  const SettingsPage({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final session = ref.watch(sessionManagerProvider);

    return Scaffold(
      appBar: AppBar(title: const Text('设置')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          // ---- 服务器 ----
          _SectionCard(
            title: '服务器',
            icon: Icons.dns,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                _InfoRow(
                  label: '当前地址',
                  value: session.serverUrl.isEmpty ? '未设置' : session.serverUrl,
                ),
                const SizedBox(height: 12),
                SizedBox(
                  width: double.infinity,
                  child: FilledButton.tonalIcon(
                    icon: const Icon(Icons.edit, size: 18),
                    label: const Text('修改服务器地址'),
                    onPressed: () => _showServerUrlDialog(context, ref),
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 12),
          // ---- 安全状态 ----
          _SectionCard(
            title: '安全状态',
            icon: Icons.lock_outline,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                _StatusRow(
                  icon: Icons.wifi,
                  label: '会话状态',
                  value: session.isSessionReady ? '已加密' : '未加密',
                  isActive: session.isSessionReady,
                ),
                if (session.sessionId.isNotEmpty) ...[
                  const SizedBox(height: 4),
                  _InfoRow(
                    label: 'Session ID',
                    value:
                        '${session.sessionId.substring(0, session.sessionId.length > 8 ? 8 : session.sessionId.length)}...',
                  ),
                ],
                if (session.keyExchangeTime > 0) ...[
                  const SizedBox(height: 4),
                  _InfoRow(
                    label: '密钥交换',
                    value:
                        '${(DateTime.now().millisecondsSinceEpoch / 1000 - session.keyExchangeTime).round() ~/ 60} 分钟前',
                  ),
                ],
                const SizedBox(height: 12),
                SizedBox(
                  width: double.infinity,
                  child: OutlinedButton.icon(
                    icon: const Icon(Icons.refresh, size: 18),
                    label: const Text('刷新会话密钥'),
                    onPressed: () async {
                      try {
                        final http = HttpService(session);
                        final authService = AuthService(http, session);
                        await authService.keyExchange();
                        if (context.mounted) {
                          _showSuccessSnackBar(context, '会话密钥已刷新');
                        }
                      } catch (e) {
                        if (context.mounted) {
                          _showErrorSnackBar(context, '刷新失败: $e');
                        }
                      }
                    },
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 12),
          // ---- 外观（v1.5.0 新增：三态主题切换） ----
          const _ThemeModeCard(),
          const SizedBox(height: 12),
          // ---- 笔记目录配置 ----
          _NotesDirConfigCard(),
          const SizedBox(height: 12),
          // ---- 账号 ----
          _SectionCard(
            title: '账号',
            icon: Icons.person_outline,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                _InfoRow(label: '用户名', value: session.username),
                const SizedBox(height: 4),
                _StatusRow(
                  icon: Icons.badge,
                  label: '角色',
                  value: session.role == 'admin' ? '管理员' : '普通用户',
                  isActive: true,
                ),
                if (session.tokenExpiresAt > 0) ...[
                  const SizedBox(height: 4),
                  _InfoRow(
                    label: 'Token 过期',
                    value: DateTime.fromMillisecondsSinceEpoch(
                      (session.tokenExpiresAt * 1000).toInt(),
                    ).toString().substring(0, 19),
                  ),
                ],
                const SizedBox(height: 12),
                SizedBox(
                  width: double.infinity,
                  child: OutlinedButton.icon(
                    icon: const Icon(
                      Icons.logout,
                      size: 18,
                      color: AppTokens.danger500,
                    ),
                    label: const Text(
                      '退出登录',
                      style: TextStyle(color: AppTokens.danger500),
                    ),
                    onPressed: () async {
                      final http = HttpService(session);
                      final authService = AuthService(http, session);
                      await authService.logout();
                      if (context.mounted) {
                        context.go('/login');
                      }
                    },
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 12),
          // ---- 账号安全（v1.11.2：自助改密 / 两步验证） ----
          const AccountSecurityCard(),
          const SizedBox(height: 12),
          // ---- 管理面板（仅 admin） ----
          if (session.isAdmin) ...[
            _SectionCard(
              title: '管理面板',
              icon: Icons.admin_panel_settings_outlined,
              child: Column(
                children: [
                  _AdminListTile(
                    icon: Icons.people_outline,
                    title: '用户管理',
                    onTap: () => context.push('/admin/users'),
                  ),
                  const Divider(height: 1, indent: 16),
                  _AdminListTile(
                    icon: Icons.cloud_outlined,
                    title: '磁盘管理',
                    onTap: () => context.push('/admin/disks'),
                  ),
                  const Divider(height: 1, indent: 16),
                  _AdminListTile(
                    icon: Icons.security_outlined,
                    title: '权限配置',
                    onTap: () => context.push('/admin/permissions'),
                  ),
                  const Divider(height: 1, indent: 16),
                  _AdminListTile(
                    icon: Icons.tune,
                    title: '系统设置',
                    onTap: () => context.push('/admin/system'),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 12),
                  const SizedBox(height: 12),
          ],
          // ---- 关于 ----
          _SectionCard(
            title: '关于',
            icon: Icons.info_outline,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                _InfoRow(label: '版本', value: 'v1.11.2'),
                const SizedBox(height: 6),
                Text(
                  '私有文档 & 笔记管理系统',
                  style: TextStyle(fontSize: 12.5, color: context.tokens.fgMuted),
                ),
                const SizedBox(height: 4),
                Text(
                  'X25519 ECDH + ChaCha20-Poly1305 + ES256 JWT',
                  style: TextStyle(
                    fontSize: 11,
                    color: context.tokens.fgSubtle,
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 32),
        ],
      ),
    );
  }

  /// 修改服务器地址对话框
  Future<void> _showServerUrlDialog(BuildContext context, WidgetRef ref) async {
    final session = ref.read(sessionManagerProvider);
    final controller = TextEditingController(text: session.serverUrl);

    final newUrl = await showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('修改服务器地址'),
        content: TextField(
          controller: controller,
          decoration: const InputDecoration(
            labelText: '服务器地址',
            hintText: 'http://192.168.1.100:8989',
            prefixIcon: Icon(Icons.dns),
          ),
          autofocus: true,
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(ctx, controller.text.trim()),
            child: const Text('确定'),
          ),
        ],
      ),
    );

    if (newUrl != null && newUrl.isNotEmpty && newUrl != session.serverUrl) {
      session.serverUrl = newUrl;
      await session.saveToStorage();
      ref.invalidate(sessionManagerProvider);
      if (context.mounted) {
        _showSuccessSnackBar(context, '服务器地址已更新');
      }
    }
  }
}

// ============ 页内通用提示 ============
// 设置页与「账号安全」卡片共用同一套 SnackBar 形态（原先仅在 SettingsPage 内，
// v1.11.2 提到文件级，避免卡片再抄一遍）。

/// 成功提示
void _showSuccessSnackBar(BuildContext context, String message) {
  ScaffoldMessenger.of(context).showSnackBar(
    SnackBar(
      content: Row(
        children: [
          const Icon(
            Icons.check_circle_outline,
            color: Colors.white,
            size: 20,
          ),
          const SizedBox(width: 12),
          Expanded(child: Text(message)),
        ],
      ),
      behavior: SnackBarBehavior.floating,
      margin: const EdgeInsets.fromLTRB(16, 0, 16, 16),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
      duration: const Duration(seconds: 3),
    ),
  );
}

/// 失败提示
void _showErrorSnackBar(BuildContext context, String message) {
  ScaffoldMessenger.of(context).showSnackBar(
    SnackBar(
      content: Row(
        children: [
          const Icon(Icons.error_outline, color: Colors.white, size: 20),
          const SizedBox(width: 12),
          Expanded(child: Text(message)),
        ],
      ),
      behavior: SnackBarBehavior.floating,
      margin: const EdgeInsets.fromLTRB(16, 0, 16, 16),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
      duration: const Duration(seconds: 3),
    ),
  );
}

// ============ 子组件 ============

/// 外观卡片：三态主题切换（v1.5.0 新增）
///
/// 与桌面端托盘「主题」子菜单、Web 端 ThemeToggle 语义一致：
/// 跟随系统 / 亮色 / 暗色。选择会立即生效并持久化（`themeModeProvider`）。
class _ThemeModeCard extends ConsumerWidget {
  const _ThemeModeCard();

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final t = context.tokens;
    final current = ref.watch(themeModeProvider);

    return AppCard(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Container(
                width: 26,
                height: 26,
                decoration: BoxDecoration(
                  color: t.bgActive,
                  borderRadius: BorderRadius.circular(t.rSm),
                ),
                child: const Icon(
                  Icons.brightness_6_outlined,
                  size: 15,
                  color: AppTokens.brand600,
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  '外观',
                  style: TextStyle(
                    fontSize: 14.5,
                    fontWeight: FontWeight.w600,
                    color: t.fgDefault,
                  ),
                ),
              ),
              AppBadge(current.label, tone: BadgeTone.brand),
            ],
          ),
          const SizedBox(height: 12),
          // 三选一分段控件：跟随系统 / 亮色 / 暗色
          Container(
            padding: const EdgeInsets.all(3),
            decoration: BoxDecoration(
              color: t.bgSunken,
              borderRadius: BorderRadius.circular(t.rMd),
            ),
            child: Row(
              children: [
                for (final mode in AppThemeMode.values)
                  Expanded(
                    child: _ThemeModeOption(
                      mode: mode,
                      selected: mode == current,
                      onTap: () => ref
                          .read(themeModeProvider.notifier)
                          .setMode(mode),
                    ),
                  ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

/// 外观分段控件的单个选项
class _ThemeModeOption extends StatelessWidget {
  const _ThemeModeOption({
    required this.mode,
    required this.selected,
    required this.onTap,
  });

  final AppThemeMode mode;
  final bool selected;
  final VoidCallback onTap;

  /// 每个模式对应的图标（语义化，避免只用文字）
  IconData get _icon {
    switch (mode) {
      case AppThemeMode.system:
        return Icons.brightness_auto_outlined;
      case AppThemeMode.light:
        return Icons.light_mode_outlined;
      case AppThemeMode.dark:
        return Icons.dark_mode_outlined;
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(t.rSm),
        child: AnimatedContainer(
          duration: t.durFast,
          padding: const EdgeInsets.symmetric(vertical: 9),
          decoration: BoxDecoration(
            color: selected ? t.bgSurface : Colors.transparent,
            borderRadius: BorderRadius.circular(t.rSm),
            boxShadow: selected ? t.e1 : null,
          ),
          child: Row(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Icon(
                _icon,
                size: 15,
                color: selected ? AppTokens.brand600 : t.fgMuted,
              ),
              const SizedBox(width: 6),
              Text(
                mode.label,
                style: TextStyle(
                  fontSize: 12.5,
                  fontWeight: selected ? FontWeight.w600 : FontWeight.w400,
                  color: selected ? t.fgDefault : t.fgMuted,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// 带图标的分组卡片（v1.5.0：改用统一 AppCard + 设计令牌）
class _SectionCard extends StatelessWidget {
  final String title;
  final IconData icon;
  final Widget child;

  const _SectionCard({
    required this.title,
    required this.icon,
    required this.child,
  });

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return AppCard(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Container(
                width: 26,
                height: 26,
                decoration: BoxDecoration(
                  color: t.bgActive,
                  borderRadius: BorderRadius.circular(t.rSm),
                ),
                child: Icon(icon, size: 15, color: AppTokens.brand600),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  title,
                  style: TextStyle(
                    fontSize: 14.5,
                    fontWeight: FontWeight.w600,
                    color: t.fgDefault,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          child,
        ],
      ),
    );
  }
}

/// 信息行（标签 + 值）

class _InfoRow extends StatelessWidget {
  final String label;
  final String value;

  const _InfoRow({required this.label, required this.value});

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        SizedBox(
          width: 90,
          child: Text(
            label,
            style: TextStyle(fontSize: 12.5, color: t.fgMuted),
          ),
        ),
        Expanded(
          child: Text(
            value,
            style: TextStyle(fontSize: 13.5, color: t.fgDefault, height: 1.4),
          ),
        ),
      ],
    );
  }
}

/// 状态行（带状态徽标）
class _StatusRow extends StatelessWidget {
  final IconData icon;
  final String label;
  final String value;
  final bool isActive;

  const _StatusRow({
    required this.icon,
    required this.label,
    required this.value,
    required this.isActive,
  });

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return Row(
      children: [
        SizedBox(
          width: 90,
          child: Text(
            label,
            style: TextStyle(fontSize: 12.5, color: t.fgMuted),
          ),
        ),
        AppBadge(
          value,
          icon: icon,
          tone: isActive ? BadgeTone.success : BadgeTone.neutral,
        ),
      ],
    );
  }
}

/// 管理面板列表项
class _AdminListTile extends StatelessWidget {
  final IconData icon;
  final String title;
  final VoidCallback onTap;

  const _AdminListTile({
    required this.icon,
    required this.title,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return ListTile(
      leading: Icon(icon),
      title: Text(title),
      trailing: const Icon(Icons.chevron_right, size: 20),
      onTap: onTap,
      contentPadding: const EdgeInsets.symmetric(horizontal: 4),
    );
  }
}

class _NotesDirConfigCard extends ConsumerStatefulWidget {
  @override
  ConsumerState<_NotesDirConfigCard> createState() =>
      _NotesDirConfigCardState();
}

class _NotesDirConfigCardState extends ConsumerState<_NotesDirConfigCard> {
  /// 当前配置的快照，null 表示加载中/未配置
  _NotesDiskSnapshot? _snapshot;
  bool _loading = true;
  String? _errorMsg;

  @override
  void initState() {
    super.initState();
    _loadConfig();
  }

  Future<void> _loadConfig() async {
    setState(() {
      _loading = true;
      _errorMsg = null;
    });
    try {
      final session = ref.read(sessionManagerProvider);
      final http = HttpService(session);
      final noteService = NoteService(http);
      final result = await noteService.getNotesDiskConfig();
      final disks =
          (result['disks'] as List<dynamic>?)
              ?.map((e) => e as Map<String, dynamic>)
              .toList() ??
          [];
      final diskId = result['disk_id'] as int?;
      final path = result['path'] as String? ?? '';
      setState(() {
        _snapshot = _NotesDiskSnapshot(
          diskId: diskId,
          path: path,
          disks: disks,
        );
        _loading = false;
      });
    } catch (e) {
      setState(() {
        _errorMsg = e.toString();
        _loading = false;
      });
    }
  }

  String _formatCurrent() {
    if (_snapshot == null) return '未配置';
    if (_snapshot!.diskId == null) return '未配置';
    final diskName = _snapshot!.disks
        .where((d) => d['id'] == _snapshot!.diskId)
        .map((d) => d['name'] as String)
        .firstOrNull;
    final diskLabel = diskName ?? '磁盘#${_snapshot!.diskId}';
    final pathLabel = _snapshot!.path.isEmpty ? '（根目录）' : _snapshot!.path;
    return '$diskLabel / $pathLabel';
  }

  Future<void> _openConfigDialog() async {
    final session = ref.read(sessionManagerProvider);
    final http = HttpService(session);
    final noteService = NoteService(http);
    final diskService = DiskService(http);

    // 传入当前快照，若未加载则重新获取
    final snapshot = _snapshot ?? await _fetchSnapshot(noteService);
    if (!mounted) return;

    final result = await showDialog<_NotesDiskSnapshot>(
      context: context,
      builder: (ctx) => _NotesDirDialog(
        initial: snapshot,
        diskService: diskService,
        noteService: noteService,
      ),
    );

    if (result != null && mounted) {
      try {
        await noteService.setNotesDiskConfig(result.diskId, path: result.path);
        setState(() => _snapshot = result);
        // 笔记页持有的是旧的 FutureProvider 缓存；目录变更后让它重新加载。
        ref.invalidate(noteListProvider);
        if (mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(content: Text('笔记目录已设置为：${_formatCurrent()}')),
          );
        }
      } catch (e) {
        if (mounted) {
          ScaffoldMessenger.of(
            context,
          ).showSnackBar(SnackBar(content: Text('保存失败: $e')));
        }
      }
    }
  }

  Future<_NotesDiskSnapshot> _fetchSnapshot(NoteService noteService) async {
    final result = await noteService.getNotesDiskConfig();
    final disks =
        (result['disks'] as List<dynamic>?)
            ?.map((e) => e as Map<String, dynamic>)
            .toList() ??
        [];
    return _NotesDiskSnapshot(
      diskId: result['disk_id'] as int?,
      path: result['path'] as String? ?? '',
      disks: disks,
    );
  }

  @override
  Widget build(BuildContext context) {
    return _SectionCard(
      title: '笔记目录',
      icon: Icons.menu_book_outlined,
      child: _loading
          ? const SizedBox(
              height: 24,
              child: Center(child: LinearProgressIndicator()),
            )
          : Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                _InfoRow(label: '当前配置', value: _formatCurrent()),
                if (_errorMsg != null) ...[
                  const SizedBox(height: 4),
                  Text(
                    '加载失败: $_errorMsg',
                    style: const TextStyle(
                      fontSize: 12,
                      color: AppTokens.danger500,
                    ),
                  ),
                ],
                const SizedBox(height: 12),
                SizedBox(
                  width: double.infinity,
                  child: FilledButton.tonalIcon(
                    icon: const Icon(Icons.edit, size: 18),
                    label: const Text('配置笔记目录'),
                    onPressed: _openConfigDialog,
                  ),
                ),
              ],
            ),
    );
  }
}

/// 笔记目录配置快照
class _NotesDiskSnapshot {
  final int? diskId;
  final String path;
  final List<Map<String, dynamic>> disks;

  const _NotesDiskSnapshot({
    this.diskId,
    this.path = '',
    this.disks = const [],
  });
}

/// 笔记目录配置对话框
class _NotesDirDialog extends StatefulWidget {
  final _NotesDiskSnapshot initial;
  final DiskService diskService;
  final NoteService noteService;

  const _NotesDirDialog({
    required this.initial,
    required this.diskService,
    required this.noteService,
  });

  @override
  State<_NotesDirDialog> createState() => _NotesDirDialogState();
}

class _NotesDirDialogState extends State<_NotesDirDialog> {
  late int? _selectedDiskId;
  late String _selectedPath;
  late List<Map<String, dynamic>> _disks;
  List<Map<String, dynamic>> _subdirs = [];
  List<String> _pathStack = [''];
  bool _loadingDirs = false;

  @override
  void initState() {
    super.initState();
    _selectedDiskId = widget.initial.diskId;
    _selectedPath = widget.initial.path;
    _disks = widget.initial.disks;
    _pathStack = [_selectedPath.isEmpty ? '' : _selectedPath];
    if (_selectedDiskId != null) {
      _loadSubdirs();
    }
  }

  Future<void> _loadSubdirs() async {
    if (_selectedDiskId == null) return;
    setState(() => _loadingDirs = true);
    try {
      final dirs = await widget.diskService.browseDirs(
        _selectedDiskId!,
        path: _pathStack.last,
      );
      if (mounted) {
        setState(() {
          _subdirs = dirs;
          _loadingDirs = false;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _subdirs = [];
          _loadingDirs = false;
        });
      }
    }
  }

  void _onDiskChanged(int? diskId) {
    setState(() {
      _selectedDiskId = diskId;
      _pathStack = [''];
      _selectedPath = '';
    });
    if (diskId != null) _loadSubdirs();
  }

  void _enterDir(String dirPath) {
    setState(() {
      _pathStack.add(dirPath);
    });
    _loadSubdirs();
  }

  void _goBack() {
    if (_pathStack.length > 1) {
      setState(() {
        _pathStack.removeLast();
      });
      _loadSubdirs();
    }
  }

  void _goRoot() {
    setState(() {
      _pathStack = [''];
    });
    _loadSubdirs();
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final currentPath = _pathStack.last;
    return AlertDialog(
      title: const Text('配置笔记目录'),
      content: SizedBox(
        width: 360,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('第 1 步：选择虚拟磁盘'),
            const SizedBox(height: 4),
            DropdownButtonFormField<int>(
              initialValue: _selectedDiskId,
              decoration: const InputDecoration(
                isDense: true,
                contentPadding: EdgeInsets.symmetric(
                  horizontal: 12,
                  vertical: 8,
                ),
              ),
              hint: const Text('选择磁盘'),
              items: _disks.map((d) {
                final id = d['id'] as int;
                return DropdownMenuItem<int>(
                  value: id,
                  child: Text(d['name'] as String),
                );
              }).toList(),
              onChanged: _onDiskChanged,
            ),
            const SizedBox(height: 12),
            const Text('第 2 步：浏览并选择子目录'),
            const SizedBox(height: 4),
            Row(
              children: [
                Expanded(
                  child: Text(
                    '路径: /${currentPath.isEmpty ? "" : currentPath}',
                    style: theme.textTheme.bodySmall,
                    overflow: TextOverflow.ellipsis,
                  ),
                ),
                if (_pathStack.length > 1)
                  IconButton(
                    icon: const Icon(Icons.arrow_upward, size: 18),
                    tooltip: '返回上级',
                    onPressed: _goBack,
                    visualDensity: VisualDensity.compact,
                  ),
                IconButton(
                  icon: const Icon(Icons.home, size: 18),
                  tooltip: '根目录',
                  onPressed: _goRoot,
                  visualDensity: VisualDensity.compact,
                ),
              ],
            ),
            const SizedBox(height: 4),
            _selectedDiskId == null
                ? Padding(
                    padding: const EdgeInsets.symmetric(vertical: 20),
                    child: EmptyState(
                      icon: Icons.folder_off_outlined,
                      title: '请先选择虚拟磁盘',
                      subtitle: '选择磁盘后可浏览并挑选笔记目录',
                    ),
                  )
                : _loadingDirs
                ? const ListSkeleton(rows: 3)
                : _subdirs.isEmpty
                ? const Padding(
                    padding: EdgeInsets.symmetric(vertical: 20),
                    child: EmptyState(
                      icon: Icons.folder_open_outlined,
                      title: '此目录下没有子文件夹',
                      subtitle: '可直接使用当前目录作为笔记目录',
                    ),
                  )
                : SizedBox(
                    height: 180,
                    child: ListView.builder(
                      itemCount: _subdirs.length,
                      itemBuilder: (ctx, i) {
                        final dir = _subdirs[i];
                        return ListTile(
                          dense: true,
                          leading: const Icon(Icons.folder_outlined, size: 20),
                          title: Text(dir['name'] as String),
                          onTap: () => _enterDir(dir['path'] as String),
                        );
                      },
                    ),
                  ),
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('取消'),
        ),
        FilledButton(
          onPressed: () {
            if (_selectedDiskId == null) return;
            Navigator.pop(
              context,
              _NotesDiskSnapshot(
                diskId: _selectedDiskId,
                path: currentPath,
                disks: _disks,
              ),
            );
          },
          child: const Text('确定'),
        ),
      ],
    );
  }
}

// ============ 账号安全（v1.11.2）============

/// 自己的两步验证状态快照（对应 `GET /api/v1/users/me/totp`）
typedef _TotpStatusSnapshot = ({
  bool enabled,
  bool required,
  String confirmedAt,
});

/// 「账号安全」卡片（v1.11.2）
///
/// 需求 `文档记录/需求文档/v1.11.2.md` FR-1 / AC-1~AC-4 的移动端落点：
///
/// 1. **修改密码**：原密码 + 新密码 + 确认。成功后服务端递增 `token_version`
///    并吊销全部 refresh token —— 因此这里必须**清空本地会话并回登录页**，
///    否则界面会停留在「点了没反应、但其实令牌已失效」的假登录态。
/// 2. **两步验证**：展示「已启用 / 未启用 / 被管理员强制」。
///    - 未启用 → 开启向导：二维码 + Base32 + 6 位验证码 + 8 个一次性恢复码；
///    - 已启用 → 重置：输入当前密码（防会话劫持），成功后清会话回登录页。
/// 3. 管理员账号**恒强制**，本卡片只提供「开启 / 重置」，
///    **不提供「关闭」语义**（需求 §5 决策：避免绕过管理员强制）。
class AccountSecurityCard extends ConsumerStatefulWidget {
  const AccountSecurityCard({super.key});

  @override
  ConsumerState<AccountSecurityCard> createState() =>
      _AccountSecurityCardState();
}

class _AccountSecurityCardState extends ConsumerState<AccountSecurityCard> {
  _TotpStatusSnapshot? _status;
  bool _loading = true;
  String? _error;

  @override
  void initState() {
    super.initState();
    _loadStatus();
  }

  /// 拉取自己的 TOTP 状态（失败时展示可读文案 + 重试，不静默）
  Future<void> _loadStatus() async {
    if (!mounted) return;
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final status = await ref.read(userServiceProvider).getMyTotpStatus();
      if (!mounted) return;
      setState(() {
        _status = status;
        _loading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = userFacingError(e, fallback: '两步验证状态加载失败');
        _loading = false;
      });
    }
  }

  /// 状态文案：已启用 / 强制启用（未配置）/ 未启用
  String get _statusLabel {
    final status = _status;
    if (status == null) return '未知';
    if (status.enabled) return '已启用';
    if (status.required) return '强制启用（未配置）';
    return '未启用';
  }

  /// 修改密码：服务端成功后**必须先清会话再跳转**（令牌已被吊销）
  Future<void> _onChangePassword() async {
    final done = await showDialog<bool>(
      context: context,
      builder: (ctx) =>
          ChangePasswordDialog(service: ref.read(userServiceProvider)),
    );
    if (done != true || !mounted) return;
    await _logoutToLogin('密码已修改，请使用新密码重新登录');
  }

  /// 开启两步验证向导（成功后刷新状态；不需要清会话）
  Future<void> _onBeginTotpSetup() async {
    final enabled = await showDialog<bool>(
      context: context,
      barrierDismissible: false,
      builder: (ctx) =>
          TotpSetupDialog(service: ref.read(userServiceProvider)),
    );
    if (enabled != true || !mounted) return;
    await _loadStatus();
    if (mounted) _showSuccessSnackBar(context, '两步验证已开启');
  }

  /// 重置两步验证（验当前密码；成功后服务端吊销全部令牌 → 清会话回登录页）
  Future<void> _onResetTotp() async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (ctx) => ResetTotpDialog(
        service: ref.read(userServiceProvider),
        required: _status?.required ?? false,
      ),
    );
    if (confirmed != true || !mounted) return;
    await _logoutToLogin('两步验证已重置，请重新登录');
  }

  /// 清空本地会话（token / refresh token / session key）并回登录页。
  ///
  /// 服务端在改密 / 重置 TOTP 时已经吊销全部令牌，本地若不清理，
  /// 下次请求只会得到 401；这里主动清干净并给出提示。
  Future<void> _logoutToLogin(String message) async {
    await ref.read(sessionManagerProvider).clear();
    if (!mounted) return;
    _showSuccessSnackBar(context, message);
    context.go('/login');
  }

  @override
  Widget build(BuildContext context) {
    final status = _status;
    final t = context.tokens;
    return _SectionCard(
      title: '账号安全',
      icon: Icons.shield_outlined,
      child: _loading
          ? const SizedBox(
              height: 24,
              child: Center(child: LinearProgressIndicator()),
            )
          : Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                _StatusRow(
                  icon: status?.enabled == true
                      ? Icons.verified_user_outlined
                      : Icons.gpp_maybe_outlined,
                  label: '两步验证',
                  value: _statusLabel,
                  isActive: status?.enabled == true,
                ),
                if (status != null && status.required && !status.enabled) ...[
                  const SizedBox(height: 6),
                  const Text(
                    '管理员已强制启用两步验证，完成配置后才能正常登录；'
                    '重置后仍需重新配置。',
                    style: TextStyle(
                      fontSize: 12,
                      color: AppTokens.warning500,
                      height: 1.5,
                    ),
                  ),
                ],
                if (status != null &&
                    status.enabled &&
                    status.confirmedAt.isNotEmpty) ...[
                  const SizedBox(height: 6),
                  _InfoRow(label: '配置时间', value: status.confirmedAt),
                ],
                if (_error != null) ...[
                  const SizedBox(height: 6),
                  Text(
                    '状态加载失败：$_error',
                    style: const TextStyle(
                      fontSize: 12,
                      color: AppTokens.danger500,
                      height: 1.5,
                    ),
                  ),
                  Align(
                    alignment: Alignment.centerLeft,
                    child: TextButton.icon(
                      onPressed: _loadStatus,
                      icon: const Icon(Icons.refresh, size: 16),
                      label: const Text('重试'),
                    ),
                  ),
                ],
                const SizedBox(height: 12),
                SizedBox(
                  width: double.infinity,
                  child: FilledButton.tonalIcon(
                    icon: const Icon(Icons.password_outlined, size: 18),
                    label: const Text('修改密码'),
                    onPressed: _onChangePassword,
                  ),
                ),
                if (status != null && !status.enabled) ...[
                  const SizedBox(height: 8),
                  SizedBox(
                    width: double.infinity,
                    child: FilledButton.icon(
                      icon: const Icon(Icons.qr_code_2, size: 18),
                      label: const Text('开启两步验证'),
                      onPressed: _onBeginTotpSetup,
                    ),
                  ),
                ] else if (status != null) ...[
                  const SizedBox(height: 8),
                  SizedBox(
                    width: double.infinity,
                    child: OutlinedButton.icon(
                      style: OutlinedButton.styleFrom(
                        foregroundColor: AppTokens.danger500,
                      ),
                      icon: const Icon(Icons.restart_alt, size: 18),
                      label: const Text('重置两步验证'),
                      onPressed: _onResetTotp,
                    ),
                  ),
                ],
                const SizedBox(height: 6),
                Text(
                  '两步验证开启后，登录时需额外输入认证器上的 6 位验证码。',
                  style: TextStyle(fontSize: 11.5, color: t.fgSubtle, height: 1.4),
                ),
              ],
            ),
    );
  }
}

/// 修改密码对话框（v1.11.2）
///
/// 只负责「输入 + 本地一致性校验 + 调用服务端」；
/// 清理会话与跳转由调用方处理（便于单测直接断言服务端调用）。
class ChangePasswordDialog extends StatefulWidget {
  const ChangePasswordDialog({super.key, required this.service});

  final UserService service;

  @override
  State<ChangePasswordDialog> createState() => _ChangePasswordDialogState();
}

class _ChangePasswordDialogState extends State<ChangePasswordDialog> {
  final _oldCtrl = TextEditingController();
  final _newCtrl = TextEditingController();
  final _confirmCtrl = TextEditingController();
  bool _submitting = false;
  String? _error;

  @override
  void dispose() {
    _oldCtrl.dispose();
    _newCtrl.dispose();
    _confirmCtrl.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    final oldPwd = _oldCtrl.text;
    final newPwd = _newCtrl.text;
    final confirmPwd = _confirmCtrl.text;
    if (oldPwd.isEmpty || newPwd.isEmpty) {
      setState(() => _error = '原密码与新密码均不能为空');
      return;
    }
    // 本地只校验「两次输入一致」；密码强度策略（长度 / 弱口令 / 含用户名）
    // 由服务端校验，失败时把服务端 detail 原样展示。
    if (newPwd != confirmPwd) {
      setState(() => _error = '两次输入的新密码不一致');
      return;
    }
    setState(() {
      _submitting = true;
      _error = null;
    });
    try {
      await widget.service.changeOwnPassword(oldPwd, newPwd);
      if (!mounted) return;
      Navigator.of(context).pop(true);
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _submitting = false;
        _error = userFacingError(e, fallback: '修改失败，请检查密码是否符合要求');
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return AlertDialog(
      title: const Text('修改密码'),
      content: SingleChildScrollView(
        child: SizedBox(
          width: 320,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                '修改成功后本账号全部设备将下线，需要用新密码重新登录。',
                style: TextStyle(fontSize: 12.5, color: t.fgMuted, height: 1.5),
              ),
              const SizedBox(height: 12),
              TextField(
                controller: _oldCtrl,
                obscureText: true,
                autofocus: true,
                decoration: const InputDecoration(
                  labelText: '原密码',
                  prefixIcon: Icon(Icons.lock_outline),
                ),
              ),
              const SizedBox(height: 8),
              TextField(
                controller: _newCtrl,
                obscureText: true,
                decoration: const InputDecoration(
                  labelText: '新密码',
                  prefixIcon: Icon(Icons.lock_reset),
                ),
              ),
              const SizedBox(height: 8),
              TextField(
                controller: _confirmCtrl,
                obscureText: true,
                decoration: const InputDecoration(
                  labelText: '确认新密码',
                  prefixIcon: Icon(Icons.lock_reset),
                ),
              ),
              if (_error != null) ...[
                const SizedBox(height: 10),
                Text(
                  _error!,
                  style: const TextStyle(
                    fontSize: 12.5,
                    color: AppTokens.danger500,
                    height: 1.5,
                  ),
                ),
              ],
            ],
          ),
        ),
      ),
      actions: [
        TextButton(
          onPressed: _submitting ? null : () => Navigator.of(context).pop(false),
          child: const Text('取消'),
        ),
        FilledButton(
          onPressed: _submitting ? null : _submit,
          child: _submitting
              ? const SizedBox(
                  width: 16,
                  height: 16,
                  child: CircularProgressIndicator(strokeWidth: 2),
                )
              : const Text('确认修改'),
        ),
      ],
    );
  }
}

/// 开启两步验证向导（v1.11.2）
///
/// UI 参考 `login_page.dart` 的 TOTP 引导：
/// 步骤 1 展示 `QrImageView(provisioning_uri)` + Base32 密钥 + 6 位验证码输入；
/// 步骤 2 展示 8 个一次性恢复码（**只显示一次**，必须用户点「我已保存」）。
/// 返回 `true` 表示配置成功。
class TotpSetupDialog extends StatefulWidget {
  const TotpSetupDialog({super.key, required this.service});

  final UserService service;

  @override
  State<TotpSetupDialog> createState() => _TotpSetupDialogState();
}

class _TotpSetupDialogState extends State<TotpSetupDialog> {
  final _codeCtrl = TextEditingController();
  bool _loading = true;
  bool _submitting = false;
  String? _error;
  String _secret = '';
  String _uri = '';
  String _challenge = '';
  List<String> _recoveryCodes = const [];
  /// 已进入「恢复码展示」步骤（此步骤不可取消，必须确认已保存）
  bool _done = false;

  @override
  void initState() {
    super.initState();
    _begin();
  }

  @override
  void dispose() {
    _codeCtrl.dispose();
    super.dispose();
  }

  Future<void> _begin() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final info = await widget.service.beginTotpSetup();
      if (!mounted) return;
      setState(() {
        _secret = info.secretBase32;
        _uri = info.provisioningUri;
        _challenge = info.challengeToken;
        _loading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _error = userFacingError(e, fallback: '无法开始配置两步验证，请稍后重试');
      });
    }
  }

  Future<void> _confirm() async {
    final code = _codeCtrl.text.replaceAll(RegExp(r'\s'), '');
    if (code.length != 6) {
      setState(() => _error = '请输入认证器显示的 6 位验证码');
      return;
    }
    setState(() {
      _submitting = true;
      _error = null;
    });
    try {
      final codes = await widget.service.confirmTotpSetup(_challenge, code);
      if (!mounted) return;
      setState(() {
        _recoveryCodes = codes;
        _done = true;
        _submitting = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _submitting = false;
        _error = userFacingError(e, fallback: '验证码校验失败，请重新输入');
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    if (_loading) {
      return AlertDialog(
        title: const Text('开启两步验证'),
        content: const SizedBox(
          height: 60,
          child: Center(child: CircularProgressIndicator()),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('取消'),
          ),
        ],
      );
    }
    // 第一步都还没成功（拿不到密钥 / challenge），只给「重试 / 关闭」
    if (_challenge.isEmpty) {
      return AlertDialog(
        title: const Text('开启两步验证'),
        content: Text(
          _error ?? '无法开始配置两步验证，请稍后重试',
          style: const TextStyle(fontSize: 13, height: 1.5),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('关闭'),
          ),
          FilledButton(onPressed: _begin, child: const Text('重试')),
        ],
      );
    }
    final t = context.tokens;
    return AlertDialog(
      title: Text(_done ? '请保存恢复码' : '开启两步验证'),
      content: SingleChildScrollView(
        child: SizedBox(
          width: 320,
          child: _done ? _buildRecoveryCodes(t) : _buildScanStep(t),
        ),
      ),
      actions: _done
          ? [
              FilledButton(
                onPressed: () => Navigator.of(context).pop(true),
                child: const Text('我已保存，完成'),
              ),
            ]
          : [
              TextButton(
                onPressed: _submitting
                    ? null
                    : () => Navigator.of(context).pop(false),
                child: const Text('取消'),
              ),
              FilledButton(
                onPressed: _submitting ? null : _confirm,
                child: _submitting
                    ? const SizedBox(
                        width: 16,
                        height: 16,
                        child: CircularProgressIndicator(strokeWidth: 2),
                      )
                    : const Text('确认开启'),
              ),
            ],
    );
  }

  /// 步骤 1：二维码 + Base32 密钥 + 验证码输入
  Widget _buildScanStep(AppTokens t) {
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          '用认证器 App（Google Authenticator / Aegis 等）扫描下方二维码，'
          '或手动输入密钥。',
          style: TextStyle(fontSize: 12.5, color: t.fgMuted, height: 1.5),
        ),
        const SizedBox(height: 12),
        if (_uri.isNotEmpty)
          Center(
            child: Container(
              padding: const EdgeInsets.all(8),
              color: Colors.white,
              child: QrImageView(
                data: _uri,
                size: 168,
                backgroundColor: Colors.white,
              ),
            ),
          ),
        const SizedBox(height: 12),
        Text('手动输入密钥', style: TextStyle(fontSize: 12, color: t.fgMuted)),
        const SizedBox(height: 4),
        Container(
          width: double.infinity,
          padding: const EdgeInsets.all(8),
          decoration: BoxDecoration(
            color: t.bgSunken,
            borderRadius: BorderRadius.circular(t.rMd),
            border: Border.all(color: t.borderDefault),
          ),
          child: SelectableText(
            _secret,
            style: TextStyle(
              fontSize: 12,
              letterSpacing: 1.2,
              color: t.fgDefault,
            ),
          ),
        ),
        const SizedBox(height: 12),
        TextField(
          controller: _codeCtrl,
          keyboardType: TextInputType.number,
          maxLength: 6,
          autofocus: true,
          decoration: const InputDecoration(
            labelText: '认证器显示的 6 位验证码',
            prefixIcon: Icon(Icons.pin_outlined),
            counterText: '',
          ),
        ),
        if (_error != null) ...[
          const SizedBox(height: 8),
          Text(
            _error!,
            style: const TextStyle(
              fontSize: 12.5,
              color: AppTokens.danger500,
              height: 1.5,
            ),
          ),
        ],
      ],
    );
  }

  /// 步骤 2：8 个一次性恢复码（只显示这一次）
  Widget _buildRecoveryCodes(AppTokens t) {
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Container(
          padding: EdgeInsets.all(t.s3),
          decoration: BoxDecoration(
            color: AppTokens.warning500.withValues(alpha: 0.10),
            borderRadius: BorderRadius.circular(t.rMd),
            border: Border.all(
              color: AppTokens.warning500.withValues(alpha: 0.35),
            ),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                '请立即保存以下恢复码',
                style: TextStyle(
                  fontSize: 13,
                  fontWeight: FontWeight.w600,
                  color: t.fgDefault,
                ),
              ),
              const SizedBox(height: 4),
              Text(
                '手机丢失且收不到验证码时可用，每个只能使用一次；'
                '关闭此窗口后无法再次查看。',
                style: TextStyle(fontSize: 12, color: t.fgMuted, height: 1.5),
              ),
            ],
          ),
        ),
        const SizedBox(height: 12),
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
                .map(
                  (c) => SelectableText(
                    c,
                    style: TextStyle(
                      fontSize: 13,
                      fontFamily: 'monospace',
                      color: t.fgDefault,
                    ),
                  ),
                )
                .toList(),
          ),
        ),
        if (_recoveryCodes.isEmpty) ...[
          const SizedBox(height: 8),
          const Text(
            '服务端未返回恢复码，请重试或联系管理员。',
            style: TextStyle(fontSize: 12, color: AppTokens.danger500),
          ),
        ],
      ],
    );
  }
}

/// 重置两步验证对话框（v1.11.2）
///
/// **必须输入当前密码**：服务端强制校验，防止会话被劫持后直接重置绕过 TOTP。
/// 返回 `true` 表示重置成功，调用方负责清会话并回登录页。
class ResetTotpDialog extends StatefulWidget {
  const ResetTotpDialog({
    super.key,
    required this.service,
    this.required = false,
  });

  final UserService service;

  /// 是否被管理员强制启用（重置后仍需重新配置，文案要说明）
  final bool required;

  @override
  State<ResetTotpDialog> createState() => _ResetTotpDialogState();
}

class _ResetTotpDialogState extends State<ResetTotpDialog> {
  final _pwdCtrl = TextEditingController();
  bool _submitting = false;
  String? _error;

  @override
  void dispose() {
    _pwdCtrl.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    final password = _pwdCtrl.text;
    if (password.isEmpty) {
      setState(() => _error = '请输入当前密码以确认身份');
      return;
    }
    setState(() {
      _submitting = true;
      _error = null;
    });
    try {
      await widget.service.resetMyTotp(password);
      if (!mounted) return;
      Navigator.of(context).pop(true);
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _submitting = false;
        _error = userFacingError(e, fallback: '重置失败，请检查当前密码');
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = context.tokens;
    return AlertDialog(
      title: const Text('重置两步验证'),
      content: SingleChildScrollView(
        child: SizedBox(
          width: 320,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Container(
                padding: EdgeInsets.all(t.s2),
                decoration: BoxDecoration(
                  color: AppTokens.danger500.withValues(alpha: 0.10),
                  borderRadius: BorderRadius.circular(t.rMd),
                  border: Border.all(
                    color: AppTokens.danger500.withValues(alpha: 0.35),
                  ),
                ),
                child: Text(
                  widget.required
                      ? '重置后本账号全部设备立即下线；由于管理员强制启用，'
                            '重新登录后仍需重新配置两步验证。'
                      : '重置后本账号全部设备立即下线，需要重新登录并重新配置两步验证。',
                  style: const TextStyle(
                    fontSize: 12.5,
                    color: AppTokens.danger500,
                    height: 1.5,
                  ),
                ),
              ),
              const SizedBox(height: 12),
              TextField(
                controller: _pwdCtrl,
                obscureText: true,
                autofocus: true,
                decoration: const InputDecoration(
                  labelText: '当前密码',
                  prefixIcon: Icon(Icons.lock_outline),
                ),
              ),
              if (_error != null) ...[
                const SizedBox(height: 10),
                Text(
                  _error!,
                  style: const TextStyle(
                    fontSize: 12.5,
                    color: AppTokens.danger500,
                    height: 1.5,
                  ),
                ),
              ],
            ],
          ),
        ),
      ),
      actions: [
        TextButton(
          onPressed: _submitting ? null : () => Navigator.of(context).pop(false),
          child: const Text('取消'),
        ),
        FilledButton(
          style: FilledButton.styleFrom(
            backgroundColor: AppTokens.danger500,
          ),
          onPressed: _submitting ? null : _submit,
          child: _submitting
              ? const SizedBox(
                  width: 16,
                  height: 16,
                  child: CircularProgressIndicator(strokeWidth: 2),
                )
              : const Text('确认重置'),
        ),
      ],
    );
  }
}
