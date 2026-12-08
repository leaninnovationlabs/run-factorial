import type { ReactNode } from "react";
import type { ProjectDetail } from "../../api/types/projects";
import { formatRelative, NO_VALUE, shortSha } from "../../format";
import { Fact, FlowFacts, isProcessConfigLike } from "../flow";
import { Button, ErrorMessage, Icon, Lozenge, Tab, TabList, TabPanel, Tabs, Tooltip } from "../ui";
import { agentsFromQuery } from "./AgentCards";
import { LaneView } from "./LaneView";
import type { useProcessSection } from "./useProcessSection";

/** One tab per lane, each panel the lane's graph, agents, skills and MCP servers. */
export function LaneTabs({
  project,
  processKey,
  notConnected,
  notices,
  s,
}: {
  project: ProjectDetail;
  processKey: string;
  notConnected: boolean;
  /** The branch's trouble and the last sync's word, built once by the section. */
  notices: ReactNode;
  s: ReturnType<typeof useProcessSection>;
}) {
  const {
    setProcess,
    selectNode,
    graphContent,
    agents,
    selectedNode,
    canManage,
    editBlocked,
    setFileToOpen,
    setEditingKey,
    setEditing,
    shown,
    lane,
    setDefault,
  } = s;
  return (
    <Tabs
      id="process-lanes"
      selected={processKey}
      onChange={(key) => {
        setProcess(key);
        selectNode(null);
      }}
    >
      {/* A project may run any number of lanes: past the width, the row scrolls rather
      than wrapping or squeezing a name. */}
      <div className="overflow-x-auto px-4 pt-2 [&_[role=tab]]:shrink-0 [&_[role=tab]]:whitespace-nowrap">
        <TabList label="Processes">
          {project.processes.map((entry) => (
            <Tab key={entry.process_key} value={entry.process_key}>
              <Icon glyph="lane" />
              {entry.process_key}
              {entry.is_default && <Lozenge isQuiet>default</Lozenge>}
            </Tab>
          ))}
        </TabList>
      </div>
      {/* Everything about the lane — its graph, agents, skills and MCP servers — under its tab.
      Each part rules itself off below; the panel's edge is the last one's. */}
      <TabPanel value={processKey} flush className="[&>:last-child]:border-b-0">
        {notices}
        {graphContent && isProcessConfigLike(graphContent) && (
          <LaneView
            config={graphContent}
            agents={agentsFromQuery(agents)}
            selectedId={selectedNode}
            onSelect={selectNode}
            onOpenTool={
              notConnected || (canManage && editBlocked)
                ? undefined
                : (path) => {
                    setFileToOpen(path);
                    setEditingKey(processKey);
                    setEditing(true);
                  }
            }
            caption={
              <FlowFacts>
                <Fact term="commit" value={shown ? shortSha(shown.source_commit_sha) : NO_VALUE} />
                {shown?.adopted_by && <Fact term="adopted by" value={shown.adopted_by} />}
              </FlowFacts>
            }
            // Where this config CAME FROM, in the bottom corner: a different question from
            // the caption's "what is this", and one the reader consults rather than reads.
            footerStart={
              <FlowFacts>
                <Fact term="ref" value={shown?.source_ref ?? "default branch"} />
                <Fact term="synced" value={shown ? formatRelative(shown.activated_at) : NO_VALUE} />
              </FlowFacts>
            }
            // Promoting a lane acts on the one being drawn, so the control belongs on the
            // stage that draws it, opposite the facts.
            footerEnd={
              canManage && !lane?.is_default ? (
                <Tooltip content="Issues with no process label use this process" describes>
                  <Button
                    spacing="compact"
                    isLoading={setDefault.isPending}
                    onClick={() => setDefault.mutate(processKey)}
                  >
                    Set as default
                  </Button>
                </Tooltip>
              ) : null
            }
          />
        )}
        <ErrorMessage error={setDefault.error} className="mx-4 my-3" />
      </TabPanel>
    </Tabs>
  );
}
