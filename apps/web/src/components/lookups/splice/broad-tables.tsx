"use client";

import type { UseQueryResult } from "@tanstack/react-query";
import { cn } from "@/lib/utils";
import {
  type Effect,
  failureText,
  isMainTranscript,
  type Outcome,
  PRIORITY_LABEL,
  type PredictionAnswer,
  type ProteinWindow,
  type Sai10kAberration,
  type ScoredTranscript,
  type SpliceAiAnswer,
  sortedTranscripts,
  type Transcript,
} from "./broad";
import { type Consequences, consequenceOf } from "./consequences";
import {
  BIOTYPES_URL,
  ENSEMBL_CONSEQUENCES_URL,
  ensemblGeneUrl,
  ensemblTranscriptUrl,
  geneLinks,
  MANE_URL,
  refseqUrl,
} from "./links";
import {
  CELL,
  GROUP_CELL,
  HEAD_CELL,
  Hinted,
  HintText,
  LAST_OF_GROUP,
  LinkRow,
  Notice,
  NUMBER,
  Outside,
  PlainButton,
  PredictorColumns,
  ScoreCell,
  ShadeLegend,
  SMALL,
  TABLE,
  TableFrame,
} from "./parts";
import { BROAD_CUT_OFFS, shownScore } from "./shading";
import { VariantCell } from "./variant-cell";
import { type Coordinates, variantId } from "./variant-input";

// The tables of the results that the curator's browser fetched from the Broad Institute's public
// SpliceAI-lookup services, drawn as that institute's page draws them: SpliceAI's scores, which
// this page always calls SpliceAI1, Pangolin's, and the consequences that the SAI-10k calculator
// predicts from SpliceAI1's scores.

/** What stands in a table's place while its service has not answered, or where it gave no answer
 *  the page can draw. Null where there is an answer to draw. */
export function Unanswered({
  model,
  asked,
}: {
  /** Which of the Broad Institute's services: "SpliceAI1", "Pangolin". */
  model: string;
  asked: UseQueryResult<Outcome<unknown>>;
}): React.ReactElement | null {
  const service = `the Broad Institute's ${model} service`;
  const Service = `The Broad Institute's ${model} service`;
  if (asked.isPending || asked.isFetching) {
    return (
      <Notice tone="wait" role="status">
        <p>Asking {service}…</p>
      </Notice>
    );
  }
  if (asked.isError) {
    return (
      <Notice tone="problem" role="alert" title={`No scores from ${service}`}>
        <p>
          This browser could not reach {service}. The service may be down, or
          the network may block the browser&apos;s request.
        </p>
        <PlainButton onClick={() => void asked.refetch()}>
          Ask again
        </PlainButton>
      </Notice>
    );
  }
  const outcome = asked.data;
  if (outcome === undefined || outcome.kind === "answer") return null;
  const said = outcome.kind === "error" || outcome.kind === "notAsked";
  return (
    <Notice
      tone={said ? "caution" : "problem"}
      role={said ? "status" : "alert"}
      title={
        outcome.kind === "error"
          ? `${Service} returned this message instead of scores`
          : outcome.kind === "notAsked"
            ? `The page did not ask ${service}`
            : `No scores from ${service}`
      }
    >
      <p data-part="detail">{failureText(Service, outcome)}</p>
    </Notice>
  );
}

/** A service's answer where it has one to draw. */
export function answerOf<Answer>(
  asked: UseQueryResult<Outcome<Answer>>,
): Answer | null {
  if (asked.isPending || asked.isFetching) return null;
  return asked.data?.kind === "answer" ? asked.data.answer : null;
}

/** The background of a transcript's rows, as on the Broad Institute's page: one tint for the
 *  transcript the tables show first, one for a transcript that codes for no protein. */
const MAIN_TINT = "bg-agent-tint";
const NON_CODING_TINT = "bg-surface-inset";

