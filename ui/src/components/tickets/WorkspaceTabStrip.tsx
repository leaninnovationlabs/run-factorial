import type { ReactNode } from "react";
import { ROLE_DOT, type Role } from "../../status";
import { cx, Icon, IconButton, Pressable, panelId, TabList, Tabs, Tooltip, tabId } from "../ui";
import { docName, docOf, type TabId } from "./workspaceTabs";

/**
 * The centre's tabs: the Ticket tab, pinned first and never closed, then a tab per opened step and
 * per opened doc. The arrow keys move between them (`TabList`); each tab's close button is a stop
 * of its own beside it. The switch at the far end shows or hides the side panel.
 */
export function WorkspaceTabStrip({
  id,
  open,
  selected,
  stepRole,
  onSelect,
  onClose,
  panel,
}: {
  /** Names the tabs and the panel they show (`tabId`, `panelId`). */
  id: string;
  open: TabId[];
  selected: TabId | null;
  /** The dot of a step's tab: its latest attempt's status. */
  stepRole: (step: string) => Role;
  onSelect: (id: TabId) => void;
  onClose: (id: TabId) => void;
  panel: { shown: boolean; label: string; onToggle: () => void };
}) {
  return (
    <div className="flex shrink-0 items-stretch bg-surface-sunken">
      <div className="min-w-0 flex-1 overflow-x-auto">
        <Tabs id={id} selected={selected ?? ""} onChange={(value) => onSelect(value as TabId)}>
          <TabList label="Open tabs">
            <TabFace
              id={id}
              value="ticket"
              selected={selected}
              // With no tab selected the strip still needs one stop for the keyboard.
              reachable={selected === null}
              tooltip="Ticket details · pinned"
              onSelect={onSelect}
              className="sticky left-0 z-card ml-2"
            >
              <Icon glyph="pin" size="small" className="text-icon-subtle" />
              <span className="font-semibold">Ticket</span>
            </TabFace>
            {open.map((tab) => {
              const doc = docOf(tab);
              const step = tab.slice("step:".length);
              return (
                <TabFace
                  key={tab}
                  id={id}
                  value={tab}
                  selected={selected}
                  tooltip={doc?.path}
                  onSelect={onSelect}
                  onClose={onClose}
                >
                  {doc ? (
                    <>
                      <Icon glyph="file" size="small" className="text-icon-subtle" />
                      <span>{docName(doc.path)}</span>
                    </>
                  ) : (
                    <>
                      <span
                        aria-hidden
                        className={cx("size-1.5 shrink-0 rounded-full", ROLE_DOT[stepRole(step)])}
                      />
                      <span className="font-mono">{step}</span>
                    </>
                  )}
                </TabFace>
              );
            })}
          </TabList>
        </Tabs>
      </div>
      <div className="flex shrink-0 items-center border-b border-default px-2">
        <IconButton
          icon="side-panel"
          label={panel.label}
          spacing="compact"
          isSelected={panel.shown}
          onClick={panel.onToggle}
        />
      </div>
    </div>
  );
}

function TabFace({
  id,
  value,
  selected,
  reachable = false,
  tooltip,
  onSelect,
  onClose,
  className,
  children,
}: {
  id: string;
  value: TabId;
  selected: TabId | null;
  reachable?: boolean;
  tooltip?: string;
  onSelect: (id: TabId) => void;
  onClose?: (id: TabId) => void;
  className?: string;
  children: ReactNode;
}) {
  const isActive = value === selected;
  const face = (
    <Pressable
      appearance="subtle"
      role="tab"
      id={tabId(id, value)}
      data-value={value}
      aria-selected={isActive}
      // Only the shown panel exists, and a reference to one that does not is a broken one.
      aria-controls={isActive ? panelId(id, value) : undefined}
      tabIndex={isActive || reachable ? 0 : -1}
      onClick={() => onSelect(value)}
      className={cx(
        "focus-inset flex h-full items-center gap-1.5 rounded-t-md pl-3 text-body-sm whitespace-nowrap",
        onClose ? "pr-1" : "pr-3",
        !isActive && "text-subtle",
      )}
    >
      {children}
    </Pressable>
  );
  return (
    <div
      className={cx(
        "relative mt-1 flex h-9 shrink-0 items-center overflow-hidden rounded-t-md border border-b-0 transition-colors",
        // The open tab carries a bar along its top, as the editor's open file does.
        "before:absolute before:inset-x-0 before:top-0 before:border-t-2 before:border-selected before:transition before:duration-200 before:ease-out-bold motion-reduce:before:transition-none",
        isActive
          ? "-mb-px border-default bg-surface before:scale-x-100"
          : "border-transparent bg-surface-sunken before:scale-x-0",
        className,
      )}
    >
      {tooltip ? <Tooltip content={tooltip}>{face}</Tooltip> : face}
      {onClose && (
        <IconButton
          icon="close"
          label="Close tab"
          spacing="compact"
          onClick={() => onClose(value)}
          className="mr-1"
        />
      )}
    </div>
  );
}
