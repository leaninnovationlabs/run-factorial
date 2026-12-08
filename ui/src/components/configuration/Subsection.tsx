import type { ReactNode } from "react";
import type { ReadinessItem } from "../../api/types/config";
import { ROLE_ICON } from "../../status";
import { cx, Icon, ServerText } from "../ui";
import { readinessOf } from "./readiness";

/** One requirement of a page that holds several: its heading, its state on a line of its own
 *  under it, then its body. */
export function Subsection({
  title,
  row,
  children,
}: {
  title: string;
  row?: ReadinessItem | null;
  children: ReactNode;
}) {
  return (
    <section className="space-y-3 p-4">
      <div className="space-y-1">
        <h3 className="text-heading-sm text-default">{title}</h3>
        {row && <RowState row={row} />}
      </div>
      {children}
    </section>
  );
}

/** A row's one-line state under its heading. A row nobody could check reads as information —
 *  "not checked: Factorial cannot reach …" is an explanation, not a defect — and says why when the
 *  server said, since "not checked" alone sends nobody anywhere. */
export function RowState({ row }: { row: ReadinessItem }) {
  const readiness = readinessOf(row.key, row.state);
  const ink = row.state === "unknown" ? ROLE_ICON.information.ink : readiness.ink;
  const glyph = row.state === "unknown" ? ROLE_ICON.information.glyph : readiness.glyph;
  return (
    <p className="flex items-start gap-1.5 text-body-sm text-subtle">
      <Icon glyph={glyph} label={readiness.label} size="small" className={cx("mt-0.5", ink)} />
      <span className="min-w-0">
        <ServerText text={row.state === "unknown" && row.detail ? row.detail : row.summary} />
      </span>
    </p>
  );
}
