import { spliceLookupHref } from "@/lib/routes";
import {
  type CandidateDiagnoses_Gap_Block as Block,
  type CandidateDiagnoses_CallsetCounts as CallsetCounts,
  type CandidateDiagnoses_CandidateDiagnosis as CandidateDiagnosis,
  type CandidateDiagnoses_ClinVar as ClinVar,
  type CandidateDiagnoses_PanelEntry_Confidence as Confidence,
  type CandidateDiagnoses_Constraint as Constraint,
  CandidateDiagnoses_Variant_Disomy as Disomy,
  type CandidateDiagnoses_Entry as Entry,
  type CandidateDiagnoses_Gap as Gap,
  type CandidateDiagnoses_GeneFacts as GeneFacts,
  type CandidateDiagnoses_MemberCall as MemberCall,
  type CandidateDiagnoses_PanelEntry as PanelEntry,
  type CandidateDiagnoses_Population as Population,
  type CandidateDiagnoses_PredictorScore as PredictorScore,
  type CandidateDiagnoses_SetAside as SetAside,
  type CandidateDiagnoses_Validity as Validity,
  type CandidateDiagnoses_Variant as Variant,
  type CandidateDiagnoses_VariantFacts as VariantFacts,
} from "@/models/widgets";
import { signedNumber } from "../svcv4/model";
import {
  disomyWord,
  inheritanceWord,
  parentOfOriginWord,
  predictorWord,
} from "./words";

// What the Candidates widget draws, read off its payload: the print of a position, an allele, a
// count and a symbolic allele's span, the arithmetic on two numbers of one statement that it does
// where it shows the result (an allele balance from a call's reads, a callset's frequency from its
// count and its allele number), the order and the folding of rows by a field the record states,
// and the links to a variant's pages (docs/design/analysis-scenarios.md, "What stays in the web
// app").

// A fixed locale, so the server's render and the browser's print the same digits.
const GROUPED = new Intl.NumberFormat("en-US");

/** A count or a position with its thousands grouped: `2,004,500`. */
export function grouped(value: number | bigint): string {
  return GROUPED.format(value);
}

/** A count with its noun in the number the count takes: `1 allele`, `2 alleles`. */
export function plural(
  count: number | bigint,
  one: string,
  many: string,
): string {
  return `${grouped(count)} ${Number(count) === 1 ? one : many}`;
}

// An allele up to this many letters is drawn whole; a longer one as its first and last bases.
const ALLELE_WHOLE = 20;
const ALLELE_HEAD = 8;
const ALLELE_TAIL = 4;

/** An allele or an HGVS expression as a variant's line draws it. */
export interface LineText {
  /** The whole of it, or its first and last characters around an ellipsis. */
  shown: string;
  /** Whether `shown` leaves characters out. */
  cut: boolean;
}

function ends(
  text: string,
  whole: number,
  head: number,
  tail: number,
): LineText {
  if (text.length <= whole) return { shown: text, cut: false };
  return { shown: `${text.slice(0, head)}…${text.slice(-tail)}`, cut: true };
}

/** `allele` as its line draws it: whole up to `ALLELE_WHOLE` letters, which holds every symbolic
 *  allele, and cut to its two ends above that, so a line keeps its height whatever the allele's
 *  length. */
export function alleleText(allele: string): LineText {
  return ends(allele, ALLELE_WHOLE, ALLELE_HEAD, ALLELE_TAIL);
}

// An HGVS expression up to this many characters is drawn whole; a longer one, which writes out a
// long run of inserted bases or residues, as its first and last characters.
const HGVS_WHOLE = 200;
const HGVS_HEAD = 60;
const HGVS_TAIL = 20;

/** An HGVS expression as a variant's line draws it: whole up to `HGVS_WHOLE` characters, and cut
 *  to its two ends above that, so a line keeps a bounded height whatever the expression writes
 *  out. */
export function hgvsText(expression: string): LineText {
  return ends(expression, HGVS_WHOLE, HGVS_HEAD, HGVS_TAIL);
}

/** A number of bases in the largest unit that keeps it at one or more, to three significant
 *  digits: `850 bp`, `5.3 kb`, `1.25 Mb`. */
export function basesLength(bases: number): string {
  let value = bases;
  for (const unit of ["bp", "kb"]) {
    const rounded = Number(value.toPrecision(3));
    if (rounded < 1000) return `${rounded} ${unit}`;
    value /= 1000;
  }
  return `${Number(value.toPrecision(3))} Mb`;
}

