import { type ReactNode, useState } from "react";
import { useDeleteRuntimeCredential } from "../../api/queries";
import type { CredentialCheck, Runtime, RuntimeCredential } from "../../api/types/runtimes";
import { formatRelative } from "../../format";
import { Button, ConfirmDialog, Lozenge, SectionMessage, showFlag } from "../ui";

/** A heading and the rows it owns, boxed together so a row can only be read as part of it. */
export function Group({
  title,
  note,
  children,
}: {
  title: string;
  note?: string;
  children: ReactNode;
}) {
  return (
    <section className="space-y-2">
      <div>
        <h3 className="text-body-sm font-semibold text-subtle">{title}</h3>
        {note && <p className="text-body-sm text-subtlest">{note}</p>}
      </div>
      <ul className="divide-y divide-default rounded-md border border-default">{children}</ul>
    </section>
  );
}

/** The one shape every row takes: what it is and whether it is set, the facts under it, its
 *  actions on the right, and its form (when open) below. */
export function Row({
  title,
  status,
  meta,
  actions,
  children,
}: {
  title: ReactNode;
  status?: ReactNode;
  meta: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <li className="space-y-3 px-3 py-3">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="min-w-0 space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-body font-medium text-default">{title}</span>
            {status}
          </div>
          <p className="text-body-sm text-subtle">{meta}</p>
        </div>
        {actions && <div className="flex shrink-0 items-center gap-1">{actions}</div>}
      </div>
      {children}
    </li>
  );
}

export function Outcome({ title, check }: { title: string; check: CredentialCheck }) {
  return (
    <SectionMessage appearance={check.ok ? "success" : "error"} title={title}>
      {check.detail}
    </SectionMessage>
  );
}

export function SetLozenge({ set, optional = false }: { set: boolean; optional?: boolean }) {
  if (set) return <Lozenge appearance="success">Stored</Lozenge>;
  return optional ? null : <Lozenge appearance="warning">Needed to run</Lozenge>;
}

export function clocks(credential: RuntimeCredential): string {
  const replaced = credential.updated_at !== credential.created_at;
  return `stored ${formatRelative(credential.created_at)}${
    replaced ? ` · updated ${formatRelative(credential.updated_at)}` : ""
  }`;
}

export function stored(runtime: Runtime, name: string): RuntimeCredential | undefined {
  return runtime.credentials.find((credential) => credential.name === name);
}

export function RemoveCredential({ runtimeId, name }: { runtimeId: number; name: string }) {
  const remove = useDeleteRuntimeCredential(runtimeId);
  const [confirming, setConfirming] = useState(false);
  return (
    <>
      <Button spacing="compact" onClick={() => setConfirming(true)}>
        Remove
      </Button>
      {confirming && (
        <ConfirmDialog
          title={`Remove ${name}?`}
          consequence="You can't undo this. Runs on this runtime can't start until you save it again."
          confirmLabel="Remove credential"
          isPending={remove.isPending}
          error={remove.error}
          onCancel={() => {
            remove.reset();
            setConfirming(false);
          }}
          onConfirm={() =>
            remove.mutate(name, {
              onSuccess: () => {
                setConfirming(false);
                showFlag({ appearance: "success", title: `Removed ${name}` });
              },
            })
          }
        />
      )}
    </>
  );
}
