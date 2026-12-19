import 'dart:async';
import 'dart:convert';
import 'dart:math';

import 'package:crypto/crypto.dart';
import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';

import '../config/app_config.dart';
import 'crypto.dart';
import 'exception.dart';
import 'session.dart';
import 'token_manager.dart';
import 'stream_frame.dart';

/// HTTP 服务（加密通信层）
///
/// 对标 jflove-desktop/src/utils/http_client.py。
/// 服务端明文响应白名单（仅 3 条；其余路径成功响应必须是信封）。
/// v1.11.4：不再按响应形状判断是否解密（防注入「非信封 200」伪造业务数据）。
const List<String> kPlainResponsePaths = <String>[
  '/health',
  '/api/v1/auth/key-exchange',
  '/api/v1/auth/admin-exists',
];

/// 请求路径是否属于明文响应白名单
bool isPlainResponsePath(String path) {
  final clean = path.split('?').first;
  return kPlainResponsePaths.any(
    (p) => clean == p || clean.startsWith('$p/'),
  );
}

/// 非白名单响应无法验证时的统一文案
const String kUnverifiedResponseText = '响应无法验证（未加密或格式异常）';

class HttpService {
  late final Dio _dio;
  final SessionManager _session;

  /// v1.11.0 认证体系 v2.0：令牌主动续约管理器（单飞 + 预续约）
  final TokenManager _tokenManager = TokenManager();

  /// 会话密钥刷新的单飞 Future（审查 M2）
  Future<void>? _refreshEcdhInFlight;

  HttpService(this._session) {
    _dio = Dio(
      BaseOptions(
        connectTimeout: const Duration(seconds: AppConfig.connectTimeout),
        sendTimeout: const Duration(seconds: AppConfig.sendTimeout),
        receiveTimeout: const Duration(seconds: AppConfig.receiveTimeout),
        headers: {'Content-Type': 'application/json'},
      ),
    );

    _dio.interceptors.add(
      InterceptorsWrapper(
        onRequest: (options, handler) {
          if (kDebugMode) {
            // ignore: avoid_print
            print('[HTTP] ${options.method} ${options.path}');
          }
          handler.next(options);
        },
      ),
    );
  }

  Map<String, dynamic> _buildPayload(Map<String, dynamic>? data) {
    final payload = <String, dynamic>{};
    if (_session.token.isNotEmpty) {
      payload['token'] = _session.token;
    }
    if (data != null) {
      payload.addAll(data);
    }
    // v1.11.4 重放防护：毫秒时间戳 + 16 字节随机数（Base64）
    payload.putIfAbsent('_ts', () => DateTime.now().millisecondsSinceEpoch);
    if (!payload.containsKey('_nonce')) {
      final rng = Random.secure();
      final bytes = List<int>.generate(16, (_) => rng.nextInt(256));
      payload['_nonce'] = base64Encode(bytes);
    }
    return payload;
  }

  Map<String, dynamic>? _decryptEnvelope(Map<String, dynamic> body) {
    try {
      if (body.containsKey('nonce') && body.containsKey('ciphertext')) {
        if (_session.sessionKey == null) return null;
        final plainBytes = CryptoUtils.decryptEnvelope(
          _session.sessionKey!,
          body['nonce'] as String,
          body['ciphertext'] as String,
        );
        return jsonDecode(utf8.decode(plainBytes)) as Map<String, dynamic>;
      }
      return body;
    } catch (_) {
      return null;
    }
  }

  /// v1.11.4 fail-closed：非白名单路径的响应必须是可解开的信封。
  ///
  /// 成功响应解不开 / 不是信封 → 抛 `AppException.serverError('响应解密失败')`；
  /// 不再把非信封 body 当明文业务数据返回（防中间人注入伪造数据）。
  Map<String, dynamic> _decryptOrThrow(Map<String, dynamic> body, String path) {
    if (!body.containsKey('nonce') || !body.containsKey('ciphertext')) {
      if (isPlainResponsePath(path)) return body;
      throw AppException.serverError('响应解密失败');
    }
    final decrypted = _decryptEnvelope(body);
    if (decrypted == null) {
      throw AppException.serverError('响应解密失败');
    }
    return decrypted;
  }

