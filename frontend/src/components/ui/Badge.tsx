import {
  StatusBadge,
  type BadgeTone,
  type StatusBadgeProps,
  type TaskStatus,
} from "../StatusBadge";

export type BadgeProps = StatusBadgeProps;
export type { BadgeTone, TaskStatus };

export function Badge(props: BadgeProps) {
  return <StatusBadge {...props} />;
}
