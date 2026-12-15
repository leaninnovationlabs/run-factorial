/** The assistant's settings, and a test turn. Under Settings in the side navigation; the chat
 *  itself is the Assistant page. A reader who may use the assistant sets its text size here; the
 *  organization's settings are for those who may configure it. */

import { useCan } from "../api/organizationQueries";
import { AssistantSettings } from "../components/settings/AssistantSettings";
import { TextSizeSetting } from "../components/settings/TextSizeSetting";
import { PageHeader, usePageTitle } from "../components/ui";

export default function SettingsPage() {
  usePageTitle(["Assistant settings"]);
  const canConfigure = useCan("assistant:configure");
  return (
    <div className="space-y-6">
      <PageHeader
        title="Assistant settings"
        bottomBar="The assistant is a chat that can read your projects and tickets and propose changes for you to approve."
      />
      <TextSizeSetting />
      {canConfigure && <AssistantSettings />}
    </div>
  );
}
