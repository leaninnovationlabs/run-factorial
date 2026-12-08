import { useState } from "react";
import { useCan } from "../../api/organizationQueries";
import { useUpdateProject } from "../../api/queries";
import type { ProjectDetail } from "../../api/types/projects";
import { Button, ErrorMessage, Form, FormFooter, TextArea, TextField } from "../ui";
import { FIELD_WIDTH } from "./RowMessage";

/** The project's name and description. */
export function ProjectDetailsBody({ project }: { project: ProjectDetail }) {
  const update = useUpdateProject(project.id);
  const canManage = useCan("projects:manage");
  const [name, setName] = useState(project.name);
  const [description, setDescription] = useState(project.description ?? "");
  const nameProblem = name.trim() === "" ? "A project needs a name." : null;
  const changes = {
    ...(name.trim() !== project.name && { name: name.trim() }),
    // Empty clears it rather than storing "", so the list renders no subtitle at all.
    ...(description.trim() !== (project.description ?? "") && {
      description: description.trim() || null,
    }),
  };
  const changed = Object.keys(changes).length > 0;

  return (
    <Form
      onSubmit={() => canManage && update.mutate(changes)}
      validate={() => !nameProblem}
      className="space-y-4 p-4"
    >
      {({ attempted }) => (
        <>
          <div className={FIELD_WIDTH.name}>
            <TextField
              label="Name"
              isRequired
              readOnly={!canManage}
              value={name}
              onChange={(event) => setName(event.target.value)}
              errorMessage={attempted ? (nameProblem ?? undefined) : undefined}
            />
          </div>
          <div className={FIELD_WIDTH.prose}>
            <TextArea
              label="Description"
              readOnly={!canManage}
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder={canManage ? "What this project builds, for whom" : undefined}
            />
          </div>
          {canManage && (
            <>
              <ErrorMessage error={update.error} title="Couldn't save the details" />
              <FormFooter>
                <Button
                  type="submit"
                  appearance="primary"
                  isDisabled={!changed}
                  isLoading={update.isPending}
                >
                  Save details
                </Button>
              </FormFooter>
            </>
          )}
        </>
      )}
    </Form>
  );
}
