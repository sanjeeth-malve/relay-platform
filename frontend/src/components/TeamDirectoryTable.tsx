import { type MouseEvent } from "react";
import { Link } from "react-router";
import type { HumanTeamMember } from "../types/team";
import { ShieldCheckIcon, UserIcon } from "./TeamIcons";

export interface TeamDirectoryTableProps {
  members: readonly HumanTeamMember[];
  selectedMemberId: string | null;
  onSelectMember: (member: HumanTeamMember) => void;
  onResendInvite: (member: HumanTeamMember) => void;
  hasActiveFilters: boolean;
  onResetFilters: () => void;
}

function getRoleBadgeStyle(role: HumanTeamMember["role"]): string {
  switch (role) {
    case "Admin":
      return "border-brand-forest/30 bg-section-sage text-brand-forest";
    case "Lead Ops":
      return "border-border-strong/50 bg-surface-1 text-text-primary";
    case "Analyst":
      return "border-border-default bg-surface-2 text-text-secondary";
    case "Invited":
      return "border-warning-border/45 bg-section-ochre/65 text-warning";
  }
}

function getSnapshotActivityText(member: HumanTeamMember): string {
  if (member.status === "invited") {
    return member.lastActiveLabel;
  }
  if (member.lastActiveLabel === "Online now") {
    return "Current session snapshot";
  }
  return member.lastActiveLabel;
}

/**
 * Human Organization Directory for RELAY Stage 2.2.
 * Uses clean typographic member records without decorative avatars or fake live presence indicators.
 */