export function rowTint(
  transcript: Transcript,
  main: boolean,
): string | undefined {
  if (main) return MAIN_TINT;
  return transcript.type === "protein_coding" ? undefined : NON_CODING_TINT;
}

/** The head of the transcript column, which says what the two row tints mark. */
export function TranscriptHead({
  mainLabel,
}: {
  /** What the transcripts shown first are called, as "MANE Select"; null where none is. */
  mainLabel: string | null;
}): React.ReactElement {
  return (
    // The head is named by the column alone: the legend beside it is no part of the name.
    <th scope="col" aria-label="Transcript" className={HEAD_CELL}>
      <span className="flex flex-wrap items-center justify-between gap-x-[12px] gap-y-[2px]">
        Transcript
        <span
          data-part="row-tints"
          className="flex flex-wrap items-center gap-x-[10px] text-[11.5px] font-normal text-ink-muted"
        >
          {[
            ...(mainLabel === null
              ? []
              : [[MAIN_TINT, `${mainLabel} transcript`]]),
            [NON_CODING_TINT, "non-coding transcript"],
          ].map(([tint, label]) => (
            <span key={label} className="inline-flex items-center gap-[5px]">
              <span
                aria-hidden
                className={cn(
                  "inline-block size-[11px] rounded-[3px] border border-line-input",
                  tint,
                )}
              />
              {label}
            </span>
          ))}
        </span>
      </span>
    </th>
  );
}

/** The choice between the transcripts shown first and all of them, which stands between the two
 *  tables it applies to, as on the Broad Institute's page. Nothing where there is no choice. */
export function TranscriptChoice({
  mainLabel,
  transcriptCount,
  showAll,
  onChoice,
}: {
  mainLabel: string | null;
  /** How many transcripts the two tables hold between them. */
  transcriptCount: number;
  showAll: boolean;
  onChoice: (showAll: boolean) => void;
}): React.ReactElement | null {
  if (mainLabel === null || transcriptCount <= 1) return null;
  return (
    <fieldset
      data-part="transcript-choice"
      className="inline-flex self-start overflow-hidden rounded-field border border-line-input text-[12.5px]"
    >
      <legend className="sr-only">
        Transcripts shown for SpliceAI1 and Pangolin
      </legend>
      {[
        { all: false, text: `${mainLabel} transcript` },
        { all: true, text: `All ${transcriptCount} transcripts` },
      ].map((choice) => (
        <button
          key={choice.text}
          type="button"
          aria-pressed={showAll === choice.all}
          onClick={() => onChoice(choice.all)}
          className={cn(
            "px-[12px] py-[5px] font-medium focus-visible:shadow-focus-ring",
            showAll === choice.all
              ? "bg-teal-tint text-teal-fg"
              : "bg-white text-ink-muted hover:text-ink-primary",
          )}
        >
          {choice.text}
        </button>
      ))}
    </fieldset>
  );
}

/** A transcript as the cell of a group of rows: its gene, its ids, what kind it is, what the
 *  variant does to it, and other sites' pages on its gene. */
