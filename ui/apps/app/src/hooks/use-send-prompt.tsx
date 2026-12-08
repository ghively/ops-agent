"use client";

import { createContext, useContext } from "react";

/**
 * Lets a card send a follow-up message as if the user typed it ("Tell me more
 * about Dune", "Find the missing episodes"). Anything that changes the library
 * still goes through the agent and the server-side Approve gate.
 * null outside the chat (tests, previews): cards then hide their action buttons.
 */
export type SendPrompt = (text: string) => void;

const SendPromptContext = createContext<SendPrompt | null>(null);

export const SendPromptProvider = SendPromptContext.Provider;

export function useSendPrompt(): SendPrompt | null {
  return useContext(SendPromptContext);
}