// An allele drawn in full is drawn whole up to this many letters; a longer one as this many of
// its first and of its last, so that an allele of any length puts a bounded text on the page.
const FULL_WHOLE = 10_000;
const FULL_END = 5_000;

/** An allele or an HGVS expression as the box that holds it in full draws it. */
export interface FullAllele {
  /** The whole of it, or its first letters where `omitted` is not 0. */
  head: string;
  /** How many letters between `head` and `tail` are left out. */
  omitted: number;
  /** Its last letters where `omitted` is not 0, and empty otherwise. */
  tail: string;
}

/** `allele` as it is drawn in full: whole up to `FULL_WHOLE` letters, and above that its first and
 *  last `FULL_END` letters around a count of the letters between them. An HGVS expression is drawn
 *  in full by the same bounds. */
export function fullAllele(allele: string): FullAllele {
  if (allele.length <= FULL_WHOLE)
    return { head: allele, omitted: 0, tail: "" };
  return {
    head: allele.slice(0, FULL_END),
    omitted: allele.length - 2 * FULL_END,
    tail: allele.slice(-FULL_END),
  };
}

// The record's name of the mitochondrial genome.
const MITOCHONDRIAL = "chrM";

// The record's symbolic allele for a uniparental disomy.
const UNIPARENTAL_DISOMY = "<UPD>";

/** Whether a variant's alternate allele is symbolic. The record's rule tells one by its first
 *  letter. */
export function isSymbolic(variant: Variant): boolean {
  return variant.alt.startsWith("<");
}

export function isUniparentalDisomy(variant: Variant): boolean {
  return variant.alt === UNIPARENTAL_DISOMY;
}

/** What a structural variant or a uniparental disomy states beside its symbolic allele. */
export interface StructuralSpan {
  /** The position of the last base the variant covers. */
  end: number;
  /** How many bases the variant covers, in a readable unit; undefined for a structural variant
   *  whose end is its position, which covers none. */
  length: string | undefined;
}

/** The end and the length of a variant whose alternate allele is symbolic; undefined for a variant
 *  whose alternate allele is written in bases, which states no end. A structural variant covers
 *  the bases after `pos` up to `end`: the row of a call file has at `pos` the base before the
 *  variant. A uniparental disomy covers `pos` to `end`, both included. */
export function structuralSpan(variant: Variant): StructuralSpan | undefined {
  if (!isSymbolic(variant)) return undefined;
  const covered = isUniparentalDisomy(variant)
    ? variant.end - variant.pos + 1
    : variant.end - variant.pos;
  return {
    end: variant.end,
    length: covered > 0 ? basesLength(covered) : undefined,
  };
}

/** What a uniparental disomy says where another variant states its zygosity and its origin: its
 *  parent of origin, and its kind where the record states one. */
export function disomyWords(variant: Variant): string[] {
  const origin = parentOfOriginWord(variant.parentOfOrigin);
  return variant.disomy === Disomy.UNSPECIFIED
    ? [origin]
    : [origin, disomyWord(variant.disomy)];
}

/** An HGVS expression without the accession of its reference sequence: `NM_000000.0:c.100A>G`
 *  reads `c.100A>G`. An expression that states no accession is returned as it is. */
export function withoutAccession(hgvs: string): string {
  const colon = hgvs.indexOf(":");
  return colon === -1 ? hgvs : hgvs.slice(colon + 1);
}

/** A variant's HGVS name on the transcript its facts annotate it on, the c. and the p. expression
 *  each without its accession; either is empty where the record holds none. Undefined where the
 *  record holds neither, and the variant is drawn as the row of a call file. */
export function hgvsName(
  variant: Variant,
): { c: string; p: string } | undefined {
  const annotation = variant.facts?.annotation;
  if (annotation === undefined) return undefined;
  const c = withoutAccession(annotation.hgvsC);
  const p = withoutAccession(annotation.hgvsP);
  return c === "" && p === "" ? undefined : { c, p };
}

/** A variant as the row of a call file names it in one line of text, its alleles cut as its line
 *  cuts them: `chr6:60,000,060 AC>A`. A symbolic allele is named without its reference base,
 *  which stands in its row for no base the variant changes, and with its end:
 *  `chr8:80,012,000 <DEL> to 80,018,500`. */
export function callFileName(variant: Variant): string {
  const span = structuralSpan(variant);
  const alt = alleleText(variant.alt).shown;
  const alleles = isSymbolic(variant)
    ? alt
    : `${alleleText(variant.ref).shown}>${alt}`;
  const place = `${variant.chrom}:${grouped(variant.pos)} ${alleles}`;
  return span === undefined ? place : `${place} to ${grouped(span.end)}`;
}

