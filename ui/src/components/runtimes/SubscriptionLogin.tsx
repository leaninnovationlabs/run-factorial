/** The codex subscription row. The paste textarea is cleared on the write that succeeds, and
 *  the device code is the only value the page shows: it is not a credential, and it expires
 *  in fifteen minutes. */

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../../api/client";
import {
  keys,
  usePutRuntimeCredential,
  useRuntimeLoginStatus,
  useStartRuntimeLogin,
} from "../../api/queries";
import type { Runtime, RuntimeLogin, RuntimeLoginState } from "../../api/types/runtimes";
import { formatRelative } from "../../format";
import {
  Button,
  Code,
  CopyButton,
  ErrorMessage,
  Form,
  FormFooter,
  Icon,
  SectionMessage,
  showFlag,
  TextArea,
  useDismissible,
} from "../ui";
import { clocks, RemoveCredential, Row, SetLozenge, stored } from "./CredentialRows";
import { SUBSCRIPTION_CREDENTIAL } from "./runtimes";

/**
 * The codex subscription: the device flow first — one click starts `codex login --device-auth`
 * on the host, the URL and the one-time code come back, and the page polls until the login
 * settles — and pasting `auth.json` behind its own button, for a host with no browser at hand.
 * Completion is the API storing the bundle, so the runtime list is invalidated then.
 */
export function SubscriptionRow({ runtime }: { runtime: Runtime }) {
  const start = useStartRuntimeLogin(runtime.id);
  const [login, setLogin] = useState<RuntimeLogin | null>(null);
  const [pasting, setPasting] = useState(false);
  const status = useRuntimeLoginStatus(runtime.id, login?.session_id ?? null);
  const client = useQueryClient();
  // A lost session (the API restarted) must release the button, not pin it on "pending".
  const state = status.error ? "failed" : (status.data?.status ?? (login ? "pending" : null));
  const held = stored(runtime, SUBSCRIPTION_CREDENTIAL);

  useEffect(() => {
    if (state === "complete") client.invalidateQueries({ queryKey: keys.runtimes });
  }, [state, client]);

  // The create page sends `?connect=chatgpt` after making a Codex runtime that signs in with
  // ChatGPT. The ref outlives StrictMode's second effect, so one visit starts one login. The
  // call skips the mutation: StrictMode's remount drops a per-call `mutate` callback and leaves
  // the observer pending, so the code never showed and the button spun for good.
  const [params, setParams] = useSearchParams();
  const autoStarted = useRef(false);
  const [autoPending, setAutoPending] = useState(false);
  const [autoError, setAutoError] = useState<unknown>(null);
  const connect = params.get("connect") === "chatgpt";
  useEffect(() => {
    if (!connect || autoStarted.current) return;
    autoStarted.current = true;
    if (!held) {
      setAutoPending(true);
      api
        .startRuntimeLogin(runtime.id)
        .then(setLogin, setAutoError)
        .finally(() => setAutoPending(false));
    }
    setParams(
      (next) => {
        next.delete("connect");
        return next;
      },
      { replace: true },
    );
  }, [connect, held, runtime.id, setParams]);

  return (
    <Row
      title="ChatGPT sign-in"
      status={<SetLozenge set={held !== undefined} />}
      meta={
        <>
          <Code>{SUBSCRIPTION_CREDENTIAL}</Code> ·{" "}
          {held
            ? clocks(held)
            : "Sign in with your ChatGPT subscription. Runs use your plan's limits."}
        </>
      }
      actions={
        <>
          <Button
            appearance={held ? "default" : "primary"}
            spacing="compact"
            isLoading={start.isPending || autoPending || state === "pending"}
            onClick={() => {
              setAutoError(null);
              start.mutate(undefined, { onSuccess: setLogin });
            }}
          >
            {held ? "Reconnect subscription" : "Connect subscription"}
          </Button>
          {!pasting && (
            <Button spacing="compact" onClick={() => setPasting(true)}>
              Paste auth.json
            </Button>
          )}
          {held && <RemoveCredential runtimeId={runtime.id} name={SUBSCRIPTION_CREDENTIAL} />}
        </>
      }
    >
      <ErrorMessage error={start.error ?? autoError ?? status.error} />
      {login && state !== null && (
        <DeviceCode
          login={login}
          state={state}
          detail={
            status.data?.detail ??
            (status.error ? "The sign-in session was lost. Connect again." : null)
          }
        />
      )}
      {pasting && <PasteBundle runtime={runtime} onDone={() => setPasting(false)} />}
    </Row>
  );
}

function DeviceCode({
  login,
  state,
  detail,
}: {
  login: RuntimeLogin;
  state: RuntimeLoginState;
  detail: string | null;
}) {
  // Each Connect starts a new login, so the next one's Connected shows again.
  const [connected, dismiss] = useDismissible(state === "complete" ? login : null);
  if (state === "complete") {
    return connected ? (
      <SectionMessage appearance="success" title="Connected" onDismiss={dismiss} />
    ) : null;
  }
  if (state === "failed") {
    return (
      <SectionMessage appearance="error" title="Sign-in failed" isAlert>
        {detail}
      </SectionMessage>
    );
  }
  if (state === "expired") {
    return (
      <SectionMessage appearance="warning" title="The code expired">
        The sign-in didn't finish in time. Connect again for a new code.
      </SectionMessage>
    );
  }
  return (
    <div className="space-y-2 rounded-md bg-neutral p-4">
      <p className="text-body text-default">
        Open{" "}
        <a
          href={login.verification_url}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-1 underline underline-offset-2"
        >
          {login.verification_url}
          <Icon glyph="link-external" size="small" />
        </a>{" "}
        and enter this code:
      </p>
      <div className="flex items-center gap-3">
        <output className="font-mono text-metric-md tracking-[0.2em] text-default">
          {login.user_code}
        </output>
        <CopyButton value={login.user_code} label="Copy code" />
      </div>
      <p className="text-body-sm text-subtle">
        The code expires {formatRelative(login.expires_at)}. This page updates once you finish
        signing in.
      </p>
    </div>
  );
}

/**
 * `~/.codex/auth.json` from a machine that has signed in. Cleared only on success — a rejected
 * write leaves the text in the box, or the operator fetches it again — and never written back
 * once stored.
 */
function PasteBundle({ runtime, onDone }: { runtime: Runtime; onDone: () => void }) {
  const put = usePutRuntimeCredential(runtime.id);
  const [value, setValue] = useState("");

  return (
    <Form
      validate={() => value.trim() !== ""}
      onSubmit={() =>
        put.mutate(
          { name: SUBSCRIPTION_CREDENTIAL, value },
          {
            onSuccess: () => {
              setValue("");
              onDone();
              showFlag({
                appearance: "success",
                title: "Saved the ChatGPT sign-in",
                description: "Stored encrypted. You can't view it again.",
              });
            },
          },
        )
      }
      className="space-y-2"
    >
      {({ attempted }) => (
        <>
          <TextArea
            id="field-auth-json"
            label="auth.json"
            value={value}
            onChange={(event) => setValue(event.target.value)}
            minimumRows={4}
            spellCheck={false}
            autoComplete="off"
            isMonospaced
            placeholder="The contents of ~/.codex/auth.json from a signed-in machine"
            errorMessage={
              attempted && value.trim() === "" ? "Paste the file's contents first." : undefined
            }
          />
          <ErrorMessage error={put.error} />
          <FormFooter>
            <Button onClick={onDone}>Cancel</Button>
            <Button type="submit" appearance="primary" isLoading={put.isPending}>
              Save auth.json
            </Button>
          </FormFooter>
        </>
      )}
    </Form>
  );
}
