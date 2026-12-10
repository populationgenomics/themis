"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ArrowUp } from "lucide-react";
import { useRouter } from "next/navigation";
import { useMemo, useRef, useState } from "react";
import { Eyebrow } from "@/components/eyebrow";
import { FamilyPicker } from "@/components/families/family-picker";
import { RetryButton } from "@/components/families/retry-button";
import {
  familyErrorText,
  registryHoldsNoDataset,
  sortFamilies,
} from "@/lib/families";
import { familyScopeRules } from "@/lib/family-scope";
import {
  type FamilyReads,
  useCreateAnalysis,
  useProjectFamilies,
} from "@/lib/queries";
import { errorMessage } from "@/lib/rpc";
import { type Scenario, scenarioName } from "@/lib/scenario";
import { cn } from "@/lib/utils";
import type { ListedFamily } from "@/models/sample-metadata";
import {
  type ComposerFields,
  createRequest,
  type FamilyEntry,
  familyIdProblem,
  familySearchProblem,
  initialFields,
  kickoffBodyProblem,
  pickedScopeProblem,
  requiresFamily,
  SCENARIOS,
  scopeFamiliesProblem,
  withTypedFamiliesListed,
} from "./composer-inputs";

// The one client island on the Project page: state a scenario's inputs and go to the Analysis they
// start. The created Analysis is the composer's only outcome, so this never renders a run in
// progress. Each scenario contributes its own form and its own `AnalysisInputs`; the agent's kickoff
// text is rendered server-side from those (docs/design/analysis-scenarios.md). A form that states
// families offers the Project's own, from the listing the family page reads
// (docs/design/project-families.md §"Choosing a family when creating an Analysis").

type CreateRequest = NonNullable<ReturnType<typeof createRequest>>;

/** The one Workbench method the composer reads families through. Its tests hand it their own. */
export type ComposerReads = Pick<FamilyReads, "listProjectFamilies">;

/** Where the Project's listing of families stands, as a form that states families shows it. */
export type FamilyListing =
  /** Nobody has turned to a family field, so the sample registry has not been asked. */
  | { state: "unasked" }
  | { state: "loading" }
  /** `families` are in the order to offer them. */
  | { state: "listed"; families: readonly ListedFamily[] }
  /** The registry answered that it holds no dataset for the Project, so there is no family to
   *  offer and none to type. */
  | { state: "noDataset" }
  /** The registry gave no answer. `failure` says why, and is null while `onRetry` has the
   *  registry asked again. `onRetry` resolves to whether the registry then answered. */
  | {
      state: "unlisted";
      failure: string | null;
      onRetry: () => Promise<boolean>;
    };

function familyEntry(listing: FamilyListing): FamilyEntry {
  switch (listing.state) {
    case "unasked":
    case "loading":
      return "pending";
    case "listed":
    case "noDataset":
      return "picked";
    case "unlisted":
      return "typed";
  }
}

/** `caseAnalysisKickoffBody` is the server's default body of a case analysis's kickoff, which
 *  that scenario's form shows for editing. */
export function Composer({
  projectId,
  caseAnalysisKickoffBody,
}: {
  projectId: string;
  caseAnalysisKickoffBody: string;
}) {
  // Latched rather than `isPending`: the mutation settles when the id comes back, but the navigation
  // it triggers is still in flight, and a second create would start a second Analysis.
  const [submitted, setSubmitted] = useState(false);
  const createAnalysis = useCreateAnalysis();
  const router = useRouter();

  const create = (request: CreateRequest) => {
    if (submitted) return;
    setSubmitted(true);
    createAnalysis.mutate(request, {
      onSuccess: (res) => {
        // Invalidates the client router cache, so this Project's list is re-read when the
        // curator comes back to it rather than served without the Analysis they just created.
        router.refresh();
        router.push(`/analysis/${res.id}`);
      },
      onError: () => setSubmitted(false),
    });
  };

  return (
    <ComposerForm
      projectId={projectId}
      caseAnalysisKickoffBody={caseAnalysisKickoffBody}
      creating={submitted}
      refusal={
        createAnalysis.isError ? errorMessage(createAnalysis.error) : null
      }
      onCreate={create}
      // Only a settled refusal is cleared: resetting a create in flight would drop its outcome.
      onEdit={() => {
        if (createAnalysis.isError) createAnalysis.reset();
      }}
    />
  );
}

