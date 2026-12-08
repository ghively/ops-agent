import { useDefaultRenderTool, useInterrupt } from "@copilotkit/react-core/v2";
import { ApprovalCard, type ApprovalRequest } from "@/components/generative-ui/approval-card";
import { renderToolCall } from "@/components/generative-ui/oa-cards/registry";

/** Live tool steps and the ops tool cards (see TOOL_CARDS in oa-cards/registry.tsx). */
export const useOpsToolCards = () => {
  useDefaultRenderTool({ render: renderToolCall });
};

interface ApprovalEventValue {
  interrupts?: ApprovalRequest[];
  canApprove?: boolean;
}

/**
 * The approval card. Every tool that changes something (the agent's DESTRUCTIVE set) pauses the run on the
 * server with a native Strands interrupt before it runs; the agent forwards it as CopilotKit's "on_interrupt"
 * event. Approve resumes the run with {approved: true}; Decline resumes it with {approved: false} and the
 * tool is cancelled. The agent writes each decision to the audit log.
 */
export const useApproval = () => {
  useInterrupt({
    enabled: (event) => Array.isArray((event.value as ApprovalEventValue | undefined)?.interrupts),
    render: ({ event, resolve }) => {
      const value = event.value as ApprovalEventValue;
      return (
        <ApprovalCard
          key={(value.interrupts ?? []).map((item) => item.id).join(",")}
          interrupts={value.interrupts ?? []}
          canApprove={value.canApprove !== false}
          onAnswer={(approved) => resolve({ approved })}
        />
      );
    },
  });
};
