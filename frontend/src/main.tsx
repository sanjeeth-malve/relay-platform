import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./index.css";
import "./styles/landing.css";

(
  globalThis as unknown as {
    __RELAY_VITE_ENV__?: {
      VITE_API_BASE_URL?: string;
      VITE_USE_MOCKS?: string;
      DEV?: boolean;
    };
  }
).__RELAY_VITE_ENV__ = {
  VITE_API_BASE_URL: import.meta.env.VITE_API_BASE_URL,
  VITE_USE_MOCKS: import.meta.env.VITE_USE_MOCKS,
  DEV: import.meta.env.DEV,
};

const rootElement = document.getElementById("root");
if (!rootElement) {
  throw new Error("Root element '#root' was not found.");
}

createRoot(rootElement).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
