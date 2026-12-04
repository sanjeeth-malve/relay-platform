import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

(
  globalThis as unknown as {
    __RELAY_VITE_ENV__?: {
      VITE_API_BASE_URL?: string;
      VITE_USE_MOCKS?: string;
      DEV?: boolean;
    };
  }
).__RELAY_VITE_ENV__ = {
  VITE_USE_MOCKS: "true",
  VITE_API_BASE_URL: "http://localhost:8000",
  DEV: true,
};

afterEach(() => {
  cleanup();
});

if (typeof window !== "undefined" && !window.matchMedia) {
  window.matchMedia = (query: string): MediaQueryList => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  });
}

if (typeof globalThis.ResizeObserver === "undefined") {
  globalThis.ResizeObserver = class ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
}
