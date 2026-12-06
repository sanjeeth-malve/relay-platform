import { createMockSseResponse } from "../../mocks/mockSse";
import type {
  TaskEventName,
  TaskStatus,
  TaskTimelineEvent,
  UserRole,
} from "../../types/api";
import { buildApiEndpointUrl } from "./client";
import {
  buildAuthHeaders,
  isMockModeEnabled,
  notifyUnauthorizedResponse,
} from "./config";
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
 * `retry:`, and comment lines (`:...` keepalives).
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

const VALID_TASK_STATUSES = new Set<string>([
  "queued",
  "planning",
  "running",
  "waiting_input",
  "waiting_approval",
  "verifying",
  "completed",
  "failed",
  "cancelled",
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asOptionalString(value: unknown): string | undefined {
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

function asOptionalTaskStatus(value: unknown): TaskStatus | undefined {
  return typeof value === "string" && VALID_TASK_STATUSES.has(value)
    ? (value as TaskStatus)
    : undefined;
}

function isTerminalTaskEvent(evt: TaskTimelineEvent): boolean {
  if (evt.type === "output.ready" || evt.type === "task.failed") {
    return true;
  }
  const status = evt.payload.status;
  return status === "completed" || status === "failed" || status === "cancelled";
}

function isPausedWaitingTaskEvent(evt: TaskTimelineEvent): boolean {
  if (evt.type === "review.required") {
    return true;
  }
  const status = evt.payload.status;
  return status === "waiting_approval" || status === "waiting_input";
}

/**
 * Parses backend `TaskEvent` JSON frames (`{ id, task_id, type, data, created_at }`)
 * while remaining compatible with legacy flat mock payloads.
 */
export function parseTimelineEvent(
  taskId: string,
  frame: RawSseEvent,
): TaskTimelineEvent {
  let rawJson: Record<string, unknown> = {};
  let rawFallbackMessage: string | undefined;
  try {
    const parsed = JSON.parse(frame.data) as unknown;
    if (isRecord(parsed)) {
      rawJson = parsed;
    } else {
      rawFallbackMessage = frame.data;
    }
  } catch {
    rawFallbackMessage = frame.data;
  }

  const envelopeType = asOptionalString(rawJson.type);
  const resolvedTypeName =
    envelopeType && VALID_TASK_EVENTS.has(envelopeType)
      ? (envelopeType as TaskEventName)
      : VALID_TASK_EVENTS.has(frame.event)
        ? (frame.event as TaskEventName)
        : "task.status";

  const nestedData = isRecord(rawJson.data) ? rawJson.data : {};
  const normalizedData: Record<string, unknown> = isRecord(rawJson.data)
    ? nestedData
    : rawJson;

  const idValue =
    frame.id ||
    (rawJson.id !== undefined ? String(rawJson.id) : "") ||
    asOptionalString(rawJson.event_id) ||
    `${resolvedTypeName}-${Date.now()}`;

  const resolvedTaskId = asOptionalString(rawJson.task_id) ?? taskId;
  const createdAt =
    asOptionalString(rawJson.created_at) ??
    asOptionalString(rawJson.timestamp) ??
    new Date().toISOString();

  const status =
    asOptionalTaskStatus(normalizedData.status) ?? asOptionalTaskStatus(rawJson.status);
  const agentName =
    asOptionalString(normalizedData.agent_name) ?? asOptionalString(rawJson.agent_name);
  const toolName =
    asOptionalString(normalizedData.tool_name) ?? asOptionalString(rawJson.tool_name);
  const reviewItemId =
    asOptionalString(normalizedData.review_item_id) ??
    asOptionalString(rawJson.review_item_id);

  const rawPlan = normalizedData.plan ?? rawJson.plan;
  const plan = Array.isArray(rawPlan)
    ? rawPlan.filter((step): step is string => typeof step === "string")
    : undefined;

  const message =
    asOptionalString(normalizedData.message) ??
    asOptionalString(rawJson.message) ??
    asOptionalString(normalizedData.summary) ??
    rawFallbackMessage ??
    (status ? `Task status: ${status}` : `Received ${resolvedTypeName}`);

  return {
    id: idValue,
    task_id: resolvedTaskId,
    type: resolvedTypeName,
    data: normalizedData,
    created_at: createdAt,
    event: resolvedTypeName,
    receivedAt: createdAt,
    payload: {
      event_id: idValue,
      task_id: resolvedTaskId,
      timestamp: createdAt,
      status,
      agent_name: agentName,
      tool_name: toolName,
      message,
      review_item_id: reviewItemId,
      plan,
      data: normalizedData,
    },
  };
}

export type SseConnectionState =
  "idle" | "connecting" | "connected" | "reconnecting" | "paused" | "closed" | "error";

export interface SubscribeTaskEventsOptions {
  taskId: string;
  signal: AbortSignal;
  initialLastEventId?: string | null;
  follow?: boolean;
  organizationId?: string;
  accessToken?: string | null;
  devRole?: UserRole | null;
  includeDevRole?: boolean;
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

function isNonRetryableSseHttpStatus(status: number): boolean {
  return (
    status === 400 ||
    status === 401 ||
    status === 403 ||
    status === 404 ||
    status === 422 ||
    status === 501
  );
}

/**
 * Authenticated `fetch`-based SSE stream subscriber (`GET /api/v1/tasks/{id}/events?follow=true`).
 * - Never uses EventSource or passes access tokens in URL query parameters.
 * - Sends `Authorization` + dev `X-Dev-Role` via shared `buildAuthHeaders` + `Last-Event-ID`.
 * - Deduplicates replayed events by ID and stops cleanly on terminal or human-waiting states.
 */
export async function subscribeToTaskEvents({
  taskId,
  signal,
  initialLastEventId = null,
  follow = true,
  organizationId,
  accessToken,
  devRole,
  includeDevRole,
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
  const seenEventIds = new Set<string>();
  let consecutiveEmptyCleanCloses = 0;

  while (!signal.aborted) {
    onStateChange?.(
      reconnectAttempt === 0 ? "connecting" : "reconnecting",
      reconnectAttempt,
    );

    let sawTerminalEvent = false;
    let sawPausedEvent = false;
    let receivedNewEventThisConnection = false;

    try {
      const mockMode = isMockModeEnabled(useMocksOverride);
      let response: Response;
      let hasAuthorizationHeader = false;

      if (mockMode && fetchFn === fetch) {
        response = createMockSseResponse({
          taskId,
          lastEventId,
          delayMs: mockDelayMs,
        });
      } else {
        const url = buildApiEndpointUrl(
          `/api/v1/tasks/${encodeURIComponent(taskId)}/events`,
          {
            follow: follow ? "true" : "false",
            organization_id: organizationId,
          },
          baseUrlOverride,
        );

        const headers = await buildAuthHeaders(
          { accessToken, organizationId, devRole, includeDevRole },
          {
            Accept: "text/event-stream",
            "Cache-Control": "no-cache",
          },
        );
        hasAuthorizationHeader = headers.has("Authorization");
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
        if (response.status === 401) {
          notifyUnauthorizedResponse({
            hadBearerToken: hasAuthorizationHeader,
          });
        }
        if (isNonRetryableSseHttpStatus(response.status)) {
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
          } else if (isPausedWaitingTaskEvent(timelineEvent)) {
            sawPausedEvent = true;
          }

          if (!seenEventIds.has(timelineEvent.id)) {
            seenEventIds.add(timelineEvent.id);
            receivedNewEventThisConnection = true;
            onEvent(timelineEvent);
          }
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

      if (signal.aborted || sawTerminalEvent || !follow) {
        onStateChange?.("closed", reconnectAttempt);
        return;
      }

      // Backend intentionally closes SSE stream when task pauses for human input/approval.
      if (sawPausedEvent) {
        onStateChange?.("paused", reconnectAttempt);
        return;
      }

      if (receivedNewEventThisConnection) {
        consecutiveEmptyCleanCloses = 0;
        reconnectAttempt = 0;
      } else {
        consecutiveEmptyCleanCloses += 1;
        // Stop cleanly if server immediately closes empty follow streams repeatedly
        // (e.g. task already waiting_approval/terminal prior to Last-Event-ID).
        if (consecutiveEmptyCleanCloses >= 2) {
          onStateChange?.("closed", reconnectAttempt);
          return;
        }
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