/** What a control on a variant calls it: its HGVS c., else its p., cut as its line cuts it, else
 *  `callFileName`. */
export function variantName(variant: Variant): string {
  const hgvs = hgvsName(variant);
  if (hgvs === undefined) return callFileName(variant);
  return hgvsText(hgvs.c === "" ? hgvs.p : hgvs.c).shown;
}

/** A part of a variant that its line cuts: what the fold that holds it in full is called, the
 *  whole of it, and the unit its length is counted in. */
export interface CutPart {
  title: string;
  whole: string;
  unit: "bp" | "characters";
}

/** The parts of a variant that its line and its card's head cut: an HGVS expression longer than
 *  `HGVS_WHOLE` characters and an allele longer than `ALLELE_WHOLE` letters. Empty for a variant
 *  that is drawn whole. */
export function cutParts(variant: Variant): CutPart[] {
  const hgvs = hgvsName(variant);
  const parts: CutPart[] = [];
  if (hgvs !== undefined && hgvsText(hgvs.c).cut) {
    parts.push({ title: "HGVS c.", whole: hgvs.c, unit: "characters" });
  }
  if (hgvs !== undefined && hgvsText(hgvs.p).cut) {
    parts.push({ title: "HGVS p.", whole: hgvs.p, unit: "characters" });
  }
  if (alleleText(variant.ref).cut) {
    parts.push({ title: "Reference allele", whole: variant.ref, unit: "bp" });
  }
  if (alleleText(variant.alt).cut) {
    parts.push({ title: "Alternate allele", whole: variant.alt, unit: "bp" });
  }
  return parts;
}

/** A call's allele balance, the share of its reads that carry the alternate allele, to two
 *  decimals. Undefined where the call states no depth or no alternate reads, or a depth of 0. */
export function alleleBalance(call: MemberCall): string | undefined {
  if (call.depth === undefined || call.altReads === undefined) return undefined;
  if (call.depth === 0) return undefined;
  return (call.altReads / call.depth).toFixed(2);
}

/** An allele frequency as people write one, to two significant digits: `0.0058`, and below one
 *  in a thousand `3.7e-6`. */
export function frequencyText(frequency: number): string {
  if (frequency === 0) return "0";
  return frequency >= 0.001
    ? frequency.toPrecision(2)
    : frequency.toExponential(1);
}

/** The frequency of an allele among the alleles that one statement counts: its count over its
 *  allele number, where both are of the same samples, as a callset's and an ancestry group's are.
 *  Undefined where the statement holds no allele number, or one of 0. */
export function countOverNumber(
  alleleCount: bigint,
  alleleNumber: bigint | undefined,
): number | undefined {
  if (alleleNumber === undefined || alleleNumber === BigInt(0))
    return undefined;
  return Number(alleleCount) / Number(alleleNumber);
}

/** What the widget says of a population block whose source holds no gnomAD entry for the allele.
 *  The source does not show whether gnomAD covered the position, so the words say nothing of
 *  gnomAD itself. */
export const NO_GNOMAD_ENTRY = "No gnomAD entry";

/** Why a variant's line has a dash in place of its gnomAD counts where the tables hold none. */
export const NO_GNOMAD_ENTRY_REASON =
  "No gnomAD entry: the family's tables hold none for this allele, and they do not show whether gnomAD covered its position.";

/** Whether a population block holds a count: the joint counts, or those of a callset. A block
 *  that holds none says that its source has no entry for the allele. */
export function hasGnomadEntry(population: Population): boolean {
  return (
    population.joint !== undefined ||
    population.exomes !== undefined ||
    population.genomes !== undefined
  );
}

/** What a variant's line says of its population counts, in the words of its chips. */
export interface PopulationSaid {
  /** The joint numbers, over both callsets and every ancestry group: the frequency as the source
   *  states it, or the joint count where it states no frequency, and the joint homozygotes where
   *  it states them. Empty where the source states no joint count. */
  joint: string[];
  /** Each callset's count by the callset's name, over its allele number where the callset states
   *  one, for a block without joint counts. Empty for a block that holds them. */
  callsets: string[];
  /** Each callset's hemizygotes by the callset's name, where it states them. The source states no
   *  joint count of them. */
  hemizygotes: string[];
}

