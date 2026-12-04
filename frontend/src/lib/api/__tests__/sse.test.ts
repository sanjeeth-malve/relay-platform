import { beforeEach, describe, expect, it } from "vitest";
import { createMockSseResponse } from "../../../mocks/mockSse";
import {
  createSseFrameParser,
  registerAuthTokenProvider,
  setDevRole,
  subscribeToTaskEvents,
  type RawSseEvent,
  type SseConnectionState,
} from "../index";
import type { TaskTimelineEvent } from "../../../types/api";

describe("SSE parser, backend envelope, waiting/terminal closure, and Last-Event-ID replay", () => {
  beforeEach(() => {
    registerAuthTokenProvider(() => null);
    setDevRole("client");
    (
      globalThis as unknown as {
        __RELAY_VITE_ENV__?: {
          VITE_API_BASE_URL?: string;
          VITE_USE_MOCKS?: string;
          DEV?: boolean;
        };
      }
    ).__RELAY_VITE_ENV__ = {
      VITE_API_BASE_URL: "http://localhost:8000",
      VITE_USE_MOCKS: "false",
      DEV: false,
    };
  });

  it("parses id, event, multi-line data, comments, and split CRLF/chunk boundaries", () => {
    const received: RawSseEvent[] = [];
    const retryValues: number[] = [];

    const parser = createSseFrameParser({
      onEvent: (frame) => received.push(frame),
      onRetry: (ms) => retryValues.push(ms),
    });

    parser.feed(": keepalive ping\r\n");
    parser.feed("retry: 1200\r\n");
    parser.feed("id: 10\r");
    parser.feed("\nevent: tool.started\r\n");
    parser.feed('data: {"message":"line 1"');
    parser.feed("\n");
    parser.feed('data: "line 2"}\n\n');
    parser.flush();

    expect(retryValues).toEqual([1200]);
    expect(received).toHaveLength(1);
    expect(received[0]).toEqual({
      id: "10",
      event: "tool.started",
      data: '{"message":"line 1"\n"line 2"}',
    });
    expect(parser.getLastEventId()).toBe("10");
  });

  it("requests ?follow=true, parses backend TaskEvent envelope, deduplicates replayed events, and stops on terminal state", async () => {
    registerAuthTokenProvider(() => "jwt-test-token");
    setDevRole("reviewer");
    const calls: Array<{
      url: string;
      auth: string | null;
      devRole: string | null;
      lastId: string | null;
    }> = [];

    let attempt = 0;
    const encoder = new TextEncoder();

    const mockFetch: typeof fetch = async (input, init) => {
      const headers = new Headers(init?.headers);
      calls.push({
        url: String(input),
        auth: headers.get("Authorization"),
        devRole: headers.get("X-Dev-Role"),
        lastId: headers.get("Last-Event-ID"),
      });

      attempt += 1;
      if (attempt === 1) {
        const chunk =
          "id: 1\n" +
          "event: task.status\n" +
          'data: {"id":1,"task_id":"t-9","type":"task.status","data":{"status":"planning","agent_name":"supervisor","message":"Planned close"},"created_at":"2026-12-03T10:00:00Z"}\n\n';
        return new Response(
          new ReadableStream({
            start(controller) {
              controller.enqueue(encoder.encode(chunk));
              controller.close();
            },
          }),
          { status: 200 },
        );
      }

      // Replay overlaps id=1, then emits terminal output.ready id=2
      const replayAndFinal =
        "id: 1\n" +
        "event: task.status\n" +
        'data: {"id":1,"task_id":"t-9","type":"task.status","data":{"status":"planning","agent_name":"supervisor","message":"Planned close"},"created_at":"2026-12-03T10:00:00Z"}\n\n' +
        "id: 2\n" +
        "event: output.ready\n" +
        'data: {"id":2,"task_id":"t-9","type":"output.ready","data":{"status":"completed","agent_name":"verifier","message":"Verified cleanly"},"created_at":"2026-12-03T10:00:05Z"}\n\n';

      return new Response(
        new ReadableStream({
          start(controller) {
            controller.enqueue(encoder.encode(replayAndFinal));
            controller.close();
          },
        }),
        { status: 200 },
      );
    };

    const controller = new AbortController();
    const events: TaskTimelineEvent[] = [];
    const states: SseConnectionState[] = [];

    await subscribeToTaskEvents({
      taskId: "t-9",
      signal: controller.signal,
      devRole: "reviewer",
      baseUrlOverride: "http://localhost:8000",
      useMocksOverride: false,
      initialRetryDelayMs: 5,
      fetchFn: mockFetch,
      onStateChange: (s) => states.push(s),
      onEvent: (evt) => events.push(evt),
    });

    expect(calls).toHaveLength(2);
    expect(calls[0]).toEqual({
      url: "http://localhost:8000/api/v1/tasks/t-9/events?follow=true",
      auth: "Bearer jwt-test-token",
      devRole: "reviewer",
      lastId: null,
    });
    expect(calls[1]).toEqual({
      url: "http://localhost:8000/api/v1/tasks/t-9/events?follow=true",
      auth: "Bearer jwt-test-token",
      devRole: "reviewer",
      lastId: "1",
    });
    expect(calls[0].url).not.toContain("token");
    expect(events.map((e) => e.id)).toEqual(["1", "2"]);
    expect(events[0].type).toBe("task.status");
    expect(events[0].created_at).toBe("2026-12-03T10:00:00Z");
    expect(events[0].payload.agent_name).toBe("supervisor");
    expect(events[0].payload.status).toBe("planning");
    expect(events[1].payload.status).toBe("completed");
    expect(states[states.length - 1]).toBe("closed");
  });

  it("does NOT reconnect when server intentionally closes stream on waiting_approval or waiting_input", async () => {
    const encoder = new TextEncoder();

    for (const waitingCase of [
      {
        eventLine: "review.required",
        payload: {
          id: 5,
          task_id: "t-wait-1",
          type: "review.required",
          data: {
            status: "waiting_approval",
            agent_name: "supervisor",
            review_item_id: "rev-99",
            message: "Awaiting reviewer decision",
          },
          created_at: "2026-12-03T10:01:00Z",
        },
      },
      {
        eventLine: "task.status",
        payload: {
          id: 6,
          task_id: "t-wait-2",
          type: "task.status",
          data: {
            status: "waiting_input",
            message: "Missing bank statement PDF",
          },
          created_at: "2026-12-03T10:02:00Z",
        },
      },
    ]) {
      let fetchCalls = 0;
      const states: SseConnectionState[] = [];
      const events: TaskTimelineEvent[] = [];

      await subscribeToTaskEvents({
        taskId: waitingCase.payload.task_id,
        signal: new AbortController().signal,
        baseUrlOverride: "http://localhost:8000",
        useMocksOverride: false,
        initialRetryDelayMs: 5,
        fetchFn: async () => {
          fetchCalls += 1;
          const chunk = `id: ${waitingCase.payload.id}\nevent: ${waitingCase.eventLine}\ndata: ${JSON.stringify(waitingCase.payload)}\n\n`;
          return new Response(
            new ReadableStream({
              start(ctrl) {
                ctrl.enqueue(encoder.encode(chunk));
                ctrl.close();
              },
            }),
            { status: 200 },
          );
        },
        onStateChange: (s) => states.push(s),
        onEvent: (evt) => events.push(evt),
      });

      expect(fetchCalls).toBe(1);
      expect(events).toHaveLength(1);
      expect(states).not.toContain("reconnecting");
      expect(states[states.length - 1]).toBe("paused");
    }
  });

  it("handles 401/501 immediately without retrying and exhausts network retries cleanly", async () => {
    let errCalls = 0;
    const errors: Error[] = [];
    const errStates: SseConnectionState[] = [];

    await subscribeToTaskEvents({
      taskId: "t-auth-fail",
      signal: new AbortController().signal,
      baseUrlOverride: "http://localhost:8000",
      useMocksOverride: false,
      fetchFn: async () => {
        errCalls += 1;
        return new Response(
          JSON.stringify({
            error: {
              code: "NOT_IMPLEMENTED",
              message: "Prod auth disabled",
              details: {},
            },
          }),
          { status: 501 },
        );
      },
      onStateChange: (s) => errStates.push(s),
      onError: (e) => errors.push(e),
      onEvent: () => {},
    });

    expect(errCalls).toBe(1);
    expect(errStates).toEqual(["connecting", "error"]);
    expect(errors[0]).toMatchObject({ status: 501, code: "NOT_IMPLEMENTED" });

    let netCalls = 0;
    const netErrors: Error[] = [];
    const netStates: SseConnectionState[] = [];
    await subscribeToTaskEvents({
      taskId: "t-net-fail",
      signal: new AbortController().signal,
      baseUrlOverride: "http://localhost:8000",
      useMocksOverride: false,
      maxReconnectAttempts: 2,
      initialRetryDelayMs: 1,
      fetchFn: async () => {
        netCalls += 1;
        throw new TypeError("Network dropped");
      },
      onStateChange: (s) => netStates.push(s),
      onError: (e) => netErrors.push(e),
      onEvent: () => {},
    });

    expect(netCalls).toBe(3);
    expect(netStates[netStates.length - 1]).toBe("error");
    expect(netErrors[0].message).toContain("Network dropped");
  });

  it("replays the exact 8-step scripted mock sequence and honors Last-Event-ID replay", async () => {
    const controller = new AbortController();
    const fullEvents: TaskTimelineEvent[] = [];

    await subscribeToTaskEvents({
      taskId: "tsk-2026-11-close",
      signal: controller.signal,
      useMocksOverride: true,
      mockDelayMs: 0,
      onEvent: (evt) => fullEvents.push(evt),
    });

    expect(fullEvents.map((e) => e.event)).toEqual([
      "task.status",
      "plan.created",
      "agent.started",
      "tool.started",
      "tool.completed",
      "review.required",
      "agent.completed",
      "output.ready",
    ]);
    expect(fullEvents.map((e) => e.id)).toEqual(["1", "2", "3", "4", "5", "6", "7", "8"]);

    const replayResponse = createMockSseResponse({
      taskId: "tsk-2026-11-close",
      lastEventId: "5",
      delayMs: 0,
    });
    const text = await replayResponse.text();
    expect(text).toContain("id: 6");
    expect(text).toContain("review.required");
    expect(text).not.toContain("id: 5");
  });
});
