"use client";

import { X } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { familiesFoundById } from "@/lib/families";
import { cn } from "@/lib/utils";
import type { ListedFamily } from "@/models/sample-metadata";

// The field that states families of a Project (docs/design/project-families.md §"Choosing a family
// when creating an Analysis"). A person types part of a family's external id or of its registry id
// and picks among the families that either id finds, so only a family of the Project's listing is
// ever picked. The listing is filtered here, in the browser, and what is typed goes nowhere: it is
// no family until one is picked for it, and the caller holds it so as to refuse a form that still
// has some. Where no listing could be loaded, the same field takes registry ids as typed text.

/** The most options the list draws. A Project can hold thousands of families, and a list that long
 *  is narrowed by typing more of an id. */
export const MAX_OPTIONS = 50;

const count = new Intl.NumberFormat("en");

/** The field as it takes typed registry ids. */
export interface TypedFamilies {
  value: string;
  onChange: (value: string) => void;
  /** Whether what is typed breaks a rule that the caller states beside the field. */
  invalid: boolean;
  placeholder: string;
}

export function FamilyPicker({
  labelledBy,
  describedBy,
  fieldClassName,
  families,
  noFamilies,
  onOpen,
  picked,
  max,
  onPick,
  search,
  onSearch,
  searchInvalid,
  typed,
  focusRequest,
  onKeyDown,
}: {
  /** The id of the element that labels the field. */
  labelledBy: string;
  /** The id of the element that says what to enter, or what is wrong with it. */
  describedBy: string;
  /** Classes of the text field; the caller owns its look. */
  fieldClassName: string;
  /** The Project's families in the order to offer them, or null while they are not loaded. */
  families: readonly ListedFamily[] | null;
  /** What the open list says where `families` holds none. */
  noFamilies: string;
  /** Called each time the list opens, which is when a caller that loads the families late has
   *  reason to load them. */
  onOpen: () => void;
  picked: readonly ListedFamily[];
  /** The most families that can be picked. The text field goes once that many are. */
  max: number;
  onPick: (picked: readonly ListedFamily[]) => void;
  /** What is typed to find a family. The caller holds it, since text that is no pick is the
   *  caller's to refuse. */
  search: string;
  onSearch: (search: string) => void;
  /** Whether the caller states a problem with `search` beside the field. */
  searchInvalid: boolean;
  /** Set where no listing could be loaded: the field then takes this text and offers nothing. */
  typed: TypedFamilies | null;
  /** A count the caller raises to have the focus put in the field once it is drawn: in the text
   *  field, or on the last pick's button where as many families are picked as the field takes. */
  focusRequest: number;
  /** Keys the field does not use itself, for the form's own shortcuts. */
  onKeyDown: (event: React.KeyboardEvent) => void;
}) {
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const listId = useId();
  const field = useRef<HTMLInputElement>(null);
  const lastRemove = useRef<HTMLButtonElement>(null);
  const activeOption = useRef<HTMLDivElement>(null);
  // What the next render owes the keyboard: the focus, when the element that held it has gone, and
  // the active option in view, when an arrow key moved it.
  const afterRender = useRef<
    "focusField" | "focusPicked" | "showActive" | null
  >(null);
  const focusAnswered = useRef(focusRequest);
  // A list that was open when the listing failed stays shut when the listing arrives after all:
  // it would lie over the note that says what became of the typed ids.
  if (typed !== null && open) setOpen(false);

  const found = useMemo(() => {
    const pickedIds = new Set(picked.map((family) => family.familyId));
    return familiesFoundById(families ?? [], search).filter(
      (family) => !pickedIds.has(family.familyId),
    );
  }, [families, search, picked]);
  const options = found.slice(0, MAX_OPTIONS);
  const listed = typed === null && open && options.length > 0;
  const activeId = listed ? `${listId}-${active}` : undefined;

  useEffect(() => {
    if (focusAnswered.current !== focusRequest) {
      focusAnswered.current = focusRequest;
      (field.current ?? lastRemove.current)?.focus();
    }
    if (afterRender.current === "focusField") field.current?.focus();
    if (afterRender.current === "focusPicked") lastRemove.current?.focus();
    if (afterRender.current === "showActive") {
      activeOption.current?.scrollIntoView({ block: "nearest" });
    }
    afterRender.current = null;
  });

  const show = (): void => {
    setOpen(true);
    onOpen();
  };

  const pick = (family: ListedFamily): void => {
    afterRender.current =
      picked.length + 1 < max ? "focusField" : "focusPicked";
    onPick([...picked, family]);
    onSearch("");
    setActive(0);
    setOpen(false);
  };

  const remove = (family: ListedFamily): void => {
    afterRender.current = "focusField";
    onPick(picked.filter((each) => each.familyId !== family.familyId));
  };

  const onFieldKeyDown = (event: React.KeyboardEvent): void => {
    if (typed === null) {
      switch (event.key) {
        case "ArrowDown":
        case "ArrowUp": {
          event.preventDefault();
          if (!open) {
            show();
            return;
          }
          const step = event.key === "ArrowDown" ? 1 : -1;
          afterRender.current = "showActive";
          setActive((at) =>
            Math.max(0, Math.min(at + step, options.length - 1)),
          );
          return;
        }
        case "Escape":
          if (open) {
            event.preventDefault();
            setOpen(false);
            return;
          }
          break;
        case "Enter":
          if (listed && !event.metaKey && !event.ctrlKey) {
            event.preventDefault();
            pick(options[active]);
            return;
          }
          break;
      }
    }
    onKeyDown(event);
  };

  const summary = listSummary(
    families,
    noFamilies,
    found.length,
    options.length,
    search,
  );

  return (
    <div className="flex flex-col gap-[6px]">
      {typed === null && picked.length > 0 && (
        <ul aria-label="Picked" className="flex flex-wrap gap-[6px]">
          {picked.map((family, index) => (
            <li
              key={family.familyId}
              className="flex min-h-[32px] max-w-full items-center gap-x-[10px] rounded-field border border-line-primary bg-surface-warm-panel py-[3px] pr-[4px] pl-[12px]"
            >
              <FamilyIds family={family} />
              <button
                type="button"
                ref={index === picked.length - 1 ? lastRemove : undefined}
                aria-label={`Remove ${family.externalId}, registry id ${family.familyId}`}
                onClick={() => remove(family)}
                onKeyDown={onKeyDown}
                className="flex size-[24px] shrink-0 items-center justify-center rounded-[5px] text-ink-faint outline-none hover:bg-surface-idle hover:text-ink-primary focus-visible:shadow-focus-ring"
              >
                <X className="size-[13px]" aria-hidden />
              </button>
            </li>
          ))}
        </ul>
      )}
      {(typed !== null || picked.length < max) && (
        <div className="relative">
          {/* One element for both ways of stating a family, so that a field which holds the focus
              when the listing fails still holds it as the typed field. */}
          <input
            ref={field}
            aria-labelledby={labelledBy}
            aria-describedby={describedBy}
            onKeyDown={onFieldKeyDown}
            onBlur={() => setOpen(false)}
            autoComplete="off"
            spellCheck={false}
            className={fieldClassName}
            {...(typed !== null
              ? {
                  "aria-invalid": typed.invalid,
                  value: typed.value,
                  placeholder: typed.placeholder,
                  onChange: (event: React.ChangeEvent<HTMLInputElement>) =>
                    typed.onChange(event.target.value),
                }
              : {
                  role: "combobox",
                  "aria-autocomplete": "list",
                  "aria-expanded": listed,
                  "aria-controls": listed ? listId : undefined,
                  "aria-activedescendant": activeId,
                  "aria-invalid": searchInvalid,
                  value: search,
                  placeholder: "external id or registry id",
                  onClick: show,
                  onChange: (event: React.ChangeEvent<HTMLInputElement>) => {
                    onSearch(event.target.value);
                    setActive(0);
                    show();
                  },
                })}
          />
          {typed === null && open && (
            // biome-ignore lint/a11y/noStaticElementInteractions: no interaction of its own; it keeps the focus in the text field while an option is clicked or the list is scrolled, and the field's blur is what closes the list
            <div
              onMouseDown={(event) => event.preventDefault()}
              className="absolute left-0 z-40 mt-1 w-full overflow-hidden rounded-button border border-line-primary bg-white shadow-[0_8px_24px_rgba(0,0,0,0.10)]"
            >
              {listed && (
                <div
                  id={listId}
                  role="listbox"
                  aria-labelledby={labelledBy}
                  className="tscroll max-h-[252px] overflow-auto border-b border-line-soft py-1"
                >
                  {options.map((family, index) => (
                    // biome-ignore lint/a11y/useKeyWithClickEvents: the keyboard reaches an option through the text field, which holds the focus and names the active option
                    <div
                      key={family.familyId}
                      id={`${listId}-${index}`}
                      ref={index === active ? activeOption : undefined}
                      role="option"
                      aria-selected={index === active}
                      tabIndex={-1}
                      onClick={() => pick(family)}
                      className={cn(
                        "flex cursor-pointer items-baseline gap-x-[10px] px-[14px] py-[6px] hover:bg-surface-warm-panel",
                        index === active && "bg-surface-idle",
                      )}
                    >
                      <FamilyIds family={family} />
                    </div>
                  ))}
                </div>
              )}
              <p
                aria-hidden
                className="px-[14px] py-[7px] text-[11.5px] text-ink-faintest"
              >
                {summary}
              </p>
            </div>
          )}
        </div>
      )}
      {/* There before its text changes, which is what has a screen reader read the change out. It
          reads out what the list offers. Where the listing stands, and text that finds nothing,
          are the caller's to announce, so that neither is read out twice. */}
      <p role="status" className="sr-only">
        {listed ? summary : ""}
      </p>
    </div>
  );
}

