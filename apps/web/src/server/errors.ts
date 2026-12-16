// Typed errors the backend/BFF raise; the RPC error interceptor (server/rpc/interceptors.ts)
// maps each to its Connect code. A plain Error matches none and surfaces as `internal`,
// its message replaced so no internal detail reaches the client.
//
// Catch sites discriminate through the guards below — `name`, never `instanceof`: the
// backend is memoized on `globalThis` (server/context.ts) and its instances cross Next's
// page/route module graphs, so an error thrown in one graph reaches a catch holding the
// other graph's class object, and `instanceof` is false there. The constructors pin
// `name` as the graph-independent discriminant.

/** Thrown for an unknown analysis or document version — a caller reference that
 *  resolves to nothing. Not for invariant breaks: those stay plain Errors. */
export class ResourceNotFoundError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ResourceNotFoundError";
  }
}

/** Thrown when a request that must be authenticated carries no verifiable
 *  identity — a missing or invalid IAP assertion. A forged or absent token is never
 *  trusted. */
export class UnauthenticatedError extends Error {
  constructor(message: string, options?: { cause?: unknown }) {
    super(message, options);
    this.name = "UnauthenticatedError";
  }
}

/** Thrown when an authenticated caller is not admitted to the deployment: the ACL lists them
 *  on no Project, and they are not the deployment's operator account. Maps to 403 (Connect
 *  `PermissionDenied`): the caller has proved who they are, so authenticating again would not help. */
export class NotAdmittedError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "NotAdmittedError";
  }
}

/** Thrown when a call needs the conversation of an Analysis that has no session storage
 *  (docs/design/conversation-view.md, "An Analysis without session storage"). Maps to Connect
 *  `FailedPrecondition`; the message reaches the curator, so it holds no internal state. */
export class NoSessionStorageError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "NoSessionStorageError";
  }
}

/** Thrown when the caller's own request is malformed — a blank required field, an unspecified enum.
 *  Maps to Connect `InvalidArgument`, and unlike the masked internal errors its message (a field-level
 *  description, never internal state) reaches the caller, since the fault is theirs to fix. */
export class ClientInputError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ClientInputError";
  }
}

/** Thrown when an analysis row's `inputs` payload cannot be decoded. Carries the row's Project so
 *  the point-access check can still authorize against it: without that, an undecodable row would
 *  answer a non-member differently from an unknown id and become an existence oracle. Not a
 *  `ResourceNotFoundError` — for a member the row is a genuine fault and must surface as one. */
export class UndecodableAnalysisError extends Error {
  readonly projectId: string;

  constructor(
    analysisId: string,
    projectId: string,
    options?: { cause?: unknown },
  ) {
    super(`analysis inputs do not decode: ${analysisId}`, options);
    this.name = "UndecodableAnalysisError";
    this.projectId = projectId;
  }
}

/** Thrown when the sheaf service gave no usable answer to a read of a workspace repository's pack,
 *  before the pack's first byte or partway through it: the service could not be reached, turned
 *  the web tier away, failed, or did not answer in time. Asking again later may succeed. Maps to
 *  503. It carries the status code of the service's answer and nothing else of it, and no cause:
 *  the transport's error holds the call's metadata, and the service's message can name an account.
 *  The message stays server-side. */
export class WorkspaceUnavailableError extends Error {
  constructor(
    message: string,
    /** The name of the gRPC status the service answered with, as Connect names it. */
    readonly code: string,
  ) {
    super(message);
    this.name = "WorkspaceUnavailableError";
  }
}

/** Thrown when the sheaf service found an Analysis's workspace repository damaged: a stored ref
 *  document it cannot parse, or a pack the document lists that the store does not hold. Damage, not
 *  a fault a retry clears. Maps to Connect `DataLoss`, which the browser must not retry; the message
 *  stays server-side. */
export class WorkspaceDamagedError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "WorkspaceDamagedError";
  }
}

