import { AnimatePresence, motion } from "framer-motion";
import { useMemo, useState, type FormEvent } from "react";
import { AiWorkforceSection } from "../components/AiWorkforceSection";
import { Button } from "../components/Button";
import { SelectDropdown } from "../components/SelectDropdown";
import { TeamDirectoryTable } from "../components/TeamDirectoryTable";
import { TeamEntityInspectorDrawer } from "../components/TeamEntityInspectorDrawer";
import {
  CpuIcon,
  LockIcon,
  PlusIcon,
  ShieldCheckIcon,
  UsersIcon,
} from "../components/TeamIcons";
import { WorkforceGovernanceAndActivity } from "../components/WorkforceGovernanceAndActivity";
import {
  ARCHITECTURAL_EASE,
  OVERLAY_DURATION_SEC,
  useMotionPreference,
} from "../context/MotionPreferenceContext";
import {
  AI_WORKFORCE_UNITS,
  HUMAN_TEAM_MEMBERS_INITIAL,
} from "../data/teamMock";
import { getWorkerIdentity } from "../utils/workerIdentity";
import type {
  AiWorkerFilter,
  HumanRoleFilter,
  HumanTeamMember,
  SelectedTeamEntity,
  TeamMemberTab,
} from "../types/team";

type InviteRoleOption = "Admin" | "Lead Ops" | "Analyst";

const ROLE_FILTER_OPTIONS: readonly HumanRoleFilter[] = [
  "All Roles",
  "Admin",
  "Lead Ops",
  "Analyst",
  "Invited",
];

const INVITE_ROLE_OPTIONS: readonly InviteRoleOption[] = [
  "Analyst",
  "Lead Ops",
  "Admin",
];

function initialsFromEmailOrName(name: string, email: string): string {
  const source = name.trim() || email.split("@")[0] || "UM";
  const parts = source.split(/[\s._-]+/).filter(Boolean);
  if (parts.length >= 2) {
    return `${parts[0][0]}${parts[1][0]}`.toUpperCase();
  }
  return source.slice(0, 2).toUpperCase();
}

