"use client";

import { useState, type ComponentProps } from "react";
import { CopilotChatAssistantMessage } from "@copilotkit/react-core/v2";
import { Icon } from "@/components/icons";
import { useSendPrompt } from "@/hooks/use-send-prompt";
import { AnswerMarkdown } from "./answer-markdown";

type Props = ComponentProps<typeof CopilotChatAssistantMessage>;

/** The text of an assistant message (CopilotKit keeps it as a string; tool-only turns have none). */
export function answerText(message: Props["message"]): string {
  const content = (message as { content?: unknown }).content;
  return typeof content === "string" ? content.trim() : "";
}

/**
 * The prompt the Save to KB button sends. The agent then calls kb_save, which stops for the Approve/Decline
 * card like every other change, and writes a draft page to the agent's own `runs` space only.
 */
export function savePrompt(text: string): string {
  const start = text.replace(/\s+/g, " ").slice(0, 90);
  return `Save your answer that starts "${start}${text.length > 90 ? "…" : ""}" to the knowledge base with kb_save: `
    + "use that answer as the body unchanged, a short title, and kind lesson, runbook or note (whichever fits).";
}

type ToolCallLike = { function?: { name?: string } };

/**
 * No Save to KB on model-free slash-command replies (ids start with "slash-") or on the kb_save confirmation:
 * the reply in a turn (since the last user message) where the agent called kb_save.
 */
export function hideSave(message: Props["message"], messages: Props["messages"]): boolean {
  if (String(message.id ?? "").startsWith("slash-")) return true;
  if (!messages) return false;
  const i = messages.findIndex((m) => m.id === message.id);
  if (i < 0) return false;
  for (let j = i; j >= 0; j--) {
    const m = messages[j] as { role?: string; toolCalls?: ToolCallLike[] };
    if (m.role === "user") break;
    if (m.role === "assistant" && m.toolCalls?.some((tc) => tc.function?.name === "kb_save")) return true;
  }
  return false;
}

/** CopilotKit's assistant message with our Markdown renderer and a "Save to KB" toolbar button. */
function OpsAssistantMessageComponent(props: Props) {
  const send = useSendPrompt();
  const [asked, setAsked] = useState(false);
  const text = answerText(props.message);
  const canSave = Boolean(send && text && !props.isRunning && !text.startsWith("**Slash commands**")
    && !hideSave(props.message, props.messages));
  return (
    <CopilotChatAssistantMessage
      {...props}
      markdownRenderer={AnswerMarkdown}
      additionalToolbarItems={(
        <>
          {props.additionalToolbarItems}
          {canSave && (
            <button type="button" className="oa-save-kb" data-testid="oa-save-kb" disabled={asked}
              title="Ask the agent to save this answer as a draft page (you approve it first)"
              onClick={() => { setAsked(true); send?.(savePrompt(text)); }}>
              <Icon name="book" size={14} /> {asked ? "Save asked" : "Save to KB"}
            </button>
          )}
        </>
      )}
    />
  );
}

// Keep the compound-component statics CopilotKit's assistantMessage slot type expects.
export const OpsAssistantMessage = Object.assign(OpsAssistantMessageComponent, CopilotChatAssistantMessage);
