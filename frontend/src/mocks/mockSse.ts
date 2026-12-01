import type { TaskEventName, TaskEventPayload } from "../types/api";

export interface ScriptedSseFrame {
  id: string;
  event: TaskEventName;
  data: TaskEventPayload;
}

export function buildScriptedTaskSseSequence(
  taskId: string,
): readonly ScriptedSseFrame[] {
  return [
    {
      id: "1",
      event: "task.status",
      data: {
        event_id: "1",
        task_id: taskId,
        timestamp: "2026-12-01T09:00:01Z",
        status: "planning",
        agent_name: "supervisor",
        message: "Task transitioned from queued to planning for period 2026-11.",
      },
    },
    {
      id: "2",
      event: "plan.created",
      data: {
        event_id: "2",
        task_id: taskId,
        timestamp: "2026-12-01T09:00:04Z",
        agent_name: "supervisor",
        message:
          "Created execution plan: Intake -> Bookkeeping -> Verifier -> Tax Summary.",
        plan: ["intake", "bookkeeping", "verifier", "tax"],
      },
    },
    {
      id: "3",
      event: "agent.started",
      data: {
        event_id: "3",
        task_id: taskId,
        timestamp: "2026-12-01T09:00:08Z",
        status: "running",
        agent_name: "bookkeeping",
        message: "Bookkeeping agent started invoice extraction and GSTIN checks.",
      },
    },
    {
      id: "4",
      event: "tool.started",
      data: {
        event_id: "4",
        task_id: taskId,
        timestamp: "2026-12-01T09:00:12Z",
        agent_name: "bookkeeping",
        tool_name: "extract_invoice_fields",
        message:
          "Executing tool extract_invoice_fields on sup-inv-1142-sharma-steels.pdf.",
      },
    },
    {
      id: "5",
      event: "tool.completed",
      data: {
        event_id: "5",
        task_id: taskId,
        timestamp: "2026-12-01T09:00:19Z",
        agent_name: "bookkeeping",
        tool_name: "extract_invoice_fields",
        message:
          "Completed extract_invoice_fields (₹48,250.00 total, confidence 0.74 < 0.80).",
      },
    },
    {
      id: "6",
      event: "review.required",
      data: {
        event_id: "6",
        task_id: taskId,
        timestamp: "2026-12-01T09:00:24Z",
        status: "waiting_approval",
        agent_name: "supervisor",
        review_item_id: "rev-001",
        message:
          "Paused for human confirmation: low extraction confidence (0.74) and unmatched debit ₹18,450.00.",
      },
    },
    {
      id: "7",
      event: "agent.completed",
      data: {
        event_id: "7",
        task_id: taskId,
        timestamp: "2026-12-01T09:05:10Z",
        status: "verifying",
        agent_name: "verifier",
        message:
          "Verifier agent completed independent double-entry balance and GSTIN validation.",
      },
    },
    {
      id: "8",
      event: "output.ready",
      data: {
        event_id: "8",
        task_id: taskId,
        timestamp: "2026-12-01T09:05:18Z",
        status: "completed",
        agent_name: "supervisor",
        message:
          "Verified monthly close package ready with balanced ledger entries and audit trail.",
      },
    },
  ];
}

export function formatSseFrame(frame: ScriptedSseFrame): string {
  return `id: ${frame.id}\nevent: ${frame.event}\ndata: ${JSON.stringify(frame.data)}\n\n`;
}

export function createMockSseResponse({
  taskId,
  lastEventId,
  delayMs = 80,
}: {
  taskId: string;
  lastEventId?: string | null;
  delayMs?: number;
}): Response {
  const sequence = buildScriptedTaskSseSequence(taskId);
  const parsedLastId = lastEventId ? Number.parseInt(lastEventId, 10) : 0;
  const startThreshold = Number.isFinite(parsedLastId) ? parsedLastId : 0;
  const toEmit = sequence.filter((item) => Number(item.id) > startThreshold);

  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    async start(controller) {
      for (const frame of toEmit) {
        if (delayMs > 0) {
          await new Promise((resolve) => setTimeout(resolve, delayMs));
        }
        try {
          controller.enqueue(encoder.encode(formatSseFrame(frame)));
        } catch {
          return;
        }
      }
      try {
        controller.close();
      } catch {
        // Stream already cancelled on abort
      }
    },
  });

  return new Response(stream, {
    status: 200,
    headers: {
      "Content-Type": "text/event-stream; charset=utf-8",
      "Cache-Control": "no-cache",
    },
  });
}
