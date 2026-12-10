import {
  CandidateDiagnoses_Gap_Block as Block,
  CandidateDiagnoses_MemberCall_Zygosity as CallZygosity,
  CandidateDiagnoses_PanelEntry_Confidence as Confidence,
  CandidateDiagnoses_Variant_Disomy as Disomy,
  CandidateDiagnoses_CandidateDiagnosis_Inheritance as Inheritance,
  type CandidateDiagnoses_MemberCall as MemberCall,
  CandidateDiagnoses_Variant_Origin as Origin,
  CandidateDiagnoses_Outcome as Outcome,
  CandidateDiagnoses_Variant_ParentOfOrigin as ParentOfOrigin,
  CandidateDiagnoses_CandidateDiagnosis_Phase as Phase,
  CandidateDiagnoses_PredictorScore_Predictor as Predictor,
  CandidateDiagnoses_Strength as Strength,
  CandidateDiagnoses_Verdict as Verdict,
  CandidateDiagnoses_Variant_Zygosity as Zygosity,
} from "@/models/widgets";

// The words the Candidates widget draws the record's vocabularies in. Each table is a `Record` over
// the members a record states, so a member added to the schema fails the type check until it has a
// word here. No table has a word for the member numbered 0, which states no value: the widget draws
// a payload that passed the record's rules, and those admit a 0 only where the widget draws nothing
// for it or words the absence itself (a rating that is unset, an entry with no verdict).

/** A vocabulary: what it is called, and the word of each member a record states. */
interface Vocabulary<Member extends number> {
  name: string;
  words: Record<Member, string>;
}

/** The word of `value` in a vocabulary. Raises for a value the vocabulary has no word for, which
 *  no payload that passed the record's rules holds where the widget asks for its word. */
function word<Member extends number>(
  { name, words }: Vocabulary<Member>,
  value: number,
): string {
  const known: Partial<Record<number, string>> = words;
  const text = known[value];
  if (text === undefined) {
    throw new Error(`the widget has no word for the ${name} numbered ${value}`);
  }
  return text;
}

// The three zygosities of the nuclear genome in the short forms that curators write.
const ZYGOSITY: Vocabulary<Exclude<Zygosity, Zygosity.UNSPECIFIED>> = {
  name: "zygosity",
  words: {
    [Zygosity.HETEROZYGOUS]: "het",
    [Zygosity.HOMOZYGOUS]: "hom",
    [Zygosity.HEMIZYGOUS]: "hemi",
    // The word stands beside an origin, so it names what is unknown.
    [Zygosity.UNKNOWN]: "zygosity unknown",
    [Zygosity.HOMOPLASMIC]: "homoplasmic",
    [Zygosity.HETEROPLASMIC]: "heteroplasmic",
  },
};

/** How the affected member carries a variant, as the record states it. */
export function zygosityWord(value: Zygosity): string {
  return word(ZYGOSITY, value);
}

const ZYGOSITY_SPOKEN: Vocabulary<Exclude<Zygosity, Zygosity.UNSPECIFIED>> = {
  name: "zygosity",
  words: {
    ...ZYGOSITY.words,
    [Zygosity.HETEROZYGOUS]: "heterozygous",
    [Zygosity.HOMOZYGOUS]: "homozygous",
    [Zygosity.HEMIZYGOUS]: "hemizygous",
  },
};

/** A zygosity in full, as a screen reader says the short form a line shows. */
export function zygositySpoken(value: Zygosity): string {
  return word(ZYGOSITY_SPOKEN, value);
}

// The family's tables word a call from the alleles of its genotype alone, whatever the member's
// sex and the chromosome: `hom_alt` of a genotype of one allele as of one of two, and `hom_ref` of
// a member whose alleles at the site are other alternate alleles as of one with the reference
// allele alone. "hom ref" is the tables' own word, in a curator's shorthand, so it is true of that
// member only as the tables' word.
const CALL_ZYGOSITY: Vocabulary<
  Exclude<CallZygosity, CallZygosity.UNSPECIFIED>
> = {
  name: "zygosity of a call",
  words: {
    [CallZygosity.HOM_REF]: "hom ref",
    [CallZygosity.HET]: "heterozygous",
    [CallZygosity.HOM_ALT]: "this allele only",
  },
};

/** The tables' zygosity of a call that states one. */
export function callZygosityWord(value: CallZygosity): string {
  return word(CALL_ZYGOSITY, value);
}

/** What the tables state of a variant's allele in one sample, in words: the zygosity where the
 *  call states one, otherwise whether the member carries the allele, and "no call" for a call
 *  that states neither. */
export function callWord(
  call: Pick<MemberCall, "zygosity" | "carries">,
): string {
  if (call.zygosity !== CallZygosity.UNSPECIFIED) {
    return callZygosityWord(call.zygosity);
  }
  if (call.carries === undefined) return "no call";
  return call.carries ? "carries it" : "does not carry it";
}