interface ComposerFormProps {
  projectId: string;
  caseAnalysisKickoffBody: string;
  creating: boolean;
  refusal: string | null;
  onCreate: (request: CreateRequest) => void;
  onEdit: () => void;
  /** What the form reads the Project's families through, where it is not the browser's own
   *  Workbench client. */
  reads?: ComposerReads;
}

/** The composer's form, apart from the call that creates: the scenario picker, the picked
 *  scenario's fields, and Create. `refusal` is why the last create failed, shown until `onEdit`
 *  says the form no longer holds the request it was about. */
export function ComposerForm(props: ComposerFormProps) {
  // A client of the form's own: the listing of the Project's families is held for as long as the
  // page is, and goes with it.
  const [queryClient] = useState(() => new QueryClient());
  return (
    <QueryClientProvider client={queryClient}>
      <Form {...props} />
    </QueryClientProvider>
  );
}

function Form({
  projectId,
  caseAnalysisKickoffBody,
  creating,
  refusal,
  onCreate,
  onEdit,
  reads,
}: ComposerFormProps) {
  const [scenario, setScenario] = useState<Scenario>("variantClassification");
  const [fields, setFields] = useState(() =>
    initialFields(caseAnalysisKickoffBody),
  );
  // Latched by the first turn to a family field. Drawing the Project page asks the sample registry
  // nothing, so a slow registry never holds up the page that leads to every Analysis.
  const [familiesAsked, setFamiliesAsked] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const listing = useProjectFamilies(projectId, reads, {
    enabled: familiesAsked,
  });
  const listed = useMemo(
    () =>
      listing.data === undefined ? null : sortFamilies(listing.data.families),
    [listing.data],
  );

  const retry = async (): Promise<boolean> => {
    const askedWith = fields;
    // The typed fields stay up, and stay what a request is built from, until the registry answers.
    setRetrying(true);
    const { data, error } = await listing.refetch();
    const answered =
      data?.families ?? (registryHoldsNoDataset(error) ? [] : null);
    if (answered !== null) {
      onEdit();
      setFields((current) =>
        withTypedFamiliesListed(current, answered, askedWith),
      );
    }
    setRetrying(false);
    return answered !== null;
  };

  const families: FamilyListing = retrying
    ? { state: "unlisted", failure: null, onRetry: retry }
    : listing.isError
      ? registryHoldsNoDataset(listing.error)
        ? { state: "noDataset" }
        : {
            state: "unlisted",
            failure: familyErrorText(listing.error, "list"),
            onRetry: retry,
          }
      : listed !== null
        ? { state: "listed", families: listed }
        : { state: familiesAsked ? "loading" : "unasked" };

  const request = createRequest(
    projectId,
    scenario,
    fields,
    caseAnalysisKickoffBody,
    familyEntry(families),
  );

  const submit = () => {
    if (request === null || creating) return;
    onCreate(request);
  };

  const edit: EditField = (field, value) => {
    onEdit();
    setFields((current) => ({ ...current, [field]: value }));
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) submit();
  };

  return (
    <section className="flex flex-col gap-[14px] rounded-card border border-line-primary bg-white px-[20px] py-[18px]">
      <div className="flex items-center gap-[14px]">
        <Eyebrow className="text-[10px]">New analysis</Eyebrow>
        <div className="flex items-center gap-[2px] rounded-field border border-line-primary p-[2px]">
          {SCENARIOS.map((value) => (
            <button
              key={value}
              type="button"
              aria-pressed={scenario === value}
              onClick={() => {
                onEdit();
                setScenario(value);
                if (requiresFamily(value)) setFamiliesAsked(true);
              }}
              className={cn(
                "h-[26px] rounded-[5px] px-[11px] text-[12px] font-medium",
                scenario === value
                  ? "bg-primary text-primary-foreground"
                  : "text-ink-muted hover:bg-surface-idle hover:text-ink-primary",
              )}
            >
              {scenarioName(value)}
            </button>
          ))}
        </div>
      </div>

      <ScenarioFields
        scenario={scenario}
        fields={fields}
        edit={edit}
        onKeyDown={onKeyDown}
        families={families}
        onFamiliesWanted={() => setFamiliesAsked(true)}
      />

      <div className="flex items-center justify-end gap-[14px]">
        <span className="text-[11.5px] text-ink-faintest">⌘↵ to create</span>
        <button
          type="button"
          onClick={submit}
          disabled={request === null}
          // Not `disabled` while a create is in flight: a disabled button loses the focus, and a
          // refused create would leave a keyboard user at the top of the page.
          aria-disabled={creating}
          className="flex h-[40px] shrink-0 items-center gap-[7px] rounded-field bg-primary px-[18px] text-[13.5px] font-semibold text-primary-foreground shadow-[0_1px_2px_rgba(0,0,0,0.06)] disabled:opacity-50 aria-disabled:opacity-50"
        >
          <ArrowUp className="size-[16px]" strokeWidth={2.4} aria-hidden />
          Create
        </button>
      </div>

      {refusal !== null && (
        <p role="alert" className="text-[12.5px] text-error-text">
          Could not create the analysis: {refusal}
        </p>
      )}
    </section>
  );
}

