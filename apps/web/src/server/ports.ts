import type { GetAccessResponse } from "@/gen/themis/rpc/auth_pb";
import type {
  LocateResponse,
  PaperInfo,
  Representation,
} from "@/models/literature";
import type {
  DescribeProjectFamilyResponse,
  ListProjectFamiliesResponse,
} from "@/models/sample-metadata";
import type {
  PublishIntent,
  PublishResponse,
  RefDocSnapshot,
  SignPackUrlsResponse,
} from "@/models/sheaf";
import type {
  Analysis,
  AnalysisInputs,
  Effort,
  PollResponse,
  Project,
  ThreadResponse,
} from "@/models/workbench";
import type { SessionClinVarMask } from "./clinvar-mask";
import type { SessionDataScope } from "./data-scope";
import type { RangedBytes, RangedRead } from "./ranged-read";

// The server's ports — what an adapter implements. `AnalysisDataPlane` is the raw,
// unauthorized persistence layer; `ProjectMembership` is the caller's Projects for one request.
// RPC handlers reach neither directly: `AuthorizedBackend` (authorized-backend.ts)
// wraps the pair, bound to the verified user, and `userContext` is its sole
// constructor — so every access is membership-scoped by construction. See
// docs/design/workspace-model.md (Authorization) and docs/design/security.md.
//
// The methods return protobuf-es view-model messages (constructed with `create`), which
// Connect serializes as they are.

export interface CreateAnalysisInput {
  // What the Analysis was asked to do: the scenario and its inputs. The agent's kickoff text is
  // rendered from these (server/kickoff.ts), never supplied by the caller.
  inputs: AnalysisInputs;
  // The Project the analysis lands in — named by the caller and membership-verified
  // by `AuthorizedBackend`, not chosen by the data plane.
  projectId: string;
  // The verified caller, recorded as the analysis creator.
  userEmail: string;
  // What to store with the Analysis's session.
  session: SessionAttributes;
  // What the request states about how the run is carried out.
  run: RunSettings;
}

/** The model and the effort level a create request states for its run
 *  (docs/design/agent-runtime.md, "The model and effort of an Analysis"). Each is stated or left
 *  to the deployment by itself. */
export interface RunSettings {
  /** One of the ids the deployment offers; undefined for the deployment's default model. */
  readonly modelId: string | undefined;
  /** `Effort.UNSPECIFIED` for the level the deployment's agent declares. */
  readonly effort: Effort;
}

/** What a session is stored with beside its Project and its Analysis: the data scope and the
 *  ClinVar mask a service resolves from the session's token. */
export interface SessionAttributes {
  readonly dataScope: SessionDataScope;
  readonly clinvarMask: SessionClinVarMask;
}

/** A created Analysis, and the attributes the adapter stored with its session. */
export interface CreatedAnalysis {
  analysis: Analysis;
  session: SessionAttributes;
}

/** Raw analysis persistence + retrieval, with NO authorization. Only the
 *  composition root and `AuthorizedBackend` hold one; a handler never does. The live
 *  adapter composes SQL / Anthropic / KMS / GCS behind these methods.
 *
 *  A run whose session the platform does not hold (`lib/harness.ts`) is served differently by the
 *  four session-touching methods, and an implementation owes the same shape: `pollEvents` answers
 *  with no events and whatever document version the store has, since the version signal rides on
 *  that response and the pane has no other source; `getThread`, `steerAnalysis` and
 *  `interruptAnalysis` raise `UnmanagedSessionError`. Everything else is the same for either. */
export interface AnalysisDataPlane {
  /** Create the analysis and kick off its agent session: mint the id + session, store the
   *  session's attributes, seed the run, and return the new row with the attributes it stored. The
   *  row states the model and the effort level the session runs on, also where `input.run` states
   *  neither. Trusts `input.run.modelId` to be one of `offeredModels`. */
  createAnalysis(input: CreateAnalysisInput): Promise<CreatedAnalysis>;

