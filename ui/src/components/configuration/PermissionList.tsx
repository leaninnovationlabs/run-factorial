/** The permissions a Git credential must grant, each with why Factorial needs it. */

export interface Permission {
  scope: string;
  access: string;
}

const NAMES: Record<string, string> = {
  contents: "Contents",
  issues: "Issues",
  pull_requests: "Pull requests",
  checks: "Checks",
  metadata: "Metadata",
};

export const REASONS: Record<string, string> = {
  contents: "Push branches and read files.",
  issues: "Labels and comments on tickets.",
  pull_requests: "Open and merge pull requests.",
  checks: "Read CI results.",
  metadata: "Required by GitHub.",
  api: "Issues, merge requests, labels and comments.",
  read_repository: "Read files and branches.",
  write_repository: "Push branches.",
};

export function PermissionList({
  heading,
  permissions,
}: {
  heading?: string;
  permissions: readonly Permission[];
}) {
  if (permissions.length === 0) return null;
  return (
    <div data-permissions className="text-body-sm">
      {heading && <h4 className="font-medium text-default">{heading}</h4>}
      <ul className="text-subtle">
        {permissions.map(({ scope, access }) => (
          <li key={scope}>
            <span className="font-medium text-default">{NAMES[scope] ?? scope}</span>
            {access ? `: ${access}. ` : ": "}
            {REASONS[scope] ?? ""}
          </li>
        ))}
      </ul>
    </div>
  );
}