export function TeamDirectoryTable({
  members,
  selectedMemberId,
  onSelectMember,
  onResendInvite,
  hasActiveFilters,
  onResetFilters,
}: TeamDirectoryTableProps) {
  if (members.length === 0) {
    return (
      <div className="rounded-[8px] border border-section-sage-border bg-surface-elevated px-6 py-10 text-center shadow-[var(--shadow-control)]">
        <p className="font-display text-lg font-medium text-text-primary">
          No human team members match the current filters
        </p>
        <p className="mx-auto mt-1.5 max-w-md text-xs leading-relaxed text-text-secondary">
          Clear the role filter, search query, or tab selection to restore all
          human accounts in the organization directory.
        </p>
        {hasActiveFilters && (
          <button
            type="button"
            onClick={onResetFilters}
            className="mt-4 inline-flex h-8 items-center rounded-[6px] border border-border-interactive bg-surface-1 px-3 font-mono text-[11px] font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            Reset human filters
          </button>
        )}
      </div>
    );
  }

  const handleRowClick = (
    event: MouseEvent<HTMLTableRowElement>,
    member: HumanTeamMember,
  ) => {
    const target = event.target as HTMLElement;
    if (target.closest("a, button")) return;
    onSelectMember(member);
  };

  return (
    <div className="space-y-3">
      {/* Desktop Editorial Directory Table (>=1024px) */}
      <div className="hidden overflow-hidden rounded-[8px] border border-section-sage-border bg-surface-elevated shadow-[var(--shadow-surface)] lg:block">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[740px] border-collapse text-left">
            <thead>
              <tr className="border-b border-border-default bg-surface-1">
                <th
                  scope="col"
                  className="px-4 py-3 font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-metadata"
                >
                  Member &amp; Function
                </th>
                <th
                  scope="col"
                  className="px-3.5 py-3 font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-metadata"
                >
                  Workspace Role
                </th>
                <th
                  scope="col"
                  className="px-3.5 py-3 font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-metadata"
                >
                  Decision &amp; Approval Authority
                </th>
                <th
                  scope="col"
                  className="px-3.5 py-3 font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-metadata"
                >
                  Delegated Tasks
                </th>
                <th
                  scope="col"
                  className="px-4 py-3 text-right font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-metadata"
                >
                  Account &amp; Actions
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-default/75">
              {members.map((member) => {
                const isSelected = selectedMemberId === member.id;
                const isInvited = member.status === "invited";
                const snapshotActivity = getSnapshotActivityText(member);
                const primaryCapability =
                  member.capabilities[0] ?? member.authorityLabel;

                return (
                  <tr
                    key={member.id}
                    onClick={(event) => handleRowClick(event, member)}
                    className={`group cursor-pointer transition-colors ${
                      isSelected
                        ? "bg-section-sage/45"
                        : "hover:bg-surface-1/80"
                    }`}
                  >
                    {/* 1. Member & Function (Typographic Identity, no fake presence or photo avatars) */}
                    <td
                      className={`px-4 py-3.5 align-top ${
                        isSelected
                          ? "border-l-[3px] border-l-brand-forest pl-[13px]"
                          : "border-l-[3px] border-l-transparent pl-[13px]"
                      }`}
                    >
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            onClick={() => onSelectMember(member)}
                            className="text-left text-[13.5px] font-semibold text-text-primary underline-offset-4 transition-colors hover:text-brand-forest hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                          >
                            {member.name}
                          </button>
                          <span className="inline-flex items-center gap-1 rounded-[4px] border border-border-default bg-surface-1 px-1.5 py-0.5 font-mono text-[9.5px] uppercase tracking-wider text-text-metadata">
                            <UserIcon className="h-2.5 w-2.5" />
                            Human
                          </span>
                        </div>
                        <p className="mt-0.5 font-mono text-[11px] text-text-secondary">
                          {member.email}
                        </p>
                        <p className="mt-1 text-[11.5px] text-text-metadata">
                          {member.department}
                        </p>
                      </div>
                    </td>

                    {/* 2. Workspace Role */}
                    <td className="px-3.5 py-3.5 align-top">
                      <div className="flex flex-col items-start gap-1">
                        <span
                          className={`inline-flex items-center rounded-[4px] border px-2 py-0.5 font-mono text-[10.5px] font-medium ${getRoleBadgeStyle(
                            member.role,
                          )}`}
                        >
                          {member.role}
                        </span>
                        <span className="font-mono text-[10px] text-text-metadata">
                          {member.rbacTierLabel}
                        </span>
                      </div>
                    </td>

                    {/* 3. Approval Authority */}
                    <td className="px-3.5 py-3.5 align-top">
                      <div className="flex flex-col items-start gap-1">
                        {member.canApprove ? (
                          <span className="inline-flex items-center gap-1 rounded-[4px] border border-success/35 bg-section-sage/65 px-2 py-0.5 font-mono text-[10px] font-medium text-success">
                            <ShieldCheckIcon className="h-3 w-3 shrink-0" />
                            Approver · {member.authorityLabel}
                          </span>
                        ) : (
                          <span className="inline-flex items-center rounded-[4px] border border-border-default bg-surface-2 px-2 py-0.5 font-mono text-[10px] font-medium text-text-secondary">
                            {member.authorityLabel}
                          </span>
                        )}
                        <p className="max-w-[230px] text-[11.5px] leading-snug text-text-secondary">
                          {primaryCapability}
                        </p>
                      </div>
                    </td>

                    {/* 4. Delegated Tasks */}
                    <td className="px-3.5 py-3.5 align-top">
                      {member.assignedTasks.length > 0 ? (
                        <div className="flex flex-wrap gap-1.5">
                          {member.assignedTasks.map((task) => (
                            <Link
                              key={task.id}
                              to={task.taskPath}
                              title={task.title}
                              className="inline-flex items-center rounded-[4px] border border-border-default bg-surface-1 px-2 py-0.5 font-mono text-[10.5px] font-medium text-brand-forest transition-colors hover:border-border-interactive hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                            >
                              {task.id}
                            </Link>
                          ))}
                        </div>
                      ) : (
                        <span className="font-mono text-[11px] text-text-metadata">
                          No active tasks
                        </span>
                      )}
                    </td>

                    {/* 5. Account Status & Actions */}
                    <td className="px-4 py-3.5 text-right align-top">
                      <div className="flex flex-col items-end gap-1.5">
                        {isInvited ? (
                          <span className="inline-flex items-center rounded-[4px] border border-warning-border/45 bg-section-ochre/65 px-2 py-0.5 font-mono text-[10px] font-medium text-warning">
                            Pending Invite
                          </span>
                        ) : (
                          <span className="inline-flex items-center rounded-[4px] border border-success/30 bg-surface-1 px-2 py-0.5 font-mono text-[10px] font-medium text-success">
                            Active Member
                          </span>
                        )}

                        <span className="font-mono text-[10px] text-text-metadata">
                          {snapshotActivity}
                        </span>

                        <div className="mt-0.5 flex items-center justify-end gap-1.5">
                          {isInvited && (
                            <button
                              type="button"
                              onClick={() => onResendInvite(member)}
                              className="inline-flex h-7 items-center rounded-[4px] border border-warning-border/45 bg-surface-1 px-2 font-mono text-[10px] font-medium text-warning transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                            >
                              Resend invite
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => onSelectMember(member)}
                            aria-label={`Inspect ${member.name}`}
                            className={`inline-flex h-7 items-center rounded-[4px] border px-2.5 font-mono text-[10px] font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                              isSelected
                                ? "border-brand-forest bg-brand-forest text-on-deep"
                                : "border-border-default bg-surface-1 text-text-primary hover:border-border-interactive hover:bg-surface-hover"
                            }`}
                          >
                            {isSelected ? "Inspecting" : "Inspect"}
                          </button>
                        </div>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Tablet & Mobile Stacked Member Dossiers (<1024px) */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 lg:hidden">
        {members.map((member) => {
          const isSelected = selectedMemberId === member.id;
          const isInvited = member.status === "invited";
          const snapshotActivity = getSnapshotActivityText(member);
          const primaryCapability =
            member.capabilities[0] ?? member.authorityLabel;

          return (
            <article
              key={member.id}
              className={`rounded-[8px] border p-4 shadow-[var(--shadow-control)] transition-colors ${
                isSelected
                  ? "border-brand-forest bg-surface-elevated ring-1 ring-brand-forest/30"
                  : "border-section-sage-border bg-surface-elevated"
              }`}
            >
              <div className="flex items-start justify-between gap-2.5">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <h3 className="text-sm font-semibold text-text-primary">
                      {member.name}
                    </h3>
                    <span
                      className={`inline-flex items-center rounded-[4px] border px-1.5 py-0.5 font-mono text-[10px] font-medium ${getRoleBadgeStyle(
                        member.role,
                      )}`}
                    >
                      {member.role}
                    </span>
                  </div>
                  <p className="mt-0.5 truncate font-mono text-[11px] text-text-secondary">
                    {member.email}
                  </p>
                  <p className="mt-0.5 text-[11px] text-text-metadata">
                    {member.department} · {member.rbacTierLabel}
                  </p>
                </div>

                {isInvited ? (
                  <span className="shrink-0 rounded-[4px] border border-warning-border/45 bg-section-ochre/65 px-2 py-0.5 font-mono text-[10px] font-medium text-warning">
                    Pending Invite
                  </span>
                ) : (
                  <span className="shrink-0 rounded-[4px] border border-success/30 bg-section-sage/55 px-2 py-0.5 font-mono text-[10px] font-medium text-success">
                    Active
                  </span>
                )}
              </div>

              <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-border-default/70 pt-3">
                {member.canApprove ? (
                  <span className="inline-flex items-center gap-1 rounded-[4px] border border-success/35 bg-section-sage/65 px-2 py-0.5 font-mono text-[10px] font-medium text-success">
                    <ShieldCheckIcon className="h-3 w-3" />
                    Approver · {member.authorityLabel}
                  </span>
                ) : (
                  <span className="inline-flex items-center rounded-[4px] border border-border-default bg-surface-2 px-2 py-0.5 font-mono text-[10px] font-medium text-text-secondary">
                    {member.authorityLabel}
                  </span>
                )}
                <span className="font-mono text-[10px] text-text-metadata">
                  {snapshotActivity}
                </span>
              </div>

              <p className="mt-1.5 text-xs leading-relaxed text-text-secondary">
                {primaryCapability}
              </p>

              {member.assignedTasks.length > 0 && (
                <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                  <span className="font-mono text-[10px] uppercase tracking-wider text-text-metadata">
                    Tasks:
                  </span>
                  {member.assignedTasks.map((task) => (
                    <Link
                      key={task.id}
                      to={task.taskPath}
                      title={task.title}
                      className="rounded-[4px] border border-border-default bg-surface-1 px-2 py-0.5 font-mono text-[10.5px] font-medium text-brand-forest hover:bg-surface-hover"
                    >
                      {task.id}
                    </Link>
                  ))}
                </div>
              )}

              <div className="mt-3.5 flex flex-wrap items-center gap-2 border-t border-border-default/70 pt-3">
                <button
                  type="button"
                  onClick={() => onSelectMember(member)}
                  className="inline-flex h-8 flex-1 items-center justify-center rounded-[6px] border border-border-interactive bg-surface-1 px-3 font-mono text-[11px] font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                >
                  Inspect Member
                </button>
                {isInvited && (
                  <button
                    type="button"
                    onClick={() => onResendInvite(member)}
                    className="inline-flex h-8 items-center justify-center rounded-[6px] border border-warning-border/45 bg-surface-1 px-3 font-mono text-[11px] font-medium text-warning transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                  >
                    Resend Invite
                  </button>
                )}
              </div>
            </article>
          );
        })}
      </div>
    </div>
  );
}
