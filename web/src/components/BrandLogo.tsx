interface BrandLogoProps {
  size?: number;
  showWordmark?: boolean;
}

/** y-point 极简几何品牌标识（多路协同汇聚于一点）。 */
export function BrandLogo({ size = 28, showWordmark = true }: BrandLogoProps) {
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
        <rect
          x="1"
          y="1"
          width="30"
          height="30"
          rx="8"
          fill="var(--yp-color-surface)"
          stroke="var(--yp-color-border)"
          strokeWidth="1.25"
        />
        <path
          d="M9.5 9.5L16 16.5L22.5 9.5"
          stroke="currentColor"
          strokeWidth="2.25"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <path
          d="M16 16.5V23.25"
          stroke="currentColor"
          strokeWidth="2.25"
          strokeLinecap="round"
        />
        <circle cx="16" cy="16.5" r="3" fill="var(--yp-color-brand)" />
      </svg>
      {showWordmark ? (
        <span className="yp-brand-wordmark">
          y-point
        </span>
      ) : null}
    </span>
  );
}
