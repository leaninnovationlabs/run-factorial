/**
 * What a runtime needs before it can run, one row each: the model provider's key, token or
 * subscription, and on an E2B runtime its E2B team — the team's key and the template built in
 * it. Every row reads the same way: what it is, whether it is set, and the one way to set it.
 * A missing row opens its form; a set one keeps it behind Replace. The row parts are in
 * `CredentialRows.tsx`, the template row in `TemplateRows.tsx` and the codex subscription row in
 * `SubscriptionLogin.tsx`.
 *
 * Nothing here can show a credential. `Runtime.credentials` is names and clocks only, the key
 * field is uncontrolled so no value of it is ever in the markup, and it is cleared on the write
 * that succeeds. Test credential shows only the API's fixed sentences, never a vendor's own
 * answer.
 */

import { type ReactNode, useState } from "react";
import { Link } from "react-router-dom";
import { useOrganizationDetail } from "../../api/organizationQueries";
import {
  usePutRuntimeCredential,
  useRuntimeOptions,
  useTestRuntimeCredential,
  useUpdateRuntime,
} from "../../api/queries";
import type { CredentialTest, Runtime } from "../../api/types/runtimes";
import { NO_VALUE } from "../../format";
import {
  Button,
  Code,
  ConfirmDialog,
  ErrorDetails,
  ErrorMessage,
  Form,
  FormFooter,
  Lozenge,
  RelativeTime,
  SectionMessage,
  showFlag,
  TextField,
} from "../ui";
import {
  clocks,
  Group,
  Outcome,
  RemoveCredential,
  Row,
  SetLozenge,
  stored,
} from "./CredentialRows";
import { hoursLead, managedKeyMeta, offerKey, runCount } from "./runtimeChoice";
import {
  type CredentialForm as CredentialCopy,
  credentialFormFor,
  credentialNameFor,
  E2B_CREDENTIAL,
  E2B_KEY_FORM,
  isolationOf,
  RUNTIME_TYPE_LABELS,
  requiresStoredCredential,
  typeAvailable,
} from "./runtimes";
import { SubscriptionRow } from "./SubscriptionLogin";
import { TemplateRow } from "./TemplateRows";

/** What an own-key runtime's group offers: a move to the Factorial Managed Key, when the
 *  deployment covers its offer and its organization may use the key. */
function useManagedOffer(runtime: Runtime): {
  covered: boolean;
  limit: number | null;
  hours: number | null;
} {
  const options = useRuntimeOptions();
  const organization = useOrganizationDetail().data;
  const limit = organization?.managed_sandbox_limit ?? null;
  const covered =
    options.data?.managed_sandbox.includes(offerKey(runtime.type, "e2b")) === true &&
    limit !== null &&
    limit > 0;
  return { covered, limit, hours: organization?.managed_weekly_hours ?? null };
}

