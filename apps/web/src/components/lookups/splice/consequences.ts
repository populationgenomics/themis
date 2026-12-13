import { type Coordinates, variantId } from "./variant-input";

// What a variant does to each transcript, in GeneBe's words: the consequence line that the Broad
// Institute's page writes into a transcript's cell. GeneBe's `variant-relaxed` call lists the
// sequence-ontology terms of the variant for every transcript it knows, and the page shows the
// most severe one of a transcript, ranked as Ensembl ranks its terms. The terms are GeneBe's own:
// the page compares no allele and works out no consequence itself.

/** GeneBe's most severe consequence term of the variant for each transcript, keyed by
 *  `transcriptKey`. */
export type Consequences = ReadonlyMap<string, string>;

/** Ensembl's consequence terms, most severe first
 *  (https://rest.ensembl.org/info/variation/consequence_types?rank=1, as the Broad Institute's
 *  page holds them). */
const SEVERITY_ORDER: readonly string[] = [
  "transcript_ablation",
  "splice_acceptor_variant",
  "splice_donor_variant",
  "stop_gained",
  "frameshift_variant",
  "stop_lost",
  "start_lost",
  "transcript_amplification",
  "feature_elongation",
  "feature_truncation",
  "inframe_insertion",
  "inframe_deletion",
  "missense_variant",
  "protein_altering_variant",
  "splice_donor_5th_base_variant",
  "splice_region_variant",
  "splice_donor_region_variant",
  "splice_polypyrimidine_tract_variant",
  "incomplete_terminal_codon_variant",
  "start_retained_variant",
  "stop_retained_variant",
  "synonymous_variant",
  "coding_sequence_variant",
  "mature_miRNA_variant",
  "5_prime_UTR_variant",
  "3_prime_UTR_variant",
  "non_coding_transcript_exon_variant",
  "intron_variant",
  "NMD_transcript_variant",
  "non_coding_transcript_variant",
  "coding_transcript_variant",
  "upstream_gene_variant",
  "downstream_gene_variant",
  "TFBS_ablation",
  "TFBS_amplification",
  "TF_binding_site_variant",
  "regulatory_region_ablation",
  "regulatory_region_amplification",
  "regulatory_region_variant",
  "intergenic_variant",
  "sequence_variant",
];

/** Terms of GeneBe's that Ensembl's ranking does not list, each with the Ensembl term it ranks
 *  beside. */
const RANKED_AS: ReadonlyMap<string, string> = new Map([
  ["5_prime_UTR_premature_start_codon_gain_variant", "5_prime_UTR_variant"],
  ["exon_region", "non_coding_transcript_exon_variant"],
  ["conservative_inframe_deletion", "inframe_deletion"],
  ["disruptive_inframe_deletion", "inframe_deletion"],
  ["conservative_inframe_insertion", "inframe_insertion"],
  ["disruptive_inframe_insertion", "inframe_insertion"],
  ["intragenic_variant", "coding_transcript_variant"],
]);

/** The rank of a term, lower for a more severe one. A term in neither list ranks after all that
 *  are. */
function rank(term: string): number {
  const index = SEVERITY_ORDER.indexOf(RANKED_AS.get(term) ?? term);
  return index === -1 ? SEVERITY_ORDER.length : index;
}

/** The most severe of `terms`, the earlier one of two that rank alike. */
function mostSevere(terms: readonly string[]): string {
  return terms.reduce((worst, term) =>
    rank(term) < rank(worst) ? term : worst,
  );
}

/** A transcript id without its version, in upper case: the form in which an id of GeneBe's and an
 *  id of the prediction services name the same transcript. */
export function transcriptKey(transcriptId: string): string {
  return transcriptId.split(".")[0].toUpperCase();
}

/** The address of GeneBe's annotation of a variant held as coordinates. */
export function consequencesUrl(
  endpoint: string,
  variant: Coordinates,
): string {
  return `${endpoint}?${new URLSearchParams({ variant: `chr${variantId(variant)}`, genome: "hg38" })}`;
}

/** Raised where a consequence record does not have its form. */
class Unreadable extends Error {}

/** The terms of one record of GeneBe's for one transcript, or null for a record that names no
 *  transcript or states no term. */
function recordOf(value: unknown): { key: string; terms: string[] } | null {
  if (typeof value !== "object" || value === null) throw new Unreadable();
  const { feature, consequences } = value as Record<string, unknown>;
  if (feature === null || feature === undefined || feature === "") return null;
  if (consequences === null || consequences === undefined) return null;
  if (typeof feature !== "string" || !Array.isArray(consequences)) {
    throw new Unreadable();
  }
  const terms = consequences.map((term: unknown) => {
    if (typeof term !== "string") throw new Unreadable();
    return term;
  });
  return terms.length === 0 ? null : { key: transcriptKey(feature), terms };
}

/** What GeneBe's answer to a request about one variant says of the variant's consequences. */
export type Annotation =
  | { kind: "consequences"; consequences: Consequences }
  /** GeneBe gives no variant, or states a warning: it then put the reference genome's base in
   *  place of the one asked about, so its answer describes another variant. */
  | { kind: "none" }
  /** An error status, or an answer that is not in the form the page reads. */
  | { kind: "failed" };

/** GeneBe's answer to a request about one variant. Several records of one transcript are ranked
 *  together, since GeneBe may list a transcript more than once. */
export function readAnnotation(status: number, body: unknown): Annotation {
  if (status < 200 || status >= 300) return { kind: "failed" };
  const variants =
    typeof body === "object" && body !== null && "variants" in body
      ? body.variants
      : undefined;
  if (!Array.isArray(variants)) return { kind: "failed" };
  const first: unknown = variants[0];
  if (first === undefined) return { kind: "none" };
  if (typeof first !== "object" || first === null) return { kind: "failed" };
  const { warning, consequences } = first as Record<string, unknown>;
  if (warning !== null && warning !== undefined && warning !== "") {
    return { kind: "none" };
  }
  const records = consequences ?? [];
  if (!Array.isArray(records)) return { kind: "failed" };
  const pooled = new Map<string, string[]>();
  try {
    for (const one of records) {
      const record = recordOf(one);
      if (record === null) continue;
      pooled.set(record.key, [
        ...(pooled.get(record.key) ?? []),
        ...record.terms,
      ]);
    }
  } catch (error) {
    if (error instanceof Unreadable) return { kind: "failed" };
    throw error;
  }
  return {
    kind: "consequences",
    consequences: new Map(
      [...pooled].map(([key, terms]): [string, string] => [
        key,
        mostSevere(terms),
      ]),
    ),
  };
}

/** The consequences in GeneBe's answer to a request about one variant, or null where the answer
 *  holds none the page can show (`readAnnotation`). */
export function readConsequences(
  status: number,
  body: unknown,
): Consequences | null {
  const annotation = readAnnotation(status, body);
  return annotation.kind === "consequences" ? annotation.consequences : null;
}

/** The consequence to show for a transcript: GeneBe's term in words, and whether it is one of
 *  Ensembl's own terms, which Ensembl's page of consequences explains. Null where GeneBe gave the
 *  transcript none. */
export function consequenceOf(
  consequences: Consequences,
  transcriptId: string,
): { text: string; ensemblTerm: boolean } | null {
  const term = consequences.get(transcriptKey(transcriptId));
  if (term === undefined) return null;
  return {
    text: term.replace(/_/g, " "),
    ensemblTerm: SEVERITY_ORDER.includes(term),
  };
}