export function TeamPage() {
  const { reducedMotion } = useMotionPreference();
  const [members, setMembers] = useState<readonly HumanTeamMember[]>(
    HUMAN_TEAM_MEMBERS_INITIAL,
  );
  const [activeTab, setActiveTab] = useState<TeamMemberTab>("all");
  const [roleFilter, setRoleFilter] = useState<HumanRoleFilter>("All Roles");
  const [searchQuery, setSearchQuery] = useState("");

  const [aiFilter, setAiFilter] = useState<AiWorkerFilter>("all");
  const [aiSearchQuery, setAiSearchQuery] = useState("");

  const [selectedEntity, setSelectedEntity] =
    useState<SelectedTeamEntity | null>(null);

  const [isInviteOpen, setIsInviteOpen] = useState(false);
  const [inviteName, setInviteName] = useState("");
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState<InviteRoleOption>("Analyst");
  const [inviteError, setInviteError] = useState<string | null>(null);
  const [statusNotice, setStatusNotice] = useState<string | null>(null);

  const counts = useMemo(
    () => ({
      total: members.length,
      approvers: members.filter((m) => m.canApprove).length,
      pending: members.filter((m) => m.status === "invited").length,
      aiUnitsTotal: AI_WORKFORCE_UNITS.length,
      aiUnitsActive: AI_WORKFORCE_UNITS.filter((unit) => unit.isActiveNow).length,
    }),
    [members],
  );

  const filteredMembers = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    return members.filter((member) => {
      if (activeTab === "approvers" && !member.canApprove) return false;
      if (activeTab === "pending" && member.status !== "invited") return false;
      if (roleFilter !== "All Roles" && member.role !== roleFilter) return false;
      if (!query) return true;
      return (
        member.name.toLowerCase().includes(query) ||
        member.email.toLowerCase().includes(query) ||
        member.role.toLowerCase().includes(query) ||
        member.department.toLowerCase().includes(query) ||
        member.assignedTasks.some((t) => t.id.toLowerCase().includes(query))
      );
    });
  }, [members, activeTab, roleFilter, searchQuery]);

  const filteredAiUnits = useMemo(() => {
    const query = aiSearchQuery.trim().toLowerCase();
    return AI_WORKFORCE_UNITS.filter((unit) => {
      if (aiFilter === "active" && !unit.isActiveNow) return false;
      if (aiFilter === "tools" && unit.allowedTools.length === 0) return false;
      if (aiFilter === "analysis" && unit.allowedTools.length > 0) return false;
      if (!query) return true;
      return (
        unit.name.toLowerCase().includes(query) ||
        unit.specialization.toLowerCase().includes(query) ||
        unit.stageCode.toLowerCase().includes(query) ||
        getWorkerIdentity(unit.stageId)
          .categoryLabel.toLowerCase()
          .includes(query) ||
        unit.allowedTools.some((tool) => tool.toLowerCase().includes(query))
      );
    });
  }, [aiFilter, aiSearchQuery]);

  const hasHumanFilters =
    activeTab !== "all" ||
    roleFilter !== "All Roles" ||
    searchQuery.trim().length > 0;

  const resetHumanFilters = () => {
    setActiveTab("all");
    setRoleFilter("All Roles");
    setSearchQuery("");
  };

  const handleResendInvite = (member: HumanTeamMember) => {
    setStatusNotice(
      `Local UI prototype only: queued reminder note for ${member.email}. Organization invite delivery requires backend integration.`,
    );
  };

  const handleInviteSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmedEmail = inviteEmail.trim().toLowerCase();
    const trimmedName = inviteName.trim();

    if (!trimmedEmail || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmedEmail)) {
      setInviteError("Enter a valid organization email address.");
      document.getElementById("invite-member-email")?.focus();
      return;
    }

    if (members.some((m) => m.email.toLowerCase() === trimmedEmail)) {
      setInviteError("A member or pending invite with this email already exists.");
      document.getElementById("invite-member-email")?.focus();
      return;
    }

    const displayName =
      trimmedName ||
      trimmedEmail
        .split("@")[0]
        .split(/[._-]+/)
        .filter(Boolean)
        .map((part) => part[0].toUpperCase() + part.slice(1))
        .join(" ");

    const newInvite: HumanTeamMember = {
      id: `usr-invite-${Date.now()}`,
      entityKind: "human",
      initials: initialsFromEmailOrName(displayName, trimmedEmail),
      name: displayName,
      email: trimmedEmail,
      role: "Invited",
      rbacTierLabel: `Pending Invite · Target ${inviteRole}`,
      department: "Sales Organization",
      canApprove: false,
      authorityLabel: "Pending",
      status: "invited",
      lastActiveLabel: "Invite queued (Mock)",
      capabilities: [
        "Local prototype invite — permissions activate once accepted",
        `Target workspace role: ${inviteRole}`,
      ],
      assignedTasks: [],
    };

    setMembers((prev) => [...prev, newInvite]);
    setInviteName("");
    setInviteEmail("");
    setInviteRole("Analyst");
    setInviteError(null);
    setIsInviteOpen(false);
    setActiveTab("all");
    setRoleFilter("All Roles");
    setStatusNotice(
      `Added ${displayName} (${trimmedEmail}) locally in UI prototype state. Endpoint POST /api/v1/team/members is not connected.`,
    );
  };

  const tabItems: readonly {
    id: TeamMemberTab;
    labelPrefix: string;
    labelSuffix?: string;
    count: number;
  }[] = [
    {
      id: "all",
      labelPrefix: "All",
      labelSuffix: "Members",
      count: counts.total,
    },
    { id: "approvers", labelPrefix: "Approvers", count: counts.approvers },
    {
      id: "pending",
      labelPrefix: "Pending",
      labelSuffix: "Invites",
      count: counts.pending,
    },
  ];

  return (
    <div className="mx-auto flex w-full max-w-[1160px] min-w-0 flex-col gap-6">
      {/* 1. Editorial Page Header */}
      <header className="flex flex-col justify-between gap-4 border-b border-border-default pb-5 sm:flex-row sm:items-end">
        <div className="min-w-0 max-w-2xl space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-text-metadata">
              Organization Workforce · Governance &amp; Execution
            </span>
            <span className="rounded-[4px] border border-border-default bg-surface-1 px-2 py-0.5 font-mono text-[10px] text-text-metadata">
              UI Prototype · Local Snapshot
            </span>
          </div>

          <h1 className="font-display text-[30px] font-medium leading-[1.15] tracking-[-0.02em] text-text-primary sm:text-[34px]">
            Workforce
          </h1>

          <p className="text-[13.5px] leading-relaxed text-text-secondary">
            RELAY separates human governance from autonomous execution. Human
            members manage access tiers, delegate objectives, and authorize
            checkpoints; specialized AI units execute bounded subtasks under
            Supervisor orchestration and Tool Executor controls.
          </p>
        </div>

        <Button
          variant="primary"
          size="md"
          onClick={() => {
            setIsInviteOpen((prev) => !prev);
            setInviteError(null);
          }}
          className="shrink-0 self-start sm:self-auto"
        >
          <PlusIcon className="h-4 w-4" />
          <span>{isInviteOpen ? "Close Invite Form" : "Invite Member"}</span>
        </Button>
      </header>

      {/* 2. Dual-Identity Workforce Architecture Summary */}
      <section
        aria-label="Organization workforce summary"
        className="grid grid-cols-1 gap-3.5 md:grid-cols-2"
      >
        {/* Human Governance Summary Card (Soft Sage Identity) */}
        <div className="flex flex-col justify-between rounded-[8px] border border-section-sage-border bg-section-sage p-4 shadow-[var(--shadow-control)] sm:px-5">
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-brand-forest">
              <UsersIcon className="h-3.5 w-3.5" />
              Human Workforce · Governance
            </span>
            <span className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-[4px] border border-section-sage-border bg-surface-elevated px-2 py-0.5 font-mono text-[10px] font-medium text-success">
              <ShieldCheckIcon className="h-3 w-3 shrink-0" />
              {counts.approvers} Approvers
            </span>
          </div>

          <div className="mt-3 flex flex-wrap items-baseline gap-x-4 gap-y-1">
            <div className="flex items-baseline gap-1.5">
              <span className="font-display text-[28px] font-medium leading-none text-text-primary tabular-nums">
                {counts.total}
              </span>
              <span className="text-xs font-medium text-text-secondary">
                human accounts
              </span>
            </div>
            <span className="font-mono text-[11px] text-text-secondary tabular-nums">
              · {counts.pending} pending{" "}
              {counts.pending === 1 ? "invite" : "invites"}
            </span>
          </div>

          <p className="mt-2 text-xs text-text-secondary">
            Own workspace roles, delegate research briefs, and hold final
            approval authority over gated actions.
          </p>
        </div>

        {/* Controlled AI Execution Summary Card (Deep Forest Identity) */}
        <div className="flex flex-col justify-between rounded-[8px] border border-border-deep bg-surface-deep p-4 text-on-deep shadow-[var(--shadow-control)] sm:px-5">
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-on-deep">
              <CpuIcon className="h-3.5 w-3.5 text-on-deep-muted" />
              AI Workforce · Controlled Execution
            </span>
            <span className="shrink-0 whitespace-nowrap rounded-[4px] border border-border-deep bg-[#1B2E29] px-2 py-0.5 font-mono text-[10px] text-on-deep-muted">
              Tool Executor gated
            </span>
          </div>

          <div className="mt-3 flex flex-wrap items-baseline gap-x-4 gap-y-1">
            <div className="flex items-baseline gap-1.5">
              <span className="font-display text-[28px] font-medium leading-none text-on-deep tabular-nums">
                {counts.aiUnitsTotal}
              </span>
              <span className="text-xs font-medium text-on-deep-muted">
                units (1 Supervisor ·{" "}
                {Math.max(0, counts.aiUnitsTotal - 1)} specialists)
              </span>
            </div>
            <span className="font-mono text-[11px] text-on-deep-muted tabular-nums">
              · {counts.aiUnitsActive} active in snapshots
            </span>
          </div>

          <p className="mt-2 text-xs text-on-deep-muted">
            Coordinate subtasks inside a single LangGraph workflow; no direct
            provider credentials or user privilege escalation.
          </p>
        </div>
      </section>

      {/* 3. Section A: Human Workforce Domain (#team-directory in Soft Sage) */}
      <section
        id="team-directory"
        aria-label="Human organization directory"
        className="scroll-mt-[var(--relay-anchor-offset,120px)] space-y-4 rounded-[8px] border border-section-sage-border bg-section-sage p-5 shadow-[var(--shadow-surface)] sm:p-6"
      >
        <div className="flex flex-col justify-between gap-3 border-b border-section-sage-border pb-4 sm:flex-row sm:items-end">
          <div className="space-y-1">
            <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-brand-forest">
              Human Workforce · Organization Directory
            </span>
            <h2 className="font-display text-[22px] font-medium leading-tight tracking-[-0.015em] text-text-primary sm:text-[26px]">
              Organization Members &amp; Approvers
            </h2>
            <p className="text-[13px] text-text-secondary">
              Review human team roles, explicit approval gates, and currently
              delegated tasks.
            </p>
          </div>

          <div className="font-mono text-[10.5px] text-text-secondary">
            Showing {filteredMembers.length} of {members.length} accounts
          </div>
        </div>

        {/* Collapsible Prototype Invite Member Composer */}
        <AnimatePresence initial={false}>
          {isInviteOpen && (
            <motion.form
              key="invite-member-form"
              onSubmit={handleInviteSubmit}
              aria-label="Invite organization member prototype form"
              initial={reducedMotion ? false : { opacity: 0, y: -8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={
                reducedMotion
                  ? { opacity: 0, transition: { duration: 0 } }
                  : { opacity: 0, y: -6, pointerEvents: "none" }
              }
              transition={{
                duration: reducedMotion ? 0 : OVERLAY_DURATION_SEC,
                ease: ARCHITECTURAL_EASE,
              }}
              className="space-y-3 rounded-[8px] border border-section-sage-border bg-surface-elevated p-4 shadow-[var(--shadow-control)] sm:p-5"
            >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.07em] text-brand-forest">
                Invite Human Member · UI Session Prototype
              </span>
              <button
                type="button"
                onClick={() => {
                  setIsInviteOpen(false);
                  setInviteError(null);
                }}
                className="font-mono text-[11px] text-text-metadata transition-colors hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                Cancel
              </button>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-12">
              <div className="sm:col-span-4">
                <label
                  htmlFor="invite-member-name"
                  className="mb-1 block text-xs font-medium text-text-secondary"
                >
                  Full Name (Optional)
                </label>
                <input
                  id="invite-member-name"
                  type="text"
                  value={inviteName}
                  onChange={(event) => setInviteName(event.target.value)}
                  placeholder="e.g. Meera Iyer"
                  className="h-9 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 px-3 text-xs text-text-primary placeholder:text-text-metadata focus:border-focus-ring focus:ring-2 focus:ring-focus-ring/15 focus:outline-none"
                />
              </div>

              <div className="sm:col-span-5">
                <label
                  htmlFor="invite-member-email"
                  className="mb-1 block text-xs font-medium text-text-secondary"
                >
                  Work Email
                </label>
                <input
                  id="invite-member-email"
                  type="email"
                  value={inviteEmail}
                  onChange={(event) => {
                    setInviteEmail(event.target.value);
                    if (inviteError) setInviteError(null);
                  }}
                  placeholder="meera.iyer@relay-ops.io"
                  aria-invalid={Boolean(inviteError)}
                  aria-describedby={
                    inviteError ? "invite-member-email-error" : undefined
                  }
                  className={`h-9 w-full rounded-[var(--radius-control)] border bg-surface-1 px-3 text-xs text-text-primary placeholder:text-text-metadata focus:border-focus-ring focus:ring-2 focus:ring-focus-ring/15 focus:outline-none ${
                    inviteError ? "border-danger" : "border-border-interactive"
                  }`}
                />
              </div>

              <div className="flex flex-col justify-end sm:col-span-3">
                <label
                  htmlFor="invite-member-role-trigger"
                  className="mb-1 block text-xs font-medium text-text-secondary"
                >
                  Target Role
                </label>
                <SelectDropdown<InviteRoleOption>
                  id="invite-member-role"
                  label="Target role"
                  value={inviteRole}
                  options={INVITE_ROLE_OPTIONS}
                  onChange={setInviteRole}
                  fullWidth
                />
              </div>
            </div>

            {inviteError && (
              <p
                id="invite-member-email-error"
                role="alert"
                className="text-xs font-medium text-danger"
              >
                {inviteError}
              </p>
            )}

            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
              <span className="font-mono text-[10.5px] text-text-metadata">
                Prototype preview only — adds pending invite to current session
                state (
                <code className="rounded-[3px] bg-surface-1 px-1 py-0.5 font-mono text-[10px] text-text-secondary">
                  POST /api/v1/team/members
                </code>{" "}
                pending).
              </span>
              <Button type="submit" size="sm" variant="primary">
                Queue Prototype Invite
              </Button>
            </div>
            </motion.form>
          )}
        </AnimatePresence>

        {/* Local Prototype Action Feedback Banner */}
        {statusNotice && (
          <div
            role="status"
            aria-live="polite"
            className="flex flex-wrap items-center justify-between gap-2 rounded-[6px] border border-brand-forest/30 bg-surface-elevated px-3.5 py-2.5 text-xs shadow-[var(--shadow-control)]"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded-[4px] border border-section-sage-border bg-section-sage px-2 py-0.5 font-mono text-[10px] font-medium text-brand-forest">
                Prototype Action
              </span>
              <span className="text-text-secondary">{statusNotice}</span>
            </div>
            <button
              type="button"
              onClick={() => setStatusNotice(null)}
              className="inline-flex min-h-[28px] items-center rounded-[var(--radius-badge)] px-2 font-mono text-[11px] text-text-metadata transition-colors hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Dismiss
            </button>
          </div>
        )}

        {/* Human Directory Filter & Search Control Bar */}
        <div className="flex flex-col items-stretch justify-between gap-2.5 xl:flex-row xl:items-center">
          {/* Segmented Filter Tabs */}
          <div
            role="group"
            aria-label="Filter team members"
            className="flex w-full shrink-0 flex-wrap items-center gap-1.5 sm:w-auto sm:self-start"
          >
            {tabItems.map((tab) => {
              const isSelected = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  aria-pressed={isSelected}
                  onClick={() => setActiveTab(tab.id)}
                  className={`inline-flex h-8 shrink-0 items-center justify-center gap-1.5 rounded-[6px] border px-3 font-mono text-[11px] leading-none whitespace-nowrap transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                    isSelected
                      ? "border-brand-forest bg-surface-elevated font-semibold text-brand-forest shadow-[var(--shadow-control)]"
                      : "border-section-sage-border bg-surface-1/85 text-text-secondary hover:bg-surface-elevated hover:text-text-primary"
                  }`}
                >
                  <span>
                    {tab.labelPrefix}
                    {tab.labelSuffix && (
                      <span className="hidden sm:inline">
                        {" "}
                        {tab.labelSuffix}
                      </span>
                    )}
                  </span>
                  <span className="text-[10px] text-text-metadata tabular-nums">
                    ({tab.count})
                  </span>
                </button>
              );
            })}
          </div>

          {/* Search Input & Role SelectDropdown */}
          <div className="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-center">
            <div className="relative min-w-0 flex-1 sm:w-60 xl:w-64">
              <label htmlFor="team-member-search" className="sr-only">
                Search human members by name, email, role, or task ID
              </label>
              <input
                id="team-member-search"
                type="text"
                value={searchQuery}
                onChange={(event) => setSearchQuery(event.target.value)}
                placeholder="Search by name, email, or task..."
                className="h-9 w-full rounded-[var(--radius-control)] border border-section-sage-border bg-surface-elevated px-3 text-xs text-text-primary placeholder:text-text-metadata transition-colors focus:border-focus-ring focus:ring-2 focus:ring-focus-ring/15 focus:outline-none"
              />
            </div>

            <SelectDropdown<HumanRoleFilter>
              id="team-role-filter"
              label="Filter by role"
              inlineLabel="Role"
              value={roleFilter}
              options={ROLE_FILTER_OPTIONS}
              onChange={setRoleFilter}
              className="shrink-0"
              menuClassName="right-0 left-auto"
            />
          </div>
        </div>

        {/* High-Density Human Organization Members Directory */}
        <TeamDirectoryTable
          members={filteredMembers}
          selectedMemberId={
            selectedEntity?.kind === "human" ? selectedEntity.member.id : null
          }
          onSelectMember={(member) =>
            setSelectedEntity({ kind: "human", member })
          }
          onResendInvite={handleResendInvite}
          hasActiveFilters={hasHumanFilters}
          onResetFilters={resetHumanFilters}
        />

        {/* Backend Authorization Caveat Footer */}
        <div className="flex items-start gap-2 rounded-[6px] border border-section-sage-border bg-surface-1/85 px-3.5 py-2.5 text-[11px] leading-relaxed text-text-secondary">
          <LockIcon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-text-metadata" />
          <span>
            Directory visibility is a UI representation of sample workspace
            accounts. Membership verification, approval eligibility, and tenant
            isolation execute strictly in FastAPI and PostgreSQL RLS.
          </span>
        </div>
      </section>

      {/* 4. Section B: Controlled AI Workforce Units (#ai-workforce-units in Deep Forest) */}
      <div
        id="ai-workforce-units"
        className="scroll-mt-[var(--relay-anchor-offset,120px)]"
      >
        <AiWorkforceSection
          units={filteredAiUnits}
          filter={aiFilter}
          onFilterChange={setAiFilter}
          searchQuery={aiSearchQuery}
          onSearchChange={setAiSearchQuery}
          selectedWorkerId={
            selectedEntity?.kind === "ai_worker"
              ? selectedEntity.worker.id
              : null
          }
          onSelectWorker={(worker) =>
            setSelectedEntity({ kind: "ai_worker", worker })
          }
        />
      </div>

      {/* 5. Section C: Workspace Access Tiers (#access-tiers) & Verifiable Activity (#activity-history) */}
      <WorkforceGovernanceAndActivity />

      {/* 6. Slide-Over Entity Inspector Drawer */}
      <TeamEntityInspectorDrawer
        selected={selectedEntity}
        onClose={() => setSelectedEntity(null)}
        onResendInvite={(memberId) => {
          const found = members.find((m) => m.id === memberId);
          if (found) handleResendInvite(found);
        }}
      />
    </div>
  );
}
