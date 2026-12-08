/**
 * The connection of a ticket source that is not the code host, drawn from what the tracker
 * states (`GET /api/trackers`): an input for each of its settings and each of its credentials,
 * and the address its webhook delivers to. Nothing here names a tracker, and every label and
 * help text is the server's, shown as given.
 */

import { useState } from "react";
import { createPortal } from "react-dom";
import { useCan } from "../../api/organizationQueries";
import { usePutTrackerConnection, useTrackerConnection } from "../../api/queries";
import type { SettingFieldOut, TrackerConnectionOut, TrackerOut } from "../../api/types/requests";
import {
  Button,
  CopyButton,
  ErrorMessage,
  Form,
  FormFooter,
  QueryBoundary,
  Select,
  SkeletonRows,
  TextArea,
  TextField,
} from "../ui";
import { FIELD_WIDTH } from "./RowMessage";

/** A webhook secret for a person to paste into the tracker: 32 random bytes, as hex. */
export function generatedSecret(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function TrackerConnectionForm({
  projectId,
  tracker,
  messagesSlot,
}: {
  projectId: number;
  tracker: TrackerOut;
  /** Where the form's messages go: the top of the page. Undefined renders them in place. */
  messagesSlot?: HTMLElement | null;
}) {
  const connection = useTrackerConnection(projectId);
  return (
    <QueryBoundary
      query={connection}
      loading={<SkeletonRows rows={3} />}
      errorTitle={`Couldn't load the ${tracker.name} connection`}
    >
      {(stored) => (
        <ConnectionFields
          key={JSON.stringify(stored.settings)}
          projectId={projectId}
          tracker={tracker}
          stored={stored}
          messagesSlot={messagesSlot}
        />
      )}
    </QueryBoundary>
  );
}

function ConnectionFields({
  projectId,
  tracker,
  stored,
  messagesSlot,
}: {
  projectId: number;
  tracker: TrackerOut;
  stored: TrackerConnectionOut;
  messagesSlot?: HTMLElement | null;
}) {
  const put = usePutTrackerConnection(projectId);
  const canManage = useCan("projects:manage");
  const [settings, setSettings] = useState(() => settingsOf(tracker.fields, stored));
  const blank = () => Object.fromEntries(tracker.credentials.map((name) => [name, ""]));
  const [values, setValues] = useState<Record<string, string>>(blank);
  // A generated secret stays readable until the save, so a person can paste it into the tracker.
  const [generated, setGenerated] = useState<string | null>(null);
  const missing = (field: SettingFieldOut) => field.required && !settings[field.name]?.trim();
  const unset = (name: string) => !values[name]?.trim();
  const messages = (
    <ErrorMessage error={put.error} title={`Couldn't save the ${tracker.name} connection`} />
  );
  return (
    <Form
      onSubmit={() => {
        if (!canManage) return;
        put.mutate(
          { settings: trimmed(settings), values },
          {
            onSuccess: () => {
              setValues(blank());
              setGenerated(null);
            },
          },
        );
      }}
      validate={() => !tracker.fields.some(missing) && !tracker.credentials.some(unset)}
      className="space-y-4"
    >
      {({ attempted }) => (
        <>
          {messagesSlot === undefined
            ? messages
            : messagesSlot && createPortal(messages, messagesSlot)}
          {tracker.fields.map((field) => (
            <SettingInput
              key={field.name}
              field={field}
              value={settings[field.name] ?? ""}
              onChange={(value) => setSettings({ ...settings, [field.name]: value })}
              readOnly={!canManage}
              errorMessage={attempted && missing(field) ? `${field.label} is required.` : undefined}
            />
          ))}
          {tracker.credentials.map((name) => {
            const shown = name === generated;
            return (
              <div key={name}>
                {canManage && (
                  <div className={`flex items-end gap-2 ${FIELD_WIDTH.repository}`}>
                    <div className="min-w-0 flex-1">
                      <TextField
                        label={name}
                        type={shown ? "text" : "password"}
                        autoComplete="new-password"
                        isMonospaced
                        isRequired
                        value={values[name] ?? ""}
                        onChange={(event) => {
                          setValues({ ...values, [name]: event.target.value });
                          if (shown) setGenerated(null);
                        }}
                        errorMessage={attempted && unset(name) ? `${name} is required.` : undefined}
                        helperMessage={
                          stored.stored[name]
                            ? "Stored. A save sends every credential, so type it again to save a change."
                            : undefined
                        }
                      />
                    </div>
                    {name === tracker.webhook_credential && (
                      <Button
                        spacing="default"
                        onClick={() => {
                          setValues({ ...values, [name]: generatedSecret() });
                          setGenerated(name);
                        }}
                      >
                        Generate
                      </Button>
                    )}
                    {shown && (
                      <CopyButton value={values[name] ?? ""} name={name} spacing="default" />
                    )}
                  </div>
                )}
                <p data-stored-state className="pt-1 text-body-sm text-subtle">
                  {name}: {stored.stored[name] ? "Stored" : "Not set"}
                </p>
              </div>
            );
          })}
          {stored.webhook_url && (
            <div className={FIELD_WIDTH.repository}>
              <div className="flex items-end gap-2">
                <div className="min-w-0 flex-1">
                  <TextField label="Webhook URL" readOnly value={stored.webhook_url} isMonospaced />
                </div>
                <CopyButton value={stored.webhook_url} name="Webhook URL" spacing="default" />
              </div>
              <p className="mt-1 text-body-sm text-subtlest">
                Where {tracker.name} delivers this project's webhooks.
              </p>
            </div>
          )}
          {canManage && (
            <FormFooter>
              <Button type="submit" appearance="primary" isLoading={put.isPending}>
                Save connection
              </Button>
            </FormFooter>
          )}
        </>
      )}
    </Form>
  );
}

function SettingInput({
  field,
  value,
  onChange,
  readOnly,
  errorMessage,
}: {
  field: SettingFieldOut;
  value: string;
  onChange: (value: string) => void;
  readOnly: boolean;
  errorMessage?: string;
}) {
  if (field.kind === "choice") {
    return (
      <Select
        label={field.label}
        width="large"
        isRequired={field.required}
        options={field.choices.map((choice) => ({ value: choice, label: choice }))}
        value={value}
        disabled={readOnly}
        onChange={(event) => onChange(event.target.value)}
        helperMessage={field.help}
        errorMessage={errorMessage}
      />
    );
  }
  if (field.kind === "pem") {
    return (
      <TextArea
        label={field.label}
        name={field.name}
        className={FIELD_WIDTH.prose}
        isRequired={field.required}
        isMonospaced
        minimumRows={4}
        placeholder="Paste the PEM, from -----BEGIN CERTIFICATE----- on"
        readOnly={readOnly}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        helperMessage={field.help}
        errorMessage={errorMessage}
      />
    );
  }
  return (
    <TextField
      label={field.label}
      name={field.name}
      type={field.kind === "url" ? "url" : field.kind === "email" ? "email" : "text"}
      className={FIELD_WIDTH.repository}
      isRequired={field.required}
      isMonospaced={field.kind === "url"}
      readOnly={readOnly}
      value={value}
      onChange={(event) => onChange(event.target.value)}
      helperMessage={field.help}
      errorMessage={errorMessage}
    />
  );
}

/** Each field's stored value, else its default, else empty. */
function settingsOf(
  fields: SettingFieldOut[],
  stored: TrackerConnectionOut,
): Record<string, string> {
  return Object.fromEntries(
    fields.map((field) => {
      const value = stored.settings[field.name];
      return [field.name, typeof value === "string" ? value : (field.default ?? "")];
    }),
  );
}

/** The settings as typed, an empty one left out so the tracker applies its own default. */
function trimmed(settings: Record<string, string>): Record<string, string> {
  return Object.fromEntries(
    Object.entries(settings)
      .map(([name, value]) => [name, value.trim()] as const)
      .filter(([, value]) => value !== ""),
  );
}
