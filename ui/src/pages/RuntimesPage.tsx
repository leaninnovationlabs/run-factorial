/**
 * The Runtimes page: the operator-owned substrates a repo's `process.yaml` may name by slug.
 *
 * One full-width list, each row a link to its own page, because a runtime is a thing an
 * operator opens, reads and comes back to, not a row to edit beside a table. The slug is the
 * one column a repo depends on: `process.yaml` writes it after `runtime:`, so it is shown as
 * code, exactly as it must be typed.
 */

import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { useCan } from "../api/organizationQueries";
import { keys, useManagedRuntime, useRuntimes } from "../api/queries";
import type { Runtime } from "../api/types/runtimes";
import {
  credentialState,
  RUNTIME_TYPE_LABELS,
  sandboxLabelOf,
} from "../components/runtimes/runtimes";
import {
  Button,
  Code,
  DataTable,
  EmptyState,
  ErrorMessage,
  IconButton,
  LinkButton,
  Lozenge,
  PageHeader,
  Panel,
  RelativeTime,
  staleSince,
  Tag,
  useCopy,
  usePageTitle,
} from "../components/ui";

const HEAD = [
  { key: "name", content: "Name" },
  { key: "slug", content: "Slug" },
  { key: "type", content: "CLI and authentication" },
  { key: "sandbox", content: "Sandbox" },
  { key: "connected", content: "Connected repositories", align: "end" },
  { key: "credential", content: "Credential" },
  { key: "created", content: "Created" },
] as const;

export function RuntimesPage() {
  const query = useRuntimes();
  usePageTitle(["Runtimes"]);
  const [addError, setAddError] = useState<unknown>(null);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Runtimes"
        actions={
          <>
            <AddManaged onError={setAddError} />
            <LinkButton
              to="/runtimes/new"
              appearance="primary"
              iconBefore="plus"
              data-assist-anchor="runtimes.new"
            >
              Create runtime
            </LinkButton>
          </>
        }
        staleSince={staleSince(query)}
      />

      {addError !== null && (
        <ErrorMessage error={addError} title="Couldn't add Factorial Managed" />
      )}

      {query.error && !query.data ? (
        <ErrorMessage
          error={query.error}
          title="Couldn't load the runtimes"
          onRetry={() => query.refetch()}
        />
      ) : (
        <Panel>
          <DataTable
            label="Runtimes"
            head={[...HEAD]}
            rows={query.data}
            isLoading={query.isPending}
            rowKey={(runtime) => runtime.id}
            rowHref={(runtime) => `/runtimes/${runtime.slug}`}
            emptyView={
              <EmptyState
                header="No runtimes yet"
                description="Create one, then name its slug in a repository's process.yaml."
                primaryAction={
                  <LinkButton to="/runtimes/new" appearance="primary">
                    Create runtime
                  </LinkButton>
                }
              />
            }
            cells={(runtime) => {
              const connected =
                credentialState(runtime.type, runtime.credential_names, runtime.details) ===
                "connected";
              return {
                name: (
                  <Link to={`/runtimes/${runtime.slug}`} className="font-medium hover:underline">
                    {runtime.name}
                  </Link>
                ),
                slug: <Slug slug={runtime.slug} />,
                type: <Tag>{RUNTIME_TYPE_LABELS[runtime.type]}</Tag>,
                sandbox: sandboxLabelOf(runtime),
                connected: runtime.connected_projects,
                credential: (
                  <Lozenge appearance={connected ? "success" : "neutral"}>
                    {connected ? "Connected" : "None"}
                  </Lozenge>
                ),
                created: <RelativeTime iso={runtime.created_at} />,
              };
            }}
          />
        </Panel>
      )}
    </div>
  );
}

/** One click puts back the seeded runtime an org deleted, through its own route so the server
 *  keeps the org's choice to have removed it until this button is pressed. */
function AddManaged({ onError }: { onError: (error: unknown) => void }) {
  const canManage = useCan("runtimes:manage");
  const state = useManagedRuntime({ enabled: canManage });
  const client = useQueryClient();
  const navigate = useNavigate();
  const inFlight = useRef(false);
  const [pending, setPending] = useState(false);
  if (!canManage || !state.data?.offered || state.data.present) return null;

  async function add() {
    if (inFlight.current) return;
    inFlight.current = true;
    setPending(true);
    onError(null);
    try {
      const row = await api.addManagedRuntime();
      client.setQueryData<Runtime[]>(keys.runtimes, (rows) => rows && [...rows, row]);
      void client.invalidateQueries({ queryKey: keys.runtimes });
      void client.invalidateQueries({ queryKey: keys.runtimeManaged });
      navigate(`/runtimes/${row.slug}`);
    } catch (caught) {
      onError(caught);
    } finally {
      inFlight.current = false;
      setPending(false);
    }
  }

  return (
    <Button onClick={add} isLoading={pending}>
      Add Factorial Managed
    </Button>
  );
}

function Slug({ slug }: { slug: string }) {
  const { copied, copy } = useCopy();
  return (
    <span className="inline-flex items-center gap-1">
      <Code>{slug}</Code>
      <IconButton
        icon={copied ? "check" : "copy"}
        label={copied ? "Copied" : `Copy slug ${slug}`}
        spacing="compact"
        onClick={() => copy(slug)}
      />
    </span>
  );
}
