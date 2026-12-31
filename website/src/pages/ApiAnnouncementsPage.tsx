import { meta, openapi } from '../content';
import { InfoBar, KVTable, PageHead, SectionTitle } from '../components/ui';

/**
 * API 公告页。
 *
 * **数据源说明（重要）**：项目里没有结构化的接口变更台账，
 * 发布记录里的接口变更以散文形式散落在「发布范围」章节。
 * 因此本页内容**取自** `文档记录/版本发布记录/v<当前版本>.md` 的公开结论，
 * 并且**只在有真实记录时才写**，不编造变更条目。
 *
 * 已知的可核对事实（v1.12.3）：
 *   - v1.11.6 等安全修复：受保护接口空 body 400、_ts/_nonce 防重放、refresh 需 proof、
 *     /docs 默认 404、init-admin 一次性引导口令、下载 meta_frame、Web 读接口 POST + 兼容头
 *     （依据 `文档记录/版本发布记录/v1.11.6.md:12`、`jflove-server/src/utils/middleware.py:10-14`）
 *   - v1.12.0 新增 3 个远程终端 HTTP 接口 + WebSocket /api/v1/remote/ws（OpenAPI 93 操作 / 13 分组），
 *     新增 remote_devices / remote_terminal_sessions 两表（依据 `文档记录/版本发布记录/v1.12.0.md:11-12`、
 *     `jflove-server/src/controllers/remote_terminal_controller.py:1-20`）
 *   - v1.12.1~v1.12.3 无接口增删、无 DDL（桌面端修复）
 *   - 加密协议版本未变（下载/预览 X-Encrypted-Stream: v1；stream 预览 v2）
 */