const INPUT =
  "h-[40px] w-full rounded-card border border-line-input bg-white px-[14px] font-mono text-[13px] text-ink-body outline-none placeholder:font-mono placeholder:text-ink-faintest focus:shadow-focus-ring";

/** A field of prose, apart from its least height. */
const PROSE =
  "tscroll w-full resize-y rounded-card border border-line-input bg-white px-[14px] py-[10px] text-[13.5px] leading-[1.55] text-ink-body outline-none placeholder:text-ink-faintest focus:shadow-focus-ring";

type EditField = <Key extends keyof ComposerFields>(
  field: Key,
  value: ComposerFields[Key],
) => void;

/** The picked scenario's fields. The switch has no default, so a scenario without a form here fails
 *  the type check rather than rendering a picker button that leads to nothing. `onFamiliesWanted`
 *  is called when a person turns to a field that states families. */
export function ScenarioFields({
  scenario,
  fields,
  edit,
  onKeyDown,
  families,
  onFamiliesWanted,
}: {
  scenario: Scenario;
  fields: ComposerFields;
  edit: EditField;
  onKeyDown: (e: React.KeyboardEvent) => void;
  families: FamilyListing;
  onFamiliesWanted: () => void;
}): React.JSX.Element {
  const { pickedFamily } = fields;
  // One list for as long as the pick stands, which is what the picker's own memo keys on.
  const casePicked = useMemo(
    () => (pickedFamily === null ? [] : [pickedFamily]),
    [pickedFamily],
  );
  switch (scenario) {
    case "variantClassification":
      return (
        <div className="flex flex-col gap-[12px]">
          <Field
            htmlFor="variant"
            label="Variant"
            hint="transcript and coding change"
          >
            <input
              id="variant"
              value={fields.variant}
              onChange={(e) => edit("variant", e.target.value)}
              onKeyDown={onKeyDown}
              placeholder="NM_001382309.1:c.332del"
              className={INPUT}
            />
          </Field>
          <Field
            htmlFor="clinical-context"
            label="Clinical context"
            hint="phenotype, inheritance, what else was excluded"
          >
            <textarea
              id="clinical-context"
              value={fields.clinicalContext}
              onChange={(e) => edit("clinicalContext", e.target.value)}
              onKeyDown={onKeyDown}
              rows={5}
              // Composed for this placeholder — no case, record, or participant is behind it.
              placeholder="Proband with global developmental delay and hypotonia; no other candidate variant; de novo, parental relationships confirmed."
              className={cn(PROSE, "min-h-[110px]")}
            />
          </Field>
        </div>
      );
    case "caseAnalysis": {
      const bodyProblem = kickoffBodyProblem(fields.kickoffBody);
      return (
        <div className="flex flex-col gap-[12px]">
          <FamilyField
            id="family"
            words={CASE_FAMILY}
            listing={families}
            onWanted={onFamiliesWanted}
            max={1}
            picked={casePicked}
            onPick={(picked) => edit("pickedFamily", picked[0] ?? null)}
            pickedProblem={null}
            search={fields.familySearch}
            onSearch={(value) => edit("familySearch", value)}
            typed={fields.typedFamilyId}
            onTyped={(value) => edit("typedFamilyId", value)}
            typedProblem={familyIdProblem(fields.typedFamilyId)}
            onKeyDown={onKeyDown}
          />
          <Field htmlFor="kickoff-body" label="Instructions">
            <textarea
              id="kickoff-body"
              value={fields.kickoffBody}
              onChange={(e) => edit("kickoffBody", e.target.value)}
              onKeyDown={onKeyDown}
              rows={12}
              aria-invalid={bodyProblem !== null}
              aria-describedby="kickoff-body-hint"
              className={cn(PROSE, "min-h-[260px]")}
            />
            <FieldNote
              id="kickoff-body-hint"
              hint="Sent to the agent after a first line that names the family."
              problem={bodyProblem}
            />
          </Field>
        </div>
      );
    }
    case "freeForm":
      return (
        <div className="flex flex-col gap-[12px]">
          <textarea
            value={fields.prompt}
            onChange={(e) => edit("prompt", e.target.value)}
            onKeyDown={onKeyDown}
            rows={7}
            placeholder="Describe the task to run…"
            aria-label="Analysis prompt"
            className={cn(PROSE, "min-h-[150px]")}
          />
          <FamilyField
            id="scope-families"
            words={SCOPE_FAMILIES}
            listing={families}
            onWanted={onFamiliesWanted}
            max={familyScopeRules().maxFamilies}
            picked={fields.pickedScopeFamilies}
            onPick={(picked) => edit("pickedScopeFamilies", picked)}
            pickedProblem={pickedScopeProblem(fields.pickedScopeFamilies)}
            search={fields.scopeFamilySearch}
            onSearch={(value) => edit("scopeFamilySearch", value)}
            typed={fields.typedScopeFamilyIds}
            onTyped={(value) => edit("typedScopeFamilyIds", value)}
            typedProblem={scopeFamiliesProblem(fields.typedScopeFamilyIds)}
            onKeyDown={onKeyDown}
          />
        </div>
      );
  }
}