/** What a variant's line says of its population counts, the same for every mode of inheritance
 *  and with no number picked by one. A number the source does not state is left out, never drawn
 *  as 0, and none is added up from others. A block that holds no count has nothing in any list,
 *  and its line says `NO_GNOMAD_ENTRY`. */
export function populationSaid(population: Population): PopulationSaid {
  const { joint } = population;
  const callsets = [
    ["exomes", population.exomes],
    ["genomes", population.genomes],
  ] as const;
  const said: PopulationSaid = { joint: [], callsets: [], hemizygotes: [] };
  if (joint !== undefined) {
    said.joint.push(
      joint.frequency === undefined
        ? plural(joint.alleleCount, "allele", "alleles")
        : frequencyText(joint.frequency),
    );
    if (joint.homozygotes !== undefined)
      said.joint.push(`${grouped(joint.homozygotes)} hom`);
  }
  for (const [name, counts] of callsets) {
    if (counts === undefined) continue;
    if (joint === undefined)
      said.callsets.push(`${name} ${callsetAlleles(counts)}`);
    if (counts.hemizygotes !== undefined)
      said.hemizygotes.push(`${name} ${grouped(counts.hemizygotes)} hemi`);
  }
  return said;
}

/** A callset's count of the allele in words: over its allele number where the callset states
 *  one, and alone where it states none. */
function callsetAlleles(counts: CallsetCounts): string {
  return counts.alleleNumber === undefined
    ? plural(counts.alleleCount, "allele", "alleles")
    : `${grouped(counts.alleleCount)} of ${plural(counts.alleleNumber, "allele", "alleles")}`;
}

// gnomAD's codes for the ancestry groups that its callsets count, each with the name that gnomAD
// publishes for it, as its browser words the name. One name to a code, and the code as written.
const ANCESTRY_GROUP_NAMES: ReadonlyMap<string, string> = new Map([
  ["afr", "African/African American"],
  ["ami", "Amish"],
  ["amr", "Admixed American"],
  ["asj", "Ashkenazi Jewish"],
  ["eas", "East Asian"],
  ["fin", "European (Finnish)"],
  ["mid", "Middle Eastern"],
  ["nfe", "European (non-Finnish)"],
  ["sas", "South Asian"],
  ["remaining", "Remaining"],
]);

/** gnomAD's name for the ancestry group that `code` is its code of; undefined for a label that is
 *  none of gnomAD's codes, which is drawn as the source states it. */
export function ancestryGroupName(code: string): string | undefined {
  return ANCESTRY_GROUP_NAMES.get(code);
}

/** A population block in lines of text, for the help on a variant's line: the joint counts, then
 *  each callset's count over its own allele number, each line with the numbers that its source
 *  states and no other. A line that the record does not hold says so, and a block that holds none
 *  is the one line `NO_GNOMAD_ENTRY`. */
export function populationLines(population: Population): string[] {
  if (!hasGnomadEntry(population)) return [NO_GNOMAD_ENTRY];
  const { joint, exomes, genomes } = population;
  const alleles = (count: bigint) => plural(count, "allele", "alleles");
  const homozygotes = (count: bigint | undefined) =>
    count === undefined ? [] : [plural(count, "homozygote", "homozygotes")];
  const callset = (name: string, counts: typeof exomes) => {
    if (counts === undefined)
      return `${name}: the callset does not hold the allele`;
    const said = [callsetAlleles(counts), ...homozygotes(counts.homozygotes)];
    if (counts.hemizygotes !== undefined)
      said.push(plural(counts.hemizygotes, "hemizygote", "hemizygotes"));
    return `${name}: ${said.join(", ")}`;
  };
  return [
    joint === undefined
      ? "Total: the source states no total count"
      : `Total: ${[
          alleles(joint.alleleCount),
          ...(joint.frequency === undefined
            ? []
            : [`frequency ${frequencyText(joint.frequency)}`]),
          ...homozygotes(joint.homozygotes),
        ].join(", ")}`,
    callset("Exomes", exomes),
    callset("Genomes", genomes),
  ];
}

/** A predictor's score as the record states it, in the fewest digits that write that number and
 *  no other: `0.94`, `0.9894`, `29.44`. No digit is rounded away: the SVCv4 tables give a score
 *  its points by where it lies between two bounds, and a rounded score can read as lying on the
 *  other side of one. */
export function scoreText(score: number): string {
  return String(score);
}

/** A value that the record holds in 32 bits, in the fewest digits that write that number and no
 *  other, with a minus sign before a negative one: `0.42`, `−0.35`. A reader of the wire gets
 *  such a value as the 64-bit number nearest to it, which written out whole is
 *  `0.41999998688697815`. */