  String _extractErrorDetail(DioException e, {String path = ''}) {
    try {
      if (e.response?.data is Map) {
        final data = e.response!.data as Map<String, dynamic>;
        final decrypted = _decryptEnvelope(data);
        if (decrypted != null && decrypted.containsKey('detail')) {
          return decrypted['detail'] as String;
        }
        // v1.11.4 fail-closed：非白名单路径的明文错误不展示（防伪造 detail）
        if (isPlainResponsePath(path) && data.containsKey('detail')) {
          return data['detail'] as String;
        }
      }
    } catch (_) {}
    // 没有拿到服务端 detail 时，不再把 Dio 的英文原文抛给界面。
    switch (e.type) {
      case DioExceptionType.connectionTimeout:
      case DioExceptionType.sendTimeout:
      case DioExceptionType.receiveTimeout:
      case DioExceptionType.transformTimeout:
        return '连接超时，请检查网络或服务器地址';
      case DioExceptionType.connectionError:
        return '无法连接服务器，请检查网络或服务器地址';
      case DioExceptionType.badCertificate:
        return '服务器证书校验失败';
      case DioExceptionType.cancel:
        return '请求已取消';
      case DioExceptionType.badResponse:
        return e.response?.statusCode == 401
            ? '登录已过期，请重新登录'
            : '请求失败（${e.response?.statusCode ?? '未知状态'}）';
      case DioExceptionType.unknown:
        return '网络请求失败，请检查网络或服务器地址';
    }
  }

  bool _isEcdhSessionError(String detail) {
    return detail.contains('会话') && detail.contains('过期') ||
        detail.contains('session') && detail.contains('invalid') ||
        detail.contains('密钥') && detail.contains('不存在');
  }

  /// v1.12.0：服务端在会话密钥已过期、无法加密 detail 时回 `X-JFLove-Session-Expired: 1`
  bool _hasSessionExpiredHeader(Response? resp) {
    if (resp == null) return false;
    return (resp.headers.value('x-jflove-session-expired') ?? '') == '1';
  }

  /// 启动/请求前：ECDH 会话密钥超过 20h 提前刷新（服务端 TTL 24h）
  ///
  /// 审查 M2：必须带 `refresh=true` + 旧会话证明（proof），与 desktop/Web 一致；
  /// 用单飞 Future 避免并发请求各做一次 key-exchange 互相覆盖。
  Future<void> _maybeRefreshEcdhSession() async {
    final exchangedAt = _session.keyExchangeTime;
    if (exchangedAt <= 0) return;
    final now = DateTime.now().millisecondsSinceEpoch / 1000;
    if (now - exchangedAt < 20 * 3600) return;
    if (_refreshEcdhInFlight != null) return;
    final future = _doRefreshEcdhSession();
    _refreshEcdhInFlight = future;
    try {
      await future;
    } finally {
      _refreshEcdhInFlight = null;
    }
  }

  Future<void> _doRefreshEcdhSession() async {
    try {
      final oldSessionId = _session.sessionId;
      final oldKey = _session.sessionKey;
      final kp = CryptoUtils.generateKeyPair();
      var proof = '';
      if (oldSessionId.isNotEmpty && oldKey != null) {
        final digest = Hmac(sha256, oldKey)
            .convert(utf8.encode('$oldSessionId|${kp.publicKeyB64}'))
            .bytes;
        proof = base64Url.encode(digest).replaceAll('=', '');
      }
      final resp = await plainPostWithHeaders(
        '/api/v1/auth/key-exchange',
        {
          'client_public_key': kp.publicKeyB64,
          'refresh': true,
          'proof': proof,
        },
        headers: oldSessionId.isNotEmpty
            ? {'X-Session-ID': oldSessionId}
            : null,
      );
      _session.sessionKey = CryptoUtils.deriveSessionKey(
        kp.privateKeyRaw,
        resp['server_public_key'] as String,
      );
      _session.sessionId = resp['session_id'] as String;
      _session.keyExchangeTime = DateTime.now().millisecondsSinceEpoch / 1000;
    } catch (_) {
      // 失败交给 401 恢复链
    }
  }

