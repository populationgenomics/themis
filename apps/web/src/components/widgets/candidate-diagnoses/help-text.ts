import {
  CandidateDiagnoses_Variant_Origin as Origin,
  CandidateDiagnoses_Outcome as Outcome,
  CandidateDiagnoses_CandidateDiagnosis_Phase as Phase,
  CandidateDiagnoses_Strength as Strength,
} from "@/models/widgets";

// The help the Candidates widget shows on hover and focus, all of it in this file. The texts of the
// outcome, of the two ratings, of an unset rating, of an origin and of a phase are the comments of
// schema/proto/themis/widgets/models/candidate_diagnoses.proto, word for word but for a field's
// name, which a reader of the widget does not see.

/** What a rated axis is, and what each level of it says. */
export interface RatingHelp {
  /** What the axis rates. */
  axis: string;
  levels: Record<Exclude<Strength, Strength.UNSPECIFIED>, string>;
}

export const PHENOTYPE_FIT_HELP: RatingHelp = {
  axis: "How well the entry's diagnoses, taken together, explain what the registry records of the family.",
  levels: {
    [Strength.STRONG]:
      "They explain the recorded phenotype of every affected member.",
    [Strength.MODERATE]:
      "They explain its main features and leave some of it open.",
    [Strength.WEAK]: "They fit poorly or explain only a part of it.",
  },
};

export const VARIANT_EVIDENCE_HELP: RatingHelp = {
  axis: "How strong the evidence is that these variants cause the disease. It is no classification of a variant.",
  levels: {
    [Strength.STRONG]:
      "The evidence that these variants cause the disease is established.",
    [Strength.MODERATE]:
      "The evidence points to these variants, and a part of what would establish it is missing.",
    [Strength.WEAK]:
      "The evidence is thin, as where a variant's effect is uncertain or a recessive disease has one variant found and no second.",
  },
};

/** What "not rated" says. */
export const UNRATED_HELP =
  "An entry or a diagnosis that holds no rating makes no statement, which is no claim that the fit is good or the evidence strong.";

/** What the outcome is, beside the meaning of the value shown. */
export const OUTCOME_AXIS_HELP = "The call on the list as a whole.";

export const OUTCOME_HELP: Record<
  Exclude<Outcome, Outcome.UNSPECIFIED>,
  string
> = {
  [Outcome.STRONG_CANDIDATE]:
    "The first entry is likely the explanation of the family's presentation.",
  [Outcome.POSSIBLE_CANDIDATE]:
    "The first entry may be the explanation, and the evidence for it is incomplete.",
  [Outcome.NO_STRONG_CANDIDATE]:
    "No entry is a convincing explanation. The value of an empty list.",
};

/** What an origin is, beside the meaning of the value shown. */
export const ORIGIN_AXIS_HELP =
  "Where the member's copies of the variant came from, as the run states it. The calls in the variant's evidence hold what the family's tables state of each sequenced member at the variant.";

export const ORIGIN_HELP: Record<
  Exclude<Origin, Origin.UNSPECIFIED>,
  string
> = {
  [Origin.DE_NOVO]:
    "The variant arose new in the member: neither parent carries it.",
  [Origin.MATERNAL]: "Every copy that the member carries is from the mother.",
  [Origin.PATERNAL]: "Every copy that the member carries is from the father.",
  [Origin.BIPARENTAL]: "The member has one copy from each parent.",
  [Origin.INHERITED]:
    "The member has the variant from a parent, and the data do not show from which, as where the member and both parents are heterozygous.",
  [Origin.UNKNOWN]:
    "The data do not show where the variant came from, as where a parent has no sample.",
};

/** What a phase is, beside the meaning of the value shown. */
export const PHASE_AXIS_HELP =
  "Two or more variants of a diagnosis state one phase: trans when the variants, between them, lie on both of the member's copies of the chromosome, and cis when all lie on one and the same copy and on no other. Unknown is also the value for variants that do not all lie on one pair of chromosomes, and for variants on chrM. A uniparental disomy is not counted among the variants.";