function floatText(value: number): string {
  const held = Math.fround(value);
  let text = String(held);
  for (let digits = 1; digits <= 9; digits++) {
    const shorter = Number(held.toPrecision(digits));
    if (Math.fround(shorter) === held) {
      text = String(shorter);
      break;
    }
  }
  return held < 0 ? `\u2212${text.slice(1)}` : text;
}

/** Which of a variant's constraint values a line of its evidence shows. */
export type ConstraintKey = "regionalMissense" | "mpc" | "genomicZ";

/** One of a variant's constraint values as its evidence shows it. */
interface ConstraintLine {
  key: ConstraintKey;
  label: string;
  value: string;
  /** What the record states beside the value; none where it states nothing. */
  note?: string;
}

/** The constraint values that the record states of a variant, each under its label: the regional
 *  missense constraint, the MPC score and the genomic constraint, in that order. A value that the
 *  record leaves unset has no line. */
export function constraintLines(constraint: Constraint): ConstraintLine[] {
  const lines: ConstraintLine[] = [];
  const region = constraint.regionalMissense;
  if (region?.observedExpected !== undefined) {
    lines.push({
      key: "regionalMissense",
      label: "Regional missense constraint (o/e)",
      value: floatText(region.observedExpected),
      ...(region.highCoverage === undefined
        ? {}
        : {
            note: region.highCoverage
              ? "region with high coverage in gnomAD"
              : "region without high coverage in gnomAD",
          }),
    });
  }
  if (constraint.mpc !== undefined) {
    lines.push({ key: "mpc", label: "MPC", value: floatText(constraint.mpc) });
  }
  if (constraint.genomicZ !== undefined) {
    lines.push({
      key: "genomicZ",
      label: "Genomic constraint (z)",
      value: floatText(constraint.genomicZ),
    });
  }
  return lines;
}

/** The points of a score as a number. The record holds them as decimal text; raises for a text
 *  that is no number, which the record's rules refuse. */
function pointsValue(points: string): number {
  const value = Number(points);
  if (points === "" || Number.isNaN(value)) {
    throw new Error(`the points "${points}" are no decimal number`);
  }
  return value;
}

/** The points of a score as a chip prints them after the words "SVCv4 initial": with their sign,
 *  a true minus and no trailing zero (`+2`, `+0.5`, `−1`, `0`). */
function pointsSigned(points: string): string {
  return signedNumber(pointsValue(points));
}

/** How a fact bears on the diagnosis it is drawn under: for it, partly for it, neither, or against
 *  it. */
export type Support = "strong" | "moderate" | "neutral" | "against";

/** How a score bears on the diagnosis by the initial points that its predictor's SVCv4 threshold
 *  table gives it: moderate evidence toward pathogenic or more (+2 and up) is for it, supporting
 *  evidence (+1) partly for it, no points neither, and points toward benign against it. Undefined
 *  for a score the record states no points for. */
export function pointsSupport(points: string): Support | undefined {
  if (points === "") return undefined;
  const value = pointsValue(points);
  if (value >= 2) return "strong";
  if (value > 0) return "moderate";
  if (value === 0) return "neutral";
  return "against";
}

/** How a score bears on the diagnosis: by its points, for the score of the policy's predictor where
 *  the record states them; undefined for every other score. */
export function scoreSupport(score: PredictorScore): Support | undefined {
  return score.policyPick ? pointsSupport(score.points) : undefined;
}

/** The points of a score as the widget says them. The record holds the initial points of the
 *  predictor's SVCv4 threshold table, before the framework's own factor, so the widget calls them
 *  initial points wherever it writes them out: as `pointsSigned` prints them, and the noun in the
 *  number they take (`+2 initial points`, `−1 initial point`, `0 initial points`). */
export function initialPointsWords(points: string): string {
  const noun = Math.abs(pointsValue(points)) === 1 ? "point" : "points";
  return `${pointsSigned(points)} initial ${noun}`;
}

/** What the widget says of a variant whose record holds scores, none of them marked as the score
 *  of the policy's predictor. It stands beside the scores the record holds. */
export const NO_POLICY_SCORE =
  "The record holds no score of the predictor that the SVCv4 predictor policy selects.";

/** What the help on a variant's scores says of the score that the record marks as the policy's:
 *  whose it is, and its initial points. The record holds no points where the predictor's SVCv4
 *  threshold table does not cover the score. */
