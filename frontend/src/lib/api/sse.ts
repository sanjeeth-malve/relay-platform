import { createMockSseResponse } from "../../mocks/mockSse";
import type { TaskEventName, TaskEventPayload, TaskTimelineEvent } from "../../types/api";
import { buildApiEndpointUrl } from "./client";
import { isMockModeEnabled, resolveBearerToken } from "./config";
import { ApiError, parseApiErrorEnvelope } from "./errors";

export interface RawSseEvent {
  id: string;
  event: string;
  data: string;
}

export interface SseFrameParser {
  feed: (chunk: string) => void;
  flush: () => void;
  getLastEventId: () => string | null;
}

/**
 * Stateful WHATWG-compliant SSE frame parser supporting split network chunks,
 * CRLF/LF/CR boundaries, multi-line `data:` concatenation, `id:`, `event:`,
 * `retry:`, and comment lines (`:...`).
 */
export function createSseFrameParser({
  initialLastEventId = null,
  onEvent,
  onRetry,
}: {
  initialLastEventId?: string | null;
  onEvent: (frame: RawSseEvent) => void;
  onRetry?: (retryMs: number) => void;
}): SseFrameParser {
  let buffer = "";
  let currentEventName = "message";
  let currentDataLines: string[] = [];
  let lastEventId: string | null = initialLastEventId;
  let pendingId: string | null = initialLastEventId;

  const dispatchCurrent = () => {
    if (currentDataLines.length === 0) {
      currentEventName = "message";
      return;
    }

    lastEventId = pendingId;
    onEvent({
      id: lastEventId ?? "",
      event: currentEventName || "message",
      data: currentDataLines.join("\n"),
    });

    currentEventName = "message";
    currentDataLines = [];
  };

  const processLine = (line: string) => {
    if (line === "") {
      dispatchCurrent();
      return;
    }
    if (line.startsWith(":")) {
      return;
    }

    const colonIndex = line.indexOf(":");
    const field = colonIndex === -1 ? line : line.slice(0, colonIndex);
    let value = colonIndex === -1 ? "" : line.slice(colonIndex + 1);
    if (value.startsWith(" ")) {
      value = value.slice(1);
    }

    switch (field) {
      case "event":
        currentEventName = value;
        break;
      case "data":
        currentDataLines.push(value);
        break;
      case "id":
        if (!value.includes("\u0000")) {
          pendingId = value;
        }
        break;
      case "retry":
        if (/^\d+$/.test(value)) {
          const parsed = Number.parseInt(value, 10);
          if (Number.isFinite(parsed) && parsed >= 0) {
            onRetry?.(parsed);
          }
        }
        break;
    }
  };

  const drainBuffer = (isFinalFlush: boolean) => {
    let cursor = 0;
    while (cursor < buffer.length) {
      const nextLf = buffer.indexOf("\n", cursor);
      const nextCr = buffer.indexOf("\r", cursor);

      if (nextLf === -1 && nextCr === -1) {
        break;
      }

      if (nextCr !== -1 && (nextLf === -1 || nextCr < nextLf)) {
        // Defer trailing CR until next chunk confirms whether it's part of CRLF.
        if (nextCr === buffer.length - 1 && !isFinalFlush) {
          break;
        }
        processLine(buffer.slice(cursor, nextCr));
        cursor = buffer[nextCr + 1] === "\n" ? nextCr + 2 : nextCr + 1;
      } else if (nextLf !== -1) {
        processLine(buffer.slice(cursor, nextLf));
        cursor = nextLf + 1;
      }
    }

    buffer = buffer.slice(cursor);

    if (isFinalFlush) {
      if (buffer.length > 0) {
        processLine(buffer);
        buffer = "";
      }
      dispatchCurrent();
    }
  };

  return {
    feed(chunk: string) {
      if (!chunk) return;
      buffer += chunk;
      drainBuffer(false);
    },
    flush() {
      drainBuffer(true);
    },
    getLastEventId() {
      return lastEventId;
    },
  };
}

const VALID_TASK_EVENTS = new Set<string>([
  "task.status",
  "plan.created",
  "agent.started",
  "agent.completed",
  "agent.handoff",
  "tool.started",
  "tool.completed",
  "review.required",
  "review.resolved",
  "verification.completed",
  "output.ready",
  "task.failed",
]);

function isTerminalTaskEvent(evt: TaskTimelineEvent): boolean {
  if (evt.event === "output.ready" || evt.event === "task.failed") {
    return true;
  }
  const status = evt.payload.status;
  return status === "completed" || status === "failed" || status === "cancelled";
}

function parseTimelineEvent(taskId: string, frame: RawSseEvent): TaskTimelineEvent {
  let parsedData: Partial<TaskEventPayload>;
  try {
    parsedData = JSON.parse(frame.data) as Partial<TaskEventPayload>;
  } catch {
    parsedData = {
      message: frame.data,
    };
  }

  const eventName = VALID_TASK_EVENTS.has(frame.event)
    ? (frame.event as TaskEventName)
    : "task.status";

  const id = frame.id || parsedData.event_id || `${eventName}-${Date.now()}`;
  return {
    id,
    event: eventName,
    receivedAt: parsedData.timestamp ?? new Date().toISOString(),
    payload: {
      event_id: id,
      task_id: parsedData.task_id ?? taskId,
      timestamp: parsedData.timestamp ?? new Date().toISOString(),
      status: parsedData.status,
      agent_name: parsedData.agent_name,
      tool_name: parsedData.tool_name,
      message: parsedData.message ?? `Received ${eventName}`,
      review_item_id: parsedData.review_item_id,
      plan: parsedData.plan,
      data: parsedData.data,
    },
  };
}

