"use client";

import { createContext, useContext } from "react";

/**
 * Lets a card send a follow-up message as if the user typed it ("Explain this
 * alert", "Read the runbook"). Anything that changes something still goes
 * through the agent and the server-side Approve gate.
 * null outside the chat (tests, previews): cards then hide their action buttons.
 */
export type SendPrompt = (text: string) => void;

const SendPromptContext = createContext<SendPrompt | null>(null);

export const SendPromptProvider = SendPromptContext.Provider;

export function useSendPrompt(): SendPrompt | null {
  return useContext(SendPromptContext);
}