/** What a family field says. The form that names one family and the form that lists any number
 *  differ in these words and in how many families they take. */
interface FamilyWords {
  label: string;
  hint: string;
  /** What stands in the hint's place once as many families are picked as the field takes. */
  whenFull: (max: number) => string;
  /** What stands in the hint's place for a Project whose registry lists no family, and for one
   *  that the registry holds no dataset for. */
  noFamily: string;
  noDataset: string;
  /** The label, the placeholder and the hint of the field as it takes typed registry ids, and what
   *  the failed listing's alert tells a person to do. */
  typedLabel: string;
  typedPlaceholder: string;
  typedHint: string;
  typedInstead: string;
}

const CASE_FAMILY: FamilyWords = {
  label: "Family",
  hint: "Find the family by its external id or by its id in the sample registry, and pick it.",
  whenFull: () =>
    "The family this case analysis is about. Remove it to pick another.",
  noFamily:
    "The sample registry holds no family for this Project, so no case analysis can be started.",
  noDataset:
    "The sample registry holds no dataset for this Project, so no case analysis can be started.",
  typedLabel: "Family's registry id",
  // Composed for this placeholder: it names no family in any registry.
  typedPlaceholder: "f-7",
  typedHint:
    "The family's id in the sample registry, not its external id. No id can be checked while the families cannot be listed.",
  typedInstead:
    "Until the families can be listed, name the family by its registry id.",
};

const SCOPE_FAMILIES: FamilyWords = {
  label: "Families",
  hint: "The families the agent may read. Find each by its external id or by its id in the sample registry, and pick it. With no family picked, the agent reads nothing from the sample registry.",
  whenFull: (max) => `At most ${max} families can be listed.`,
  noFamily:
    "The sample registry holds no family for this Project, so the agent reads nothing from it.",
  noDataset:
    "The sample registry holds no dataset for this Project, so the agent reads nothing from it.",
  typedLabel: "Families' registry ids",
  // Composed for this placeholder: it names no family in any registry.
  typedPlaceholder: "f-7, f-8",
  typedHint:
    "The ids of the families the agent may read, as the sample registry names them and not their external ids, separated by commas or spaces. No id can be checked while the families cannot be listed. With no family, the agent reads nothing from the sample registry.",
  typedInstead:
    "Until the families can be listed, name the families by their registry ids.",
};

const NO_FAMILIES: readonly ListedFamily[] = [];

/** A field that states families of the Project: picked from its listing, or, where the registry
 *  gave no answer, typed as registry ids under a label that says so. */
