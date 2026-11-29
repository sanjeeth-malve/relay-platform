export interface RelayMarkProps {
  /** Include the `RELAY` serif wordmark alongside the 2x2 geometric mark. */
  showWordmark?: boolean;
  /** Optional classes applied to the outer inline wrapper. */
  className?: string;
}

/**
 * Shared RELAY geometric brand mark and editorial wordmark.
 *
 * Mirrors the approved public landing & login logo proportions, Deep Sage /
 * Sage / Charcoal palette, and Newsreader weight-500 tracking (`-0.015em`).
 */
export function RelayMark({
  showWordmark = true,
  className = "",
}: RelayMarkProps) {
  return (
    <span className={`inline-flex items-center gap-2.5 ${className}`.trim()}>
      <svg
        aria-hidden="true"
        className="h-4 w-4 shrink-0"
        viewBox="0 0 20 20"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
      >
        <rect
          x="2"
          y="2"
          width="7"
          height="7"
          rx="1"
          fill="var(--rl-color-accent-sage-deep, #364739)"
        />
        <rect
          x="11"
          y="2"
          width="7"
          height="7"
          rx="1"
          fill="var(--rl-color-accent-sage, #788B78)"
          fillOpacity="0.6"
        />
        <rect
          x="2"
          y="11"
          width="7"
          height="7"
          rx="1"
          fill="var(--rl-color-accent-sage, #788B78)"
          fillOpacity="0.6"
        />
        <rect
          x="11"
          y="11"
          width="7"
          height="7"
          rx="1"
          fill="var(--rl-color-text-primary, #252720)"
        />
      </svg>
      {showWordmark && (
        <span className="font-serif text-[21px] font-medium leading-none tracking-[-0.015em] text-text-primary">
          RELAY
        </span>
      )}
    </span>
  );
}