export function TranscriptCell({
  transcript,
  rows,
  consequences,
}: {
  transcript: Transcript;
  rows: number;
  consequences: Consequences | null;
}): React.ReactElement {
  const rank = PRIORITY_LABEL[transcript.priority];
  const consequence =
    consequences === null
      ? null
      : consequenceOf(consequences, transcript.transcriptId);
  const [refseq] = transcript.refseqIds;
  return (
    <th
      scope="rowgroup"
      rowSpan={rows}
      className={cn(GROUP_CELL, "text-left font-normal")}
    >
      <span className="flex flex-col gap-[3px]">
        <span className="font-semibold text-ink-primary">
          {transcript.geneName}
        </span>
        <span
          className={cn(SMALL, "font-mono text-[11.5px] break-words")}
          data-part="ids"
        >
          <Outside href={ensemblGeneUrl(transcript.geneId)}>
            {transcript.geneId}
          </Outside>
          {" / "}
          <Outside href={ensemblTranscriptUrl(transcript.transcriptId)}>
            {transcript.transcriptId}
          </Outside>
          {refseq !== undefined && (
            <>
              {" / "}
              <Outside href={refseqUrl(refseq)}>{refseq}</Outside>
            </>
          )}
        </span>
        <span className={SMALL}>
          <Outside href={BIOTYPES_URL}>
            {transcript.type.replace(/_/g, " ")}
          </Outside>
          {rank !== "" && (
            <>
              {", "}
              {transcript.priority === "C" ? (
                `${rank} transcript`
              ) : (
                <Outside href={MANE_URL}>{rank} transcript</Outside>
              )}
            </>
          )}
          {transcript.strand === "-" ? ", minus strand" : ", plus strand"}
        </span>
        {consequence !== null && (
          <span data-part="consequence" className={SMALL}>
            {consequence.ensemblTerm ? (
              <Outside href={ENSEMBL_CONSEQUENCES_URL}>
                {consequence.text}
              </Outside>
            ) : (
              consequence.text
            )}
          </span>
        )}
        <LinkRow links={geneLinks(transcript.geneName)} />
      </span>
    </th>
  );
}

/** What a column of a model's table says on hover, in the words of the Broad Institute's page. */
interface ColumnHints {
  score: string;
  position: string;
  ref: string;
  alt: string;
}

export const SPLICEAI_HINTS: ColumnHints = {
  score:
    "A Δ score ranges from 0 to 1 and can be interpreted as the probability that the variant affects splicing at any position within the max distance. The SpliceAI paper characterises the cut-offs 0.2 (high recall), 0.5 (recommended) and 0.8 (high precision).",
  position:
    "The offset from the variant to the position with the largest change in score within the max distance. A negative value is to the left of the variant in genomic coordinates, regardless of the transcript's strand.",
  ref: "SpliceAI1's probability that the position is a splice acceptor or donor with the reference sequence.",
  alt: "SpliceAI1's probability that the position is a splice acceptor or donor with the alternate sequence.",
};

export const PANGOLIN_HINTS: ColumnHints = {
  score:
    "A Δ score ranges from 0 to 1 and can be interpreted as the probability that the variant affects splicing at any position within the max distance. The authors of Pangolin do not recommend cut-offs, so this table is shaded at the SpliceAI1 cut-offs.",
  position:
    "The offset from the variant to the position with the largest change in score within the max distance. A negative value is to the left of the variant in genomic coordinates, regardless of the transcript's strand.",
  ref: "Pangolin's probability that the position is a splice site with the reference sequence.",
  alt: "Pangolin's probability that the position is a splice site with the alternate sequence.",
};

/** The table of one prediction service's answer: a group of rows for each transcript, one row for
 *  each effect. */
