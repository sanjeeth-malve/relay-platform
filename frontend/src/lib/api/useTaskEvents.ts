import { useCallback, useEffect, useRef, useState } from "react";
import type { TaskStatus, TaskTimelineEvent } from "../../types/api";
import { subscribeToTaskEvents, type SseConnectionState } from "./sse";

export interface UseTaskEventsOptions {
  enabled?: boolean;
  follow?: boolean;
  organizationId?: string;
  mockDelayMs?: number;
  onStatusTransition?: (status: TaskStatus, event: TaskTimelineEvent) => void;
  onReviewRequired?: (event: TaskTimelineEvent) => void;
}

export interface UseTaskEventsResult {
  events: readonly TaskTimelineEvent[];
  latestStatus: TaskStatus | null;
  connectionState: SseConnectionState;
  reconnectCount: number;
  error: Error | null;
  clearEvents: () => void;
}

export function useTaskEvents(
  taskId: string | undefined,
  {
    enabled = true,
    follow = true,
    organizationId,
    mockDelayMs = 80,
    onStatusTransition,
    onReviewRequired,
  }: UseTaskEventsOptions = {},
): UseTaskEventsResult {
  const [events, setEvents] = useState<readonly TaskTimelineEvent[]>([]);
  const [latestStatus, setLatestStatus] = useState<TaskStatus | null>(null);
  const [connectionState, setConnectionState] = useState<SseConnectionState>("idle");
  const [reconnectCount, setReconnectCount] = useState(0);
  const [error, setError] = useState<Error | null>(null);

  const statusCallbackRef = useRef(onStatusTransition);
  const reviewCallbackRef = useRef(onReviewRequired);
  statusCallbackRef.current = onStatusTransition;
  reviewCallbackRef.current = onReviewRequired;

  const clearEvents = useCallback(() => {
    setEvents([]);
    setLatestStatus(null);
    setError(null);
  }, []);

  useEffect(() => {
    if (!taskId || !enabled) {
      setConnectionState("idle");
      return;
    }

    const controller = new AbortController();
    setEvents([]);
    setLatestStatus(null);
    setError(null);
    setReconnectCount(0);

    void subscribeToTaskEvents({
      taskId,
      signal: controller.signal,
      follow,
      organizationId,
      mockDelayMs,
      onStateChange: (state, count) => {
        if (controller.signal.aborted) return;
        setConnectionState(state);
        setReconnectCount(count);
      },
      onError: (err) => {
        if (controller.signal.aborted) return;
        setError(err);
      },
      onEvent: (event) => {
        if (controller.signal.aborted) return;
        setEvents((prev) => {
          if (prev.some((existing) => existing.id === event.id)) {
            return prev;
          }
          return [...prev, event];
        });

        if (event.payload.status) {
          setLatestStatus(event.payload.status);
          statusCallbackRef.current?.(event.payload.status, event);
        }
        if (event.event === "review.required") {
          reviewCallbackRef.current?.(event);
        }
      },
    });

    return () => {
      controller.abort();
    };
  }, [taskId, enabled, follow, organizationId, mockDelayMs]);

  return {
    events,
    latestStatus,
    connectionState,
    reconnectCount,
    error,
    clearEvents,
  };
}