/** Why a publish of a curator's commit did not land, each passed to the browser as the sheaf
 *  service's own code (schema/proto/themis/workbench/rpc/workbench.proto, `PublishWorkspace`):
 *  `raceLost` is `Aborted`, `branchMoved` is `FailedPrecondition`, `overCeiling` is
 *  `ResourceExhausted`, `malformed` is `InvalidArgument`. */
export type WorkspacePublishFailure =
  | "raceLost"
  | "branchMoved"
  | "overCeiling"
  | "malformed";

/** Thrown when the sheaf service answered a publish with one of the four outcomes the browser acts
 *  on. Every other failure of a publish is not this error, and stays masked. */
export class WorkspacePublishError extends Error {
  readonly failure: WorkspacePublishFailure;

  constructor(failure: WorkspacePublishFailure, message: string) {
    super(message);
    this.name = "WorkspacePublishError";
    this.failure = failure;
  }
}

/** Thrown when the site's sample registry holds a record that breaks a rule of the sample metadata
 *  contract, or a Project beyond a bound of its listing. A state of the registry that asking again
 *  does not change. Maps to Connect `FailedPrecondition`, and its message reaches the curator: it is
 *  the service's own, which names the record at fault by the registry's id and repeats no value of
 *  a record. */
export class RegistryFaultError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "RegistryFaultError";
  }
}

/** Thrown when no answer about a Project's families could be had: the registry gave the sample
 *  metadata service no usable answer, or that service did not answer in time. Asking again later
 *  may succeed. Maps to Connect `Unavailable`; the message stays server-side. */
export class RegistryUnavailableError extends Error {
  constructor(message: string, options?: { cause?: unknown }) {
    super(message, options);
    this.name = "RegistryUnavailableError";
  }
}

/** Thrown when the session store gave a call no answer: it could not be reached, its database
 *  failed, or it did not answer in time. Thrown too for an append that the session store answered
 *  as stored without a wake-up, which a repeat under the same request id enqueues. Asking again
 *  later may succeed. Maps to Connect `Unavailable`; the message stays server-side. */
export class SessionStoreUnavailableError extends Error {
  constructor(message: string, options?: { cause?: unknown }) {
    super(message, options);
    this.name = "SessionStoreUnavailableError";
  }
}

/** Thrown when no answer could be had about where a paper's object lies: the evidence service
 *  could not be reached, or did not answer in time. Asking again later may succeed. Maps to 503;
 *  the message is the evidence service's own, and stays server-side. */
export class LiteratureUnavailableError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "LiteratureUnavailableError";
  }
}

/** Thrown when the evidence service answers a SpliceAI2 call UNAVAILABLE: the model's service was
 *  busy with other variants for too long, the evidence service could not load the data that the
 *  answer rests on, or the evidence service could not be reached. Asking again later may succeed.
 *  Maps to Connect `Unavailable`; the message is the evidence service's own, and stays
 *  server-side. */
export class SpliceUnavailableError extends Error {
  constructor(message: string, options?: { cause?: unknown }) {
    super(message, options);
    this.name = "SpliceUnavailableError";
  }
}

/** Thrown when the evidence service gave up on a SpliceAI2 call at its deadline, as it does when
 *  the model's service takes too long to start. Asking again may succeed. Maps to Connect
 *  `DeadlineExceeded`; the message stays server-side. */
export class SpliceDeadlineError extends Error {
  constructor(message: string, options?: { cause?: unknown }) {
    super(message, options);
    this.name = "SpliceDeadlineError";
  }
}

/** What an error of ours keeps of a failure of the storage client. The three errors below carry
 *  this and no cause: the client's error holds storage's whole response, and its message is
 *  storage's text, which can name an account or where an object lies. */
export interface StorageFault {
  /** The HTTP status storage answered with; absent where it gave no answer. */
  readonly status?: number;
  /** A code for why: storage's reason for its answer (`forbidden`, `notFound`), or the system's
   *  code for a call that got no answer (`ENOTFOUND`, `ECONNRESET`). Letters, digits and
   *  underscores alone, so it holds neither an address nor a path. */
  readonly reason?: string;
  /** How long the web service waited, in milliseconds, where it gave up waiting for an answer. */
  readonly deadlineMs?: number;
}

