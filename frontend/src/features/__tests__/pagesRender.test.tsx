import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it } from "vitest";
import { AppProviders } from "../../app/providers";
import { AppRoutesTree } from "../../app/router";
import { AppShell } from "../../layouts/AppShell";
import { setDevMockRole } from "../../lib/api";
import { resetMockStore } from "../../mocks/mockAdapter";
import { DashboardFeaturePage } from "../dashboard/DashboardFeaturePage";
import { DocumentsFeaturePage } from "../documents/DocumentsFeaturePage";
import { ReviewDetailPage } from "../reviews/ReviewDetailPage";
import { ReviewQueuePage } from "../reviews/ReviewQueuePage";
import { TaskDetailPage } from "../tasks/TaskDetailPage";
import { TasksListPage } from "../tasks/TasksListPage";

function renderWithAppRouter(initialEntry: string) {
  return render(
    <AppProviders>
      <MemoryRouter initialEntries={[initialEntry]}>
        <AppRoutesTree />
      </MemoryRouter>
    </AppProviders>,
  );
}

describe("Mock-mode rendering of main pages, role switcher, SSE timeline, and domain placeholders", () => {
  beforeEach(() => {
    (
      globalThis as unknown as {
        __RELAY_VITE_ENV__?: { VITE_USE_MOCKS?: string; VITE_API_BASE_URL?: string };
      }
    ).__RELAY_VITE_ENV__ = {
      VITE_USE_MOCKS: "true",
      VITE_API_BASE_URL: "http://localhost:8000",
    };
    setDevMockRole("client");
    resetMockStore();
  });

  it("renders Dashboard with status badges and Start monthly close button", async () => {
    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/app"]}>
          <DashboardFeaturePage />
        </MemoryRouter>
      </AppProviders>,
    );

    expect(
      screen.getByRole("button", { name: /Start monthly close/i }),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByText("tsk-2026-11-close")).toBeInTheDocument();
    });
    expect(screen.getByText("waiting_approval")).toBeInTheDocument();
  });

  it("renders Documents upload UI and lists mock uploaded documents", async () => {
    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents"]}>
          <DocumentsFeaturePage />
        </MemoryRouter>
      </AppProviders>,
    );

    expect(screen.getByLabelText("Document drag and drop zone")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByText("sup-inv-1142-sharma-steels.pdf")).toBeInTheDocument();
    });
  });

  it("renders Tasks list and live Task Detail SSE Agent Activity Timeline + inline reviews", async () => {
    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/tasks"]}>
          <TasksListPage />
        </MemoryRouter>
      </AppProviders>,
    );
    await waitFor(() => {
      expect(screen.getByText("tsk-2026-11-close")).toBeInTheDocument();
    });

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/tasks/tsk-2026-11-close"]}>
          <Routes>
            <Route path="/tasks/:taskId" element={<TaskDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(
      () => {
        expect(screen.getByText("tool.started")).toBeInTheDocument();
        expect(screen.getByText("review.required")).toBeInTheDocument();
        expect(screen.getByText("low_confidence_invoice")).toBeInTheDocument();
      },
      { timeout: 3000 },
    );
  });

  it("renders Review Queue and Review Detail with canonical HITL Approve, Reject, and Claim actions", async () => {
    setDevMockRole("reviewer");
    const queueView = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/reviews"]}>
          <ReviewQueuePage />
        </MemoryRouter>
      </AppProviders>,
    );
    await waitFor(() => {
      expect(screen.getByText("rev-001")).toBeInTheDocument();
    });
    queueView.unmount();

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/reviews/rev-001"]}>
          <Routes>
            <Route path="/reviews/:reviewId" element={<ReviewDetailPage />} />
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Approve" })).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: "Request Changes" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reject" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    fireEvent.click(await screen.findByRole("button", { name: "Confirm Approve" }));
    await waitFor(() => {
      expect(screen.getByText(/This review is already in state/i)).toBeInTheDocument();
    });
  });

  it("filters sidebar menu by role via Dev Role Switcher and renders all domain placeholders", async () => {
    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/app"]}>
          <Routes>
            <Route element={<AppShell />}>
              <Route path="/app" element={<div>Overview Content</div>} />
            </Route>
          </Routes>
        </MemoryRouter>
      </AppProviders>,
    );

    expect(screen.queryByRole("link", { name: /Review Queue/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "reviewer" }));
    await waitFor(() => {
      expect(screen.getByRole("link", { name: /Review Queue/i })).toBeInTheDocument();
    });

    for (const [routePath, expectedTitle] of [
      ["/bookkeeping", "Books and Reports"],
      ["/tax", "Tax Preparation & GST Returns"],
    ] as const) {
      const rendered = renderWithAppRouter(routePath);
      expect(screen.getByText(expectedTitle)).toBeInTheDocument();
      rendered.unmount();
    }

    for (const removedRoute of [
      "/compliance",
      "/claims",
      "/hiring",
      "/support",
      "/workspace",
      "/team",
      "/reports",
      "/approvals",
      "/activity",
    ] as const) {
      const rendered = renderWithAppRouter(removedRoute);
      expect(screen.getByText("Page Not Found")).toBeInTheDocument();
      rendered.unmount();
    }
  });

  it("exposes only Bookkeeping & Tax Filing task types and document kinds in workspace forms", async () => {
    const tasksView = render(
      <AppProviders>
        <MemoryRouter initialEntries={["/tasks"]}>
          <TasksListPage />
        </MemoryRouter>
      </AppProviders>,
    );
    expect(
      screen.getAllByRole("option", { name: /Monthly Close \(Bookkeeping\)/i }),
    ).toHaveLength(2);
    expect(
      screen.getAllByRole("option", { name: /GST Return Prep \(Tax Filing\)/i }),
    ).toHaveLength(2);
    expect(screen.queryByRole("option", { name: /Compliance/i })).not.toBeInTheDocument();
    expect(
      screen.queryByRole("option", { name: /Insurance Claim/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("option", { name: /Hiring Shortlist/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("option", { name: /Support Triage/i }),
    ).not.toBeInTheDocument();
    tasksView.unmount();

    render(
      <AppProviders>
        <MemoryRouter initialEntries={["/documents"]}>
          <DocumentsFeaturePage />
        </MemoryRouter>
      </AppProviders>,
    );
    expect(screen.getByRole("button", { name: "Invoices" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Bank Statements" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Policy" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Resume" })).not.toBeInTheDocument();
  });
});
