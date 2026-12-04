import type { SVGProps } from "react";

export interface IconProps extends SVGProps<SVGSVGElement> {
  size?: number;
}

function SvgIcon({ size = 18, className = "", children, ...rest }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={`shrink-0 ${className}`.trim()}
      {...rest}
    >
      {children}
    </svg>
  );
}

export function DashboardIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <rect x="2.75" y="2.75" width="6" height="6" rx="1.25" />
      <rect x="11.25" y="2.75" width="6" height="4.25" rx="1.25" />
      <rect x="2.75" y="11.25" width="6" height="6" rx="1.25" />
      <rect x="11.25" y="9.5" width="6" height="7.75" rx="1.25" />
    </SvgIcon>
  );
}

export function DocumentsIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <path d="M5 2.75h6.75L15.5 6.5v10a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V3.75a1 1 0 0 1 1-1Z" />
      <path d="M11.5 2.75V6.75h4" />
      <path d="M7 10.5h6M7 13.75h4" />
    </SvgIcon>
  );
}

export function TasksIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <rect x="3" y="3.25" width="14" height="13.5" rx="2" />
      <path d="M6.5 8.5l2 2 4.75-4.5" />
      <path d="M6.5 13.5h7" />
    </SvgIcon>
  );
}

export function RequestsIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <path d="M3.5 4.25h13a1.25 1.25 0 0 1 1.25 1.25v7.25a1.25 1.25 0 0 1-1.25 1.25H8l-3.75 3v-3H3.5a1.25 1.25 0 0 1-1.25-1.25V5.5A1.25 1.25 0 0 1 3.5 4.25Z" />
      <path d="M10 7.75v1.75M10 11.75h.01" />
    </SvgIcon>
  );
}

export function ReviewQueueIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <path d="M10 2.75l6.25 2.5v4.5c0 3.9-2.6 6.7-6.25 7.75-3.65-1.05-6.25-3.85-6.25-7.75v-4.5L10 2.75Z" />
      <path d="M7.25 10.25l1.9 1.9 3.6-3.7" />
    </SvgIcon>
  );
}

export function BookkeepingIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <path d="M4.25 3.25h10.5a1 1 0 0 1 1 1v12.5a.5.5 0 0 1-.5.5H5.25a1.5 1.5 0 0 1-1.5-1.5V4.75a1.5 1.5 0 0 1 1.5-1.5Z" />
      <path d="M3.75 14.5h12" />
      <path d="M7 6.75h5.75M7 9.75h4" />
    </SvgIcon>
  );
}

export function TaxGstIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <path d="M5 2.75h10v14.5l-2-1.25-1.5 1.25-1.5-1.25-1.5 1.25-1.5-1.25-2 1.25V2.75Z" />
      <path d="M7.5 7.25h5M7.5 10.5h3.5M12 10.5l-4.5 0" />
    </SvgIcon>
  );
}

export function ComplianceIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <circle cx="10" cy="10" r="7" />
      <path d="M7.25 10.25l1.9 1.9 3.6-3.8" />
    </SvgIcon>
  );
}

export function ClaimsIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <path d="M4.5 6.5h11a1.5 1.5 0 0 1 1.5 1.5v7.25a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 15.25V8a1.5 1.5 0 0 1 1.5-1.5Z" />
      <path d="M7.5 6.5V4.75a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1V6.5" />
      <path d="M10 9.5v4.25M7.875 11.625h4.25" />
    </SvgIcon>
  );
}

export function HiringIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <circle cx="7.75" cy="7" r="2.5" />
      <path d="M3.25 15.75a4.5 4.5 0 0 1 9 0" />
      <circle cx="14" cy="7.5" r="1.75" />
      <path d="M13.5 12.25a3.5 3.5 0 0 1 3.75 3.5" />
    </SvgIcon>
  );
}