  Future<bool> _tryResyncEcdh() async {
    try {
      final kp = CryptoUtils.generateKeyPair();
      final resp = await _dio.post(
        '${_session.serverUrl}/api/v1/auth/key-exchange',
        data: {'client_public_key': kp.publicKeyB64},
      );
      final data = resp.data as Map<String, dynamic>;
      final serverPublicKeyB64 = data['server_public_key'] as String;
      final newSessionId = data['session_id'] as String;

      _session.sessionKey = CryptoUtils.deriveSessionKey(
        kp.privateKeyRaw,
        serverPublicKeyB64,
      );
      _session.sessionId = newSessionId;
      _session.keyExchangeTime = DateTime.now().millisecondsSinceEpoch / 1000;
      return true;
    } catch (_) {
      return false;
    }
  }

  /// 加密请求（返回解密后的 Map）
  /// 续约回调：用 refresh token 换新令牌。
  ///
  /// 这里刻意**不走** `_encryptedRequest`（避免触发再次续约），
  /// 而是直接发一次加密请求。服务端 `/auth/renew` 同样走加密信封。
  Future<({String token, String refreshToken, double expiresAt})> _renewToken(
    String refreshToken,
  ) async {
    // v1.11.5 P1-4：续约也属于加密请求，必须带 `_ts`/`_nonce`（此前漏了）
    final payload = _buildPayload({'refresh_token': refreshToken});
    final plainBytes = utf8.encode(jsonEncode(payload));
    final envelope = CryptoUtils.encryptEnvelope(
      _session.sessionKey!,
      plainBytes,
    );

    final resp = await _dio.post<Map<String, dynamic>>(
      '/api/v1/auth/renew',
      data: envelope,
      options: Options(headers: {'X-Session-ID': _session.sessionId}),
    );

    final body = _decryptOrThrow(resp.data!, '/api/v1/auth/renew');
    final expiresIn = (body['expires_in'] as num?)?.toDouble() ?? 3600;
    return (
      token: body['token'] as String,
      refreshToken: body['refresh_token'] as String,
      expiresAt: DateTime.now().millisecondsSinceEpoch / 1000 + expiresIn,
    );
  }

  /// 启动恢复：用持久化的 refresh token 续约一次（v1.11.3）。
  ///
  /// 场景：App 关闭超过 1 小时后重开 —— Access Token 已过期，但
  /// refresh token 仍有效（服务端 30 天滚动）。此前启动流程直接跳过自动登录，
  /// 用户被迫重新输入密码；现在先静默续约，成功则直接进主页。
  Future<bool> renewSessionOnRecover() async {
    if (_session.refreshToken.isEmpty || _session.sessionKey == null) {
      return false;
    }
    try {
      final result = await _renewToken(_session.refreshToken);
      _session.token = result.token;
      _session.refreshToken = result.refreshToken;
      _session.tokenExpiresAt = result.expiresAt;
      await _session.saveToStorage();
      return true;
    } catch (_) {
      return false;
    }
  }

  Future<Map<String, dynamic>> _encryptedRequest(
    String method,
    String path,
    Map<String, dynamic>? data,
  ) async {
    // ── 主动续约（认证体系 v2.0，v1.11.0）──
    // 在令牌**即将过期**时先换新，避免「请求失败 → 401 → 重发」打断长任务。
    // 续约是单飞的（TokenManager 保证），并发请求只会触发一次真实续约。
    //
    // 注意：续约请求自身也走 `_http.encryptedPost`，会再次进入本方法；
    // TokenManager 的 `_renewing` 单飞锁保证不会递归。
    if (_tokenManager.shouldRenew()) {
      await _tokenManager.renewNow(_renewToken);
    }
    await _maybeRefreshEcdhSession();

    try {
      return await _doEncryptedRequest(method, path, data);
    } on DioException catch (e) {
      final detail = _extractErrorDetail(e, path: path);
      if ((_hasSessionExpiredHeader(e.response) || _isEcdhSessionError(detail))
          && await _tryResyncEcdh()) {
        return await _doEncryptedRequest(method, path, data);
      }
      // JWT 类 401：先用 refresh token 续约一次再重发（v1.11.3）。
      // 续约请求本身走 `_renewToken`（不经本方法），不会递归。
      final isAuthPath = path.startsWith('/api/v1/auth/');
      if (!isAuthPath
          && e.response?.statusCode == 401
          && _session.refreshToken.isNotEmpty) {
        final renewed = await _tokenManager.renewNow(_renewToken, force: true);
        if (renewed) {
          return await _doEncryptedRequest(method, path, data);
        }
      }
      // 将加密的错误响应转换为用户可读的异常
      throw AppException(code: e.response?.statusCode ?? -1, message: detail);
    }
  }

