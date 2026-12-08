"use client";

import { CopilotChatView } from "@copilotkit/react-core/v2";
import { createContext, useContext, type ComponentProps } from "react";
import { useChatSession } from "./chat-session";

/** Handles "/status", "/alerts", "/logs <svc>", "/backup" without a model call (set by the page). */
export const SlashContext = createContext<((text: string) => boolean) | null>(null);

/** CopilotKit's chat view with the composer draft kept in our session (cleared on New chat). */
function OpsChatViewComponent(props: ComponentProps<typeof CopilotChatView>) {
  const { draft, setDraft } = useChatSession();
  const slash = useContext(SlashContext);
  return <CopilotChatView
    {...props}
    inputValue={draft}
    onInputChange={setDraft}
    onSubmitMessage={(value) => {
      setDraft("");
      if (slash?.(value)) return;
      props.onSubmitMessage?.(value);
    }}
    onSelectSuggestion={(suggestion, index) => {
      setDraft("");
      props.onSelectSuggestion?.(suggestion, index);
    }}
  />;
}

// Keep the compound-component slots expected by CopilotKit's chatView contract.
export const OpsChatView = Object.assign(OpsChatViewComponent, CopilotChatView);