export type SseConnectionState =
  "idle" | "connecting" | "connected" | "reconnecting" | "closed" | "error";

export interface SubscribeTaskEventsOptions {
  taskId: string;
  signal: AbortSignal;
  initialLastEventId?: string | null;
  accessToken?: string | null;
  baseUrlOverride?: string;
  useMocksOverride?: boolean;
  mockDelayMs?: number;
  maxReconnectAttempts?: number;
  initialRetryDelayMs?: number;
  fetchFn?: typeof fetch;
  onEvent: (event: TaskTimelineEvent) => void;
  onStateChange?: (state: SseConnectionState, reconnectCount: number) => void;
  onError?: (error: ApiError | Error) => void;
}

async function waitAbortable(ms: number, signal: AbortSignal): Promise<boolean> {
  if (signal.aborted) return false;
  if (ms <= 0) return true;
  return new Promise<boolean>((resolve) => {
    const onAbort = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", onAbort);
      resolve(false);
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve(true);
    }, ms);
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * Authenticated `fetch`-based SSE stream subscriber with automatic `Last-Event-ID`
 * replay on reconnect. Never passes access tokens in URL query parameters.
 */
export async function subscribeToTaskEvents({
  taskId,
  signal,
  initialLastEventId = null,
  accessToken,
  baseUrlOverride,
  useMocksOverride,
  mockDelayMs = 80,
  maxReconnectAttempts = 5,
  initialRetryDelayMs = 500,
  fetchFn = fetch,
  onEvent,
  onStateChange,
  onError,
}: SubscribeTaskEventsOptions): Promise<void> {
  let lastEventId: string | null = initialLastEventId;
  let retryDelayMs = initialRetryDelayMs;
  let reconnectAttempt = 0;

  while (!signal.aborted) {
    onStateChange?.(
      reconnectAttempt === 0 ? "connecting" : "reconnecting",
      reconnectAttempt,
    );

    let sawTerminalEvent = false;

    try {
      const mockMode = isMockModeEnabled(useMocksOverride);
      let response: Response;

      if (mockMode && fetchFn === fetch) {
        response = createMockSseResponse({
          taskId,
          lastEventId,
          delayMs: mockDelayMs,
        });
      } else {
        const url = buildApiEndpointUrl(
          `/api/v1/tasks/${encodeURIComponent(taskId)}/events`,
          undefined,
          baseUrlOverride,
        );
        const token = await resolveBearerToken(accessToken);

        const headers = new Headers({
          Accept: "text/event-stream",
          "Cache-Control": "no-cache",
        });
        if (token) {
          headers.set("Authorization", `Bearer ${token}`);
        }
        if (lastEventId) {
          headers.set("Last-Event-ID", lastEventId);
        }

        response = await fetchFn(url, {
          method: "GET",
          headers,
          signal,
        });
      }

      if (!response.ok) {
        const errorText = await response.text().catch(() => "");
        const parsedError = parseApiErrorEnvelope(response.status, errorText);
        if (
          response.status === 401 ||
          response.status === 403 ||
          response.status === 404
        ) {
          onStateChange?.("error", reconnectAttempt);
          onError?.(parsedError);
          return;
        }
        throw parsedError;
      }

      if (!response.body) {
        throw new ApiError({
          status: 500,
          code: "EMPTY_SSE_BODY",
          message: "SSE endpoint returned a response without a readable stream.",
        });
      }

      onStateChange?.("connected", reconnectAttempt);

      const parser = createSseFrameParser({
        initialLastEventId: lastEventId,
        onRetry: (nextRetryMs) => {
          retryDelayMs = Math.max(50, nextRetryMs);
        },
        onEvent: (frame) => {
          const timelineEvent = parseTimelineEvent(taskId, frame);
          lastEventId = parser.getLastEventId() ?? timelineEvent.id;
          if (isTerminalTaskEvent(timelineEvent)) {
            sawTerminalEvent = true;
          }
          onEvent(timelineEvent);
        },
      });

      const reader = response.body.getReader();
      const decoder = new TextDecoder();

      try {
        while (!signal.aborted) {
          const { done, value } = await reader.read();
          if (done) break;
          parser.feed(decoder.decode(value, { stream: true }));
        }
        parser.feed(decoder.decode());
        parser.flush();
      } finally {
        try {
          await reader.cancel();
        } catch {
          // Reader already closed
        }
      }

      if (signal.aborted || sawTerminalEvent) {
        onStateChange?.("closed", reconnectAttempt);
        return;
      }
    } catch (err) {
      if (signal.aborted) {
        onStateChange?.("closed", reconnectAttempt);
        return;
      }

      if (reconnectAttempt >= maxReconnectAttempts) {
        const finalError =
          err instanceof Error ? err : new Error("SSE task event stream disconnected.");
        onStateChange?.("error", reconnectAttempt);
        onError?.(finalError);
        return;
      }
    }

    if (reconnectAttempt >= maxReconnectAttempts) {
      onStateChange?.("closed", reconnectAttempt);
      return;
    }

    reconnectAttempt += 1;
    const backoff = Math.min(8000, retryDelayMs * 2 ** (reconnectAttempt - 1));
    const canContinue = await waitAbortable(backoff, signal);
    if (!canContinue) {
      onStateChange?.("closed", reconnectAttempt);
      return;
    }
  }
}