export function PredictionTable<E extends string>({
  model,
  asked,
  answer,
  effects,
  hints,
  showAll,
  mainLabel,
  refAlt,
  consequences,
}: {
  model: string;
  /** The variant the service was asked about. */
  asked: Coordinates;
  answer: PredictionAnswer<E, unknown>;
  effects: readonly { effect: E; label: string }[];
  hints: ColumnHints;
  showAll: boolean;
  /** What the transcripts shown first are called, as "MANE Select"; null where none is. */
  mainLabel: string | null;
  refAlt: boolean;
  /** What the variant does to each transcript; null where the page knows none. */
  consequences: Consequences | null;
}): React.ReactElement {
  const sorted = sortedTranscripts(answer.transcripts);
  const shown = showAll
    ? sorted
    : sorted.filter((transcript) => isMainTranscript(transcript, sorted));
  if (sorted.length === 0) {
    return (
      <Notice tone="caution" role="status">
        <p>{model} did not score the variant on any transcript.</p>
      </Notice>
    );
  }
  const scored: Coordinates = {
    chrom: asked.chrom,
    pos: answer.pos,
    ref: answer.ref,
    alt: answer.alt,
  };
  const columns = refAlt ? 7 : 5;
  return (
    <>
      <TableFrame>
        <table className={TABLE} aria-label={`${model} scores`}>
          <PredictorColumns refAlt={refAlt} />
          <thead>
            <tr>
              <th scope="col" className={HEAD_CELL}>
                Variant
              </th>
              <TranscriptHead mainLabel={mainLabel} />
              <th scope="col" className={HEAD_CELL}>
                Δ type
              </th>
              <th scope="col" className={HEAD_CELL}>
                <Hinted hint={<HintText>{hints.score}</HintText>}>
                  {model} Δ score
                </Hinted>
              </th>
              <th scope="col" className={HEAD_CELL}>
                <Hinted hint={<HintText>{hints.position}</HintText>}>
                  Position
                </Hinted>
              </th>
              {refAlt && (
                <>
                  <th scope="col" className={HEAD_CELL}>
                    <Hinted hint={<HintText>{hints.ref}</HintText>}>
                      REF score
                    </Hinted>
                  </th>
                  <th scope="col" className={HEAD_CELL}>
                    <Hinted hint={<HintText>{hints.alt}</HintText>}>
                      ALT score
                    </Hinted>
                  </th>
                </>
              )}
            </tr>
          </thead>
          {shown.length === 0 && (
            <tbody>
              <tr>
                <td
                  colSpan={columns}
                  data-part="no-main-transcript"
                  className={cn(CELL, "text-ink-muted")}
                >
                  {model} did not score any transcript that the tables show by
                  default. Choose all transcripts to see the{" "}
                  {sorted.length === 1
                    ? "1 transcript"
                    : `${sorted.length} transcripts`}{" "}
                  that {model} scored.
                </td>
              </tr>
            </tbody>
          )}
          {shown.map((transcript, group) => (
            <tbody
              key={transcript.transcriptId}
              data-transcript={transcript.transcriptId}
              className={rowTint(
                transcript,
                isMainTranscript(transcript, sorted),
              )}
            >
              {effects.map(({ effect, label }, index) => {
                const one: Effect = transcript.effects[effect];
                const last = index === effects.length - 1;
                const edge = last ? LAST_OF_GROUP : undefined;
                // As on the Broad Institute's page: a position is shown unless the change and both
                // scores are zero, when it marks nothing.
                const nothing =
                  one.delta === 0 && one.ref === 0 && one.alt === 0;
                return (
                  <tr key={effect} data-effect={effect}>
                    {index === 0 && (
                      <>
                        <VariantCell
                          variant={group === 0 ? asked : null}
                          scoredAs={
                            variantId(scored) === variantId(asked)
                              ? null
                              : scored
                          }
                          rows={effects.length}
                        />
                        <TranscriptCell
                          transcript={transcript}
                          rows={effects.length}
                          consequences={consequences}
                        />
                      </>
                    )}
                    <td className={cn(CELL, "whitespace-nowrap", edge)}>
                      {label}
                    </td>
                    <ScoreCell
                      score={one.delta}
                      cutOffs={BROAD_CUT_OFFS}
                      greyZero
                      last={last}
                    />
                    <td className={cn(CELL, NUMBER, "whitespace-nowrap", edge)}>
                      {nothing ? "" : `${one.position} bp`}
                    </td>
                    {refAlt && (
                      <>
                        <td className={cn(CELL, NUMBER, edge)}>
                          {shownScore(one.ref)}
                        </td>
                        <td className={cn(CELL, NUMBER, edge)}>
                          {shownScore(one.alt)}
                        </td>
                      </>
                    )}
                  </tr>
                );
              })}
            </tbody>
          ))}
        </table>
      </TableFrame>
      <ShadeLegend cutOffs={BROAD_CUT_OFFS}>
        <span>A score that shows as 0.00 is grey.</span>
      </ShadeLegend>
    </>
  );
}

