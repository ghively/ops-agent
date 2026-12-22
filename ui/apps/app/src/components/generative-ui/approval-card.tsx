"use client";

import { useState } from "react";
import { Icon } from "@/components/icons";
import { describeAction, exactArgs } from "@/components/generative-ui/approval-text";

export interface ApprovalRequest {
  id: string;
  toolCallId?: string;
  tool?: string;
  args?: Record<string, unknown>;
  message?: string;
}

export interface ApprovalCardProps {
  interrupts: ApprovalRequest[];
  canApprove: boolean;
  onAnswer: (approved: boolean) => void;
}

/**
 * The upstream UI's approve/decline card, driven by the agent's native interrupt: the run is paused on the server and
 * the tool has not run. Approve resumes it with {approved: true}; Decline cancels the tool. The arguments are open by
 * default and never shortened: the card is what the person approves.
 */
export function ApprovalCard({ interrupts, canApprove, onAnswer }: ApprovalCardProps) {
  const [answer, setAnswer] = useState<"approved" | "declined" | null>(null);
  const answerWith = (approved: boolean) => {
    if (answer) return;
    setAnswer(approved ? "approved" : "declined");
    onAnswer(approved);
  };
  return (
    <div className="ui-approval oa-approval" role="group" aria-label="Approve action" data-testid="oa-approval">
      <div className="ui-approval__body">
        <p className={`ui-approval__eyebrow${answer ? ` ui-approval__eyebrow--${answer}` : ""}`}>
          {answer === "approved" ? "Approved" : answer === "declined" ? "Declined" : "Needs your OK · nothing has run yet"}
        </p>
        {interrupts.map((item) => (
          <div key={item.id} className="oa-approval__item">
            <p className="ui-approval__title oa-approval__tool">{item.tool}</p>
            <p className="ui-approval__summary">{describeAction(item.tool, item.args)}</p>
            <details className="ui-approval__details" open>
              <summary>Exact action</summary>
              {exactArgs(item.args).map(({ name, value, size }) => (
                <div key={name}>
                  <p className="oa-approval__arg">{name}{size && ` · ${size}, scroll to read all`}</p>
                  <pre>{value}</pre>
                </div>
              ))}
              {exactArgs(item.args).length === 0 && <pre>(no arguments)</pre>}
            </details>
          </div>
        ))}
        {answer === "approved" && (
          <p className="ui-approval__result ui-approval__result--yes" role="status">
            <Icon name="check" size={15} strokeWidth={2.25} /> Approved. Running it now.
          </p>
        )}
        {answer === "declined" && (
          <p className="ui-approval__result ui-approval__result--no" role="status">
            <Icon name="x" size={14} strokeWidth={2.25} /> Declined. Nothing was changed.
          </p>
        )}
        {!canApprove && !answer && (
          <p className="ui-approval__result">Only signed-in users can approve. Sign in (token, Tailscale or LAN identity) to approve.</p>
        )}
        {!answer && (
          <div className="ui-approval__actions">
            <button type="button" className="ui-approval__yes" onClick={() => answerWith(true)} disabled={!canApprove}>
              Approve
            </button>
            <button type="button" className="ui-approval__no" onClick={() => answerWith(false)}>Decline</button>
          </div>
        )}
      </div>
    </div>
  );
}
