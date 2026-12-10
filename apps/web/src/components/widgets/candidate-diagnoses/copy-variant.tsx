"use client";

import { Copy } from "lucide-react";
import { useEffect, useState } from "react";
import { DropdownMenu, type MenuItem } from "@/components/ui/dropdown-menu";
import { Tooltip } from "@/components/ui/tooltip";
import type { CandidateDiagnoses_Variant as Variant } from "@/models/widgets";
import { variantFormats } from "./model";

// A variant copied to the clipboard from a menu beside its name, in the forms an analyst pastes
// into another tool: its HGVS c. name and its place as chrom-pos-ref-alt. A form the variant has
// none in is listed, greyed, with the reason. As the Analysis's identifiers are copied.

/** How long a copy stays confirmed beside the button. A failure stays until the next copy. */
const CONFIRMATION_MS = 2000;

/** How the last copy ended. */
type CopyOutcome =
  | { kind: "copied"; label: string }
  | { kind: "failed"; label: string; message: string };

export function CopyVariant({
  variant,
  name,
}: {
  variant: Variant;
  /** The variant as its line names it, which the button's label names it by. */
  name: string;
}): React.ReactElement {
  const [outcome, setOutcome] = useState<CopyOutcome | null>(null);

  useEffect(() => {
    if (outcome?.kind !== "copied") return;
    const timer = setTimeout(() => setOutcome(null), CONFIRMATION_MS);
    return () => clearTimeout(timer);
  }, [outcome]);

  async function copy(label: string, text: string): Promise<void> {
    // Emptied first, so a copy that ends as the last one did still changes what the status holds.
    setOutcome(null);
    try {
      await navigator.clipboard.writeText(text);
      setOutcome({ kind: "copied", label });
    } catch (error) {
      if (copiedBySelection(text)) {
        setOutcome({ kind: "copied", label });
        return;
      }
      setOutcome({
        kind: "failed",
        label,
        message: error instanceof Error ? error.message : String(error),
      });
    }
  }

  const items: MenuItem[] = variantFormats(variant).map((format) =>
    format.text === undefined
      ? {
          key: format.label,
          label: <span>No {format.label}</span>,
          description: format.none,
          disabled: true,
          onSelect: () => {},
        }
      : {
          key: format.label,
          label: (
            <span className="flex flex-col gap-[1px]">
              <span>Copy {format.label}</span>
              <span className="max-w-[320px] truncate font-mono text-[11.5px] text-ink-faintest">
                {format.text}
              </span>
            </span>
          ),
          onSelect: () => void copy(format.label, format.text ?? ""),
        },
  );

  return (
    <span className="ml-[4px] inline-flex items-center gap-[6px] align-middle">
      <DropdownMenu
        ariaLabel={`Copy ${name}`}
        triggerClassName="flex size-[22px] items-center justify-center rounded-[5px] text-ink-faint hover:bg-surface-idle hover:text-ink-primary"
        items={items}
      >
        <Copy className="size-[13px]" aria-hidden />
      </DropdownMenu>
      <Tooltip content={outcome?.kind === "failed" ? outcome.message : ""}>
        {/* Mounted while empty: a live region announces a change to what it holds, not its arrival. */}
        <span
          role="status"
          className={`text-[12.5px] whitespace-nowrap ${
            outcome?.kind === "failed" ? "text-error-text" : "text-ink-faint"
          }`}
        >
          {outcome === null
            ? ""
            : outcome.kind === "copied"
              ? `Copied ${outcome.label}`
              : `Couldn't copy ${outcome.label}`}
        </span>
      </Tooltip>
    </span>
  );
}

/** Copies `text` the older way, by selecting it in a field off the page, for a page whose browser
 *  refuses the clipboard's own interface, as a frame without the permission does. Whether the
 *  browser copied it. */
function copiedBySelection(text: string): boolean {
  let field: HTMLTextAreaElement | undefined;
  try {
    field = document.createElement("textarea");
    field.value = text;
    field.setAttribute("readonly", "");
    field.style.position = "fixed";
    field.style.opacity = "0";
    document.body.appendChild(field);
    field.select();
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    if (field?.parentNode) field.parentNode.removeChild(field);
  }
}