export function ApiAnnouncementsPage() {
  return (
    <>
      <PageHead
        crumb="文档 / API 公告"
        title="API 公告"
        lede="接口层的不兼容变更与升级要求。本页只记录有实据的变更，不做预告式承诺。"
      />

      <section className="py-10">
        <div className="mx-auto max-w-[1140px] px-7">
          <InfoBar>
            当前接口版本：OpenAPI {openapi.openapi} · {openapi.total} 个操作 ·{' '}
            <span className="tnum">v{openapi.info.version}</span>
          </InfoBar>

          <div className="mt-8">
            <SectionTitle
              title={`v${meta.version}`}
              sub="最近一次发布的接口层结论"
            />
            <KVTable
              rows={[
                [
                  '接口增删',
                  `v1.11.6 未增删；v1.12.0 新增 3 个远程终端 HTTP 接口（POST /api/v1/remote/devices/report、/devices/list、/devices/offline）与 WebSocket /api/v1/remote/ws，当前 OpenAPI ${openapi.total} 个操作 / ${openapi.groupCount} 个分组；v1.12.1~v1.12.5 未增删（v1.12.4 仅登录页引导口令交互与文案调整，v1.12.5 仅桌面端远程终端稳定性修复，均无接口变化）。`,
                ],
                [
                  '加密协议',
                  '信封算法未变（ChaCha20-Poly1305 + X25519 ECDH）；v1.11.6 起受保护接口空 body 一律 400、请求明文须带 _ts（±120s）/ _nonce 防重放、refresh=true 须带旧会话密钥 HMAC proof；Web 端读接口改 POST + 加密 body 并带兼容头 X-JFLove-Read-Method: GET（旧 GET query 仅过渡兼容）。协议标记：下载/预览 X-Encrypted-Stream: v1，/files/stream 为 v2（首帧 meta）。',
                ],
                [
                  '数据库变更',
                  'v1.12.0 新增 remote_devices、remote_terminal_sessions 两张表与 3 个索引；升级执行 jflove-db/migrate-1.12.0.sql（幂等），回滚用 rollback-1.12.0.sql。其余版本无 DDL。',
                ],
                [
                  '初始化与文档',
                  'POST /api/v1/auth/init-admin 需要一次性引导口令 bootstrap_token（服务端启动日志打印的位置：本地 jflove-db/init-admin-token.txt、Docker /data/init-admin-token.txt，或环境变量 JFLOVE_INIT_ADMIN_TOKEN），成功后失效；/docs、/redoc、/openapi.json 默认 404（JFLOVE_DOCS_ENABLED=1 才开）。',
                ],
                [
                  '下载与文件流',
                  '下载请求带 meta_frame=true 时首帧为加密 JSON meta（file_size / version），响应头不再返回 X-Stream-Total / X-File-Version；客户端需按帧解析并在会话密钥过期时识别 X-JFLove-Session-Expired 响应头重建 ECDH 会话。',
                ],
                [
                  '客户端要求',
                  '三端应同批次升级到当前版本以启用 fail-closed（非白名单明文响应直接报错）、防重放与下载 meta 帧；旧客户端在过渡期仍可登录，但缺少上述安全校验。',
                ],
              ]}
            />
            <p className="mt-2 text-[12px] text-ink-500">
              依据：`文档记录/版本发布记录/v{meta.version}.md` 的「发布范围」与「发布前检查」章节。
            </p>
          </div>

          <div className="mt-12">
            <SectionTitle
              title="历史上影响调用方的变更"
              sub="只列真正会让老代码调不通的那几条"
            />
            <div className="space-y-3">
              <ChangeItem
                title="读接口不再把密文放进 URL query"
                body="Web 端读请求改为 POST + 加密 body，并带兼容头 X-JFLove-Read-Method: GET；旧 GET ?nonce=&ciphertext= 仅过渡兼容，应尽快迁移。"
                tag="收紧"
              />
              <ChangeItem
                title="文件合并协议改为强制异步"
                body="旧客户端同步等待合并结果的做法不再被支持。服务端与 App / 桌面 / Web 必须同批次升级，旧客户端会被明确提示升级，不会静默失败。"
                tag="不兼容"
              />
              <ChangeItem
                title="JWT 只从加密 body 的 token 字段读取"
                body="不再支持从 Authorization 请求头兜底读取令牌。若你的脚本依赖该请求头，需要改成把 token 放进加密信封。"
                tag="不兼容"
              />
              <ChangeItem
                title="明文白名单收敛为 3 条"
                body={`只有 /health、/api/v1/auth/key-exchange、/api/v1/auth/admin-exists 为明文，其余全部加密。当前白名单共 ${openapi.plainPaths.length} 条，任何新增都需要评审。`}
                tag="收紧"
              />
            </div>
          </div>

          <div className="mt-12">
            <SectionTitle title="如何自查你的集成是否受影响" />
            <ol className="list-decimal space-y-1.5 pl-5 text-[13.5px] text-ink-700">
              <li>
                检查是否所有请求都带了 <code className="rounded bg-canvas-soft px-1">X-Session-ID</code>，
                且 body 是加密信封。
              </li>
              <li>
                检查 JWT 是否放在信封内的 <code className="rounded bg-canvas-soft px-1">token</code> 字段，
                而不是请求头。
              </li>
              <li>
                检查大文件上传完成后是否<b>轮询合并进度</b>，而不是同步等待合并返回。
              </li>
              <li>
                下载/预览是否按 <b>64KB 分帧</b>逐帧解密，而不是当作一个整体密文。
              </li>
            </ol>
          </div>
        </div>
      </section>
    </>
  );
}

function ChangeItem({ title, body, tag }: { title: string; body: string; tag: string }) {
  return (
    <div className="rounded-[10px] border border-line p-4">
      <div className="mb-1.5 flex flex-wrap items-center gap-2">
        <b className="text-[13.8px] font-[620]">{title}</b>
        <span className="rounded bg-canvas-soft px-1.5 py-0.5 text-[11px] text-ink-500">{tag}</span>
      </div>
      <p className="text-[13px] leading-relaxed text-ink-700">{body}</p>
    </div>
  );
}
