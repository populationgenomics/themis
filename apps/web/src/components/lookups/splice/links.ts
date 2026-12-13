import type { Coordinates, Position } from "./variant-input";

// The links of the Broad Institute's page to other sites' pages on the variant, a gene and a
// transcript. A link is followed by a curator in a new tab; the look-up page itself sends these
// sites nothing. Each address is built from the variant as the page holds it and from the names a
// service answered with, percent-encoded.

export interface OutsideLink {
  label: string;
  href: string;
}

const enc = encodeURIComponent;

/** The AlphaGenome atlas's page on a variant, in a window of 100 bases to each side. */
export function alphaGenomeUrl({ chrom, pos, ref, alt }: Coordinates): string {
  const contig = `chr${chrom}`;
  const fields: [string, string][] = [
    ["q", `${contig}:${pos}:${ref}>${alt}`],
    ["m", "variant"],
    ["i", `${contig}:${pos - 100}-${pos + 100}`],
    ["lItems", "avi,section:RNA_SEQ,section:DNASE,section:DNASE:REF_SCORES"],
    ["md", "SPLICE_SITE_USAGE"],
  ];
  return `https://deepmind.google.com/science/alphagenome/atlas?${fields
    .map(([name, value]) => `${name}=${enc(value)}`)
    .join("&")}`;
}

/** The UCSC genome browser at a position on GRCh38. */
export function ucscLink({ chrom, pos }: Position): OutsideLink {
  return {
    label: "UCSC",
    href: `https://genome.ucsc.edu/cgi-bin/hgTracks?db=hg38&position=${enc(`chr${chrom}:${pos}`)}`,
  };
}

/** Other sites' pages on a variant on GRCh38, in the order of the Broad Institute's page. */
export function variantLinks(variant: Coordinates): OutsideLink[] {
  const { chrom, pos, ref, alt } = variant;
  const id = `${chrom}-${pos}-${ref}-${alt}`;
  return [
    ucscLink(variant),
    {
      label: "gnomAD",
      href: `https://gnomad.broadinstitute.org/variant/${enc(id)}?dataset=gnomad_r4`,
    },
    { label: "GeneBe", href: `https://genebe.net/variant/hg38/${enc(id)}` },
    { label: "AlphaGenome", href: alphaGenomeUrl(variant) },
  ];
}

/** Other sites' pages on a gene by its symbol, in the order of the Broad Institute's page. */
export function geneLinks(symbol: string): OutsideLink[] {
  const gene = enc(symbol);
  return [
    { label: "OMIM", href: `https://www.omim.org/search?search=${gene}` },
    { label: "GTEx", href: `https://gtexportal.org/home/gene/${gene}` },
    {
      label: "gnomAD",
      href: `https://gnomad.broadinstitute.org/gene/${gene}?dataset=gnomad_r4`,
    },
    {
      label: "ClinGen",
      href: `https://search.clinicalgenome.org/kb/genes?page=1&size=25&search=${gene}`,
    },
    {
      label: "Ensembl",
      href: `https://useast.ensembl.org/Homo_sapiens/Gene/Summary?g=${gene}`,
    },
    {
      label: "Decipher",
      href: `https://www.deciphergenomics.org/gene/${gene}`,
    },
    {
      label: "GeneCards",
      href: `https://www.genecards.org/cgi-bin/carddisp.pl?gene=${gene}`,
    },
  ];
}

/** An Ensembl id without its version, as Ensembl's pages take it. */
const unversioned = (id: string): string => id.split(".")[0];

export function ensemblGeneUrl(geneId: string): string {
  return `https://useast.ensembl.org/Homo_sapiens/Gene/Summary?g=${enc(unversioned(geneId))}`;
}

export function ensemblTranscriptUrl(transcriptId: string): string {
  return `https://useast.ensembl.org/Homo_sapiens/Transcript/Summary?t=${enc(unversioned(transcriptId))}`;
}

export function refseqUrl(accession: string): string {
  return `https://www.ncbi.nlm.nih.gov/search/all/?term=${enc(accession)}`;
}

export const BIOTYPES_URL = "https://www.gencodegenes.org/pages/biotypes.html";
export const MANE_URL = "https://www.ncbi.nlm.nih.gov/refseq/MANE";
export const ENSEMBL_CONSEQUENCES_URL =
  "https://www.ensembl.org/info/genome/variation/prediction/predicted_data.html";
