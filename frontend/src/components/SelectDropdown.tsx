import { AnimatePresence, motion } from "framer-motion";
import {
  Fragment,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import {
  ARCHITECTURAL_EASE,
  MENU_DURATION_SEC,
  useMotionPreference,
} from "../context/MotionPreferenceContext";

export interface SelectDropdownOptionMeta {
  /** Optional non-interactive group label rendered above this option inside the menu. */
  groupLabelBefore?: string;
  /** Optional subtle horizontal divider rendered above this option or its group label. */
  dividerBefore?: boolean;
}

export interface SelectDropdownProps<T extends string> {
  id?: string;
  label: string;
  /** Optional inline prefix inside chip button (e.g., "Region:"). */
  inlineLabel?: string;
  value: T;
  options: readonly T[];
  /** Optional visual grouping / divider metadata keyed by option string. */
  optionMeta?: Partial<Record<T, SelectDropdownOptionMeta>>;
  onChange: (value: T) => void;
  className?: string;
  menuClassName?: string;
  fullWidth?: boolean;
  size?: "compact" | "header";
}

/**
 * Reusable accessible combobox dropdown matching RELAY's border, elevated surface, and Deep Forest focus/selection tokens.
 */
export function SelectDropdown<T extends string>({
  id,
  label,
  inlineLabel,
  value,
  options,
  optionMeta,
  onChange,
  className = "",
  menuClassName = "",
  fullWidth = false,
  size = "compact",
}: SelectDropdownProps<T>) {
  const { reducedMotion } = useMotionPreference();
  const generatedId = useId();
  const baseId = id ?? generatedId;
  const labelId = `${baseId}-label`;
  const triggerId = `${baseId}-trigger`;
  const listboxId = `${baseId}-listbox`;

  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  const [isOpen, setIsOpen] = useState(false);
  const [alignRight, setAlignRight] = useState(false);
  const [activeIndex, setActiveIndex] = useState(() =>
    Math.max(0, options.indexOf(value)),
  );

  const closeMenu = useCallback((returnFocus = false) => {
    setIsOpen(false);
    if (returnFocus) {
      triggerRef.current?.focus();
    }
  }, []);

  const openMenu = useCallback(() => {
    const selectedIdx = options.indexOf(value);
    setActiveIndex(selectedIdx >= 0 ? selectedIdx : 0);

    if (triggerRef.current && typeof window !== "undefined") {
      const rect = triggerRef.current.getBoundingClientRect();
      // Align right edge when opening near the right viewport boundary (useful on 375px)
      setAlignRight(rect.left + 210 > window.innerWidth - 16);
    }
    setIsOpen(true);
  }, [options, value]);

  useEffect(() => {
    if (!isOpen) return;

    const handlePointerDown = (event: PointerEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        closeMenu(false);
      }
    };

    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeMenu(true);
      }
    };

    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [isOpen, closeMenu]);

  const selectOption = (nextValue: T) => {
    onChange(nextValue);
    closeMenu(true);
  };

  const handleTriggerKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (options.length === 0) return;

    if (!isOpen) {
      if (
        event.key === "ArrowDown" ||
        event.key === "ArrowUp" ||
        event.key === "Enter" ||
        event.key === " "
      ) {
        event.preventDefault();
        openMenu();
      }
      return;
    }

    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        setActiveIndex((prev) => (prev + 1) % options.length);
        break;
      case "ArrowUp":
        event.preventDefault();
        setActiveIndex((prev) => (prev - 1 + options.length) % options.length);
        break;
      case "Home":
        event.preventDefault();
        setActiveIndex(0);
        break;
      case "End":
        event.preventDefault();
        setActiveIndex(options.length - 1);
        break;
      case "Enter":
      case " ": {
        event.preventDefault();
        const chosen = options[activeIndex];
        if (chosen !== undefined) {
          selectOption(chosen);
        }
        break;
      }
      case "Tab":
        closeMenu(false);
        break;
    }
  };

  return (
    <div
      ref={rootRef}
      className={`relative ${fullWidth ? "block w-full" : "inline-block"} ${className}`}
    >
      <span id={labelId} className="sr-only">
        {label}
      </span>

      <button
        ref={triggerRef}
        id={triggerId}
        type="button"
        role="combobox"
        aria-haspopup="listbox"
        aria-expanded={isOpen}
        aria-controls={listboxId}
        aria-labelledby={`${labelId} ${triggerId}`}
        aria-activedescendant={isOpen ? `${baseId}-option-${activeIndex}` : undefined}
        onClick={() => (isOpen ? closeMenu(false) : openMenu())}
        onKeyDown={handleTriggerKeyDown}
        className={`items-center gap-1.5 rounded-[var(--radius-control)] border transition-colors whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-focus-ring ${
          fullWidth
            ? "flex h-9 w-full justify-between px-3 font-sans text-[13px]"
            : size === "header"
              ? "inline-flex h-9 justify-between px-2.5 font-mono text-[11.5px]"
              : "inline-flex min-h-[28px] px-2 py-1 font-mono text-[11px]"
        } ${
          isOpen
            ? "border-accent-sage bg-surface-hover text-text-primary"
            : fullWidth
              ? "border-border-interactive bg-surface-elevated text-text-primary shadow-[var(--shadow-control)] hover:bg-surface-hover hover:border-border-strong"
              : "border-border-default bg-surface-elevated text-text-secondary shadow-[var(--shadow-control)] hover:border-border-interactive hover:bg-surface-hover hover:text-text-primary"
        }`}
      >
        {inlineLabel && (
          <span className="shrink-0 text-text-metadata select-none">{inlineLabel}:</span>
        )}
        <span
          className={
            fullWidth
              ? "min-w-0 truncate text-left text-text-primary"
              : "font-medium text-accent-sage"
          }
        >
          {value}
        </span>
        <svg
          aria-hidden="true"
          className={`h-3 w-3 shrink-0 text-text-metadata transition-transform duration-150 motion-reduce:transition-none ${
            isOpen ? "rotate-180 text-accent-sage" : ""
          }`}
          viewBox="0 0 16 16"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.75"
        >
          <path d="M4 6l4 4 4-4" />
        </svg>
      </button>

      <AnimatePresence>
        {isOpen && (
          <motion.ul
            key={listboxId}
            id={listboxId}
            role="listbox"
            aria-labelledby={labelId}
            tabIndex={-1}
            initial={reducedMotion ? false : { opacity: 0, y: -4, scale: 0.985 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={
              reducedMotion
                ? { opacity: 0, transition: { duration: 0 } }
                : { opacity: 0, y: -4, scale: 0.985, pointerEvents: "none" }
            }
            transition={{
              duration: reducedMotion ? 0 : MENU_DURATION_SEC,
              ease: ARCHITECTURAL_EASE,
            }}
            className={`absolute top-full z-40 mt-1.5 min-w-[170px] max-w-[calc(100vw-2rem)] origin-top rounded-[var(--radius-control)] border border-border-interactive bg-surface-overlay p-1 font-mono text-[11px] shadow-[var(--shadow-overlay)] ${
              alignRight ? "right-0" : "left-0"
            } ${menuClassName}`}
          >
            {options.map((opt, idx) => {
              const isSelected = opt === value;
              const isHighlighted = idx === activeIndex;
              const meta = optionMeta?.[opt];

              return (
                <Fragment key={opt}>
                  {meta?.dividerBefore && (
                    <li
                      role="presentation"
                      aria-hidden="true"
                      className="my-1 border-t border-border-default"
                    />
                  )}
                  {meta?.groupLabelBefore && (
                    <li
                      role="presentation"
                      aria-hidden="true"
                      className="px-2.5 pt-1.5 pb-1 font-mono text-[10px] font-medium uppercase tracking-[0.06em] text-text-metadata select-none"
                    >
                      {meta.groupLabelBefore}
                    </li>
                  )}
                  <li
                    id={`${baseId}-option-${idx}`}
                    role="option"
                    aria-selected={isSelected}
                    onMouseEnter={() => setActiveIndex(idx)}
                    onMouseDown={(event) => {
                      // Prevent blur before selection commits cleanly
                      event.preventDefault();
                    }}
                    onClick={() => selectOption(opt)}
                    className={`flex cursor-pointer items-center justify-between gap-2.5 rounded-[var(--radius-badge)] px-2.5 py-1.5 transition-colors whitespace-nowrap ${
                      isSelected
                        ? "bg-accent-sage/10 font-medium text-accent-sage"
                        : isHighlighted
                          ? "bg-surface-hover text-text-primary"
                          : "text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                    }`}
                  >
                    <span className="truncate">{opt}</span>
                    {isSelected && (
                      <svg
                        aria-hidden="true"
                        className="h-3 w-3 shrink-0 text-accent-sage"
                        viewBox="0 0 16 16"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="2"
                      >
                        <path d="M3.5 8.5l3 3 6-6.5" />
                      </svg>
                    )}
                  </li>
                </Fragment>
              );
            })}
          </motion.ul>
        )}
      </AnimatePresence>
    </div>
  );
}
