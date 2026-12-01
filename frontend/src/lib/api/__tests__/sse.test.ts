import { describe, expect, it } from "vitest";
import { createMockSseResponse } from "../../../mocks/mockSse";
import {
  createSseFrameParser,
  registerAuthTokenProvider,
  subscribeToTaskEvents,
  type RawSseEvent,
} from "../index";
import type { TaskTimelineEvent } from "../../../types/api";

describe("SSE parser, reconnect with Last-Event-ID, and scripted mock stream", () => {
  it("parses id, event, multi-line data, comments, and split CRLF/chunk boundaries", () => {
    const received: RawSseEvent[] = [];
    const retryValues: number[] = [];

    const parser = createSseFrameParser({
      onEvent: (frame) => received.push(frame),
      onRetry: (ms) => retryValues.push(ms),
    });

    // Split right across \r\n boundary and multi-line data
    parser.feed(": keepalive ping\r\n");
    parser.feed("retry: 1200\r\n");
    parser.feed("id: evt-10\r");
    parser.feed("\nevent: tool.started\r\n");
    parser.feed('data: {"message":"line 1"');
    parser.feed("\n");
    parser.feed('data: "line 2"}\n\n');
    parser.flush();

    expect(retryValues).toEqual([1200]);
    expect(received).toHaveLength(1);
    expect(received[0]).toEqual({
      id: "evt-10",
      event: "tool.started",
      data: '{"message":"line 1"\n"line 2"}',
    });
    expect(parser.getLastEventId()).toBe("evt-10");
  });

  it("sends Authorization header without tokens in URLs and reconnects with Last-Event-ID", async () => {
    registerAuthTokenProvider(() => "jwt-test-token");
    const calls: Array<{ url: string; auth: string | null; lastId: string | null }> = [];

    let attempt = 0;
    const encoder = new TextEncoder();

    const mockFetch: typeof fetch = async (input, init) => {
      const headers = new Headers(init?.headers);
      calls.push({
        url: String(input),
        auth: headers.get("Authorization"),
        lastId: headers.get("Last-Event-ID"),
      });

      attempt += 1;
      if (attempt === 1) {
        // Emit event id=1 then close unexpectedly before terminal status
        const chunk =
          'id: 1\nevent: task.status\ndata: {"task_id":"t-9","status":"planning","message":"Planned","timestamp":"2026-12-01T10:00:00Z"}\n\n';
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

      // On reconnect, emit terminal output.ready
      const finalChunk =
        'id: 2\nevent: output.ready\ndata: {"task_id":"t-9","status":"completed","message":"Done","timestamp":"2026-12-01T10:00:05Z"}\n\n';
      return new Response(
        new ReadableStream({
          start(controller) {
            controller.enqueue(encoder.encode(finalChunk));
            controller.close();
          },
        }),
        { status: 200 },
      );
    };

    const controller = new AbortController();
    const events: TaskTimelineEvent[] = [];

    await subscribeToTaskEvents({
      taskId: "t-9",
      signal: controller.signal,
      baseUrlOverride: "http://localhost:8000",
      useMocksOverride: false,
      initialRetryDelayMs: 5,
      fetchFn: mockFetch,
      onEvent: (evt) => events.push(evt),
    });

    expect(calls).toHaveLength(2);
    expect(calls[0]).toEqual({
      url: "http://localhost:8000/api/v1/tasks/t-9/events",
      auth: "Bearer jwt-test-token",
      lastId: null,
    });
    expect(calls[1]).toEqual({
      url: "http://localhost:8000/api/v1/tasks/t-9/events",
      auth: "Bearer jwt-test-token",
      lastId: "1",
    });
    expect(calls[0].url).not.toContain("token");
    expect(events.map((e) => e.event)).toEqual(["task.status", "output.ready"]);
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
