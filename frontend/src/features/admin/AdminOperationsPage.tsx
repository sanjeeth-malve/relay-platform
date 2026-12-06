import { useQuery } from "@tanstack/react-query";
import { Background, Controls, ReactFlow, type Edge, type Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { useAuthRole } from "../../app/roleContext";
import { ErrorBanner } from "../../components/ErrorBanner";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  PageHeader,
  Spinner,
} from "../../components/ui";
import {
  describeError,
  getHealth,
  isMockModeEnabled,
  listBookkeepingAuditEvents,
  listBookkeepingReviews,
  listReviewQueue,
  listTaskAgentRuns,
  listTaskToolExecutions,
  listTasks,
} from "../../lib/api";

export function AdminOperationsPage() {
  const { role, user, selectedOrganizationId } = useAuthRole();
  const organizationId = selectedOrganizationId ?? user?.organization_id ?? undefined;
  const isAdmin = role === "admin";
  const isMockMode = isMockModeEnabled();

  const [selectedTaskId, setSelectedTaskId] = useState("");

  const healthQuery = useQuery({
    queryKey: ["admin", "health"],
    queryFn: () => getHealth(),
    enabled: isAdmin,
  });

  const tasksQuery = useQuery({
    queryKey: ["admin", "tasks", organizationId],
    queryFn: () =>
      listTasks({ limit: 20, organization_id: organizationId }, { organizationId }),
    enabled: isAdmin,
  });

  const tasks = useMemo(
    () => (Array.isArray(tasksQuery.data?.items) ? tasksQuery.data.items : []),
    [tasksQuery.data],
  );

  useEffect(() => {
    if (!selectedTaskId && tasks.length > 0) {
      setSelectedTaskId(tasks[0].id);
    }
  }, [tasks, selectedTaskId]);

  const runsQuery = useQuery({
    queryKey: ["admin", "task-runs", selectedTaskId, organizationId],
    queryFn: () => listTaskAgentRuns(selectedTaskId, { organizationId }),
    enabled: isAdmin && Boolean(selectedTaskId),
  });

  const toolsQuery = useQuery({
    queryKey: ["admin", "task-tools", selectedTaskId, organizationId],
    queryFn: () => listTaskToolExecutions(selectedTaskId, { organizationId }),
    enabled: isAdmin && Boolean(selectedTaskId),
  });

  const reviewsQuery = useQuery({
    queryKey: ["admin", "reviews", organizationId],
    queryFn: () =>
      listReviewQueue({ limit: 15, organization_id: organizationId }, { organizationId }),
    enabled: isAdmin,
  });

  const auditEventsQuery = useQuery({
    queryKey: ["admin", "bookkeeping-audit", organizationId],
    queryFn: () => listBookkeepingAuditEvents({ limit: 25 }, { organizationId }),
    enabled: isAdmin && !isMockMode,
  });

  const bkReviewsQuery = useQuery({
    queryKey: ["admin", "bookkeeping-reviews", organizationId],
    queryFn: () => listBookkeepingReviews({ limit: 15 }, { organizationId }),
    enabled: isAdmin && !isMockMode,
  });

  const runs = useMemo(
    () => (Array.isArray(runsQuery.data) ? runsQuery.data : []),
    [runsQuery.data],
  );
  const tools = useMemo(
    () => (Array.isArray(toolsQuery.data) ? toolsQuery.data : []),
    [toolsQuery.data],
  );

  // Read-only React Flow execution graph representing Supervisor -> Agents -> Tool Executor -> Verifier
  const { nodes, edges } = useMemo(() => {
    if (!selectedTaskId) return { nodes: [] as Node[], edges: [] as Edge[] };

    const graphNodes: Node[] = [
      {
        id: "supervisor",
        position: { x: 40, y: 90 },
        data: { label: "Supervisor Orchestrator" },
        type: "input",
      },
    ];
    const graphEdges: Edge[] = [];

    const agentRuns = runs.filter(
      (r) =>
        r.agent_name.toLowerCase() !== "supervisor" &&
        r.agent_name.toLowerCase() !== "verifier",
    );
    const verifierRuns = runs.filter((r) => r.agent_name.toLowerCase() === "verifier");

    const middleAgents = agentRuns.length > 0 ? agentRuns : runs.slice(0, 4);

    middleAgents.forEach((run, idx) => {
      const nodeId = `run-${run.id}`;
      graphNodes.push({
        id: nodeId,
        position: { x: 290, y: 20 + idx * 75 },
        data: {
          label: `${run.agent_name} (${run.status} · ${(run.confidence * 100).toFixed(0)}%)`,
        },
      });
      graphEdges.push({
        id: `e-sup-${nodeId}`,
        source: "supervisor",
        target: nodeId,
        label: run.step_name ?? "dispatch",
      });
    });

    if (tools.length > 0) {
      graphNodes.push({
        id: "tool-executor",
        position: { x: 560, y: 60 },
        data: {
          label: `Central Tool Executor (${tools.length} call${tools.length === 1 ? "" : "s"})`,
        },
      });
      middleAgents.forEach((run) => {
        graphEdges.push({
          id: `e-run-tools-${run.id}`,
          source: `run-${run.id}`,
          target: "tool-executor",
        });
      });
    }

    if (verifierRuns.length > 0) {
      const ver = verifierRuns[0];
      graphNodes.push({
        id: "verifier",
        position: { x: 560, y: 170 },
        data: { label: `Independent Verifier (${ver.status})` },
        type: "output",
      });
      graphEdges.push({
        id: "e-sup-verifier",
        source: "supervisor",
        target: "verifier",
        label: "verify",
      });
    }

    return { nodes: graphNodes, edges: graphEdges };
  }, [selectedTaskId, runs, tools]);

  if (!isAdmin) {
    return (
      <div className="space-y-4">
        <PageHeader
          eyebrow="Platform Administration"
          title="Admin Access Required"
          description="Operational telemetry, audit visibility, and system health diagnostics require Admin authorization."
        />
        <Card title="Permission Boundary" surface={2}>
          <p className="text-xs text-text-secondary">
            Current role <code>{role}</code> cannot access Admin Operations. Sign in with
            an Admin account (or switch role in development mode) to view platform logs.
          </p>
        </Card>
      </div>
    );
  }

  const firstError =
    healthQuery.error ??
    tasksQuery.error ??
    runsQuery.error ??
    toolsQuery.error ??
    reviewsQuery.error ??
    auditEventsQuery.error ??
    bkReviewsQuery.error;

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Platform Governance"
        title="Admin Operations & Audit Visibility"
        description="Inspect backend runtime status, persisted workflow runs, Supervisor → Agent → Tool Executor traces, HITL review queues, and bookkeeping audit logs."
        badge={
          healthQuery.data ? (
            <Badge
              tone={healthQuery.data.status === "ok" ? "success" : "warning"}
              label={`API ${healthQuery.data.status} · auth=${healthQuery.data.auth_mode} · llm=${healthQuery.data.llm_mode}`}
            />
          ) : undefined
        }
        actions={
          <Button
            variant="secondary"
            size="sm"
            onClick={() => {
              void healthQuery.refetch();
              void tasksQuery.refetch();
              void reviewsQuery.refetch();
              void auditEventsQuery.refetch();
            }}
          >
            Refresh Telemetry
          </Button>
        }
      />

      {Boolean(firstError) && (
        <ErrorBanner title="Admin Telemetry Notice" {...describeError(firstError)} />
      )}

      {/* Backend Capability Boundary Disclosure */}
      <Card
        title="Implemented Telemetry vs Backend API Boundaries"
        subtitle="Only endpoints present in `docs/contracts/openapi.json` are called here."
        surface={2}
      >
        <div className="grid gap-4 text-xs sm:grid-cols-2">
          <div className="space-y-1">
            <div className="font-semibold text-text-primary">
              Active Admin Data Sources
            </div>
            <ul className="list-disc space-y-0.5 pl-4 text-text-secondary">
              <li>
                <code>GET /api/v1/health</code> (auth/llm runtime status)
              </li>
              <li>
                <code>GET /api/v1/tasks</code>, <code>/runs</code>, <code>/tools</code>
              </li>
              <li>
                <code>GET /api/v1/reviews/queue</code> & detail/history bundles
              </li>
              <li>
                <code>GET /api/v1/bookkeeping/audit-events</code> &{" "}
                <code>/bookkeeping/reviews</code>
              </li>
            </ul>
          </div>
          <div className="space-y-1">
            <div className="font-semibold text-text-primary">
              Not Yet Exposed by Backend OpenAPI Contract
            </div>
            <ul className="list-disc space-y-0.5 pl-4 text-text-secondary">
              <li>
                Organization/client directory endpoints (e.g. <code>/clients</code>)
              </li>
              <li>
                Staff user directory & role management (<code>/users</code>)
              </li>
              <li>Dynamic threshold / auto-approval configuration endpoints</li>
              <li>Cross-domain unified audit log outside bookkeeping</li>
            </ul>
          </div>
        </div>
      </Card>

      {/* Workflow DAG + Task Run / Tool Inspection */}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card
          title="Recent Workflow Runs"
          subtitle="Select a task to inspect its orchestration graph"
          surface={1}
        >
          {tasksQuery.isLoading ? (
            <Spinner size="sm" label="Loading tasks..." />
          ) : tasks.length === 0 ? (
            <EmptyState
              title="No tasks found"
              description="Persisted workflows appear here once created."
            />
          ) : (
            <ul className="max-h-96 space-y-2 overflow-y-auto text-xs">
              {tasks.map((task) => {
                const selected = task.id === selectedTaskId;
                return (
                  <li key={task.id}>
                    <button
                      type="button"
                      onClick={() => setSelectedTaskId(task.id)}
                      className={`w-full rounded-[var(--radius-control)] border p-2.5 text-left ${
                        selected
                          ? "border-brand-forest bg-surface-2"
                          : "border-border-default bg-surface-1 hover:bg-surface-hover"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-text-primary">
                          {task.type}
                        </span>
                        <Badge status={task.status} />
                      </div>
                      <div className="mt-0.5 break-all font-mono text-[10.5px] text-text-muted">
                        {task.id} · attempts: {task.attempt_count ?? 0}
                      </div>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        <Card
          title="Read-Only Agent Orchestration & Tool Trace"
          subtitle={
            selectedTaskId
              ? `Task ${selectedTaskId} — hub-and-spoke via Supervisor & central Tool Executor`
              : "Select a task"
          }
          surface={1}
          className="min-w-0 lg:col-span-2"
          action={
            selectedTaskId ? (
              <Link
                to={`/tasks/${selectedTaskId}`}
                className="text-xs font-medium text-brand-forest hover:underline"
              >
                Open Full Task Timeline →
              </Link>
            ) : undefined
          }
        >
          {!selectedTaskId ? (
            <EmptyState
              title="No task selected"
              description="Choose a workflow run from the left panel."
            />
          ) : runsQuery.isLoading || toolsQuery.isLoading ? (
            <Spinner size="sm" label="Loading agent runs and tool calls..." />
          ) : (
            <div className="space-y-4">
              <div
                aria-label="Agent orchestration workflow graph"
                className="relay-react-flow h-64 w-full rounded-[var(--radius-control)] border border-border-default bg-surface-1"
              >
                <ReactFlow
                  nodes={nodes}
                  edges={edges}
                  nodesDraggable={false}
                  nodesConnectable={false}
                  elementsSelectable={false}
                  fitView
                >
                  <Background color="#d6d0c2" gap={18} />
                  <Controls showInteractive={false} />
                </ReactFlow>
              </div>

              <div className="grid gap-3 text-xs sm:grid-cols-2">
                <div className="min-w-0 rounded border border-border-default bg-surface-2 p-3">
                  <div className="mb-1.5 font-mono text-[10.5px] font-semibold uppercase text-text-muted">
                    Agent Runs ({runs.length})
                  </div>
                  {runs.length === 0 ? (
                    <p className="text-text-secondary">No agent runs recorded.</p>
                  ) : (
                    <ul className="space-y-1">
                      {runs.map((r) => (
                        <li key={r.id} className="flex flex-wrap justify-between gap-2">
                          <span className="font-mono text-text-primary">
                            {r.agent_name}
                          </span>
                          <span className="text-text-muted">
                            {r.status} · {(r.confidence * 100).toFixed(0)}%
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                <div className="min-w-0 rounded border border-border-default bg-surface-2 p-3">
                  <div className="mb-1.5 font-mono text-[10.5px] font-semibold uppercase text-text-muted">
                    Tool Executions ({tools.length})
                  </div>
                  {tools.length === 0 ? (
                    <p className="text-text-secondary">No tool calls recorded.</p>
                  ) : (
                    <ul className="space-y-1">
                      {tools.map((t) => (
                        <li key={t.id} className="flex flex-wrap justify-between gap-2">
                          <span className="break-all font-mono text-text-primary">
                            {t.tool_name}
                          </span>
                          <Badge
                            tone={
                              t.risk_level === "consequential" ? "warning" : "neutral"
                            }
                            label={`${t.risk_level} · ${t.status}`}
                            showDot={false}
                          />
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
            </div>
          )}
        </Card>
      </div>

      {/* Review Governance + Bookkeeping Audit Events */}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card
          title="Canonical HITL Queue Snapshot"
          subtitle="Cross-status overview via GET /api/v1/reviews/queue"
          surface={1}
          action={
            <Link
              to="/reviews"
              className="text-xs font-medium text-brand-forest hover:underline"
            >
              Open Full Queue →
            </Link>
          }
        >
          {(reviewsQuery.data?.items.length ?? 0) === 0 ? (
            <EmptyState
              title="No review items"
              description="Review queue is currently empty."
            />
          ) : (
            <ul className="space-y-2 text-xs">
              {(reviewsQuery.data?.items ?? []).map((rev) => (
                <li
                  key={rev.id}
                  className="flex items-center justify-between gap-2 rounded border border-border-default bg-surface-2 p-2.5"
                >
                  <div className="min-w-0">
                    <Link
                      to={`/reviews/${rev.id}`}
                      className="block truncate font-semibold text-text-primary hover:underline"
                    >
                      {rev.title}
                    </Link>
                    <span className="font-mono text-[10.5px] text-text-muted">
                      {rev.review_category} · risk: {rev.risk_level}
                    </span>
                  </div>
                  <Badge tone="info" label={rev.status} />
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card
          title="Bookkeeping Audit Events & Domain Reviews"
          subtitle="Persisted audit trail via /api/v1/bookkeeping/audit-events"
          surface={1}
        >
          {isMockMode ? (
            <p className="text-xs text-text-secondary">
              Bookkeeping audit events require live backend mode (
              <code>VITE_USE_MOCKS=false</code>).
            </p>
          ) : auditEventsQuery.isLoading ? (
            <Spinner size="sm" label="Loading audit log..." />
          ) : (auditEventsQuery.data?.items.length ?? 0) === 0 ? (
            <EmptyState
              title="No bookkeeping audit events yet"
              description={`Bookkeeping domain reviews: ${bkReviewsQuery.data?.total ?? 0}`}
            />
          ) : (
            <ul className="max-h-72 space-y-2 overflow-y-auto text-xs">
              {(auditEventsQuery.data?.items ?? []).map((ev) => (
                <li
                  key={ev.id}
                  className="rounded border border-border-default bg-surface-2 p-2.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono font-semibold text-text-primary">
                      {ev.event_type}
                    </span>
                    <span className="font-mono text-[10px] text-text-muted">
                      {ev.entity_type} · {new Date(ev.created_at).toLocaleString("en-IN")}
                    </span>
                  </div>
                  <div className="mt-0.5 font-mono text-[10.5px] text-text-secondary">
                    actor: {ev.actor_role ?? "system"} ({ev.entity_id.slice(0, 8)})
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </div>
  );
}