  Future<Map<String, dynamic>> _doEncryptedRequest(
    String method,
    String path,
    Map<String, dynamic>? data,
  ) async {
    final payload = _buildPayload(data);
    final plainBytes = utf8.encode(jsonEncode(payload));
    final envelope = CryptoUtils.encryptEnvelope(
      _session.sessionKey!,
      plainBytes,
    );

    Response resp;
    final url = '${_session.serverUrl}$path';
    final body = {'nonce': envelope.nonce, 'ciphertext': envelope.ciphertext};
    final opts = Options(headers: {'X-Session-ID': _session.sessionId});

    switch (method.toUpperCase()) {
      case 'POST':
        resp = await _dio.post(url, data: body, options: opts);
        break;
      case 'GET':
        resp = await _dio.get(url, data: body, options: opts);
        break;
      case 'PUT':
        resp = await _dio.put(url, data: body, options: opts);
        break;
      case 'DELETE':
        resp = await _dio.delete(url, data: body, options: opts);
        break;
      default:
        throw ArgumentError('不支持的 HTTP 方法: $method');
    }

    final respData = resp.data as Map<String, dynamic>;
    return _decryptOrThrow(respData, path);
  }

  // ---- 公开接口 ----

  Future<Map<String, dynamic>> plainPost(
    String path,
    Map<String, dynamic> body,
  ) async {
    final resp = await _dio.post('${_session.serverUrl}$path', data: body);
    return resp.data as Map<String, dynamic>;
  }

  /// 明文 POST + 自定义头（v1.11.4：密钥刷新需带旧 X-Session-ID）
  Future<Map<String, dynamic>> plainPostWithHeaders(
    String path,
    Map<String, dynamic> body, {
    Map<String, String>? headers,
  }) async {
    final resp = await _dio.post(
      '${_session.serverUrl}$path',
      data: body,
      options: Options(headers: headers),
    );
    return resp.data as Map<String, dynamic>;
  }

  Future<Map<String, dynamic>> plainGet(String path) async {
    final resp = await _dio.get('${_session.serverUrl}$path');
    return resp.data as Map<String, dynamic>;
  }

  Future<Map<String, dynamic>> encryptedPost(
    String path,
    Map<String, dynamic>? data,
  ) => _encryptedRequest('POST', path, data);

  Future<Map<String, dynamic>> encryptedGet(
    String path,
    Map<String, dynamic>? data,
  ) => _encryptedRequest('GET', path, data);

  Future<Map<String, dynamic>> encryptedPut(
    String path,
    Map<String, dynamic>? data,
  ) => _encryptedRequest('PUT', path, data);

  Future<Map<String, dynamic>> encryptedDelete(
    String path,
    Map<String, dynamic>? data,
  ) => _encryptedRequest('DELETE', path, data);

  /// 流式下载（兼容旧调用：只返回解密流）
  Future<Stream<Uint8List>> encryptedDownloadStream(
    String path,
    Map<String, dynamic> data,
  ) async {
    final response =
        await encryptedDownloadStreamWithHeaders(path, data);
    return response.stream;
  }

