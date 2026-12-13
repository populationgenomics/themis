"use client";

import {
  QueryClient,
  QueryClientProvider,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";
import { FrameScrollArea } from "@/components/viewport-frame";
import { type LoadIgv, loadIgvWith } from "@/components/widgets/reads/igv";
import { workbench } from "@/lib/rpc";
import type { SpliceLookupEndpoints } from "@/lib/third-party";
import type { SpliceAi2Outcome } from "@/models/splice";
import {
  fetchJson as browserFetchJson,
  type FetchJson,
  MAX_QUERY_LENGTH,
  type Outcome,
  otherScoresUrl,
  predictionUrl,
  readOtherScores,
  readPangolin,
  readPangolinReference,
  readSpliceAi,
  readSpliceAiReference,
  referenceUrl,
} from "./broad";
import { consequencesUrl, readAnnotation } from "./consequences";
import { type Translation, translate } from "./genebe";
import type { GenomeScores } from "./genome-tracks";
import { GenomeView } from "./genome-view";
import {
  gnomadRequest,
  myvariantUrl,
  readGnomad,
  readMyvariant,
} from "./other-scores";
import { Hinted, HintText, Notice } from "./parts";
import { PositionResults } from "./position-results";
import { Results } from "./results";
import { SPLICE_PREDICTION_TRACK } from "./splice-prediction-track";
import { drawableTable } from "./spliceai2";
import {
  type Coordinates,
  DEFAULT_DISTANCE,
  type FormFields,
  fragmentOf,
  type Lookup,
  lookupOf,
  MAX_DISTANCE,
  type Position,
  parseCoordinates,
  parsePosition,
  positionId,
  positionLabel,
  readFragment,
  type Unoffered,
  variantId,
  variantLabel,
} from "./variant-input";

// The splice look-up page's one client island (docs/design/splice-lookup.md). A curator types a
// variant; the page asks Themis for SpliceAI2's scores and, from this browser, public services
// for SpliceAI1, Pangolin and the other scores, and draws every answer in one results area.
// No answer waits for another, and none fails with another. The look-up on screen is the one the
// address's fragment states, so a look-up can be linked, and the browser's back button walks
// through them.
//
// Nothing here navigates through the app's router: the page is served with a content security
// policy of its own, which a navigation inside the running app would carry to another page.

/** What the page asks beyond its own address: Themis for SpliceAI2, and the outside services. */
export interface LookupServices {
  predictSpliceAi2(
    variant: string,
    signal: AbortSignal,
  ): Promise<SpliceAi2Outcome>;
  fetchJson: FetchJson;
}

const browserServices: LookupServices = {
  predictSpliceAi2: (variant, signal) =>
    workbench.predictSpliceAi2({ variant }, { signal }),
  fetchJson: browserFetchJson,
};

/** The fragment of the page's address, as the page reads and writes it. */
export interface Address {
  /** The fragment now, with its `#`, or empty. */
  read(): string;
  /** Go to `fragment` in this document: as a new entry of the browser's history, or in place of
   *  the current one. */
  write(fragment: string, how: "push" | "replace"): void;
  /** Call `onChange` whenever the fragment changed, by a `write` as by the back button. Returns
   *  how to stop. */
  subscribe(onChange: () => void): () => void;
}

/** The browser's own address. A change of the fragment alone stays in the document, so the
 *  document's policy stays the page's own. */
const browserAddress: Address = {
  read: () => window.location.hash,
  write(fragment, how) {
    if (how === "replace") window.location.replace(fragment);
    else window.location.hash = fragment;
  },
  subscribe(onChange) {
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  },
};

const loadSpliceIgv: LoadIgv = loadIgvWith([SPLICE_PREDICTION_TRACK]);

/** One ask of a service: kept while the page is open, and never repeated by itself, since each
 *  repeat is a request to a service that asks for interactive use alone. */
const ASKED_ONCE = {
  staleTime: Number.POSITIVE_INFINITY,
  gcTime: Number.POSITIVE_INFINITY,
  retry: false,
  refetchOnWindowFocus: false,
  refetchOnReconnect: false,
} as const;

const UNOFFERED_TEXT: Record<Unoffered, string> = {
  genome:
    "This link asks for a genome build other than GRCh38. This page reads all coordinates as GRCh38, where the same numbers are a different position, so the page did not look up the variant.",
  geneSet:
    "This link asks for the comprehensive Gencode gene set. This page only asks the Broad Institute's services for the basic gene set, so the SpliceAI1 and Pangolin tables show transcripts from the basic gene set.",
};

const OPTION = "flex items-center gap-[7px] text-[13px] text-ink-label";
const OPTION_BOX = "size-[14px] accent-teal-fg";
/** The name of the tables a group of options applies to, over the group. */
const OPTION_SCOPE = "text-[11.5px] text-ink-faint";

const EMPTY_FIELDS: FormFields = {
  variant: "",
  distance: String(DEFAULT_DISTANCE),
  mask: false,
  refAlt: false,
};

/** What the page did with what was typed: read it as coordinates or as a position with no
 *  alleles, or asked GeneBe. */
type Resolution =
  | { kind: "typed"; coordinates: Coordinates }
  | { kind: "position"; position: Position }
  | { kind: "translating" }
  | { kind: "unreachable" }
  | { kind: "genebe"; translation: Translation };

/** Whether two look-ups ask every service the same thing: they may differ in what the tables show
 *  of the answers. */
function sameRequests(a: Lookup, b: Lookup): boolean {
  return (
    a.variant === b.variant && a.distance === b.distance && a.mask === b.mask
  );
}

/** Whether a service answered for `asked`, whatever spelling of the chromosome it answers with. */
function sameChromosome(answered: string, asked: string): boolean {
  const plain = (chrom: string): string => {
    const name = chrom.replace(/^chr/i, "").toUpperCase();
    return name === "MT" ? "M" : name;
  };
  return plain(answered) === plain(asked);
}

/** The prefix of every query of the page, by which the look-up on screen is asked again. */
const QUERIES = "splice-lookup";

function Lookups({
  endpoints,
  examples,
  services,
  address,
  loadIgv,
}: {
  endpoints: SpliceLookupEndpoints;
  examples: readonly string[];
  services: LookupServices;
  address: Address;
  loadIgv: LoadIgv;
}): React.ReactElement {
  const variantInputId = useId();
  const distanceInputId = useId();
  const [fields, setFields] = useState<FormFields>(EMPTY_FIELDS);
  const queryClient = useQueryClient();
  const [lookup, setLookup] = useState<Lookup | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [unoffered, setUnoffered] = useState<Unoffered[]>([]);

  // The look-up on screen, for the callbacks that compare a new one with it.
  const onScreen = useRef<Lookup | null>(null);
  const take = useCallback((next: Lookup | null): void => {
    onScreen.current = next;
    setLookup(next);
  }, []);

  /** Take the look-up that the address states. The form is filled in from the address, except
   *  where the address states the look-up already on screen: the form may then hold what a curator
   *  is typing next. */
  const follow = useCallback((): void => {
    const read = readFragment(address.read());
    setUnoffered(read.unoffered);
    if (read.fields === null) {
      take(null);
      setProblem(null);
      return;
    }
    const judged = read.unoffered.includes("genome")
      ? { problem: null }
      : lookupOf(read.fields);
    if ("problem" in judged) {
      setFields(read.fields);
      take(null);
      setProblem(judged.problem);
      return;
    }
    setProblem(null);
    const before = onScreen.current;
    if (before !== null && sameRequests(before, judged.lookup)) {
      const { refAlt } = judged.lookup;
      setFields((typing) => ({ ...typing, refAlt }));
      take(judged.lookup);
      return;
    }
    setFields(read.fields);
    take(judged.lookup);
  }, [address, take]);

  useEffect(() => {
    follow();
    return address.subscribe(follow);
  }, [address, follow]);

  /** Look up what the form states. A new look-up is written into the address, which the page then
   *  follows. For the look-up already on screen the page drops every answer it shows and asks each
   *  service again, once: a name's translation first, and the rest when GeneBe has answered. */
  const submit = (submitted: FormFields): void => {
    const judged = lookupOf(submitted);
    if ("problem" in judged) {
      setProblem(judged.problem);
      return;
    }
    const fragment = fragmentOf(judged.lookup);
    const before = onScreen.current;
    if (before !== null && fragmentOf(before) === fragment) {
      setProblem(null);
      const { variant } = judged.lookup;
      if (
        parseCoordinates(variant) !== null ||
        parsePosition(variant) !== null
      ) {
        void queryClient.resetQueries({ queryKey: [QUERIES], type: "active" });
      } else {
        // While GeneBe is asked again the page holds no coordinates, so a request that rests on
        // them would be dropped half way. Their answers are only let go of here, and the page asks
        // for them anew with the coordinates of GeneBe's new answer.
        void queryClient.resetQueries({
          queryKey: [QUERIES, "genebe"],
          type: "active",
        });
        for (const query of queryClient
          .getQueryCache()
          .findAll({ queryKey: [QUERIES], type: "active" })) {
          if (query.queryKey[1] !== "genebe") query.reset();
        }
      }
      // A link may state the look-up in fewer words than the page writes it in.
      if (address.read() !== fragment) address.write(fragment, "replace");
      return;
    }
    address.write(fragment, "push");
  };

  const typedText = lookup?.variant ?? null;
  const typed = useMemo(
    () => (typedText === null ? null : parseCoordinates(typedText)),
    [typedText],
  );
  // A position with no alleles, which SpliceAI1 and Pangolin score with the reference sequence
  // alone. It is no variant, so it has no name to translate and nothing else is asked about it.
  const position = useMemo(
    () => (typedText === null ? null : parsePosition(typedText)),
    [typedText],
  );
  const name = typed === null && position === null ? typedText : null;

  const translation = useQuery({
    queryKey: [QUERIES, "genebe", name],
    queryFn: ({ signal }) => {
      if (name === null) throw new Error("no name to translate");
      return translate(endpoints.genebe, name, services.fetchJson, signal);
    },
    enabled: name !== null,
    ...ASKED_ONCE,
  });

  const resolution: Resolution | null =
    lookup === null
      ? null
      : typed !== null
        ? { kind: "typed", coordinates: typed }
        : position !== null
          ? { kind: "position", position }
          : translation.isPending || translation.isFetching
            ? { kind: "translating" }
            : translation.isError
              ? { kind: "unreachable" }
              : { kind: "genebe", translation: translation.data };
  const translated =
    name !== null &&
    !translation.isPending &&
    !translation.isFetching &&
    translation.data?.kind === "translated"
      ? translation.data.coordinates
      : null;
  const coordinates: Coordinates | null = typed ?? translated;
  const id = coordinates === null ? null : variantId(coordinates);
  const distance = lookup?.distance ?? DEFAULT_DISTANCE;
  const mask = lookup?.mask ?? false;

  const spliceai2 = useQuery({
    queryKey: [QUERIES, "spliceai2", id],
    queryFn: ({ signal }) => {
      if (id === null) throw new Error("no variant to ask about");
      return services.predictSpliceAi2(id, signal);
    },
    enabled: id !== null,
    ...ASKED_ONCE,
  });

  /** One request to a prediction service, read by `reader`. For a variant too long for the
   *  service's request nothing is sent. An answer about another chromosome than the one asked
   *  about is not the answer to this request, and none of it is drawn. */
  const predicted = async <Answer extends { chrom: string }>(
    endpoint: string,
    reader: (status: number, body: unknown) => Outcome<Answer>,
    signal: AbortSignal,
  ): Promise<Outcome<Answer>> => {
    if (coordinates === null) throw new Error("no variant to ask about");
    const url = predictionUrl(endpoint, coordinates, { distance, mask });
    if (url === null) {
      return {
        kind: "notAsked",
        message: `This variant is too long for the Broad Institute's services. The services accept a request of up to ${MAX_QUERY_LENGTH.toLocaleString("en")} characters, and the alleles of this variant make the request longer.`,
      };
    }
    const { status, body } = await services.fetchJson(url, signal);
    const outcome = reader(status, body);
    return outcome.kind === "answer" &&
      !sameChromosome(outcome.answer.chrom, coordinates.chrom)
      ? { kind: "unreadable" }
      : outcome;
  };

  const spliceai = useQuery({
    queryKey: [QUERIES, "spliceai", id, distance, mask],
    queryFn: ({ signal }) =>
      predicted(endpoints.spliceai, readSpliceAi, signal),
    enabled: id !== null,
    ...ASKED_ONCE,
  });
  const pangolin = useQuery({
    queryKey: [QUERIES, "pangolin", id, distance, mask],
    queryFn: ({ signal }) =>
      predicted(endpoints.pangolin, readPangolin, signal),
    enabled: id !== null,
    ...ASKED_ONCE,
  });
  /** One request to a prediction service about the position, read by `reader`. As for a variant,
   *  an answer about another chromosome than the one asked about is not drawn. */
  const predictedAt = async <Answer extends { chrom: string }>(
    endpoint: string,
    reader: (status: number, body: unknown) => Outcome<Answer>,
    signal: AbortSignal,
  ): Promise<Outcome<Answer>> => {
    if (position === null) throw new Error("no position to ask about");
    const { status, body } = await services.fetchJson(
      referenceUrl(endpoint, position, distance),
      signal,
    );
    const outcome = reader(status, body);
    return outcome.kind === "answer" &&
      !sameChromosome(outcome.answer.chrom, position.chrom)
      ? { kind: "unreadable" }
      : outcome;
  };
  const at = position === null ? null : positionId(position);
  const spliceaiReference = useQuery({
    queryKey: [QUERIES, "spliceai-reference", at, distance],
    queryFn: ({ signal }) =>
      predictedAt(endpoints.spliceai, readSpliceAiReference, signal),
    enabled: at !== null,
    ...ASKED_ONCE,
  });
  const pangolinReference = useQuery({
    queryKey: [QUERIES, "pangolin-reference", at, distance],
    queryFn: ({ signal }) =>
      predictedAt(endpoints.pangolin, readPangolinReference, signal),
    enabled: at !== null,
    ...ASKED_ONCE,
  });

  const scoreLookup = useQuery({
    queryKey: [QUERIES, "other", id],
    queryFn: async ({ signal }) => {
      if (coordinates === null) throw new Error("no variant to ask about");
      const { status, body } = await services.fetchJson(
        otherScoresUrl(endpoints.scoreLookup, coordinates),
        signal,
      );
      return readOtherScores(status, body);
    },
    enabled: id !== null,
    ...ASKED_ONCE,
  });
  const gnomad = useQuery({
    queryKey: [QUERIES, "gnomad", id],
    queryFn: async ({ signal }) => {
      if (coordinates === null) throw new Error("no variant to ask about");
      const request = gnomadRequest(endpoints.gnomad, coordinates);
      const { status, body } = await services.fetchJson(request.url, signal, {
        body: request.body,
      });
      return readGnomad(status, body);
    },
    enabled: id !== null,
    ...ASKED_ONCE,
  });
  const myvariant = useQuery({
    queryKey: [QUERIES, "myvariant", id],
    queryFn: async ({ signal }) => {
      if (coordinates === null) throw new Error("no variant to ask about");
      const { status, body } = await services.fetchJson(
        myvariantUrl(endpoints.myvariant, coordinates),
        signal,
      );
      return readMyvariant(status, body);
    },
    enabled: id !== null,
    ...ASKED_ONCE,
  });
  // What the variant does to each transcript, which GeneBe states. A name's translation holds it
  // already; typed coordinates are asked about here.
  const annotation = useQuery({
    queryKey: [QUERIES, "consequences", typed === null ? null : id],
    queryFn: async ({ signal }) => {
      if (typed === null) throw new Error("no coordinates to ask about");
      const { status, body } = await services.fetchJson(
        consequencesUrl(endpoints.genebe, typed),
        signal,
      );
      return readAnnotation(status, body);
    },
    enabled: typed !== null,
    ...ASKED_ONCE,
  });
  // The tables do not wait for the consequences, and stand without them where GeneBe gives none.
  const consequences =
    typed !== null
      ? !annotation.isFetching && annotation.data?.kind === "consequences"
        ? annotation.data.consequences
        : null
      : translated !== null && translation.data?.kind === "translated"
        ? translation.data.consequences
        : null;
  // GeneBe was asked about typed coordinates and gave no answer the page reads, which is not the
  // same as GeneBe having no consequence for the variant.
  const consequencesFailed =
    typed !== null &&
    !annotation.isFetching &&
    (annotation.isError || annotation.data?.kind === "failed");

  /** The REF and ALT columns are drawn from the answers on screen, so the choice takes effect at
   *  once and asks nothing; the address keeps it in the current entry. */
  const showRefAlt = (refAlt: boolean): void => {
    setFields({ ...fields, refAlt });
    if (lookup !== null && refAlt !== lookup.refAlt) {
      address.write(fragmentOf({ ...lookup, refAlt }), "replace");
    }
  };

  const settled = <Answer,>(query: {
    isPending: boolean;
    isFetching: boolean;
    data: Outcome<Answer> | undefined;
  }): Answer | null =>
    !query.isPending && !query.isFetching && query.data?.kind === "answer"
      ? query.data.answer
      : null;
  const spliceai2Scores =
    id !== null &&
    !spliceai2.isPending &&
    !spliceai2.isFetching &&
    spliceai2.data?.outcome.case === "scores"
      ? spliceai2.data.outcome.value
      : null;
  const spliceai2Drawn = useMemo(
    () => (spliceai2Scores === null ? null : drawableTable(spliceai2Scores)),
    [spliceai2Scores],
  );
  const spliceaiAnswer = id === null ? null : settled(spliceai);
  const pangolinAnswer = id === null ? null : settled(pangolin);
  const spliceaiReferenceAnswer =
    at === null ? null : settled(spliceaiReference);
  const pangolinReferenceAnswer =
    at === null ? null : settled(pangolinReference);
  const genomeScores = useMemo((): GenomeScores | null => {
    if (position !== null) {
      return spliceaiReferenceAnswer === null &&
        pangolinReferenceAnswer === null
        ? null
        : {
            kind: "position",
            asked: position,
            distance,
            spliceai: spliceaiReferenceAnswer,
            pangolin: pangolinReferenceAnswer,
          };
    }
    if (
      coordinates === null ||
      (spliceai2Drawn === null &&
        spliceaiAnswer === null &&
        pangolinAnswer === null)
    ) {
      return null;
    }
    return {
      kind: "variant",
      asked: coordinates,
      distance,
      spliceai2: spliceai2Drawn,
      spliceai: spliceaiAnswer,
      pangolin: pangolinAnswer,
    };
  }, [
    position,
    spliceaiReferenceAnswer,
    pangolinReferenceAnswer,
    coordinates,
    distance,
    spliceai2Drawn,
    spliceaiAnswer,
    pangolinAnswer,
  ]);
  return (
    <FrameScrollArea className="px-[56px] py-[32px]">
      <div className="mx-auto flex max-w-[1100px] flex-col gap-[22px]">
        <form
          data-section="lookup-form"
          onSubmit={(event) => {
            event.preventDefault();
            submit(fields);
          }}
          className="flex flex-col gap-[10px] rounded-card border border-line-primary bg-white px-[20px] py-[18px]"
        >
          <label
            htmlFor={variantInputId}
            className="text-[13px] font-semibold text-ink-label"
          >
            Variant
          </label>
          <div className="flex flex-wrap items-center gap-[10px]">
            <input
              id={variantInputId}
              name="variant"
              type="text"
              value={fields.variant}
              onChange={(event) =>
                setFields({ ...fields, variant: event.target.value })
              }
              placeholder="chr8-140300616-T-G"
              autoComplete="off"
              autoCapitalize="off"
              spellCheck={false}
              aria-invalid={problem !== null}
              className="h-[38px] min-w-[280px] flex-1 rounded-field border border-line-input bg-white px-[12px] font-mono text-[13.5px] text-ink-body outline-none placeholder:text-ink-ghost focus:shadow-focus-ring aria-invalid:border-error-text"
            />
            <button
              type="submit"
              className="h-[38px] rounded-field bg-primary px-[18px] text-[13.5px] font-semibold text-primary-foreground hover:bg-primary-hover focus-visible:shadow-focus-ring"
            >
              Look up
            </button>
          </div>
          {/* The options stand with the form, as on the Broad Institute's page, each under the
              name of the tables it applies to. */}
          <div
            data-part="options"
            className="flex flex-wrap items-start gap-x-[28px] gap-y-[8px]"
          >
            <fieldset className="flex flex-col gap-[4px]">
              <legend className={OPTION_SCOPE}>SpliceAI1 and Pangolin</legend>
              <span className="flex flex-wrap items-center gap-x-[18px] gap-y-[6px]">
                <span className="flex items-center gap-[8px]">
                  <label htmlFor={distanceInputId} className={OPTION}>
                    <Hinted
                      hint={
                        <HintText>
                          SpliceAI1 and Pangolin look for changes within this
                          many bases on each side of the variant. The default is{" "}
                          {DEFAULT_DISTANCE} and the maximum is{" "}
                          {MAX_DISTANCE.toLocaleString("en-US")}.
                        </HintText>
                      }
                    >
                      Max distance
                    </Hinted>
                  </label>
                  <input
                    id={distanceInputId}
                    name="distance"
                    inputMode="numeric"
                    value={fields.distance}
                    onChange={(event) =>
                      setFields({ ...fields, distance: event.target.value })
                    }
                    autoComplete="off"
                    className="h-[30px] w-[78px] rounded-field border border-line-input bg-white px-[9px] font-mono text-[12.5px] text-ink-body outline-none focus:shadow-focus-ring"
                  />
                </span>
                <label className={OPTION}>
                  <input
                    type="checkbox"
                    name="mask"
                    checked={fields.mask}
                    onChange={(event) =>
                      setFields({ ...fields, mask: event.target.checked })
                    }
                    className={OPTION_BOX}
                  />
                  <Hinted
                    hint={
                      <HintText>
                        With masked scores, the tables show 0 for a change that
                        strengthens an annotated splice site or weakens an
                        unannotated splice site. The developers of SpliceAI1
                        recommend masked scores for variant interpretation and
                        unmasked scores for alternative splicing analysis.
                        Masking does not apply to a position without alleles,
                        because there is no change to mask.
                      </HintText>
                    }
                  >
                    Masked scores
                  </Hinted>
                </label>
              </span>
            </fieldset>
            <fieldset className="flex flex-col gap-[4px]">
              <legend className={OPTION_SCOPE}>
                SpliceAI2, SpliceAI1 and Pangolin
              </legend>
              <span className="flex h-[30px] items-center">
                <label className={OPTION}>
                  <input
                    type="checkbox"
                    name="show-ref-alt"
                    checked={fields.refAlt}
                    onChange={(event) => showRefAlt(event.target.checked)}
                    className={OPTION_BOX}
                  />
                  <Hinted
                    hint={
                      <HintText>
                        This option adds a REF score column and an ALT score
                        column to each table. The REF score is the model&apos;s
                        score for the affected position with the reference
                        sequence, and the ALT score is the model&apos;s score
                        with the alternate sequence. A Δ score is the difference
                        between the REF score and the ALT score. For a position
                        without alleles, the tables show only the REF score.
                      </HintText>
                    }
                  >
                    REF &amp; ALT scores
                  </Hinted>
                </label>
              </span>
            </fieldset>
          </div>
          <p className="max-w-[820px] text-[12.5px] leading-[1.5] text-ink-muted">
            Enter a variant as GRCh38 coordinates, an HGVS name, an rs id or a
            protein change. If the text is not coordinates, the page sends it as
            typed to GeneBe, a public service, and GeneBe translates it into
            coordinates. For a position without alleles, such as chr8:140300616,
            SpliceAI1 and Pangolin score the reference sequence. Changes to max
            distance and masked scores take effect with the next look-up.
          </p>
          {examples.length > 0 && (
            <p
              data-part="examples"
              className="flex flex-wrap items-baseline gap-x-[14px] gap-y-[2px] text-[12.5px] text-ink-muted"
            >
              <span>Examples</span>
              {examples.map((example) => (
                // A link to a fragment of this document: the browser stays in the document.
                <a
                  key={example}
                  href={fragmentOf({
                    variant: example,
                    distance: DEFAULT_DISTANCE,
                    mask: false,
                    refAlt: false,
                  })}
                  className="font-mono text-[12px] text-agent-fg underline decoration-agent-border underline-offset-[3px] hover:decoration-agent-fg"
                >
                  {example}
                </a>
              ))}
            </p>
          )}
          {problem !== null && (
            <p
              role="alert"
              data-part="input-problem"
              className="text-[13px] text-error-text"
            >
              {problem}
            </p>
          )}
          {unoffered.map((what) => (
            <Notice key={what} tone="caution" role="status">
              <p>{UNOFFERED_TEXT[what]}</p>
            </Notice>
          ))}
          <p
            role="status"
            data-part="resolution"
            className="text-[13px] text-ink-body"
          >
            {resolution === null ? (
              ""
            ) : resolution.kind === "typed" ? (
              <>
                The page read the input as{" "}
                <span className="font-mono text-[12.5px] font-medium text-ink-primary">
                  {variantLabel(resolution.coordinates)}
                </span>
                .
              </>
            ) : resolution.kind === "position" ? (
              <>
                The page read the input as the position{" "}
                <span className="font-mono text-[12.5px] font-medium text-ink-primary">
                  {positionLabel(resolution.position)}
                </span>{" "}
                without alleles, so SpliceAI1 and Pangolin score the reference
                sequence around this position.
              </>
            ) : resolution.kind === "translating" ? (
              "Asking GeneBe for the variant's coordinates…"
            ) : resolution.kind === "unreachable" ? (
              <span className="text-error-text">
                This browser could not reach GeneBe, so GeneBe did not translate
                the name. Enter the variant as coordinates, or look up the name
                again.
              </span>
            ) : resolution.translation.kind === "untranslated" ? (
              <span className="text-error-text">
                {resolution.translation.message}
              </span>
            ) : (
              <>
                GeneBe translated the name to{" "}
                <span className="font-mono text-[12.5px] font-medium text-ink-primary">
                  {variantLabel(resolution.translation.coordinates)}
                </span>
                .
                {resolution.translation.note !== null &&
                  ` ${resolution.translation.note}`}
              </>
            )}
          </p>
        </form>

        {position !== null && (
          <PositionResults
            asked={position}
            distance={distance}
            spliceai={spliceaiReference}
            pangolin={pangolinReference}
          >
            <GenomeView
              scores={genomeScores}
              tracks={endpoints.tracks}
              loadIgv={loadIgv}
            />
          </PositionResults>
        )}
        {coordinates !== null && (
          <Results
            asked={coordinates}
            distance={distance}
            mask={mask}
            refAlt={lookup?.refAlt ?? false}
            spliceai2={spliceai2}
            spliceai2Table={spliceai2Drawn}
            spliceai={spliceai}
            pangolin={pangolin}
            scoreLookup={scoreLookup}
            gnomad={gnomad}
            myvariant={myvariant}
            consequences={consequences}
            consequencesFailed={consequencesFailed}
          >
            <GenomeView
              scores={genomeScores}
              tracks={endpoints.tracks}
              loadIgv={loadIgv}
            />
          </Results>
        )}
      </div>
    </FrameScrollArea>
  );
}

export function SpliceLookup({
  endpoints,
  examples,
  services = browserServices,
  address = browserAddress,
  loadIgv = loadSpliceIgv,
}: {
  /** Where the page sends its requests outside the Workbench rpc. */
  endpoints: SpliceLookupEndpoints;
  /** Variants the page offers to try, as a curator would type them. */
  examples: readonly string[];
  /** What the page asks, where it is not the browser's own Workbench client and `fetch`. */
  services?: LookupServices;
  /** The address the look-up is kept in, where it is not the browser's own. */
  address?: Address;
  /** How the genome view gets igv.js. */
  loadIgv?: LoadIgv;
}): React.ReactElement {
  // A client of the page's own: every answer is held for as long as the page is, and goes with it.
  const [queryClient] = useState(() => new QueryClient());
  return (
    <QueryClientProvider client={queryClient}>
      <Lookups
        endpoints={endpoints}
        examples={examples}
        services={services}
        address={address}
        loadIgv={loadIgv}
      />
    </QueryClientProvider>
  );
}