function FamilyField({
  id,
  words,
  listing,
  onWanted,
  max,
  picked,
  onPick,
  pickedProblem,
  search,
  onSearch,
  typed,
  onTyped,
  typedProblem,
  onKeyDown,
}: {
  id: string;
  words: FamilyWords;
  listing: FamilyListing;
  onWanted: () => void;
  /** The most families the field takes. */
  max: number;
  picked: readonly ListedFamily[];
  onPick: (picked: readonly ListedFamily[]) => void;
  pickedProblem: string | null;
  /** What is typed to find a family, which is no family until one is picked for it. */
  search: string;
  onSearch: (search: string) => void;
  typed: string;
  onTyped: (typed: string) => void;
  typedProblem: string | null;
  onKeyDown: (e: React.KeyboardEvent) => void;
}) {
  const [focusRequest, setFocusRequest] = useState(0);
  const retryButton = useRef<HTMLButtonElement>(null);
  const labelId = `${id}-label`;
  const noteId = `${id}-hint`;
  const unlisted = listing.state === "unlisted";
  const listed =
    listing.state === "listed"
      ? listing.families
      : listing.state === "noDataset"
        ? NO_FAMILIES
        : null;
  const noFamilies =
    listing.state === "noDataset" ? words.noDataset : words.noFamily;
  const notice =
    listing.state === "loading"
      ? "Loading the Project's families…"
      : listed?.length === 0
        ? noFamilies
        : null;
  const searchProblem = unlisted ? null : familySearchProblem(search, listed);

  const retry = async (onRetry: () => Promise<boolean>): Promise<void> => {
    const answered = await onRetry();
    // The button goes with the typed field once the registry answers. The focus then goes to the
    // family field, unless the person has put it somewhere else in the meantime.
    const { activeElement, body } = document;
    if (
      answered &&
      (activeElement === null ||
        activeElement === body ||
        activeElement === retryButton.current)
    ) {
      setFocusRequest((made) => made + 1);
    }
  };

  return (
    <fieldset className="flex min-w-0 flex-col gap-[6px]">
      {/* A legend is laid out apart from the flex items, so the gap is its own. */}
      <legend id={labelId} className={cn(LABEL, "mb-[6px]")}>
        {unlisted ? words.typedLabel : words.label}
      </legend>
      {unlisted && (
        <div className="flex flex-wrap items-center gap-x-[12px] gap-y-[6px] text-[12.5px]">
          {listing.failure === null ? (
            <p role="status" className="text-ink-faintest">
              Asking the sample registry again…
            </p>
          ) : (
            <p role="alert" className="text-error-text">
              {listing.failure} {words.typedInstead}
            </p>
          )}
          <RetryButton
            ref={retryButton}
            onClick={() => void retry(listing.onRetry)}
            busy={listing.failure === null}
          />
        </div>
      )}
      <FamilyPicker
        labelledBy={labelId}
        describedBy={noteId}
        fieldClassName={INPUT}
        families={listed}
        noFamilies={noFamilies}
        onOpen={onWanted}
        picked={picked}
        max={max}
        onPick={onPick}
        search={search}
        onSearch={onSearch}
        searchInvalid={searchProblem !== null}
        focusRequest={focusRequest}
        typed={
          unlisted
            ? {
                value: typed,
                onChange: onTyped,
                invalid: typedProblem !== null,
                placeholder: words.typedPlaceholder,
              }
            : null
        }
        onKeyDown={onKeyDown}
      />
      <FieldNote
        id={noteId}
        hint={
          unlisted
            ? words.typedHint
            : picked.length >= max
              ? words.whenFull(max)
              : words.hint
        }
        notice={unlisted ? null : notice}
        problem={unlisted ? typedProblem : (pickedProblem ?? searchProblem)}
      />
    </fieldset>
  );
}

/** The line under a field's input: what to enter, or where the field stands, or what is wrong with
 *  what was entered. The last two are also announced when they change. */
function FieldNote({
  id,
  hint,
  notice = null,
  problem,
}: {
  id: string;
  hint: string;
  /** A state of the field that is no fault of what was entered, in the hint's place. */
  notice?: string | null;
  problem: string | null;
}) {
  return (
    <>
      <p
        id={id}
        className={cn(
          "text-[11.5px]",
          problem === null ? "text-ink-faintest" : "text-error-text",
        )}
      >
        {problem ?? notice ?? hint}
      </p>
      <p aria-live="polite" className="sr-only">
        {problem ?? notice ?? ""}
      </p>
    </>
  );
}

const LABEL =
  "flex items-baseline gap-[8px] text-[12.5px] font-medium text-ink-label";

function Field({
  htmlFor,
  label,
  hint,
  children,
}: {
  htmlFor: string;
  label: string;
  /** What to type, beside the label. A field that says it under its input passes none. */
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-[6px]">
      <label htmlFor={htmlFor} className={LABEL}>
        {label}
        {hint !== undefined && (
          <span className="font-normal text-[11.5px] text-ink-faintest">
            {hint}
          </span>
        )}
      </label>
      {children}
    </div>
  );
}
