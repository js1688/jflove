import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../config/design_tokens.dart';
import '../../models/user.dart';
import '../../providers/admin_provider.dart';
import '../../utils/exception.dart';
import '../../widgets/app_card.dart';
import '../../widgets/empty_state.dart';
import '../../widgets/error_state.dart';

/// 用户管理页（admin）
///
/// v1.5.0：列表项换 `AppCard`、角色/启用状态换 `AppBadge`、
/// 空态 / 加载态 / 错误态换统一组件，硬编码红色换 `AppTokens.danger500`。
/// 业务逻辑（列表隐藏管理员行的设计意图、启用/禁用、改密、删除）与 v1.4.2 完全一致。
class AdminUsersPage extends ConsumerWidget {
  const AdminUsersPage({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final t = context.tokens;
    final userListAsync = ref.watch(userListProvider);

    return Scaffold(
      appBar: AppBar(
        title: const Text('用户管理'),
        actions: [
          IconButton(
            icon: const Icon(Icons.add),
            tooltip: '添加用户',
            onPressed: () => _addUser(context, ref),
          ),
          IconButton(
            icon: const Icon(Icons.refresh),
            tooltip: '刷新',
            onPressed: () => ref.invalidate(userListProvider),
          ),
        ],
      ),
      body: userListAsync.when(
        data: (users) {
          final normalUsers = users.where((u) => u.role != 'admin').toList();
          if (normalUsers.isEmpty) {
            return const EmptyState(
              icon: Icons.people_outline_rounded,
              title: '暂无普通用户',
              subtitle: '点击右上角「添加用户」创建第一个普通用户',
            );
          }
          return ListView.builder(
            padding: EdgeInsets.all(t.s3),
            itemCount: normalUsers.length,
            itemBuilder: (ctx, i) => _buildUserCard(context, ref, normalUsers[i]),
          );
        },
        loading: () => const ListSkeleton(rows: 5),
        error: (e, _) => ErrorState(
          message: '$e',
          onRetry: () => ref.invalidate(userListProvider),
        ),
      ),
    );
  }

  /// 单个用户卡片（首字母头像 + 用户名 + 角色/状态徽标 + 三点菜单）
  Widget _buildUserCard(BuildContext context, WidgetRef ref, User user) {
    final t = context.tokens;
    return AppCard(
      margin: EdgeInsets.only(bottom: t.s2),
      padding: EdgeInsets.all(t.s3),
      child: Row(
        children: [
          // 首字母头像（品牌淡底 + 品牌字色）
          Container(
            width: 40,
            height: 40,
            alignment: Alignment.center,
            decoration: BoxDecoration(color: t.bgActive, shape: BoxShape.circle),
            child: Text(
              user.username.isEmpty ? '?' : user.username[0].toUpperCase(),
              style: const TextStyle(
                fontSize: 13.5,
                fontWeight: FontWeight.w600,
                color: AppTokens.brand600,
              ),
            ),
          ),
          SizedBox(width: t.s3),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  user.username,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: 13.5,
                    fontWeight: FontWeight.w600,
                    color: t.fgDefault,
                  ),
                ),
                SizedBox(height: t.s1),
                // 角色 / 启用 / 两步验证用徽标表达。
                // 用 Wrap 而不是 Row：三个徽标在窄屏（360dp）会溢出，
                // 换行比裁掉「强制」这类安全状态更安全。
                Wrap(
                  spacing: t.s2,
                  runSpacing: t.s1,
                  children: [
                    AppBadge(
                      user.role == 'admin' ? '管理员' : '普通用户',
                      tone: user.role == 'admin'
                          ? BadgeTone.brand
                          : BadgeTone.neutral,
                    ),
                    AppBadge(
                      user.enabled ? '启用' : '禁用',
                      tone: user.enabled ? BadgeTone.success : BadgeTone.neutral,
                      icon: user.enabled
                          ? Icons.check_circle_outline_rounded
                          : Icons.block_rounded,
                    ),
                    _TotpBadge(user: user),
                  ],
                ),
              ],
            ),
          ),
          PopupMenuButton<String>(
            tooltip: '操作菜单',
            onSelected: (action) {
              if (action == 'password') {
                _changePassword(context, ref, user);
              } else if (action == 'toggle') {
                _toggleEnabled(context, ref, user);
              } else if (action == 'totp-required') {
                _toggleTotpRequired(context, ref, user);
              } else if (action == 'totp-reset') {
                _resetUserTotp(context, ref, user);
              } else if (action == 'delete') {
                _deleteUser(context, ref, user);
              }
            },
            itemBuilder: (_) => [
              const PopupMenuItem(
                value: 'password',
                child: ListTile(
                  leading: Icon(Icons.lock_outline_rounded),
                  title: Text('修改密码'),
                ),
              ),
              PopupMenuItem(
                value: 'toggle',
                child: ListTile(
                  leading: Icon(
                    user.enabled ? Icons.block_rounded : Icons.check_circle,
                  ),
                  title: Text(user.enabled ? '禁用' : '启用'),
                ),
              ),
              // v1.11.2：管理员 TOTP 管控（强制开关 / 重置）
              PopupMenuItem(
                value: 'totp-required',
                child: ListTile(
                  leading: Icon(
                    user.totpRequired
                        ? Icons.gpp_good_outlined
                        : Icons.gpp_maybe_outlined,
                  ),
                  title: Text(
                    user.totpRequired ? '取消强制两步验证' : '强制两步验证',
                  ),
                ),
              ),
              const PopupMenuItem(
                value: 'totp-reset',
                child: ListTile(
                  leading: Icon(
                    Icons.restart_alt_rounded,
                    color: AppTokens.danger500,
                  ),
                  title: Text(
                    '重置两步验证',
                    style: TextStyle(color: AppTokens.danger500),
                  ),
                ),
              ),
              const PopupMenuItem(
                value: 'delete',
                child: ListTile(
                  leading: Icon(
                    Icons.delete_outline_rounded,
                    color: AppTokens.danger500,
                  ),
                  title: Text(
                    '删除',
                    style: TextStyle(color: AppTokens.danger500),
                  ),
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  void _addUser(BuildContext context, WidgetRef ref) {
    final userCtrl = TextEditingController();
    final pwdCtrl = TextEditingController();
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('添加用户'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            TextField(
              controller: userCtrl,
              decoration: const InputDecoration(labelText: '用户名'),
            ),
            const SizedBox(height: 8),
            TextField(
              controller: pwdCtrl,
              obscureText: true,
              decoration: const InputDecoration(labelText: '密码'),
            ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () async {
              Navigator.pop(ctx);
              try {
                await ref
                    .read(userServiceProvider)
                    .createUser(userCtrl.text.trim(), pwdCtrl.text);
                ref.invalidate(userListProvider);
              } catch (e) {
                if (context.mounted) {
                  ScaffoldMessenger.of(
                    context,
                  ).showSnackBar(SnackBar(content: Text('创建失败: $e')));
                }
              }
            },
            child: const Text('创建'),
          ),
        ],
      ),
    );
  }

  void _changePassword(BuildContext context, WidgetRef ref, User user) {
    final pwdCtrl = TextEditingController();
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('修改密码'),
        content: TextField(
          controller: pwdCtrl,
          obscureText: true,
          decoration: const InputDecoration(labelText: '新密码'),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () async {
              Navigator.pop(ctx);
              try {
                await ref
                    .read(userServiceProvider)
                    .changePassword(user.id, pwdCtrl.text);
                if (context.mounted) {
                  ScaffoldMessenger.of(
                    context,
                  ).showSnackBar(const SnackBar(content: Text('密码已更新')));
                }
              } catch (e) {
                if (context.mounted) {
                  ScaffoldMessenger.of(
                    context,
                  ).showSnackBar(SnackBar(content: Text('修改失败: $e')));
                }
              }
            },
            child: const Text('确认'),
          ),
        ],
      ),
    );
  }

  void _toggleEnabled(BuildContext context, WidgetRef ref, User user) {
    ref
        .read(userServiceProvider)
        .setEnabled(user.id, !user.enabled)
        .then((_) {
          ref.invalidate(userListProvider);
        })
        .catchError((e) {
          if (context.mounted) {
            ScaffoldMessenger.of(
              context,
            ).showSnackBar(SnackBar(content: Text('操作失败: $e')));
          }
        });
  }

  /// v1.11.2：切换「强制两步验证」开关。
  ///
  /// 开启后该用户下次登录必须先完成 TOTP 配置；关闭后不再强制。
  /// 对应服务端：`PUT /api/v1/users/{id}/totp/required`（`_require_admin`）。
  Future<void> _toggleTotpRequired(
    BuildContext context,
    WidgetRef ref,
    User user,
  ) async {
    final target = !user.totpRequired;
    try {
      await ref.read(userServiceProvider).setUserTotpRequired(user.id, target);
      // 服务端已更新，重新拉列表（本地不做乐观更新，避免与真实状态漂移）
      ref.invalidate(userListProvider);
      if (!context.mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            target
                ? '已强制「${user.username}」启用两步验证'
                : '已取消「${user.username}」的两步验证强制',
          ),
        ),
      );
    } catch (e) {
      if (!context.mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('操作失败: ${userFacingError(e, fallback: '请稍后重试')}'),
        ),
      );
    }
  }

  /// v1.11.2：管理员重置目标用户的两步验证（二次确认）。
  ///
  /// 重置会清除该用户的 TOTP 密钥与恢复码，并让其全部设备下线；
  /// 若该用户被强制开启，重置后仍需重新配置（服务端语义）。
  Future<void> _resetUserTotp(
    BuildContext context,
    WidgetRef ref,
    User user,
  ) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('重置两步验证'),
        content: Text(
          '将清除用户「${user.username}」的两步验证配置，'
          '该用户全部设备会立即下线，需要重新登录'
          '${user.totpRequired ? '并重新配置两步验证' : ''}。',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('取消'),
          ),
          FilledButton(
            style: FilledButton.styleFrom(
              backgroundColor: AppTokens.danger500,
            ),
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('确认重置'),
          ),
        ],
      ),
    );
    if (confirmed != true) return;
    try {
      await ref.read(userServiceProvider).resetUserTotp(user.id);
      ref.invalidate(userListProvider);
      if (!context.mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('已重置「${user.username}」的两步验证，其全部设备已下线'),
        ),
      );
    } catch (e) {
      if (!context.mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('重置失败: ${userFacingError(e, fallback: '请稍后重试')}'),
        ),
      );
    }
  }

  void _deleteUser(BuildContext context, WidgetRef ref, User user) {
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('确认删除'),
        content: Text('确定要删除用户「${user.username}」吗？'),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('取消'),
          ),
          FilledButton(
            // 危险操作：主按钮用语义色，与 Web 端 ConfirmDialog 的 danger 一致
            style: FilledButton.styleFrom(
              backgroundColor: AppTokens.danger500,
            ),
            onPressed: () async {
              Navigator.pop(ctx);
              try {
                await ref.read(userServiceProvider).deleteUser(user.id);
                ref.invalidate(userListProvider);
              } catch (e) {
                if (context.mounted) {
                  ScaffoldMessenger.of(
                    context,
                  ).showSnackBar(SnackBar(content: Text('删除失败: $e')));
                }
              }
            },
            child: const Text('删除'),
          ),
        ],
      ),
    );
  }
}

/// 两步验证徽标（v1.11.2）
///
/// 三态：
/// - `已启用`（success）
/// - `强制·未配置`（warning）——被管理员强制但用户还没配完，属「待处理」状态
/// - `未启用两步验证`（neutral）
///
/// 数据来自 `GET /users` 的 `totp_enabled` / `totp_required`（缺省 false，
/// 见 `lib/models/user.dart`）。
class _TotpBadge extends StatelessWidget {
  const _TotpBadge({required this.user});

  final User user;

  @override
  Widget build(BuildContext context) {
    if (user.totpEnabled) {
      return const AppBadge(
        '两步验证已启用',
        tone: BadgeTone.success,
        icon: Icons.verified_user_outlined,
      );
    }
    if (user.totpRequired) {
      return const AppBadge(
        '强制·未配置',
        tone: BadgeTone.warning,
        icon: Icons.gpp_maybe_outlined,
      );
    }
    return const AppBadge(
      '未启用两步验证',
      tone: BadgeTone.neutral,
      icon: Icons.gpp_bad_outlined,
    );
  }
}
