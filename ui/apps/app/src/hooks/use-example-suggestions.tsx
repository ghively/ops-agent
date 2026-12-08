import { useConfigureSuggestions } from "@copilotkit/react-core/v2";

// Starter prompts. Each one runs the real agent. className names the chip's icon (see OpsSuggestionPill).
export const OA_SUGGESTIONS = [
  { title: "Is it all up?", message: "Is everything up right now?", className: "oa-chip oa-chip--pulse" },
  { title: "Restore the KB", message: "How do I restore the knowledge base from its backup?", className: "oa-chip oa-chip--book" },
  { title: "How it connects", message: "Draw a mermaid diagram of KiwiFS, LiteLLM and the agent and how they connect.", className: "oa-chip oa-chip--diagram" },
  { title: "Sync stuck", message: "KiwiFS sync stopped pushing and every pull fails. What should I check?", className: "oa-chip oa-chip--bolt" },
];

export const useExampleSuggestions = () => {
  useConfigureSuggestions({
    suggestions: OA_SUGGESTIONS,
    available: "always",
  });
};