export function Credentials({ runtime }: { runtime: Runtime }) {
  const e2b = isolationOf(runtime.details) === "e2b";
  const managed = e2b && runtime.sandbox_key === "managed";
  const offer = useManagedOffer(runtime);
  const read = new Set([
    credentialNameFor(runtime.type),
    ...(e2b && !managed ? [E2B_CREDENTIAL] : []),
  ]);
  const unread = runtime.credentials.filter((credential) => !read.has(credential.name));
  const copy = credentialFormFor(runtime.type);

  return (
    <div className="space-y-5 p-4">
      <Group title="Model provider">
        {!typeAvailable(runtime.type) ? (
          <li className="px-3 py-3">
            <SectionMessage appearance="information" title="Not available yet">
              {`${RUNTIME_TYPE_LABELS[runtime.type]} sign-in isn't available yet.`}
            </SectionMessage>
          </li>
        ) : !requiresStoredCredential(runtime.type) ? (
          <HostRoleRow />
        ) : copy ? (
          <>
            {runtime.details.model_key === "managed" ? (
              <ManagedModelRows runtime={runtime} copy={copy} />
            ) : (
              <>
                <SecretRow runtime={runtime} name={credentialNameFor(runtime.type)} copy={copy} />
                {runtime.type === "claude_api" && <ClaudeKeyRow runtime={runtime} />}
              </>
            )}
          </>
        ) : (
          <SubscriptionRow runtime={runtime} />
        )}
      </Group>

      {e2b && (
        <Group
          title="Cloud sandbox"
          note={
            managed
              ? "Sandboxes run in Factorial's sandbox account, from a template Factorial provides."
              : "Sandboxes run in the team this key belongs to, from a template built in that team."
          }
        >
          {managed ? (
            <>
              <ManagedKeyRow runtime={runtime} limit={offer.limit} hours={offer.hours} />
              <ManagedTemplateRow runtime={runtime} />
            </>
          ) : (
            <>
              <SecretRow
                runtime={runtime}
                name={E2B_CREDENTIAL}
                copy={E2B_KEY_FORM}
                id="field-credential-e2b"
                extra={
                  offer.covered &&
                  offer.limit !== null && (
                    <UseManagedKey runtime={runtime} limit={offer.limit} hours={offer.hours} />
                  )
                }
              />
              <TemplateRow runtime={runtime} />
            </>
          )}
        </Group>
      )}

      <Group title="Check">
        {/* Keyed on the stored clocks: a result speaks for the credentials it was sent, so a
            replaced or removed one starts the row afresh. */}
        <CheckRow
          key={[...read].map((name) => stored(runtime, name)?.updated_at ?? "").join(" ")}
          runtime={runtime}
          e2b={e2b}
        />
      </Group>

      {unread.length > 0 && (
        <Group
          title="Unused credentials"
          note="Saved for a sign-in or sandbox this runtime no longer uses. You can remove them."
        >
          {unread.map((credential) => (
            <Row
              key={credential.name}
              title={<Code>{credential.name}</Code>}
              meta={clocks(credential)}
              actions={<RemoveCredential runtimeId={runtime.id} name={credential.name} />}
            />
          ))}
        </Group>
      )}
    </div>
  );
}

/** On the managed key the runtime needs no key of its own, so its key row stays hidden until
 *  asked for; the move off the managed key still waits for a stored key. */
function ManagedModelRows({ runtime, copy }: { runtime: Runtime; copy: CredentialCopy }) {
  const name = credentialNameFor(runtime.type);
  const held = stored(runtime, name) !== undefined;
  const [revealed, setRevealed] = useState(false);
  return (
    <>
      <ClaudeKeyRow
        runtime={runtime}
        onReveal={held || revealed ? undefined : () => setRevealed(true)}
      />
      {(held || revealed) && (
        <SecretRow
          runtime={runtime}
          name={name}
          copy={copy}
          optional
          onCancel={held ? undefined : () => setRevealed(false)}
        />
      )}
    </>
  );
}

/** The deployment's Claude key in place of the runtime's own (decision 105). The key is never
 *  shown; only which one the runs use. `onReveal`, while no own key is stored, opens its form. */
function ClaudeKeyRow({ runtime, onReveal }: { runtime: Runtime; onReveal?: () => void }) {
  const offered = useRuntimeOptions().data?.managed_model === true;
  const update = useUpdateRuntime(runtime.id);
  const inUse = runtime.details.model_key === "managed";
  if (!inUse && !offered) return null;
  const to = inUse ? "own" : "managed";
  const ownKeyMissing = inUse && stored(runtime, credentialNameFor(runtime.type)) === undefined;
  return (
    <Row
      title="Factorial Managed Key"
      status={inUse ? <Lozenge appearance="success">In use</Lozenge> : undefined}
      meta={
        inUse
          ? "Runs use the Factorial Managed Key, with a monthly model credit."
          : "Use the Factorial Managed Key, with a monthly model credit, in place of this key."
      }
      actions={
        onReveal ? (
          <Button appearance="link" spacing="compact" onClick={onReveal}>
            Use your own key
          </Button>
        ) : (
          <Button
            appearance={inUse ? "link" : undefined}
            spacing="compact"
            isLoading={update.isPending}
            disabledReason={ownKeyMissing ? "Store your own key below first." : undefined}
            onClick={() => update.mutate({ details: { ...runtime.details, model_key: to } })}
          >
            {inUse ? "Use your own key" : "Use the Factorial Managed Key"}
          </Button>
        )
      }
    >
      {update.error && <ErrorMessage error={update.error} title="Couldn't change the key" />}
    </Row>
  );
}

function HostRoleRow() {
  return (
    <Row
      title="Host AWS role"
      status={<Lozenge appearance="success">Connected</Lozenge>}
      meta="No key to store."
    />
  );
}

