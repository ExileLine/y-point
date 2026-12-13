import { useId } from "react";

interface BrandLogoProps {
  size?: number;
  showWordmark?: boolean;
}

/** y-point 极简几何品牌标识（多路协同汇聚于一点，中心节点采用冷光谱渐变）。 */
export function BrandLogo({ size = 28, showWordmark = true }: BrandLogoProps) {
  const gradId = useId();
  return (
    <span className="yp-brand" aria-label="y-point">
      <svg
        width={size}
        height={size}
        viewBox="0 0 32 32"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        className="yp-brand-mark"
        aria-hidden="true"
      >
        <defs>
          <linearGradient id={gradId} x1="12" y1="12" x2="20" y2="21" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#4f7bff" />
            <stop offset="55%" stopColor="#7c6bf0" />
            <stop offset="100%" stopColor="#22b8cf" />
          </linearGradient>
        </defs>
        <rect
          x="1"
          y="1"
          width="30"
          height="30"
          rx="9"
          fill="var(--yp-color-surface)"
          stroke="var(--yp-color-border-strong)"
          strokeWidth="1.2"
        />
        <path
          d="M9.5 9.5L16 16.5L22.5 9.5"
          stroke="currentColor"
          strokeWidth="2.2"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <path
          d="M16 16.5V23.25"
          stroke="currentColor"
          strokeWidth="2.2"
          strokeLinecap="round"
        />
        <circle cx="16" cy="16.5" r="3.2" fill={`url(#${gradId})`} />
      </svg>
      {showWordmark ? (
        <span className="yp-brand-wordmark">
          y-point
        </span>
      ) : null}
    </span>
  );
}
