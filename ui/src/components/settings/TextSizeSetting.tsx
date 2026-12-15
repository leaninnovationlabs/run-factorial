/**
 * The size of the assistant's text, a reader's own choice kept in this browser: it saves as it
 * changes, apart from the organization's settings and their Save.
 */

import { useAssistantIfAny } from "../assistant/AssistantProvider";
import type { TextStep } from "../assistant/frames";
import { Panel, RadioGroup } from "../ui";

const TEXT_SIZES: readonly { value: TextStep; label: string }[] = [
  { value: "small", label: "Small" },
  { value: "default", label: "Default" },
  { value: "large", label: "Large" },
];

export function TextSizeSetting() {
  const assistant = useAssistantIfAny();
  if (!assistant) return null;
  return (
    <Panel title="Text size" subtitle="Yours alone, kept in this browser.">
      <div className="p-4">
        <RadioGroup
          label="Text size"
          name="assistant-text"
          isInline
          options={[...TEXT_SIZES]}
          value={assistant.prefs.text}
          onChange={(value) => assistant.setPrefs({ text: value as TextStep })}
        />
      </div>
    </Panel>
  );
}