/** Proves the stored credential now, and says when a run last found it refused. A codex
 *  subscription is only read for its expiry: the API will not refresh a login to test it. */
function CheckRow({ runtime, e2b }: { runtime: Runtime; e2b: boolean }) {
  const test = useTestRuntimeCredential(runtime.id);
  const failure = runtime.last_auth_failure;
  const how =
    runtime.type === "codex_subscription"
      ? "A local check. It reads when the stored sign-in expires and doesn't contact OpenAI."
      : runtime.type === "codex_bedrock"
        ? "Gets a short-lived Bedrock token from the host's AWS role and calls the configured model."
        : "One authenticated call to the model provider, which spends no tokens.";
  return (
    <Row
      title="Credential check"
      meta={e2b ? `${how} The sandbox key is checked beside it.` : how}
      actions={
        <Button spacing="compact" isLoading={test.isPending} onClick={() => test.mutate()}>
          Test credential
        </Button>
      }
    >
      {failure && (
        // The API reports only a run whose failure carries the provider's own refusal
        // (`_last_auth_failures`), so the plain line is true of every reason shown here.
        <div className="text-body-sm text-subtle">
          <p>
            Last sign-in failure: the provider rejected the credential (
            <Link to={`/tickets/${failure.ticket_id}`} className="underline underline-offset-2">
              {failure.ticket}
            </Link>
            , <RelativeTime iso={failure.at} />
            ).
          </p>
          <ErrorDetails details={failure.reason} />
        </div>
      )}
      <ErrorMessage error={test.error} />
      {test.data && <TestResult result={test.data} />}
    </Row>
  );
}

function TestResult({ result }: { result: CredentialTest }) {
  return (
    <div className="space-y-2">
      <Outcome title={result.local ? "Local check" : "Model provider"} check={result} />
      {result.e2b && <Outcome title="Cloud sandbox" check={result.e2b} />}
    </div>
  );
}

/** A key or a token: one password field, open while nothing is stored and behind Replace once
 *  something is. A replace never shows what it replaces. */
function SecretRow({
  runtime,
  name,
  copy,
  id = "field-credential",
  extra,
  optional = false,
  onCancel,
}: {
  runtime: Runtime;
  name: string;
  copy: CredentialCopy;
  id?: string;
  /** Runs do not need it: nothing says it is missing. */
  optional?: boolean;
  /** Closes the form while nothing is stored. */
  onCancel?: () => void;
  /** One more action beside the row's own. */
  extra?: ReactNode;
}) {
  const held = stored(runtime, name);
  const [replacing, setReplacing] = useState(false);
  return (
    <Row
      title={copy.label}
      status={<SetLozenge set={held !== undefined} optional={optional} />}
      meta={
        <>
          <Code>{name}</Code> · {held ? clocks(held) : copy.hint}
        </>
      }
      actions={
        (held && !replacing) || extra ? (
          <>
            {held && !replacing && (
              <>
                <Button spacing="compact" onClick={() => setReplacing(true)}>
                  Replace
                </Button>
                <RemoveCredential runtimeId={runtime.id} name={name} />
              </>
            )}
            {extra}
          </>
        ) : undefined
      }
    >
      {(!held || replacing) && (
        <SecretForm
          runtime={runtime}
          name={name}
          copy={copy}
          id={id}
          onCancel={held ? () => setReplacing(false) : onCancel}
          onSaved={() => setReplacing(false)}
        />
      )}
    </Row>
  );
}

/**
 * The input is uncontrolled and read off the form on submit, so the value the operator types
 * is never a prop, never an attribute, never in the markup; the form is reset on the write that
 * succeeds and left alone on one that fails, as `PasteBundle` is.
 */
