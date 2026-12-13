---
name: reading-spliceai2-scores
description: "Illumina's precomputed SpliceAI2 scores as three SQL tables: what a row states and what a missing row means."
---

# Illumina's precomputed SpliceAI2 scores as tables

- The views `spliceai2.snvs`, `spliceai2.indels` and `spliceai2.genes` of `themis.agent.sql.connect()`, on GRCh38.
- `snvs` and `indels` have one row for a variant on a strand and name no gene: the scores are those of every gene of
  `genes` on that `strand` whose interval holds `pos`. `chrom` is written like `chr7` and `strand` is `+` or `-`. An
  insertion or deletion is left-aligned with its anchor base.
- Each effect (`donor_gain`, `donor_loss`, `acceptor_gain`, `acceptor_loss`) has its three strongest positions,
  rank 0 the strongest, each in four columns named as in `donor_gain_delta_score_0`, `donor_gain_ref_score_0`,
  `donor_gain_alt_score_0` and `donor_gain_dist_0`. `SpliceAi2Site` in
  `/usr/local/share/themis/proto/themis/rpc/splice.proto` states what each means. A rank's four are NULL where its
  delta score is below 0.05.
- `genes` has the intervals Illumina scored, from `gene_start` to `gene_end` inclusive on `strand`. `symbol` and
  `hgnc_id` are NULL for a gene that HGNC does not have.
- A variant without a row:
  - A single-base substitution inside an interval of `genes`: every delta score on that interval's strand is
    below 0.05.
  - A single-base substitution outside every interval on a strand: Illumina did not score it on that strand.
  - An insertion or deletion: Illumina's file does not hold it, or writes it another way.
  - A variant whose `ref` is not the reference genome's sequence at `pos`.
- `Splice.PredictSpliceAi2` computes the scores of a variant that Illumina did not score.