/** What the open list says of itself, under its options or in their place. */
function listSummary(
  families: readonly ListedFamily[] | null,
  noFamilies: string,
  found: number,
  drawn: number,
  search: string,
): string {
  if (families === null) return "Loading the Project's families…";
  if (families.length === 0) return noFamilies;
  if (found === 0) {
    return search.trim() === ""
      ? "Every family of this Project is picked."
      : `No family has an external id or a registry id that contains “${search.trim()}”.`;
  }
  if (found > drawn) {
    return `The first ${count.format(drawn)} of ${count.format(found)} families. Type more of an id to narrow the list.`;
  }
  return `${count.format(found)} ${found === 1 ? "family" : "families"}`;
}

/** A family by both of its ids, so that a person who holds either recognises it: the external id,
 *  which is its name, and the registry's id, labelled as that. */
function FamilyIds({ family }: { family: ListedFamily }) {
  return (
    <>
      <span className="min-w-0 font-mono text-[13px] font-medium text-ink-primary [overflow-wrap:anywhere]">
        {family.externalId}
      </span>
      <span className="min-w-0 text-[11.5px] text-ink-faint [overflow-wrap:anywhere]">
        registry id{" "}
        <span className="font-mono text-ink-muted">{family.familyId}</span>
      </span>
    </>
  );
}
