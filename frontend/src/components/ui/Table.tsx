import type { ReactNode } from "react";

export interface TableColumn<T> {
  key: string;
  header: string;
  align?: "left" | "right";
  className?: string;
  render: (row: T) => ReactNode;
}

export interface TableProps<T> {
  columns: readonly TableColumn<T>[];
  rows: readonly T[];
  getRowKey: (row: T) => string;
  emptyMessage?: string;
  onRowClick?: (row: T) => void;
  ariaLabel?: string;
  className?: string;
}

export function Table<T>({
  columns,
  rows,
  getRowKey,
  emptyMessage = "No records found.",
  onRowClick,
  ariaLabel,
  className = "",
}: TableProps<T>) {
  if (rows.length === 0) {
    return (
      <div className="rounded-[var(--radius-panel)] border border-dashed border-border-default bg-surface-1 px-4 py-8 text-center text-xs text-text-secondary">
        {emptyMessage}
      </div>
    );
  }

  return (
    <div
      className={`w-full overflow-x-auto rounded-[var(--radius-panel)] border border-border-default bg-surface-elevated shadow-[var(--shadow-control)] ${className}`.trim()}
    >
      <table
        aria-label={ariaLabel}
        className="w-full min-w-[640px] border-collapse text-left text-[13px]"
      >
        <thead>
          <tr className="border-b border-border-default bg-surface-2/80">
            {columns.map((col) => (
              <th
                key={col.key}
                scope="col"
                className={`px-3.5 py-2.5 font-mono text-[10.5px] font-semibold uppercase tracking-[0.06em] text-text-metadata ${
                  col.align === "right" ? "text-right" : "text-left"
                } ${col.className ?? ""}`.trim()}
              >
                {col.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-border-default/80">
          {rows.map((row) => {
            const key = getRowKey(row);
            return (
              <tr
                key={key}
                onClick={onRowClick ? () => onRowClick(row) : undefined}
                tabIndex={onRowClick ? 0 : undefined}
                onKeyDown={
                  onRowClick
                    ? (event) => {
                        if (event.key === "Enter" || event.key === " ") {
                          event.preventDefault();
                          onRowClick(row);
                        }
                      }
                    : undefined
                }
                className={`transition-colors ${
                  onRowClick
                    ? "cursor-pointer hover:bg-surface-hover/65 focus-visible:bg-surface-hover/65 focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring"
                    : "hover:bg-surface-1"
                }`}
              >
                {columns.map((col) => (
                  <td
                    key={col.key}
                    className={`px-3.5 py-2.5 align-middle text-text-primary ${
                      col.align === "right" ? "text-right" : "text-left"
                    } ${col.className ?? ""}`.trim()}
                  >
                    {col.render(row)}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
