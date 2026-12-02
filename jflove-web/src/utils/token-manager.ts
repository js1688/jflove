/**
 * 令牌管理器（认证体系 v2.0，v1.11.0）
 *
 * 职责：
 *   1. **主动续约**：在 Access Token 到期前（剩 15% TTL 时）自动用
 *      refresh token 换新令牌，**不依赖 401 后重试**。
 *   2. **排他锁 + 单飞**：并发请求同时发现要续约时，只有一个真正执行，
 *      其余等待同一个 Promise —— 避免 N 个并发续约把一次性 refresh token 用废
 *      （第二个请求会拿已消费的令牌，被判重放并吊销全部令牌）。
 *   3. **长任务安全**：上传/下载等长任务开始时调用 `snapshotToken()` 冻结当前令牌，
 *      续约只影响后续新请求，不打断已在进行的传输。
 *
 * 为什么不能沿用「401 后重试」：
 *   旧实现（http-client 的 handle401AndRetry）在 token 过期时先失败再重发。
 *   对普通接口没问题，但对**上传分片/下载流**意味着：
 *     - 分片可能已写了一半，重发会重复写入或丢失进度；
 *     - 下载流会从头开始，用户看到进度回退。
 *   主动续约把「过期」变成「在过期前就换好」，从根上避开这类问题。
 *
 * 安全说明：
 *   - refresh token 是**一次性**的，每次续约都会被服务端轮换。
 *     若检测到重放，服务端会吊销该用户全部 refresh token（标准 OAuth2 行为）。
 *   - 本模块**不在** console 输出任何 token 内容（安全宪法 §9.4）。
 */

import { getToken, getTokenExpiresAt, getRefreshToken, setToken, setRefreshToken, setTokenExpiresAt } from './session';

/** 提前续约比例：剩余有效期低于该比例时触发（相对一小时基准） */
const RENEW_THRESHOLD_RATIO = 0.15;

/** Access Token 的基准 TTL（秒）—— 服务端硬上限 1 小时 */
const BASE_TTL_SECONDS = 3600;

/** 触发续约的剩余秒数（1 小时的 15% = 540 秒） */
const RENEW_THRESHOLD_SECONDS = BASE_TTL_SECONDS * RENEW_THRESHOLD_RATIO;

/** 续约请求的最小间隔（毫秒），防止高频抖动 */
const MIN_RENEW_INTERVAL_MS = 5_000;

/** 进行中的续约 Promise（单飞控制） */
let renewPromise: Promise<boolean> | null = null;

/** 上次续约尝试的时间戳（防止抖动） */
let lastRenewAttempt = 0;

/** 排他锁的持有标记（JS 单线程，用一个布尔标记 + Promise 实现互斥语义） */
let renewInFlight = false;

/**
 * 判断当前令牌是否临近过期，需要续约。
 *
 * @returns 需要续约返回 true
 */
export function shouldRenew(): boolean {
  const token = getToken();
  const expiresAt = getTokenExpiresAt();
  if (!token || !expiresAt) return false;

  const now = Date.now() / 1000;
  const remaining = expiresAt - now;
  if (remaining <= 0) return true;

  // 剩余不足阈值（默认 540 秒）即触发预续约。
  // 选 15% 是因为：太早会频繁续约（每次都要消耗一个一次性 refresh token），
  // 太晚则可能来不及在长任务间隙完成。
  return remaining < RENEW_THRESHOLD_SECONDS;
}

/**
 * 执行一次令牌续约（带排他锁 + 单飞）。
 *
 * 并发调用时：第一个调用真正发起请求，其余调用等待同一个 Promise。
 * 这样保证「一次性 refresh token 只被消费一次」。
 *
 * @param renewFn 实际发起续约请求的函数（由 http-client 注入，避免循环依赖）
 * @returns 续约成功返回 true；无 refresh token 或失败返回 false
 */
export async function renewAccessToken(
  renewFn: (refreshToken: string) => Promise<{
    token: string;
    refresh_token: string;
    expires_in: number;
  }>,
): Promise<boolean> {
  // 单飞：已有续约在进行中 → 复用同一个 Promise
  if (renewPromise) {
    return renewPromise;
  }

  // 递归保护：续约失败后的 401 兜底路径可能再次进入本函数。
  // 若不拦住会重复消费一次性 refresh token，服务端判定重放后吊销全部令牌。
  if (renewInFlight) {
    return false;
  }

  const refreshToken = getRefreshToken();
  if (!refreshToken) {
    return false;
  }

  // 抖动保护：距离上次尝试太近则跳过（除非真的已经过期）
  const now = Date.now();
  const expiresAt = getTokenExpiresAt() ?? 0;
  const alreadyExpired = expiresAt <= now / 1000;
  if (!alreadyExpired && now - lastRenewAttempt < MIN_RENEW_INTERVAL_MS) {
    return false;
  }
  lastRenewAttempt = now;

  renewInFlight = true;
  renewPromise = (async () => {
    try {
      const result = await renewFn(refreshToken);
      // 原子写入：先写 refresh token（关键），再写 access token 与过期时间
      setRefreshToken(result.refresh_token);
      setToken(result.token);
      setTokenExpiresAt((Date.now() / 1000) + result.expires_in);
      return true;
    } catch {
      // 续约失败：不在这里清 session，交给上层 401 处理逻辑决定
      // （可能是网络抖动，盲目登出会让用户莫名其妙掉线）
      return false;
    } finally {
      renewPromise = null;
      renewInFlight = false;
    }
  })();

  return renewPromise;
}

/**
 * 冻结当前令牌快照（供长任务使用）。
 *
 * 长任务（上传/下载）在开始时调用本函数拿到当前令牌，
 * 之后即使后台完成续约，也不会影响这次任务已使用的令牌 ——
 * 服务端对「旧令牌 + 未过期」仍会放行，因此传输不会中断。
 *
 * @returns 当前 access token（可能为 null）
 */
export function snapshotToken(): string | null {
  return getToken();
}

/**
 * 是否正在续约（供 UI 显示「会话续期中」等提示，或调试用）。
 */
export function isRenewing(): boolean {
  return renewInFlight;
}

/**
 * 重置内部状态（登出时调用）。
 */
export function resetTokenManager(): void {
  renewPromise = null;
  renewInFlight = false;
  lastRenewAttempt = 0;
}