  /// 流式下载（v1.9.0：返回响应头，供断点续传校验偏移/版本）
  ///
  /// :param data: 加密请求体（可含 `range_start`）
  /// :returns: 解密流 + 响应头（`X-Stream-Offset` / `X-Stream-Total` / `X-File-Version`）
  Future<EncryptedDownloadResponse> encryptedDownloadStreamWithHeaders(
    String path,
    Map<String, dynamic> data,
  ) async {
    final payload = _buildPayload(data);
    // v1.11.4：首帧改为加密 meta 帧（file_size/version），响应头不再给精确大小
    payload.putIfAbsent('meta_frame', () => true);
    final plainBytes = utf8.encode(jsonEncode(payload));
    final envelope = CryptoUtils.encryptEnvelope(
      _session.sessionKey!,
      plainBytes,
    );

    try {
      final resp = await _dio.get(
        '${_session.serverUrl}$path',
        data: {'nonce': envelope.nonce, 'ciphertext': envelope.ciphertext},
        options: Options(
          headers: {'X-Session-ID': _session.sessionId},
          responseType: ResponseType.stream,
          // 接受所有状态码，手动检查避免 Dio 默认抛异常
          validateStatus: (_) => true,
        ),
      );

      if (resp.statusCode != null && resp.statusCode! >= 400) {
        // 尝试解密错误响应体获取可读错误信息
        String detail = '流式请求失败: ${resp.statusCode}';
        try {
          if (resp.data is Map) {
            final body = resp.data as Map<String, dynamic>;
            final decrypted = _decryptEnvelope(body);
            if (decrypted != null && decrypted.containsKey('detail')) {
              detail = decrypted['detail'] as String;
            }
          }
        } catch (_) {}

        // ECDH 重同步
        if (_isEcdhSessionError(detail) && await _tryResyncEcdh()) {
          return encryptedDownloadStreamWithHeaders(path, data);
        }

        throw AppException(code: resp.statusCode!, message: detail);
      }

      final headers = <String, String>{};
      resp.headers.map.forEach((key, values) {
        if (values.isNotEmpty) {
          headers[key.toLowerCase()] = values.first;
        }
      });
      final rawStream = resp.data.stream as Stream<List<int>>;
      // 通过 StreamFrameParser 逐帧解密输出（v1.11.4：首帧可能是加密 meta 帧）
      final parser = StreamFrameParser(
        sessionKey: _session.sessionKey!,
        rawStream: rawStream,
      );
      final iterator = StreamIterator<Uint8List>(parser.parse());
      var hasFirst = await iterator.moveNext();
      EncryptedDownloadMeta meta = const EncryptedDownloadMeta();
      if (hasFirst) {
        try {
          final obj = jsonDecode(utf8.decode(iterator.current));
          if (obj is Map && obj['type'] == 'meta') {
            meta = EncryptedDownloadMeta(
              fileSize: (obj['file_size'] as num?)?.toInt(),
              rangeStart: (obj['range_start'] as num?)?.toInt(),
              version: obj['version'] as String?,
            );
            hasFirst = await iterator.moveNext();
          }
        } catch (_) {
          // 首帧不是 meta（旧服务端）⇒ 按普通数据帧处理
        }
      }
      final firstChunk = hasFirst ? iterator.current : null;

      Future<void> drain(StreamController<Uint8List> out) async {
        try {
          if (firstChunk != null) out.add(firstChunk);
          while (await iterator.moveNext()) {
            out.add(iterator.current);
          }
          await out.close();
        } catch (e, st) {
          out.addError(e, st);
          await out.close();
        }
      }

      final outController = StreamController<Uint8List>();
      // 在监听时开始排空，交由调用方直接消费
      outController.onListen = () {
        unawaited(drain(outController));
      };
      return EncryptedDownloadResponse(
        stream: outController.stream,
        headers: headers,
        statusCode: resp.statusCode ?? 200,
        meta: meta,
      );
    } on AppException {
      rethrow;
    } on DioException catch (e) {
      // Dio 网络层错误（连接超时、DNS 解析失败等）
      final detail = _extractErrorDetail(e, path: path);
      if (_isEcdhSessionError(detail) && await _tryResyncEcdh()) {
        return encryptedDownloadStreamWithHeaders(path, data);
      }
      throw AppException(code: e.response?.statusCode ?? -1, message: detail);
    }
  }
}

/// 下载 meta 帧字段（v1.11.4：精确文件大小/版本改放进加密 meta 帧）
class EncryptedDownloadMeta {
  final int? fileSize;
  final int? rangeStart;
  final String? version;

  const EncryptedDownloadMeta({this.fileSize, this.rangeStart, this.version});
}

/// 加密下载响应：解密流 + 响应头（v1.9.0 断点续传）
class EncryptedDownloadResponse {
  final Stream<Uint8List> stream;
  final Map<String, String> headers;
  final int statusCode;
  final EncryptedDownloadMeta meta;

  const EncryptedDownloadResponse({
    required this.stream,
    required this.headers,
    required this.statusCode,
    this.meta = const EncryptedDownloadMeta(),
  });

  /// 读取响应头（大小写不敏感）
  String header(String name) => headers[name.toLowerCase()] ?? '';
}
