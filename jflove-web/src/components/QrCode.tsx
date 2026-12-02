/**
 * 二维码渲染组件（认证体系 v2.0，v1.11.0）
 *
 * 用途：把 `otpauth://` URI 渲染成二维码，供用户用认证器 App 扫码。
 *
 * 为什么需要它：
 *   两步验证的首次配置必须让用户把 TOTP 密钥导入认证器。
 *   虽然可以直接显示 Base32 明文让用户手输（本组件调用方也同时显示了明文），
 *   但扫码是主流方式 —— 手输 32 位 Base32 极易出错，且用户往往不理解「密钥」概念。
 *
 * 安全说明：
 *   - 二维码内容包含 TOTP 密钥，属敏感信息。渲染为本地 canvas/SVG，
 *     **不经过任何第三方图片/二维码服务**（避免密钥外泄到第三方）。
 *   - `qrcode` 库在浏览器本地生成，无网络请求。
 */

import { useEffect, useRef } from 'react';
import QRCode from 'qrcode';

interface QrCodeProps {
  /** 要编码的内容（这里是 `otpauth://` URI） */
  value: string;
  /** 渲染尺寸（像素，正方形） */
  size?: number;
}

export function QrCode({ value, size = 168 }: QrCodeProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !value) return;

    // 在本地 canvas 上绘制，不发起任何网络请求
    QRCode.toCanvas(canvas, value, {
      width: size,
      margin: 1,
      errorCorrectionLevel: 'M',
      color: {
        // 纯黑白，保证各种认证器都能扫出来（不要用品牌色，对比度不够会扫不出）
        dark: '#000000',
        light: '#FFFFFF',
      },
    }).catch(() => {
      // 渲染失败时静默降级：调用方同时显示了 Base32 明文，用户可手输
    });
  }, [value, size]);

  return (
    <canvas
      ref={canvasRef}
      width={size}
      height={size}
      aria-label="两步验证二维码"
      role="img"
    />
  );
}