export const PHASE_HELP: Record<Exclude<Phase, Phase.UNSPECIFIED>, string> = {
  [Phase.TRANS]:
    "Between them the variants are on both of the member's copies.",
  [Phase.CIS]: "All the variants are on one and the same copy and on no other.",
  [Phase.UNKNOWN]:
    "The data do not show whether the variants lie on both copies or all on one.",
};

/** What the chip that counts a gene's curations says. */
export const CURATIONS_HELP =
  "How many gene-disease validity curations the sources hold for the gene, for whatever disease. The record does not state which of them is about this diagnosis's disease. The diagnosis's evidence lists each with the disease that its source states.";

/** What the chip that counts a gene's entries on PanelApp's panels says. */
export const PANELS_HELP =
  "How many gene entries of PanelApp Australia's panels the record holds for the gene at each confidence level, whatever the panel is about. Every entry of the record is counted: for a panel that lists the gene more than once, the run writes one entry for each combination of level and mode of inheritance that the panel states. The record does not state which panel bears on this diagnosis. The diagnosis's evidence lists each entry with its panel and its level.";

export const NAMED_TRANSCRIPT_HELP =
  "The run named this transcript for the variant: its consequences, its HGVS names and the predictor are read on it. A variant for which the run names none is read on the MANE Select transcript that the family's tables state for its gene. Where the tables state no MANE Select transcript for the gene, a variant for which the run names no transcript has, in the record, no consequence term, no HGVS name but the genomic one and no score of the predictor that the SVCv4 predictor policy selects.";

export const MANE_SELECT_HELP =
  "The tag stands where the transcript is the accession that the family's tables state as the gene's MANE Select transcript. A transcript without the tag is not shown to be anything else: it can be the other accession of the same MANE Select pair, a transcript that is not MANE Select, or a transcript of a gene whose MANE Select transcript the tables do not state.";

export const PREDICTOR_HELP =
  "Every predictor score that the record holds for the variant, each by its predictor's name. The score of the predictor that the SVCv4 predictor policy selects for this gene is marked as the policy's, with the initial points that the SVCv4 threshold table of this predictor gives the score: the points before the framework's own factor for the gene's mechanism and the exon's relevance, which can lower them. The record does not state which predictor bears on this variant's consequence. The variant's full evidence lists each score with its source.";

export const CLINVAR_HELP =
  "ClinVar's aggregate classification of the variant, its review status in stars, 0 to 4, and the conditions of ClinVar's record in ClinVar's words, which include its words for a submission that names no condition, as the source named in the variant's full evidence holds them. The record does not state whether one of the conditions is this diagnosis's disease.";

export const POPULATION_HELP =
  "gnomAD's counts of the allele, as the family's tables state them. The joint frequency and the joint homozygotes count the exome and the genome callset together, over every ancestry group, whatever mode of inheritance the diagnosis claims. An allele can be far more frequent in one ancestry group than overall: the variant's full evidence lists each callset's groups. The tables state no joint allele number and no joint hemizygotes; hemizygotes are stated by callset, and only on chrX outside the pseudoautosomal regions. A callset's frequency is its own count over its own allele number. No gnomAD entry: the family's tables hold none for this allele, and they do not show whether gnomAD covered its position.";

/** What the date of a curation's statement is, at the head of its column. */
export const STATEMENT_DATE_HELP =
  "The date that the source states for the statement, as the source writes it: ClinGen's date of the classification, or the date that a GenCC submitter gives its submission, which the submitters write in several forms. An empty cell: the source states no date. A curation's statements stand in the order of the source's table, which is no order in time.";

/** What the genotype of a call is, at the head of its column. */
export const GENOTYPE_HELP =
  "The genotype as the family's tables write it in the row of this allele: 1 is this allele, 0 is any other allele, which is the reference allele or another alternate allele at the site, and a dot is a missing allele. A bar stands between phased alleles.";

/** What the words of a call say, at the head of their column. */
export const CALL_HELP =
  'What the family\'s tables state of the call. They work it out from the alleles of the genotype alone, whatever the member\'s sex and the chromosome, and have no word for a hemizygous call. "This allele only": every allele of the genotype is this allele, in a genotype of one allele as in a genotype of two. "Does not carry it": no allele of the genotype is this allele, and the member can carry another alternate allele at the site. "No call": the tables state nothing of the allele in the member.';