const grouped = new Intl.NumberFormat("en-US");

/** A text with every whole number in it grouped into thousands. */
const withGroupedNumbers = (text: string): string =>
  text.replace(/\d+/g, (digits) => grouped.format(Number(digits)));

/** The colour of a predicted consequence's status, as the Broad Institute's page colours it. */
const STATUS_TONE: ReadonlyMap<string, string> = new Map([
  ["in-frame", "text-status-done-fg"],
  ["coding", "text-status-done-fg"],
  ["frameshift", "text-error-text"],
  ["non-coding change", "text-agent-fg"],
  ["start codon lost", "text-error-text"],
  ["stop codon lost", "text-error-text"],
]);
const UNSURE_STATUS = new Set([
  "size unclear",
  "could not be mapped",
  "unknown",
]);

/** The longest stretch of changed residues written out whole. */
const SHOWN_RESIDUES = 50;

function ProteinRow({
  title,
  protein,
}: {
  title: string;
  protein: ProteinWindow;
}): React.ReactElement {
  const changed =
    protein.changedAa !== null && protein.changedAa.length > SHOWN_RESIDUES
      ? `${protein.changedAa.slice(0, 25)}...${protein.changedAa.slice(-25)}`
      : protein.changedAa;
  return (
    <span className="block">
      <span className="block font-semibold">{title}</span>
      <span className="block font-mono text-[11.5px] break-all">
        {protein.prefixHiddenAa > 0 &&
          `${grouped.format(protein.prefixHiddenAa)} aa + `}
        {protein.visibleAa}
        {changed !== null && (
          <span className="font-semibold text-amber-uncertainty-icon">
            {changed === "" ? "|" : `[${changed}]`}
          </span>
        )}
        {protein.trailingVisibleAa}
        {protein.suffixHiddenAa > 0 &&
          ` + ${grouped.format(protein.suffixHiddenAa)} aa`}
        {` = ${grouped.format(protein.totalAa)} aa in all`}
      </span>
    </span>
  );
}

/** One predicted consequence in the wording of the Broad Institute's page:
 *  "Exon 11 skipping (146bp coding seq.) - frameshift". */
function Aberration({
  aberration,
}: {
  aberration: Sai10kAberration;
}): React.ReactElement {
  const { description, frameshift, wtProtein, alteredProtein } = aberration;
  const inBrackets = [
    description.sizeBp === null
      ? ""
      : `${grouped.format(description.sizeBp)}bp${description.sizeIsCoding ? " coding seq." : ""}`,
    description.consequence === null
      ? ""
      : withGroupedNumbers(description.consequence),
  ].filter((part) => part !== "");
  return (
    <span data-part="aberration">
      {withGroupedNumbers(description.label)}
      {inBrackets.length > 0 && ` (${inBrackets.join(" ")})`}
      {description.status !== null && (
        <>
          {" - "}
          <span
            data-part="status"
            className={cn(
              STATUS_TONE.get(description.status),
              UNSURE_STATUS.has(description.status) && "text-ink-faint italic",
            )}
          >
            {description.status}
          </span>
        </>
      )}
      {/* A frameshift implies a premature stop, so the clause is left to the other cases. */}
      {description.introducesStopCodon && !frameshift && (
        <span className="text-error-text"> but introduces a stop codon</span>
      )}
      {description.extendsPastNativeStop && " and extends past the native stop"}
      {wtProtein !== null && alteredProtein !== null && (
        <>
          {" "}
          <Hinted
            hint={
              <span className="flex max-w-[460px] flex-col gap-[6px] text-left font-normal whitespace-normal">
                <ProteinRow
                  title="Original protein sequence"
                  protein={wtProtein}
                />
                <ProteinRow
                  title="Predicted protein sequence"
                  protein={alteredProtein}
                />
              </span>
            }
            className="text-[12px] text-ink-muted"
          >
            protein sequence
          </Hinted>
        </>
      )}
    </span>
  );
}

