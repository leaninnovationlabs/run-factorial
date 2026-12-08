/** The labels the repository must carry, and the way to create them. */

import { useState } from "react";
import { ApiError } from "../../api/http";
import { useProjectLabels } from "../../api/queries";
import type { ProjectDetail } from "../../api/types/projects";
import { Code, EmptyState, ErrorMessage, Icon, SegmentedControl } from "../ui";
import { filterLabels, type LabelFilter, labelCounts } from "./labelFilter";
import { INTRO } from "./RowMessage";

const LABEL_FILTERS: { value: LabelFilter; label: string }[] = [
  { value: "missing", label: "Missing" },
  { value: "present", label: "Present" },
  { value: "all", label: "All" },
];

function isConflict(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409;
}

export function LabelsBody({ project }: { project: ProjectDetail }) {
  const labels = useProjectLabels(project.id);
  const [filter, setFilter] = useState<LabelFilter>("missing");

  const all = labels.data?.labels ?? [];
  const counts = labelCounts(all);
  const shown = filterLabels(all, filter);

  return (
    <div className="space-y-3">
      {labels.data && (
        <>
          <SegmentedControl
            label="Show labels"
            value={filter}
            onChange={setFilter}
            options={LABEL_FILTERS.map((option) => ({ ...option, count: counts[option.value] }))}
          />
          {shown.length === 0 ? (
            <p className={INTRO}>
              {filter === "missing"
                ? "The repository defines every label this project's processes use."
                : "No labels match this filter."}
            </p>
          ) : (
            <ul className="divide-y divide-default rounded-md border border-default">
              {shown.map((label) => (
                <li key={label.name} className="flex items-center gap-2 px-3 py-1.5 text-body">
                  {/* GitHub's own colour for the label, a fact about the repository rather than
                      a colour of this app's. */}
                  <span
                    aria-hidden
                    className="size-2.5 shrink-0 rounded-full"
                    style={{ backgroundColor: `#${label.color}` }}
                  />
                  <Code>{label.name}</Code>
                  <span className="min-w-0 flex-1 truncate text-body-sm text-subtle">
                    {label.description}
                  </span>
                  {label.exists === false && (
                    <Icon
                      glyph="status-warning"
                      label="Missing from the repository"
                      className="text-icon-warning"
                    />
                  )}
                  {label.exists === true && (
                    <Icon
                      glyph="status-success"
                      label="Defined in the repository"
                      className="text-icon-success"
                    />
                  )}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {/* A 409 is the API's answer that no process is synced yet; any other failure is not, and
          says what it is. */}
      {isConflict(labels.error) ? (
        <EmptyState
          headingLevel={3}
          header="No process config yet"
          description="Sync a process to see the labels it uses."
        />
      ) : (
        <ErrorMessage
          error={labels.error}
          title="Couldn't load the labels"
          onRetry={() => labels.refetch()}
        />
      )}
    </div>
  );
}
