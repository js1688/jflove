/// 令牌主动续约管理器（认证体系 v2.0，v1.11.0）
///
/// 职责：
///   1. **主动续约**：Access Token 到期前（剩余 < 15% TTL，约 9 分钟）自动
///      用 refresh token 换新，**不依赖 401 后重试**。
///   2. **排他锁 + 单飞**：并发调用同时发现要续约时，只有一个真正执行，
///      其余等待同一个 Future —— 避免重复消费**一次性** refresh token
///      （第二次会拿已用过的令牌，服务端判定重放并吊销全部令牌）。
///   3. **长任务安全**：上传/下载开始时用 [snapshotToken] 冻结当前令牌，
///      续约只影响后续新请求，不打断已在进行的传输。
///
/// Dart 的异步模型说明：
///   Dart 是单线程事件循环，不存在真并发写。但多个 async 任务可能**交错**执行
///   （在 await 点切换），因此用一个 `Future<bool>?` 做单飞锁是正确且必要的：
///   第一个调用创建 Future，其余直接 await 同一个 Future。
///
/// 安全说明：不在日志输出任何令牌内容（AGENTS.md §9.4）。
library;

import '../utils/session.dart';

/// 触发续约的剩余秒数（1 小时 TTL 的 15%）
const double _renewThresholdSeconds = 3600 * 0.15;

/// 续约最小间隔（秒）：防止抖动快速耗尽一次性 refresh token
const double _minRenewIntervalSeconds = 5.0;

/// 续约请求的实现类型（由 auth_service 注入，避免循环依赖）
typedef RenewCallback = Future<({String token, String refreshToken, double expiresAt})>
    Function(String refreshToken);

class TokenManager {
  TokenManager._();

  static final TokenManager _instance = TokenManager._();

  factory TokenManager() => _instance;

  /// 进行中的续约（单飞锁）
  Future<bool>? _renewing;

  /// 上次续约尝试时间（秒）
  double _lastAttempt = 0;

  /// 是否正在续约（供 UI 显示）
  bool get isRenewing => _renewing != null;

  /// 判断是否需要续约
  bool shouldRenew() {
    final session = SessionManager();
    if (session.token.isEmpty || session.refreshToken.isEmpty) return false;
    final expiresAt = session.tokenExpiresAt;
    if (expiresAt <= 0) return false;

    final now = DateTime.now().millisecondsSinceEpoch / 1000;
    final remaining = expiresAt - now;
    if (remaining <= 0) return true;
    return remaining < _renewThresholdSeconds;
  }

  /// 执行一次续约（单飞）。
  ///
  /// [force] 为 true 时忽略最小间隔（用于 401 兜底重试）。
  Future<bool> renewNow(RenewCallback cb, {bool force = false}) async {
    // 单飞：已有续约在进行中 → 复用同一个 Future
    final existing = _renewing;
    if (existing != null) return existing;

    final session = SessionManager();
    if (session.refreshToken.isEmpty) return false;

    final now = DateTime.now().millisecondsSinceEpoch / 1000;
    final alreadyExpired = session.tokenExpiresAt <= now;
    if (!force && !alreadyExpired) {
      if (now - _lastAttempt < _minRenewIntervalSeconds) return false;
    }
    _lastAttempt = now;

    final future = _doRenew(cb);
    _renewing = future;
    try {
      return await future;
    } finally {
      _renewing = null;
    }
  }

  Future<bool> _doRenew(RenewCallback cb) async {
    final session = SessionManager();
    try {
      final result = await cb(session.refreshToken);
      // 原子写入：先 refresh（关键），再 access 与过期时间
      session.refreshToken = result.refreshToken;
      session.token = result.token;
      session.tokenExpiresAt = result.expiresAt;
      await session.saveToStorage();
      return true;
    } catch (_) {
      // 续约失败不登出：可能是网络抖动，交给 401 处理链决定
      return false;
    }
  }

  /// 发起请求前调用：临近过期则主动续约。
  Future<bool> ensureValid(RenewCallback cb) async {
    if (!shouldRenew()) return true;
    return renewNow(cb);
  }

  /// 冻结当前令牌（供长任务使用）。
  String snapshotToken() => SessionManager().token;

  /// 重置内部状态（登出时调用）。
  void reset() {
    _renewing = null;
    _lastAttempt = 0;
  }
}