/** The consequences that the SAI-10k calculator predicts from SpliceAI1's scores, as the Broad
 *  Institute's service states them with its SpliceAI answer. */
export function PredictedConsequences({
  answer,
  consequences,
}: {
  answer: SpliceAiAnswer;
  consequences: Consequences | null;
}): React.ReactElement {
  const { sai10k } = answer;
  if (sai10k.kind === "failed") {
    return (
      <Notice tone="caution" role="status">
        <p>
          The Broad Institute&apos;s service says that SAI-10k-calc failed:{" "}
          <span data-part="detail">{sai10k.message}</span>
        </p>
      </Notice>
    );
  }
  if (sai10k.kind === "unreadable") {
    return (
      <Notice tone="problem" role="alert">
        <p>
          This page could not read the SAI-10k-calc predictions from the Broad
          Institute&apos;s service, so the page shows no predictions.
        </p>
      </Notice>
    );
  }
  // An answer without the calculator's part reads "No prediction", as on the Broad Institute's
  // page.
  const predicted =
    sai10k.kind === "predictions"
      ? sai10k
      : { transcriptId: null, aberrations: [] };
  const sorted = sortedTranscripts(answer.transcripts);
  const transcript: ScoredTranscript<string> | undefined =
    sorted.find((one) => one.transcriptId === predicted.transcriptId) ??
    sorted[0];
  return (
    <TableFrame>
      <table className={TABLE} aria-label="Predicted splicing consequences">
        <colgroup>
          <col style={{ width: "42%" }} />
          <col style={{ width: "16%" }} />
          <col style={{ width: "42%" }} />
        </colgroup>
        <thead>
          <tr>
            <th scope="col" className={HEAD_CELL}>
              Transcript
            </th>
            <th scope="col" className={HEAD_CELL}>
              Method
            </th>
            <th scope="col" className={HEAD_CELL}>
              Output
            </th>
          </tr>
        </thead>
        <tbody
          className={
            transcript === undefined
              ? undefined
              : rowTint(transcript, isMainTranscript(transcript, sorted))
          }
        >
          <tr>
            {transcript === undefined ? (
              <td className={GROUP_CELL} />
            ) : (
              <TranscriptCell
                transcript={transcript}
                rows={1}
                consequences={consequences}
              />
            )}
            <td className={cn(GROUP_CELL, "whitespace-nowrap")}>
              <Hinted
                hint={
                  <HintText>
                    SAI-10k-calc uses SpliceAI1 scores to predict the type of
                    splicing aberration (pseudoexon, intron retention, partial
                    exon deletion, exon skipping), the size of the inserted or
                    deleted sequence, and the effect on the reading frame
                    (Canson et al. 2023). The Broad Institute&apos;s page
                    recommends a max distance of 10,000 to better capture
                    whole-intron retention and multi-exon skipping.
                  </HintText>
                }
              >
                SAI-10k-calc
              </Hinted>
            </td>
            <td data-part="output" className={GROUP_CELL}>
              {predicted.aberrations.length === 0 ? (
                <span className="text-ink-faint italic">No prediction</span>
              ) : predicted.aberrations.length === 1 ? (
                <Aberration aberration={predicted.aberrations[0]} />
              ) : (
                <ul className="flex list-disc flex-col gap-[2px] pl-[16px]">
                  {predicted.aberrations.map((aberration, index) => (
                    // biome-ignore lint/suspicious/noArrayIndexKey: the service's list has no key, and is drawn once
                    <li key={index}>
                      <Aberration aberration={aberration} />
                    </li>
                  ))}
                </ul>
              )}
            </td>
          </tr>
        </tbody>
      </table>
    </TableFrame>
  );
}