/** What stands for a sequenced member of whom the record holds no call at a variant. */
export const NO_CALL_HELD = "not in the record";

/** The words for a sequenced member whose samples' calls at a variant state different things. */
export const SAMPLES_CALLS_DIFFER = "its samples' calls differ";

const ORIGIN: Vocabulary<Exclude<Origin, Origin.UNSPECIFIED>> = {
  name: "origin",
  words: {
    [Origin.DE_NOVO]: "de novo",
    [Origin.MATERNAL]: "maternal",
    [Origin.PATERNAL]: "paternal",
    [Origin.BIPARENTAL]: "biparental",
    // From a parent, and the data do not show from which.
    [Origin.INHERITED]: "inherited",
    // The word stands beside a zygosity, so it names what is unknown.
    [Origin.UNKNOWN]: "origin unknown",
  },
};

/** Where the member's copies of a variant came from, as the record states it. */
export function originWord(value: Origin): string {
  return word(ORIGIN, value);
}

const PARENT_OF_ORIGIN: Vocabulary<
  Exclude<ParentOfOrigin, ParentOfOrigin.UNSPECIFIED>
> = {
  name: "parent of origin",
  words: {
    // The word stands where another variant's zygosity and origin do, so it names what is
    // paternal.
    [ParentOfOrigin.PATERNAL]: "paternal origin",
    [ParentOfOrigin.MATERNAL]: "maternal origin",
  },
};

/** The parent from whom the member has both copies of what a uniparental disomy covers. */
export function parentOfOriginWord(value: ParentOfOrigin): string {
  return word(PARENT_OF_ORIGIN, value);
}

const DISOMY: Vocabulary<Exclude<Disomy, Disomy.UNSPECIFIED>> = {
  name: "kind of disomy",
  words: {
    [Disomy.ISODISOMY]: "isodisomy",
    [Disomy.HETERODISOMY]: "heterodisomy",
    [Disomy.MIXED]: "mixed iso- and heterodisomy",
  },
};

/** What the member's two copies of what a uniparental disomy covers are to each other. */
export function disomyWord(value: Disomy): string {
  return word(DISOMY, value);
}

const PHASE: Vocabulary<Exclude<Phase, Phase.UNSPECIFIED>> = {
  name: "phase",
  words: {
    [Phase.TRANS]: "trans",
    [Phase.CIS]: "cis",
    [Phase.UNKNOWN]: "unknown",
  },
};

/** How the variants of a diagnosis lie on the member's copies of their chromosome. */
export function phaseWord(value: Phase): string {
  return word(PHASE, value);
}

/** SpliceAI's name, and which of its scores the record holds: the largest of its four delta scores. */
export const SPLICEAI = "SpliceAI";
export const SPLICEAI_SCORE = "(max Δ)";

const PREDICTOR: Vocabulary<Exclude<Predictor, Predictor.UNSPECIFIED>> = {
  name: "predictor",
  words: {
    [Predictor.REVEL]: "REVEL",
    [Predictor.ALPHAMISSENSE]: "AlphaMissense",
    [Predictor.ALPHAMISSENSE_ISOFORM]: "AlphaMissense (isoform prediction)",
    [Predictor.ALPHAMISSENSE_MAX]: "AlphaMissense (max over transcripts)",
    [Predictor.SPLICEAI_MAX]: `${SPLICEAI} ${SPLICEAI_SCORE}`,
  },
};

/** What a score is a score of: the predictor, and what of the variant it scored. */
export function predictorWord(value: Predictor): string {
  return word(PREDICTOR, value);
}

const CONFIDENCE: Vocabulary<Exclude<Confidence, Confidence.UNSPECIFIED>> = {
  name: "confidence level",
  words: {
    [Confidence.GREEN]: "Green",
    [Confidence.AMBER]: "Amber",
    [Confidence.RED]: "Red",
    [Confidence.NO_LIST]: "No list",
  },
};

/** A panel's confidence level for a gene, by the colour PanelApp gives the level. */
export function confidenceWord(value: Confidence): string {
  return word(CONFIDENCE, value);
}

const INHERITANCE: Vocabulary<Exclude<Inheritance, Inheritance.UNSPECIFIED>> = {
  name: "mode of inheritance",
  words: {
    [Inheritance.AUTOSOMAL_DOMINANT]: "autosomal dominant",
    [Inheritance.AUTOSOMAL_RECESSIVE]: "autosomal recessive",
    [Inheritance.X_LINKED_DOMINANT]: "X-linked dominant",
    [Inheritance.X_LINKED_RECESSIVE]: "X-linked recessive",
    [Inheritance.MITOCHONDRIAL]: "mitochondrial",
    [Inheritance.IMPRINTED]: "imprinted",
  },
};

/** The mode of inheritance a diagnosis claims. */
export function inheritanceWord(value: Inheritance): string {
  return word(INHERITANCE, value);
}

const INHERITANCE_SHORT: Vocabulary<
  Exclude<Inheritance, Inheritance.UNSPECIFIED>