export function policyPickWords(pick: PredictorScore): string {
  const selected = `${predictorWord(pick.predictor)} is the predictor that the SVCv4 predictor policy selects for this gene.`;
  return pick.points === ""
    ? `${selected} Its SVCv4 threshold table does not cover this score.`
    : `${selected} Its SVCv4 threshold table gives this score ${initialPointsWords(pick.points)}.`;
}

/** Why the builder could not fill `block`, as its line in `gaps` says; undefined where the record
 *  holds no line for the block. */
export function gapReason(
  gaps: readonly Gap[],
  block: Block,
): string | undefined {
  return gaps.find((gap) => gap.block === block)?.reason;
}

/** What a diagnosis's title names its gene by. */
export interface GeneName {
  text: string;
  /** Whether `text` is a gene symbol; false for an HGNC id, which stands in where the record
   *  holds no symbol. */
  symbol: boolean;
}

/** The gene a diagnosis rests on: its symbol where the diagnosis's facts about it state one, else
 *  its HGNC id; undefined for a diagnosis that rests on no single gene. */
export function geneName(diagnosis: CandidateDiagnosis): GeneName | undefined {
  const symbol = diagnosis.geneFacts?.geneSymbol ?? "";
  if (symbol !== "") return { text: symbol, symbol: true };
  if (diagnosis.hgncId !== "") return { text: diagnosis.hgncId, symbol: false };
  return undefined;
}

/** One diagnosis of the leading entry as the widget's header words it. */
export interface LeadingDiagnosis {
  /** The gene's symbol, or the disease where the record holds no symbol. */
  name: string;
  /** Whether `name` is a gene symbol. */
  symbol: boolean;
  inheritance: string;
}

/** The leading entry in words: each of its diagnoses by its gene's symbol and the mode of
 *  inheritance it claims, in the entry's order. A diagnosis whose gene the record names by no
 *  symbol is worded by its disease, which says more to a person than an HGNC id. */
export function leadingEntry(entry: Entry): LeadingDiagnosis[] {
  return entry.diagnoses.map((diagnosis) => ({
    ...diagnosisName(diagnosis),
    inheritance: inheritanceWord(diagnosis.inheritance),
  }));
}

/** A diagnosis in a word: its gene's symbol, or its disease where the record holds no symbol. */
export function diagnosisName(diagnosis: CandidateDiagnosis): {
  name: string;
  symbol: boolean;
} {
  const gene = geneName(diagnosis);
  return gene?.symbol === true
    ? { name: gene.text, symbol: true }
    : { name: diagnosis.disease, symbol: false };
}

/** A gene's curations in the order of their source, then their disease's label, its id and their
 *  mode of inheritance, each as the record states it. The order ranks no curation above another:
 *  no classification is read for it. Curations that state the same of all four keep the record's
 *  order. */
export function curationsInOrder(validity: readonly Validity[]): Validity[] {
  const keys = (curation: Validity) => [
    curation.source,
    curation.disease,
    curation.ontologyId,
    curation.inheritance,
  ];
  return [...validity].sort((a, b) => {
    const [of, other] = [keys(a), keys(b)];
    const differs = of.findIndex((key, index) => key !== other[index]);
    if (differs === -1) return 0;
    return of[differs] < other[differs] ? -1 : 1;
  });
}

/** How many of a gene's entries on PanelApp's panels state one confidence level. */
export interface PanelLevel {
  confidence: Confidence;
  entries: number;
}

/** A gene's entries on PanelApp's panels, counted by the confidence level each states: one count
 *  for each level that occurs, in PanelApp's order, which is the order of the record's levels.
 *  Empty where the record holds no entry. The count is of entries, not of panels: a panel that
 *  states two levels or two modes of inheritance for the gene has two entries in the record. No
 *  level stands for the gene: a panel is about one group of conditions, and the record does not
 *  state which panel bears on a diagnosis. */
export function panelLevels(panels: readonly PanelEntry[]): PanelLevel[] {
  const counts = new Map<Confidence, number>();
  for (const { confidence } of panels) {
    counts.set(confidence, (counts.get(confidence) ?? 0) + 1);
  }
  return [...counts]
    .sort(([a], [b]) => a - b)
    .map(([confidence, count]) => ({ confidence, entries: count }));
}

/** The source names that `GeneDisease.DescribeGene` gives its curations of validity. */
const CLINGEN = "ClinGen Gene Validity";
const GENCC = "GenCC";

/** ClinGen's page for a gene, by its HGNC id: every curation of the gene. */
function clingenUrl(hgncId: string): string {
  return `https://search.clinicalgenome.org/kb/genes/${hgncId}`;
}

