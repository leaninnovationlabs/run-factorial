import { str } from "../details";
import { fact, gitlabSummary, type Handler, trackerUpdate, webhookSummary } from "./shared";

const webhookReceived: Handler = (d, { label }) => {
  return fact(
    str(d.gitlab_event) ? "GitLab update" : (trackerUpdate(d) ?? label),
    webhookSummary(d) ?? gitlabSummary(d),
    "neutral",
    false,
  );
};

export const FORGE_FACTS: Record<string, Handler> = {
  webhook_received: webhookReceived,
};