> = {
  name: "mode of inheritance",
  words: {
    [Inheritance.AUTOSOMAL_DOMINANT]: "AD",
    [Inheritance.AUTOSOMAL_RECESSIVE]: "AR",
    [Inheritance.X_LINKED_DOMINANT]: "XLD",
    [Inheritance.X_LINKED_RECESSIVE]: "XLR",
    [Inheritance.MITOCHONDRIAL]: "MT",
    [Inheritance.IMPRINTED]: "imprinted",
  },
};

/** The mode of inheritance a diagnosis claims, as a curator abbreviates it: `AD`, `XLR`. A mode
 *  with no common abbreviation is its word. */
export function inheritanceShort(value: Inheritance): string {
  return word(INHERITANCE_SHORT, value);
}

const OUTCOME: Vocabulary<Exclude<Outcome, Outcome.UNSPECIFIED>> = {
  name: "outcome",
  words: {
    [Outcome.STRONG_CANDIDATE]: "Strong candidate",
    [Outcome.POSSIBLE_CANDIDATE]: "Possible candidate",
    [Outcome.NO_STRONG_CANDIDATE]: "No strong candidate",
  },
};

/** The call on the list as a whole, of a list that states one. */
export function outcomeWord(value: Outcome): string {
  return word(OUTCOME, value);
}

const STRENGTH: Vocabulary<Exclude<Strength, Strength.UNSPECIFIED>> = {
  name: "strength",
  words: {
    [Strength.STRONG]: "strong",
    [Strength.MODERATE]: "moderate",
    [Strength.WEAK]: "weak",
  },
};

/** How strongly a rating holds. */
export function strengthWord(value: Strength): string {
  return word(STRENGTH, value);
}

const VERDICT: Vocabulary<Exclude<Verdict, Verdict.UNSPECIFIED>> = {
  name: "verdict",
  words: {
    [Verdict.VIABLE]: "Viable",
    [Verdict.FOLLOW_UP]: "Follow up",
    [Verdict.NOT_VIABLE]: "Not viable",
  },
};

/** A user's verdict on an entry that has one. */
export function verdictWord(value: Verdict): string {
  return word(VERDICT, value);
}

/** What the record holds no block of, as a sentence for the place the block would be drawn in. */
export interface BlockWords {
  /** The block's name as a heading names it. */
  name: string;
  /** What the widget says where the record holds neither the block nor a line saying why. */
  absent: string;
}

const BLOCK: Record<Exclude<Block, Block.UNSPECIFIED>, BlockWords> = {
  [Block.CALLS]: {
    name: "Calls",
    absent: "The record holds no call of this variant in a member.",
  },
  [Block.ANNOTATION]: {
    name: "Annotation",
    absent: "The record holds no annotation of this variant on a transcript.",
  },
  [Block.POPULATION]: {
    name: "Population",
    absent: "The record holds no population count for this variant.",
  },
  [Block.SCORES]: {
    name: "Predictor scores",
    absent: "The record holds no predictor score for this variant.",
  },
  [Block.CLINVAR]: {
    name: "ClinVar",
    absent: "The record holds no ClinVar lookup for this variant.",
  },
  [Block.VALIDITY]: {
    name: "Gene-disease validity",
    absent: "The record holds no gene-disease validity curation.",
  },
  [Block.PANELS]: {
    name: "PanelApp Australia panels",
    absent: "The record holds no PanelApp Australia panel.",
  },
  [Block.TRANSCRIPT_MAP]: {
    name: "Gene view",
    absent: "The record holds no map of this gene's transcript.",
  },
};

/** The words for a block of facts. Raises for a value that names no block, which the record's
 *  rules refuse in a line that says what a block lacks. */
export function blockWords(value: Block): BlockWords {
  const known: Partial<Record<number, BlockWords>> = BLOCK;
  const words = known[value];
  if (words === undefined) {
    throw new Error(`the widget has no words for the block numbered ${value}`);
  }
  return words;
}

// ClinVar's germline classifications in the short forms that curators write, each by the whole of
// the classification in lower case.
const CLINVAR_SHORT: ReadonlyMap<string, string> = new Map([
  ["pathogenic", "P"],
  ["likely pathogenic", "LP"],
  ["pathogenic/likely pathogenic", "P/LP"],
  ["uncertain significance", "VUS"],
  ["likely benign", "LB"],
  ["benign", "B"],
  ["benign/likely benign", "B/LB"],
  ["conflicting classifications of pathogenicity", "Conflicting"],
  ["conflicting interpretations of pathogenicity", "Conflicting"],
]);

/** A ClinVar classification in its short form, as "LP" or "Conflicting", where the whole of it,
 *  without the spaces around it and in whatever case, is one of the classifications that have
 *  one. Any other, a classification of several terms among them, is returned as the record states
 *  it. */
export function clinvarShort(classification: string): string {
  return (
    CLINVAR_SHORT.get(classification.trim().toLowerCase()) ?? classification
  );
}