function SecretForm({
  runtime,
  name,
  copy,
  id,
  onCancel,
  onSaved,
}: {
  runtime: Runtime;
  name: string;
  copy: CredentialCopy;
  id: string;
  onCancel?: () => void;
  onSaved: () => void;
}) {
  const put = usePutRuntimeCredential(runtime.id);
  const [filled, setFilled] = useState(false);
  return (
    <Form
      validate={() => filled}
      onSubmit={(form) => {
        const value = String(new FormData(form).get("credential") ?? "");
        put.mutate(
          { name, value },
          {
            onSuccess: () => {
              form.reset();
              setFilled(false);
              onSaved();
              showFlag({
                appearance: "success",
                title: `Saved ${copy.label}`,
                description: "Stored encrypted. You can't view it again.",
              });
            },
          },
        );
      }}
      className="space-y-2"
    >
      {({ attempted }) => (
        <>
          <TextField
            id={id}
            name="credential"
            label={onCancel ? `New ${copy.label}` : copy.label}
            labelHidden
            type="password"
            autoComplete="off"
            spellCheck={false}
            placeholder={copy.placeholder}
            onChange={(event) => setFilled(event.target.value !== "")}
            onKeyDown={(event) => {
              if (event.key === "Escape" && onCancel) {
                event.preventDefault();
                onCancel();
              }
            }}
            errorMessage={attempted && !filled ? `Paste the ${copy.noun} to save it.` : undefined}
          />
          <ErrorMessage error={put.error} />
          <FormFooter>
            {onCancel && <Button onClick={onCancel}>Cancel</Button>}
            <Button type="submit" appearance="primary" isLoading={put.isPending}>
              {`Save ${copy.noun}`}
            </Button>
          </FormFooter>
        </>
      )}
    </Form>
  );
}

/** A runtime on the Factorial Managed Key holds no key. Storing its own is the move off it: the
 *  API flips the runtime in the same request, so the row reuses the key form. */
function ManagedKeyRow({
  runtime,
  limit,
  hours,
}: {
  runtime: Runtime;
  limit: number | null;
  hours: number | null;
}) {
  const [storing, setStoring] = useState(false);
  return (
    <Row
      title="Sandbox key"
      status={<Lozenge appearance="neutral">Managed</Lozenge>}
      meta={managedKeyMeta(limit, hours)}
      actions={
        !storing && (
          <Button appearance="link" spacing="compact" onClick={() => setStoring(true)}>
            Use your own key
          </Button>
        )
      }
    >
      {runtime.sandbox_gap && (
        <SectionMessage appearance="warning" title="No sandbox can start">
          {runtime.sandbox_gap}
        </SectionMessage>
      )}
      {storing && hours !== null && (
        <p className="text-body-sm text-subtle">
          {"The key can't change while a run on this runtime is live or paused. "}
          {hours > 0
            ? "If a ticket is paused because the hours are used, restart it first, or resume it after Monday, 00:00 UTC, and change the key when it finishes."
            : "If a ticket is paused, restart it first."}
        </p>
      )}
      {storing && (
        <SecretForm
          runtime={runtime}
          name={E2B_CREDENTIAL}
          copy={E2B_KEY_FORM}
          id="field-credential-e2b"
          onCancel={() => setStoring(false)}
          onSaved={() => setStoring(false)}
        />
      )}
    </Row>
  );
}

function ManagedTemplateRow({ runtime }: { runtime: Runtime }) {
  return (
    <Row
      title="Sandbox template"
      meta={runtime.template ? <Code>{runtime.template}</Code> : NO_VALUE}
    />
  );
}

/** A PATCH replaces `details`, and the API refuses a template on this move, so every other key
 *  the runtime holds is sent back. */
function managedDetails(details: Record<string, unknown>): Record<string, unknown> {
  const { template: _template, ...kept } = details;
  return { ...kept, isolation: "e2b", sandbox_key: "managed" };
}

function UseManagedKey({
  runtime,
  limit,
  hours,
}: {
  runtime: Runtime;
  limit: number;
  hours: number | null;
}) {
  const update = useUpdateRuntime(runtime.id);
  const [confirming, setConfirming] = useState(false);
  return (
    <>
      <Button spacing="compact" onClick={() => setConfirming(true)}>
        Use the Factorial Managed Key
      </Button>
      {confirming && (
        <ConfirmDialog
          title="Use the Factorial Managed Key?"
          consequence={`The runtime's own sandbox key and its template are removed. Sandboxes then run in Factorial's sandbox account, ${hoursLead(hours)}up to ${runCount(limit)} at a time for this organization.`}
          confirmLabel="Use the managed key"
          isPending={update.isPending}
          error={update.error}
          onCancel={() => {
            update.reset();
            setConfirming(false);
          }}
          onConfirm={() =>
            update.mutate(
              { details: managedDetails(runtime.details) },
              { onSuccess: () => setConfirming(false) },
            )
          }
        />
      )}
    </>
  );
}