/** Thrown when storage holds no object where a record places a file: the registry's record of a
 *  sample's reads, the corpus's record of a paper's object. A fault of that record, and none of the
 *  caller's. Maps to 404, as a file that does not exist; the message stays server-side. */
export class StorageMissingError extends Error {
  constructor(
    message: string,
    readonly fault: StorageFault,
  ) {
    super(message);
    this.name = "StorageMissingError";
  }
}

/** Thrown when storage refuses the web service's own read of an object: the credential it
 *  presented is not accepted, or its account may not read the object. The usual cause is a read
 *  grant that was never made on the storage. Maps to 502; the message stays server-side. */
export class StorageRefusedError extends Error {
  constructor(
    message: string,
    readonly fault: StorageFault,
  ) {
    super(message);
    this.name = "StorageRefusedError";
  }
}

/** Thrown when storage gave no usable answer to a read of an object: it could not be reached, it
 *  failed, or it did not answer in time. Asking again later may succeed. Maps to 503; the message
 *  stays server-side. */
export class StorageUnavailableError extends Error {
  constructor(
    message: string,
    readonly fault: StorageFault,
  ) {
    super(message);
    this.name = "StorageUnavailableError";
  }
}

function named(error: unknown, name: string): error is Error {
  return error instanceof Error && error.name === name;
}

export function isResourceNotFoundError(
  error: unknown,
): error is ResourceNotFoundError {
  return named(error, "ResourceNotFoundError");
}

export function isUnauthenticatedError(
  error: unknown,
): error is UnauthenticatedError {
  return named(error, "UnauthenticatedError");
}

export function isNotAdmittedError(error: unknown): error is NotAdmittedError {
  return named(error, "NotAdmittedError");
}

export function isClientInputError(error: unknown): error is ClientInputError {
  return named(error, "ClientInputError");
}

export function isNoSessionStorageError(
  error: unknown,
): error is NoSessionStorageError {
  return named(error, "NoSessionStorageError");
}

export function isUndecodableAnalysisError(
  error: unknown,
): error is UndecodableAnalysisError {
  return named(error, "UndecodableAnalysisError");
}

export function isWorkspaceUnavailableError(
  error: unknown,
): error is WorkspaceUnavailableError {
  return named(error, "WorkspaceUnavailableError");
}

export function isWorkspaceDamagedError(
  error: unknown,
): error is WorkspaceDamagedError {
  return named(error, "WorkspaceDamagedError");
}

export function isWorkspacePublishError(
  error: unknown,
): error is WorkspacePublishError {
  return named(error, "WorkspacePublishError");
}

export function isRegistryFaultError(
  error: unknown,
): error is RegistryFaultError {
  return named(error, "RegistryFaultError");
}

export function isSessionStoreUnavailableError(
  error: unknown,
): error is SessionStoreUnavailableError {
  return named(error, "SessionStoreUnavailableError");
}

export function isRegistryUnavailableError(
  error: unknown,
): error is RegistryUnavailableError {
  return named(error, "RegistryUnavailableError");
}

export function isLiteratureUnavailableError(
  error: unknown,
): error is LiteratureUnavailableError {
  return named(error, "LiteratureUnavailableError");
}

export function isSpliceUnavailableError(
  error: unknown,
): error is SpliceUnavailableError {
  return named(error, "SpliceUnavailableError");
}

export function isSpliceDeadlineError(
  error: unknown,
): error is SpliceDeadlineError {
  return named(error, "SpliceDeadlineError");
}

export function isStorageMissingError(
  error: unknown,
): error is StorageMissingError {
  return named(error, "StorageMissingError");
}

export function isStorageRefusedError(
  error: unknown,
): error is StorageRefusedError {
  return named(error, "StorageRefusedError");
}

export function isStorageUnavailableError(
  error: unknown,
): error is StorageUnavailableError {
  return named(error, "StorageUnavailableError");
}