/** The page of a curation of a gene's validity: ClinGen's page for the disease the curation states,
 *  where it states a MONDO term, which lists the disease's curations with this gene's among them,
 *  and otherwise ClinGen's page for the gene; and GenCC's page for the gene's submissions grouped by
 *  disease. Undefined for a source the widget has no page for, or a gene the record names by no HGNC
 *  id. */
export function curationUrl(
  curation: Validity,
  hgncId: string,
): string | undefined {
  if (hgncId === "") return undefined;
  if (curation.source === CLINGEN) {
    return /^MONDO:[0-9]{7}$/.test(curation.ontologyId)
      ? `https://search.clinicalgenome.org/kb/conditions/${curation.ontologyId}`
      : clingenUrl(hgncId);
  }
  if (curation.source === GENCC) return `${genccUrl(hgncId)}/disease`;
  return undefined;
}

/** GenCC's page for a gene, by its HGNC id: every submission about the gene. */
function genccUrl(hgncId: string): string {
  return `https://thegencc.org/genes/${hgncId}`;
}

/** The page of gnomAD v4's browser for a variant, by its genomic change on GRCh38. Undefined for a
 *  symbolic allele, which the browser has no variant page for, and for a variant on chrM, which
 *  gnomAD v4 does not hold. */
export function gnomadUrl(variant: Variant): string | undefined {
  if (isSymbolic(variant) || variant.chrom === MITOCHONDRIAL) return undefined;
  const chrom = variant.chrom.replace(/^chr/, "");
  return `https://gnomad.broadinstitute.org/variant/${chrom}-${variant.pos}-${variant.ref}-${variant.alt}?dataset=gnomad_r4`;
}

/** A way to write a variant that an analyst copies: what it is called, and the text, or why the
 *  variant has none in that form. */
export interface VariantFormat {
  label: string;
  text?: string;
  none?: string;
}

/** The ways a variant can be copied: its HGVS c. name, as the record's annotation states it with
 *  its transcript, and its place as `chrom-pos-ref-alt`, as its row states it. A variant has no
 *  HGVS c. name where the record states none, and no `chrom-pos-ref-alt` where its allele is
 *  symbolic: a structural variant or a uniparental disomy has no bases to write. Such a variant is
 *  copied as the region it covers instead, as `chrom:first-last`: a structural variant's row
 *  states the base before the event at `pos`, as a call file's row does, so it covers `pos + 1` to
 *  `end`, and a `<UPD>` covers `pos` to `end` itself. */
export function variantFormats(variant: Variant): VariantFormat[] {
  const hgvsC = variant.facts?.annotation?.hgvsC ?? "";
  const formats: VariantFormat[] = [
    hgvsC === ""
      ? {
          label: "HGVS c.",
          none: "The record states no HGVS c. name for this variant.",
        }
      : { label: "HGVS c.", text: hgvsC },
    isSymbolic(variant)
      ? {
          label: "chrom-pos-ref-alt",
          none: `Its allele, ${variant.alt}, is symbolic and has no bases to write.`,
        }
      : {
          label: "chrom-pos-ref-alt",
          text: `${variant.chrom}-${variant.pos}-${variant.ref}-${variant.alt}`,
        },
  ];
  if (isSymbolic(variant)) {
    const first = isUniparentalDisomy(variant) ? variant.pos : variant.pos + 1;
    formats.push({
      label: "region",
      text: `${variant.chrom}:${first}-${variant.end}`,
    });
  }
  return formats;
}

/** Themis's splice look-up page opened on a variant, by its genomic change on GRCh38. The variant
 *  goes in the address's fragment, so it reaches no request. Undefined for a symbolic allele or a
 *  variant on chrM, which no predictor of that page scores. */
export function spliceLookupUrl(variant: Variant): string | undefined {
  if (isSymbolic(variant) || variant.chrom === MITOCHONDRIAL) return undefined;
  const chrom = variant.chrom.startsWith("chr")
    ? variant.chrom
    : `chr${variant.chrom}`;
  return spliceLookupHref(
    `${chrom}-${variant.pos}-${variant.ref}-${variant.alt}`,
  );
}

/** PanelApp Australia's page for the gene's entry on one panel, by the panel's id. Undefined where
 *  the record states no id of the panel or no symbol of the gene. */
