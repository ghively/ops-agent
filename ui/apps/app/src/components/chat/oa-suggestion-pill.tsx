"use client";

import { forwardRef, type ComponentProps } from "react";
import { CopilotChatSuggestionPill } from "@copilotkit/react-core/v2";
import { Icon, type IconName } from "@/components/icons";

const ICONS: IconName[] = ["pulse", "book", "diagram", "bolt", "server"];

/** The chip's icon comes from its oa-chip--<icon> class. */
export function chipIcon(className?: string): IconName | null {
  const match = className?.match(/oa-chip--(\w+)/);
  const name = match?.[1] as IconName | undefined;
  return name && ICONS.includes(name) ? name : null;
}

/** A starter chip with a drawn icon instead of an emoji (the upstream UI's pill). */
export const OpsSuggestionPill = forwardRef<HTMLButtonElement, ComponentProps<typeof CopilotChatSuggestionPill>>(
  function OpsSuggestionPill(props, ref) {
    const name = chipIcon(props.className);
    return <CopilotChatSuggestionPill ref={ref} {...props} icon={name ? <Icon name={name} size={16} /> : props.icon} />;
  },
);