  /** The ids of the models the deployment offers for an Analysis, at least one and none twice. The
   *  first is the default, which an Analysis runs on unless its create request names another. */
  offeredModels(): readonly string[];

  /** Analyses in the given Projects, newest first — the session switcher's source.
   *  An empty Project set yields no rows. */
  listAnalysesIn(projectIds: readonly string[]): Promise<Analysis[]>;

  /** One liveness tick: the FULL projected event list and the working-document
   *  version signal. `workspace_tip` is left unset: `AuthorizedBackend` reads it off
   *  the workspace repository. Takes the analysis row rather than its id — the caller
   *  has already read it to authorize the access, and the run's session lives on it. */
  pollEvents(analysis: Analysis): Promise<PollResponse>;

  /** One spawned thread's own projected stream — the body an expanded sub-agent card
   *  reveals. Takes the analysis row as `pollEvents` does; the thread is looked up in
   *  the row's session (the `ThreadRequest` proto comment has the why). Raises
   *  `ResourceNotFoundError` for a thread that session does not hold. */
  getThread(analysis: Analysis, threadId: string): Promise<ThreadResponse>;

  /** Append a curator turn to the run's session — the same `user.message` send that
   *  seeded it. Takes the analysis row for the reason `pollEvents` does, and because
   *  the row having been resolved is the precondition behind the send's failure
   *  handling (see the live adapter). */
  steerAnalysis(analysis: Analysis, text: string): Promise<void>;

  /** Halt the run's current step — the session goes idle, any in-flight tool call
   *  closed with an error result. A no-op against a run that is already idle, so a
   *  caller may race a step completing. Takes the analysis row for the reason
   *  `steerAnalysis` does. */
  interruptAnalysis(analysis: Analysis): Promise<void>;

  /** One analysis by id — the row every point access authorizes against, since it
   *  carries the owning Project. Raises `ResourceNotFoundError` when the analysis is
   *  unknown: the same not-found a non-member gets, so a caller can never
   *  distinguish "outside my Projects" from "does not exist". */
  getAnalysis(analysisId: string): Promise<Analysis>;
}

/** What the person behind an authenticated email may reach: the auth service's answer from the ACL
 *  file (docs/design/access-control.md), or the fixture's seeded one offline. */
export interface AccessPort {
  getAccess(email: string): Promise<GetAccessResponse>;
}

/** One caller's Project membership, for one request: the access boundary `AuthorizedBackend`
 *  checks every Project and Analysis against. */
export interface ProjectMembership {
  isMember(projectId: string): boolean;

  /** Every Project the caller belongs to, ordered by id. Empty ⇒ the caller can reach no Project
   *  (default-deny). */
  projects(): Project[];
}

/** A stored content object and how to serve it. Backend-neutral: the object lives in a GCS bucket
 *  (live) or the fixture's in-memory store (fixture). `mediaType` / `downloadName` come from the
 *  resolving surface and drive the egress typing the `ContentPort` applies. */
export interface ContentObject {
  bucket: string;
  object: string;
  mediaType: string;
  downloadName?: string;
}

/** Serves a stored object to the browser. The live implementation signs a short-lived V4 read URL and
 *  answers a `302` (the bytes then flow browser↔GCS, never through the BFF); the fixture streams the
 *  seeded bytes with the egress headers. A reusable primitive, today serving the literature corpus:
 *  each content surface resolves its own objects — bounding which bucket it trusts — and hands them
 *  here. */
export interface ContentPort {
  serve(object: ContentObject): Promise<Response>;
}

/** Which object of a paper to fetch. Mirrors the literature proto's ResolveContent selector. */
export type ContentSelector =
  | { kind: "markdown" }
  | { kind: "pdf" }
  | { kind: "file"; name: string };