export function panelEntryUrl(
  entry: PanelEntry,
  gene: GeneFacts,
): string | undefined {
  if (entry.panelId === undefined || gene.geneSymbol === "") return undefined;
  return `https://panelapp-aus.org/panels/${entry.panelId}/gene/${encodeURIComponent(gene.geneSymbol)}/`;
}

/** A page about a gene on another site: its link's words, and the address. */
export interface GenePage {
  label: string;
  href: string;
}

/** The pages about a diagnosis's gene on other sites: DECIPHER's, by its symbol; UniProt's for
 *  each of the gene's products, by its accession; gnomAD's and GTEx's, by the gene's Ensembl id;
 *  and last HGNC's, by the gene's HGNC id. A page whose key the record does not hold is left out,
 *  so a diagnosis that rests on no single gene has none. */
export function genePages(diagnosis: CandidateDiagnosis): GenePage[] {
  const pages: GenePage[] = [];
  const gene = diagnosis.geneFacts;
  if (gene !== undefined && gene.geneSymbol !== "") {
    pages.push({
      label: "DECIPHER",
      href: `https://www.deciphergenomics.org/gene/${encodeURIComponent(gene.geneSymbol)}`,
    });
  }
  for (const accession of gene?.hgnc?.uniprotIds ?? []) {
    pages.push({
      label: `UniProt ${accession}`,
      href: `https://www.uniprot.org/uniprotkb/${accession}/entry`,
    });
  }
  const ensembl = gene?.hgnc?.ensemblGeneId ?? "";
  if (ensembl !== "") {
    pages.push(
      {
        label: "gnomAD",
        href: gnomadGeneUrl(ensembl),
      },
      { label: "GTEx", href: `https://gtexportal.org/home/gene/${ensembl}` },
    );
  }
  if (diagnosis.hgncId !== "") {
    pages.push({
      label: "HGNC",
      href: `https://www.genenames.org/data/gene-symbol-report/hgnc_id/${diagnosis.hgncId}`,
    });
  }
  return pages;
}

/** gnomAD v4's page for a gene, by its Ensembl id. */
function gnomadGeneUrl(ensemblGeneId: string): string {
  return `https://gnomad.broadinstitute.org/gene/${ensemblGeneId}?dataset=gnomad_r4`;
}

/** ClinVar's page for the variation a ClinVar block names by its VCV accession. Undefined where
 *  the block states no accession. */
export function clinvarUrl(clinvar: ClinVar): string | undefined {
  const accession = /^VCV0*([0-9]+)/.exec(clinvar.variationId);
  if (accession === null) return undefined;
  return `https://www.ncbi.nlm.nih.gov/clinvar/variation/${accession[1]}/`;
}

// A candidate set aside is free text: a gene, a variant, a region, or a phrase about several. Up
// to this many letters it is a name that the row opening the list can hold whole. The number is a
// judgement from captures of the examples: the row's width gives none, and the row leaves out a
// name that its line has no room for.
const SET_ASIDE_NAME = 48;

/** The candidates set aside that the row opening their list names: the list's leading ones, in
 *  its order, up to the first that is too long to be drawn whole. The row so names no candidate
 *  after one it leaves out, and none where the first is too long; the opened list holds all. */
export function setAsideNames(setAside: readonly SetAside[]): string[] {
  const names = setAside.map((each) => each.candidate.trim());
  const firstLong = names.findIndex(
    (candidate) => candidate.length > SET_ASIDE_NAME,
  );
  return firstLong === -1 ? names : names.slice(0, firstLong);
}

/** What a variant's full evidence holds, for the row that opens it: one phrase for each list of
 *  its facts that is not empty. */
export function evidenceHoldings(evidence: VariantFacts | undefined): string[] {
  if (evidence === undefined) return [];
  const holdings: string[] = [];
  if (evidence.scores.length > 0)
    holdings.push(
      plural(evidence.scores.length, "predictor score", "predictor scores"),
    );
  const { exomes, genomes } = evidence.population ?? {};
  const grouped = [exomes, genomes].filter(
    (callset) => callset !== undefined && callset.byAncestry.length > 0,
  ).length;
  if (grouped > 0)
    holdings.push(
      plural(
        grouped,
        "callset by ancestry group",
        "callsets by ancestry group",
      ),
    );
  const conditions = evidence.clinvar?.conditions.length ?? 0;
  if (conditions > 0)
    holdings.push(
      plural(conditions, "ClinVar condition", "ClinVar conditions"),
    );
  if (evidence.gaps.length > 0)
    holdings.push(plural(evidence.gaps.length, "gap", "gaps"));
  return holdings;
}
