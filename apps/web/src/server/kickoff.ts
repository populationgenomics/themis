import type { AnalysisInputs } from "@/models/workbench";

// The kickoff text an Analysis's agent session opens with, rendered from its scenario inputs. This
// text is what "variant classification" MEANS to the agent, so it is server-side and never a
// client input. The one exception is the body of a case analysis's kickoff, which its creator
// may replace. The rendered text is not persisted: the conversation carries what was sent
// (docs/design/analysis-scenarios.md).

interface OutlineSection {
  heading: string;
  holds: string;
}

/** The closing section, in one wording for every outline that has it
 *  (docs/design/analysis-scenarios.md, "The working document"). */
const FEEDBACK_SECTION: OutlineSection = {
  heading: "Feedback / reflection",
  holds:
    "what cost time or left a result uncertain; what you had to find out for yourself about the data, the files or the services, or found stated wrongly; and what you could not do or could not find out. Where there is nothing, say so.",
};

/** The sections a classification's working document holds, in order. */
const VARIANT_CLASSIFICATION_OUTLINE: ReadonlyArray<OutlineSection> = [
  {
    heading: "Title",
    holds:
      'the variant (canonical and HGVS), gene, and the class verdict — or "class not established" with the classes in contention — then a notice that the framework applied is a draft standard under evaluation and the document is not a clinical classification.',
  },
  {
    heading: "Variant & MDE",
    holds:
      "resolved identifiers, gene, consequence, the chosen transcript, the disease entity with its MONDO id, and the entity's gene–disease validity gate level.",
  },
  {
    heading: "ClinVar-first check",
    holds:
      "the records surfaced (stars, review status, submitters), any VCEP consensus, and the adopt-or-proceed decision with reasoning.",
  },
  {
    heading: "Evidence assessment",
    holds:
      "the calls that span codes, each with its reasoning and an explicit uncertainty: the mechanism level with the rubric criteria met and their sum, and the exon relevance; the predictor the policy selected and the entry that decided it; then the SVCv4 classification widget, which carries every code the paths taken admit, with its status, evidence, provenance, decision-tree cell or priced cells, reasoning and uncertainty; the deposit-request list of papers the store could not serve.",
  },
  {
    heading: "Point tally",
    holds:
      "a reading of the tally the widget draws: the gate effect, what holds the class where it is, and, with a judgement input open, the classes in contention; the widget carries the audit trail, the totals, the bands, the open values and the sensitivity rows, so this section restates none of their numbers; closing with which calls the sensitivity rows show to be class-determinative.",
  },
  {
    heading: "Verdict",
    holds:
      "the holistic reading of the claims and their provenance, where the classification lands and why, and what holds it at this class rather than the one above — or, with no class established, what is open and what would settle it.",
  },
  FEEDBACK_SECTION,
];

/** The sections a case analysis's working document holds, in order
 *  (docs/design/analysis-scenarios.md, "The working document"). */
const CASE_ANALYSIS_OUTLINE: ReadonlyArray<OutlineSection> = [
  {
    heading: "Title",
    holds:
      'the family\'s external id and the diagnosis or diagnoses of the leading entry, or "no candidate found"; then a notice that the list of candidate diagnoses is not a diagnosis, and, until your closing step, that the ranking is not final.',
  },
  {
    heading: "Case",
    holds: "the case overview widget, on a line of its own with no heading.",
  },
  {
    heading: "Candidates",
    holds:
      "the candidate diagnoses widget, likewise; a poor fit to the recorded phenotype excludes no candidate, and the record rates it.",
  },
  {
    heading: "Search",
    holds:
      "how the candidates were found: the call files and annotation tables searched, the inheritance patterns considered, and for each search the filter as it ran, the number of rows it returned and the number of those rows you read; what you could not look at, which includes any result that you did not read whole; where several members are affected, the search made on the assumption that they share a cause and the search made on the assumption that they do not.",
  },
  {
    heading: "Open items",
    holds:
      "what would confirm or exclude the leading entries, such as sequencing a parent to settle whether two variants are in trans, and the calls worth a curator's judgement.",
  },
  FEEDBACK_SECTION,
];

/** The outline each scenario's kickoff closes with, by the scenario's oneof case. A scenario whose
 *  kickoff carries no outline has no entry. */
export const OUTLINES = {
  variantClassification: VARIANT_CLASSIFICATION_OUTLINE,
  caseAnalysis: CASE_ANALYSIS_OUTLINE,
} satisfies Partial<
  Record<
    NonNullable<AnalysisInputs["scenario"]["case"]>,
    ReadonlyArray<OutlineSection>
  >
>;

/** The body of a case analysis's kickoff, which is everything after the first line, where the
 *  inputs state none. The create form shows this text for the creator to edit, so the form and
 *  the kickoff read it from here. */
export function defaultCaseAnalysisKickoffBody(): string {
  return [
    "Read from the sample registry the family's members, whether each is affected, their phenotypes, and what the family and its members are called. Consider every affected member. Where several are affected, search on the assumption that they share a cause and on the assumption that they do not.",
    "Make the obvious checks first. Stop as soon as you hold a strong candidate. Until then, keep going deeper. Look at what you have not yet looked at in the family's data, the annotations and the literature. Do not take a variant's annotations as all that can be known about it: where they fall short, work out its effect yourself, from the sequence and the reads, with code that you write. Form hypotheses about the cause and test them against the data and the literature. End without a candidate only when nothing is left that could plausibly hold the cause. Follow a lead as far as its fit to the family justifies, and no further.",
    "A gene without a known disease can hold the cause. A candidate in such a gene belongs on the list as a possible new disease gene and is ranked by the strength of its evidence, like every other candidate. Do not set a candidate aside or rank it lower because its gene has no known disease.",
    "End with a list of at most ten entries, best first, where an entry holds the candidate diagnoses that you claim together.",
    "Write the working document in these sections, in this order:",
    outline(OUTLINES.caseAnalysis),
  ].join("\n\n");
}

/** The instruction to open the session with. Raises on inputs carrying no scenario — the boundary
 *  rejects those, so reaching here without one is a fault, not an empty run to start. */
export function kickoffText(inputs: AnalysisInputs): string {
  switch (inputs.scenario.case) {
    case "variantClassification": {
      const { transcript, hgvsC, clinicalContext } = inputs.scenario.value;
      return [
        `Classify ${transcript}:${hgvsC}.`,
        `Clinical context: ${clinicalContext}`,
        "Establish the disease entity or entities from the variant and the clinical context, then classify against what you establish. List any literature you needed and could not retrieve.",
        "Write the working document in these sections, in this order:",
        outline(OUTLINES.variantClassification),
      ].join("\n\n");
    }
    case "freeForm":
      return inputs.scenario.value.prompt;
    case "caseAnalysis": {
      const { familyId, kickoffBody } = inputs.scenario.value;
      // The first line is written from the family's id whatever the body holds.
      return [
        `Analyse the case of family ${familyId}.`,
        kickoffBody ?? defaultCaseAnalysisKickoffBody(),
      ].join("\n\n");
    }
    default:
      throw new Error("analysis inputs carry no scenario");
  }
}

/** The outline as the agent reads it: one numbered line per section. */
function outline(sections: ReadonlyArray<OutlineSection>): string {
  return sections
    .map((s, i) => `${i + 1}. **${s.heading}** — ${s.holds}`)
    .join("\n");
}