/** The literature read surface the pane needs. Unlike the data plane it is NOT
 *  Project-scoped: a paper is a shared-corpus resource, gated on admission at the route, so routes reach it
 *  directly (no `AuthorizedBackend`). The fixture serves a seeded corpus offline; the live adapter
 *  calls the evidence gRPC service and resolves each object through an injected `ContentPort`. */
export interface LiteraturePort {
  /** The paper's representations, default representation, and files. Raises
   *  `ResourceNotFoundError` for an unknown doc_id. */
  describePaper(docId: string): Promise<PaperInfo>;

  /** Serve the selected object: resolve it to a `ContentObject` and hand it to the `ContentPort` (a
   *  signed-URL `302` live, the seeded bytes offline). Raises `ResourceNotFoundError` for an unknown
   *  doc_id or an object the paper lacks. */
  serveContent(docId: string, selector: ContentSelector): Promise<Response>;

  /** Locate a citation's quote within a representation — code-point offsets for markdown, a page
   *  region for a PDF, or a `not_located` result when the quote is absent (a first-class outcome
   *  the pane shows as a warning chip). Raises `ResourceNotFoundError` for an unknown doc_id. */
  locate(
    docId: string,
    quote: string,
    representation: Representation,
  ): Promise<LocateResponse>;
}

/** An Analysis's workspace repository, as the browser's own copy of it reaches it
 *  (docs/design/workbench-workspace.md): the ref document, signed download URLs for the packs it
 *  lists, and a publish of a commit the browser built. Raw like the data plane, with NO
 *  authorization: each method takes the analysis row `AuthorizedBackend` already authorized, and the
 *  live adapter names that Analysis to the sheaf service through a session it derives from the row.
 *
 *  Each method answers with the sheaf service's own message and raises the service's refusals as the
 *  typed errors the Workbench contract passes through; any other failure propagates, to be masked. */
export interface WorkspaceRepository {
  /** The ref document and its generation; an unset document is a repository that does not exist
   *  yet. Raises `WorkspaceDamagedError` for a stored document the service cannot parse.
   *  `signal` is the caller's request: the read stops when it goes. */
  readRefDoc(analysis: Analysis, signal: AbortSignal): Promise<RefDocSnapshot>;

  /** A download URL, size and expiry for each pack, in the order asked. Raises
   *  `WorkspacePackNotListedError` when one is not listed by the current ref document, and
   *  `WorkspaceDamagedError` for a listed pack the store does not hold or a stored document the
   *  service cannot parse. `signal` as `readRefDoc`'s. */
  signPackUrls(
    analysis: Analysis,
    packIds: readonly string[],
    signal: AbortSignal,
  ): Promise<SignPackUrlsResponse>;

  /** Publish `intent` with the bytes of each pack it declares, in declared order. Raises
   *  `WorkspacePublishError` for the four outcomes the browser acts on, and `WorkspaceDamagedError`
   *  for a stored document the service cannot parse. Takes no signal: the message is whole once it
   *  arrives, so a publish outlives a browser that stopped waiting, and a retry of it settles as
   *  landed. */
  publish(
    analysis: Analysis,
    intent: PublishIntent,
    packs: readonly Uint8Array[],
  ): Promise<PublishResponse>;

  /** The bytes behind a URL `signPackUrls` minted, for a backend whose URLs point at the BFF rather
   *  than at the bucket. Raises `ResourceNotFoundError` for a pack the repository does not hold, and
   *  on a backend whose URLs never point here. */
  servePack(analysis: Analysis, packId: string): Promise<Response>;
}

/** A Project's families as the site's sample registry holds them, read through the sample metadata
 *  service's two web rpcs (docs/design/project-families.md). Raw like the data plane, with NO
 *  authorization: each method takes the Project `AuthorizedBackend` already found the caller to be
 *  a member of, and the service trusts it. The fixture serves a seeded registry offline; the live
 *  adapter calls the service as the web tier, with no session.
 *
 *  Each method answers with the service's own message and raises `ResourceNotFoundError` where the
 *  registry holds no dataset for the Project, `RegistryFaultError` for a fault in the registry's
 *  records or a Project beyond a bound, and `RegistryUnavailableError` where no answer could be had.
 *  `signal` is the caller's request: the read stops when it goes. */