export function SupportIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <path d="M3.75 11.5V9.75a6.25 6.25 0 1 1 12.5 0v1.75" />
      <rect x="2.75" y="10.75" width="2.75" height="4.25" rx="1" />
      <rect x="14.5" y="10.75" width="2.75" height="4.25" rx="1" />
      <path d="M14.5 15v.5a2 2 0 0 1-2 2H10" />
    </SvgIcon>
  );
}

export function AdminOpsIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <path d="M3.5 6.25h13M3.5 13.75h13" />
      <circle cx="7.5" cy="6.25" r="1.75" fill="currentColor" stroke="none" />
      <circle cx="12.5" cy="13.75" r="1.75" fill="currentColor" stroke="none" />
      <path d="M3 10h2.5l1.5-2.5 2 5 1.5-2.5H17" />
    </SvgIcon>
  );
}

export function ProfileIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <circle cx="10" cy="7" r="3" />
      <path d="M4.25 16.5a5.75 5.75 0 0 1 11.5 0" />
    </SvgIcon>
  );
}

export function SettingsIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <circle cx="10" cy="10" r="2.5" />
      <path d="M10 3.25v1.5M10 15.25v1.5M3.25 10h1.5M15.25 10h1.5M5.2 5.2l1.1 1.1M13.7 13.7l1.1 1.1M14.8 5.2l-1.1 1.1M6.3 13.7l-1.1 1.1" />
    </SvgIcon>
  );
}

export function SidebarPinIcon({
  pinned = false,
  ...props
}: IconProps & { pinned?: boolean }) {
  return (
    <SvgIcon {...props}>
      <rect x="2.75" y="3.25" width="14.5" height="13.5" rx="2" />
      <path d="M7.5 3.25v13.5" />
      {pinned ? (
        <path d="M13 8.25L10.75 10 13 11.75" />
      ) : (
        <path d="M11 8.25L13.25 10 11 11.75" />
      )}
    </SvgIcon>
  );
}

export function SearchIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <circle cx="8.75" cy="8.75" r="5" />
      <path d="M12.5 12.5l4.25 4.25" />
    </SvgIcon>
  );
}

export function PlusUploadIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <path d="M10 4.5v11M4.5 10h11" />
    </SvgIcon>
  );
}

export function MenuIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <path d="M3.5 5.5h13M3.5 10h13M3.5 14.5h13" />
    </SvgIcon>
  );
}

export function CloseIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <path d="M5 5l10 10M15 5L5 15" />
    </SvgIcon>
  );
}

export function ArrowRightIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <path d="M4.5 10h11M11.25 5.75L15.5 10l-4.25 4.25" />
    </SvgIcon>
  );
}

export function AlertCircleIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <circle cx="10" cy="10" r="7" />
      <path d="M10 6.5v4.25M10 13.5h.01" />
    </SvgIcon>
  );
}

export function ClockStatusIcon(props: IconProps) {
  return (
    <SvgIcon {...props}>
      <circle cx="10" cy="10" r="7" />
      <path d="M10 6v4l2.75 1.75" />
    </SvgIcon>
  );
}

export function FeatureNavIcon({
  id,
  size = 18,
  className = "",
}: {
  id: string;
  size?: number;
  className?: string;
}) {
  switch (id) {
    case "dashboard":
      return <DashboardIcon size={size} className={className} />;
    case "documents":
      return <DocumentsIcon size={size} className={className} />;
    case "tasks":
      return <TasksIcon size={size} className={className} />;
    case "requests":
      return <RequestsIcon size={size} className={className} />;
    case "reviews":
      return <ReviewQueueIcon size={size} className={className} />;
    case "bookkeeping":
      return <BookkeepingIcon size={size} className={className} />;
    case "tax":
      return <TaxGstIcon size={size} className={className} />;
    case "compliance":
      return <ComplianceIcon size={size} className={className} />;
    case "claims":
      return <ClaimsIcon size={size} className={className} />;
    case "hiring":
      return <HiringIcon size={size} className={className} />;
    case "support":
      return <SupportIcon size={size} className={className} />;
    case "admin":
      return <AdminOpsIcon size={size} className={className} />;
    default:
      return <DashboardIcon size={size} className={className} />;
  }
}
