import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import { useNavigate } from "react-router";
import { useAuthRole } from "../app/roleContext";
import { resolveRequiredRolesForPath } from "../app/workspaceNavigation";
import { COMMAND_PALETTE_ITEMS, type CommandDestinationItem } from "../utils/navigation";

export interface CommandPaletteProps {
  isOpen: boolean;
  onClose: () => void;
  restoreFocusRef?: React.RefObject<HTMLButtonElement | null>;
}

export function CommandPalette({
  isOpen,
  onClose,
  restoreFocusRef,
}: CommandPaletteProps) {
  const navigate = useNavigate();
  const { role } = useAuthRole();
  const inputRef = useRef<HTMLInputElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const wasOpenRef = useRef(false);

  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);

  const roleVisibleItems = useMemo(
    () =>
      COMMAND_PALETTE_ITEMS.filter((item) => {
        const allowed = resolveRequiredRolesForPath(item.path);
        return !allowed || allowed.includes(role);
      }),
    [role],
  );

  const filteredItems = useMemo(() => {
    const normalized = query.trim().toLowerCase();
    if (!normalized) return roleVisibleItems;

    return roleVisibleItems.filter(
      (item) =>
        item.label.toLowerCase().includes(normalized) ||
        item.description.toLowerCase().includes(normalized) ||
        item.path.toLowerCase().includes(normalized) ||
        item.keywords.some((kw) => kw.includes(normalized)),
    );
  }, [query, roleVisibleItems]);

  const safeActiveIndex =
    filteredItems.length === 0 ? -1 : Math.min(activeIndex, filteredItems.length - 1);

  useEffect(() => {
    if (!isOpen || safeActiveIndex < 0) return;
    const activeItem = filteredItems[safeActiveIndex];
    if (!activeItem) return;
    const optionEl = document.getElementById(`cmd-option-${activeItem.id}`);
    if (typeof optionEl?.scrollIntoView === "function") {
      optionEl.scrollIntoView({ block: "nearest" });
    }
  }, [isOpen, safeActiveIndex, filteredItems]);

  const handleClose = useCallback(() => {
    setQuery("");
    setActiveIndex(0);
    onClose();
  }, [onClose]);

  const activateItem = useCallback(
    (item: CommandDestinationItem) => {
      handleClose();
      navigate(item.path);
    },
    [handleClose, navigate],
  );

  useEffect(() => {
    if (isOpen) {
      wasOpenRef.current = true;
      setQuery("");
      setActiveIndex(0);
      const id = window.requestAnimationFrame(() => {
        inputRef.current?.focus();
      });

      const handleKeyDown = (event: globalThis.KeyboardEvent) => {
        if (event.key === "Escape") {
          event.preventDefault();
          handleClose();
          return;
        }

        if (event.key === "Tab" && dialogRef.current) {
          const focusables = dialogRef.current.querySelectorAll<HTMLElement>(
            'button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])',
          );
          if (focusables.length === 0) return;
          const first = focusables[0];
          const last = focusables[focusables.length - 1];
          if (event.shiftKey && document.activeElement === first) {
            event.preventDefault();
            last.focus();
          } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first.focus();
          }
        }
      };

      document.addEventListener("keydown", handleKeyDown);
      return () => {
        window.cancelAnimationFrame(id);
        document.removeEventListener("keydown", handleKeyDown);
      };
    }

    if (wasOpenRef.current) {
      wasOpenRef.current = false;
      restoreFocusRef?.current?.focus();
    }
  }, [isOpen, handleClose, restoreFocusRef]);

  if (!isOpen) return null;

  const handleInputKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (filteredItems.length === 0) return;

    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        setActiveIndex((prev) => (prev + 1) % filteredItems.length);
        break;
      case "ArrowUp":
        event.preventDefault();
        setActiveIndex(
          (prev) => (prev - 1 + filteredItems.length) % filteredItems.length,
        );
        break;
      case "Home":
        event.preventDefault();
        setActiveIndex(0);
        break;
      case "End":
        event.preventDefault();
        setActiveIndex(filteredItems.length - 1);
        break;
      case "Enter": {
        const chosen = filteredItems[safeActiveIndex];
        if (chosen) {
          event.preventDefault();
          activateItem(chosen);
        }
        break;
      }
    }
  };

  const operationsItems = filteredItems.filter((i) => i.group === "Operations");
  const accountItems = filteredItems.filter((i) => i.group === "Account & Audit");

  const renderGroup = (title: string, items: readonly CommandDestinationItem[]) => {
    if (items.length === 0) return null;
    return (
      <div className="py-1.5">
        <div className="px-3 py-1 font-mono text-[10px] font-semibold uppercase tracking-wider text-text-metadata">
          {title}
        </div>
        <ul role="listbox" aria-label={title} className="space-y-0.5 px-1.5">
          {items.map((item) => {
            const globalIndex = filteredItems.findIndex(
              (candidate) => candidate.id === item.id,
            );
            const isHighlighted = globalIndex === safeActiveIndex;

            return (
              <li
                key={item.id}
                id={`cmd-option-${item.id}`}
                role="option"
                aria-selected={isHighlighted}
              >
                <button
                  type="button"
                  onMouseEnter={() => setActiveIndex(globalIndex)}
                  onClick={() => activateItem(item)}
                  className={`flex w-full items-center justify-between gap-3 rounded-[var(--radius-control)] border px-3 py-2 text-left transition-colors focus-visible:outline-2 focus-visible:outline-focus-ring ${
                    isHighlighted
                      ? "border-border-interactive bg-surface-hover/75 text-text-primary"
                      : "border-transparent text-text-secondary hover:bg-surface-hover/55 hover:text-text-primary"
                  }`}
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span
                        className={`text-[13px] font-medium ${
                          item.path === "/documents"
                            ? "font-semibold text-accent-sage"
                            : "text-text-primary"
                        }`}
                      >
                        {item.label}
                      </span>
                      {item.shortcutHint && (
                        <span className="rounded-[var(--radius-badge)] border border-accent-sage/30 bg-accent-sage/10 px-1.5 py-0 font-mono text-[10px] text-accent-sage">
                          {item.shortcutHint}
                        </span>
                      )}
                    </div>
                    <p className="mt-0.5 truncate text-xs text-text-metadata">
                      {item.description}
                    </p>
                  </div>

                  <span className="shrink-0 font-mono text-[11px] text-text-metadata">
                    {item.path}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      </div>
    );
  };

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center px-4 pt-16 sm:pt-24">
      {/* Backdrop */}
      <div aria-hidden="true" onClick={handleClose} className="fixed inset-0 bg-scrim" />

      {/* Palette Dialog */}
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-label="Command palette"
        className="relative z-10 flex w-full max-w-[580px] flex-col overflow-hidden rounded-[var(--radius-panel)] border border-border-interactive bg-surface-overlay text-text-primary shadow-[var(--shadow-overlay)]"
      >
        {/* Search Input Row */}
        <div className="flex items-center gap-2.5 border-b border-border-default bg-surface-elevated px-4 py-3">
          <svg
            aria-hidden="true"
            className="h-4 w-4 shrink-0 text-text-metadata"
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
          >
            <circle cx="7" cy="7" r="4.5" />
            <path d="M10.5 10.5L14 14" />
          </svg>
          <label htmlFor="command-palette-input" className="sr-only">
            Search workspace destinations
          </label>
          <input
            ref={inputRef}
            id="command-palette-input"
            type="text"
            role="combobox"
            aria-expanded="true"
            aria-controls="command-palette-results"
            aria-activedescendant={
              safeActiveIndex >= 0 && filteredItems[safeActiveIndex]
                ? `cmd-option-${filteredItems[safeActiveIndex].id}`
                : undefined
            }
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setActiveIndex(0);
            }}
            onKeyDown={handleInputKeyDown}
            placeholder="Jump to Overview, Documents, Bookkeeping, Tax Filing, Review Queue..."
            className="min-w-0 flex-1 bg-transparent text-sm text-text-primary placeholder:text-text-metadata focus:outline-none"
          />
          <button
            type="button"
            onClick={handleClose}
            aria-label="Close command palette"
            className="rounded-[var(--radius-badge)] border border-border-default bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-text-metadata transition-colors hover:border-border-interactive hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            ESC
          </button>
        </div>

        {/* Matching Destinations */}
        <div
          id="command-palette-results"
          className="relay-subtle-scroll max-h-[min(60vh,420px)] divide-y divide-border-default/80 overflow-y-auto bg-surface-1/75"
        >
          {filteredItems.length === 0 ? (
            <div role="status" className="p-6 text-center text-xs text-text-secondary">
              No destinations match{" "}
              <span className="font-mono text-text-primary">&ldquo;{query}&rdquo;</span>.
            </div>
          ) : (
            <>
              {renderGroup("Operations", operationsItems)}
              {renderGroup("Account & Audit", accountItems)}
            </>
          )}
        </div>

        {/* Keyboard Legend Footer */}
        <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-border-default bg-surface-1 px-4 py-2 font-mono text-[10px] text-text-metadata">
          <span>↑↓ Navigate · ↵ Open destination</span>
          <span>Ctrl+K / Cmd+K to toggle · Esc to close</span>
        </footer>
      </div>
    </div>
  );
}