export interface ProjectFamiliesPort {
  /** Every family of the Project's dataset with its members. */
  listProjectFamilies(
    projectId: string,
    signal: AbortSignal,
  ): Promise<ListProjectFamiliesResponse>;

  /** One family's clinical record. Raises `ResourceNotFoundError` for a family the Project's
   *  dataset does not hold, too. */
  describeProjectFamily(
    projectId: string,
    familyId: string,
    signal: AbortSignal,
  ): Promise<DescribeProjectFamilyResponse>;
}

/** One of the two files of a sample's aligned reads. */
export type ReadsFile = "reads" | "index";

/** The aligned reads of a family's samples, read for the reads view
 *  (docs/design/access-control.md, "The web tier serves a family's reads to a member of the
 *  Project"). Raw like the data plane, with NO authorization: the method takes the Project and the
 *  family of an Analysis `AuthorizedBackend` already authorized. The live adapter asks the sample
 *  metadata service where the file lies and reads it only from the Project's dataset storage, as the
 *  web service's own account; the fixture reads seeded files offline. */
export interface ReadsPort {
  /** Read one file of the sample's aligned reads, or a part of it. Raises `ResourceNotFoundError`
   *  where the Project's dataset holds no such family, the sample is no sample of the family, or
   *  the sample has no aligned reads; `RegistryFaultError` and `RegistryUnavailableError` as
   *  `ProjectFamiliesPort` raises them; `StorageMissingError` where storage holds no file where the
   *  registry places one, `StorageRefusedError` where storage refuses the read, and
   *  `StorageUnavailableError` where it gives no usable answer. A read of the part's bytes that
   *  fails errors its stream with one of those three. */
  readSampleReads(
    sample: { projectId: string; familyId: string; sampleId: string },
    file: ReadsFile,
    read: RangedRead,
  ): Promise<RangedBytes>;
}

/** One of the two files of the reference genome. */
export type ReferenceFile = "sequence" | "index";

/** The reference genome the deployment's aligned reads are aligned to, read for the reads view.
 *  Not Project-scoped: the genome is public data, gated on admission at the route like the
 *  literature corpus. */
export interface ReferenceGenomePort {
  /** Read one of the genome's two files, or a part of it. Raises `StorageMissingError`,
   *  `StorageRefusedError` and `StorageUnavailableError` as `ReadsPort` raises them of storage. */
  readReference(file: ReferenceFile, read: RangedRead): Promise<RangedBytes>;
}

/** A document's files, by repository path. */
export type DocumentFiles = Readonly<Record<string, string | Uint8Array>>;

/** Opens a given document as a new Analysis that no run drives, in the one Project it seeds into:
 *  what the widget browser opens its examples in (docs/runbooks/widget-browser.md). */
export interface DocumentSeeding {
  /** The Project a seeded Analysis is created in. */
  readonly projectId: string;
  /** A new Analysis in `projectId`, the Project above, whose workspace repository holds `files` as
   *  its one commit, described by `prompt`. With a `familyId` it is a case analysis of that family
   *  of the Project's dataset, so its widgets read the family from the registry; with null it is a
   *  free-form one that names no family. */
  seedDocument(
    projectId: string,
    prompt: string,
    files: DocumentFiles,
    familyId: string | null,
  ): Analysis;
}

/** The raw ports an Analysis is reached through, which `AuthorizedBackend` wraps together. */
export interface AnalysisPorts {
  dataPlane: AnalysisDataPlane;
  workspace: WorkspaceRepository;
  /** Document seeding, on a backend that has it: the fixture's, and null on the live backend. */
  documents: DocumentSeeding | null;
}
