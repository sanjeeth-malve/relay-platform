import { useEffect, useRef, type RefObject } from "react";

const FOCUSABLE_SELECTOR = [
  "a[href]",
  "area[href]",
  "button:not([disabled])",
  "input:not([disabled]):not([type='hidden'])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  "[tabindex]:not([tabindex='-1'])",
].join(", ");

function getVisibleFocusables(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (el) =>
      !el.hasAttribute("disabled") &&
      !el.hasAttribute("hidden") &&
      el.getAttribute("aria-hidden") !== "true" &&
      el.getClientRects().length > 0,
  );
}

export interface UseFocusTrapDialogOptions {
  isOpen: boolean;
  containerRef: RefObject<HTMLElement | null>;
  initialFocusRef?: RefObject<HTMLElement | null>;
  onClose: () => void;
  /** Optional ref to suppress restoring focus (e.g., when closing due to route navigation). */
  suppressRestoreFocusRef?: RefObject<boolean>;
}

/**
 * Shared accessible focus-trap, Escape-key, rAF initial focus, and focus-restoration hook
 * for modal dialogs and slide-over drawers.
 */
export function useFocusTrapDialog({
  isOpen,
  containerRef,
  initialFocusRef,
  onClose,
  suppressRestoreFocusRef,
}: UseFocusTrapDialogOptions) {
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!isOpen) return;

    const activeEl = document.activeElement;
    if (activeEl instanceof HTMLElement && !containerRef.current?.contains(activeEl)) {
      previousFocusRef.current = activeEl;
    }

    const frameId = window.requestAnimationFrame(() => {
      const container = containerRef.current;
      if (!container) return;

      const preferred = initialFocusRef?.current;
      if (preferred && preferred.isConnected && preferred.getClientRects().length > 0) {
        preferred.focus();
        return;
      }

      const focusables = getVisibleFocusables(container);
      if (focusables.length > 0) {
        focusables[0].focus();
      } else {
        container.focus();
      }
    });

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCloseRef.current();
        return;
      }

      if (event.key !== "Tab") return;

      const container = containerRef.current;
      if (!container) return;

      const focusables = getVisibleFocusables(container);
      if (focusables.length === 0) {
        event.preventDefault();
        container.focus();
        return;
      }

      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const current = document.activeElement;

      if (!(current instanceof HTMLElement) || !container.contains(current)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
        return;
      }

      if (event.shiftKey && current === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && current === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", handleKeyDown);

    // Capture restore state at cleanup time only via helper so intentional dynamic
    // ref updates made immediately prior to closing (e.g. closeMobileNav(false)) take effect.
    const shouldSuppressRestore = () => Boolean(suppressRestoreFocusRef?.current);
    const previousFocusEl = previousFocusRef.current;

    return () => {
      window.cancelAnimationFrame(frameId);
      document.removeEventListener("keydown", handleKeyDown);

      if (!shouldSuppressRestore()) {
        if (previousFocusEl && previousFocusEl.isConnected) {
          previousFocusEl.focus();
        }
      }
      previousFocusRef.current = null;
    };
  }, [isOpen, containerRef, initialFocusRef, suppressRestoreFocusRef]);
}
