import { createHash } from "node:crypto";
import { create } from "@bufbuild/protobuf";
import {
  type Client,
  Code,
  ConnectError,
  createClient,
} from "@connectrpc/connect";
import { createGrpcTransport } from "@connectrpc/connect-node";
import {
  FileSelectorSchema,
  Literature,
  type LocateResponse,
  LocateResponseSchema,
  MarkdownSelectorSchema,
  type PaperInfo,
  PdfSelectorSchema,
  Representation,
  type ResolveContentRequest,
} from "@/models/literature";
import {
  LiteratureUnavailableError,
  ResourceNotFoundError,
} from "../../errors";
import type {
  ContentSelector,
  LiteraturePort,
  PaperContent,
} from "../../ports";
import { tracingInterceptor } from "../../tracing/connect";
import { loadEvidenceConfig } from "./config";
import { idTokenInterceptor } from "./id-token";
import {
  createObjectStorage,
  DESCRIBE_DEADLINE_MS,
  hasPlainSegments,
  type ObjectStorage,
  storedFile,
} from "./stored-file";

// The live literature adapter — the BFF's first gRPC client. A Connect gRPC transport over the
// protobuf-es literature stub, authenticated by an ID-token interceptor (audience = the service URL,
// as Cloud Run IAM requires). `describePaper`/`locate` return the RPC responses directly (the
// literature proto IS the BFF↔frontend view model). `readContent` resolves the object's `gs://` URI
// through the service, pins it to the corpus bucket, and reads the object from there itself.

/** How long the evidence service may take to say where a paper's object lies: as long as storage
 *  may take to describe the object. */
export const RESOLVE_CONTENT_DEADLINE_MS = DESCRIBE_DEADLINE_MS;

export class LiveLiterature implements LiteraturePort {
  constructor(
    private readonly client: Client<typeof Literature>,
    private readonly storage: ObjectStorage,
    private readonly corpusBucket: string,
    private readonly describeDeadlineMs: number = DESCRIBE_DEADLINE_MS,
    private readonly resolveDeadlineMs: number = RESOLVE_CONTENT_DEADLINE_MS,
  ) {}

  async describePaper(docId: string): Promise<PaperInfo> {
    try {
      return await this.client.describePaper({ docId });
    } catch (error) {
      throw mapNotFound(error, `unknown paper ${docId}`);
    }
  }

  async readContent(
    docId: string,
    selector: ContentSelector,
    signal: AbortSignal,
  ): Promise<PaperContent> {
    let location: { gcsUri: string; mediaType: string };
    try {
      location = await this.client.resolveContent(
        { docId, selector: encodeSelector(selector) },
        { signal, timeoutMs: this.resolveDeadlineMs },
      );
    } catch (error) {
      throw unresolved(error, signal, `${docId}: no such content`);
    }
    const object = corpusObject(location.gcsUri, this.corpusBucket);
    const file = await storedFile(
      this.storage,
      this.corpusBucket,
      object,
      `paper ${docId}'s ${named(selector)}`,
      { signal, deadlineMs: this.describeDeadlineMs },
    );
    return {
      mediaType: location.mediaType,
      downloadName: selector.kind === "file" ? selector.name : undefined,
      version: versionOf(object, file.generation),
      file,
    };
  }

  async locate(
    docId: string,
    quote: string,
    representation: Representation,
  ): Promise<LocateResponse> {
    try {
      return await this.client.locate({ docId, quote, representation });
    } catch (error) {
      // The pane has no "unavailable" highlight state — only located / not-located — so "the paper
      // lacks this representation" (FAILED_PRECONDITION) surfaces as the not-located warning for
      // either representation, matching the fixture adapter, rather than erroring the reveal.
      // UNIMPLEMENTED is only a legitimate outcome for PDF, whose server-side location is not wired
      // yet; for markdown it means version skew or a servicer bug, and must surface, not be masked.
      if (
        error instanceof ConnectError &&
        (error.code === Code.FailedPrecondition ||
          (error.code === Code.Unimplemented &&
            representation === Representation.PDF))
      ) {
        return create(LocateResponseSchema, {
          result: { case: "notLocated", value: {} },
        });
      }
      throw mapNotFound(error, `unknown paper ${docId}`);
    }
  }
}

/** The name of the object at the resolved `gs://` location, which has to lie in the corpus bucket:
 *  an evidence-service bug must not name an object in another bucket the web SA can read (a
 *  Project's dataset storage, the resources bucket), so a resolution outside `corpusBucket`, or one
 *  whose object name could leave it in a URL, is refused before storage is asked for anything. */
function corpusObject(gcsUri: string, corpusBucket: string): string {
  const { bucket, object } = parseGcsUri(gcsUri);
  if (bucket !== corpusBucket) {
    throw new Error(
      `evidence service named an object outside the corpus bucket: ${gcsUri}`,
    );
  }
  if (!hasPlainSegments(object)) {
    throw new Error(
      `evidence service named an object with an empty, "." or ".." segment: ${gcsUri}`,
    );
  }
  return object;
}

/** The selected object in the log's words. */
function named(selector: ContentSelector): string {
  switch (selector.kind) {
    case "markdown":
      return "markdown rendering";
    case "pdf":
      return "PDF";
    case "file":
      return `file ${JSON.stringify(selector.name)}`;
  }
}

/** A token for one generation of one object. The object's name is part of it because a paper's
 *  chosen rendering and current PDF revision move from one object to another, and two objects may
 *  share a generation number. Hashed, so the token says nothing of where the object lies. */
function versionOf(object: string, generation: string): string {
  return createHash("sha256")
    .update(`${object}\0${generation}`)
    .digest("base64url");
}

/** The ResolveContent selector oneof for a port `ContentSelector`. */
function encodeSelector(
  selector: ContentSelector,
): ResolveContentRequest["selector"] {
  switch (selector.kind) {
    case "markdown":
      return { case: "markdown", value: create(MarkdownSelectorSchema, {}) };
    case "pdf":
      return { case: "pdf", value: create(PdfSelectorSchema, {}) };
    case "file":
      return {
        case: "file",
        value: create(FileSelectorSchema, { name: selector.name }),
      };
  }
}

/** A failure of ResolveContent as the port's error: NOT_FOUND is `ResourceNotFoundError` with
 *  `message`, and UNAVAILABLE and DEADLINE_EXCEEDED are `LiteratureUnavailableError` with the
 *  service's message. A call the caller abandoned, and every other status, propagates as raised. */
function unresolved(
  error: unknown,
  signal: AbortSignal,
  message: string,
): unknown {
  if (signal.aborted || !(error instanceof ConnectError)) return error;
  switch (error.code) {
    case Code.NotFound:
      return new ResourceNotFoundError(message);
    case Code.Unavailable:
    case Code.DeadlineExceeded:
      return new LiteratureUnavailableError(error.rawMessage);
    default:
      return error;
  }
}

/** A NOT_FOUND gRPC status is the port's `ResourceNotFoundError`; anything else propagates. */
function mapNotFound(error: unknown, message: string): never {
  if (error instanceof ConnectError && error.code === Code.NotFound) {
    throw new ResourceNotFoundError(message);
  }
  throw error;
}

function parseGcsUri(uri: string): { bucket: string; object: string } {
  const match = /^gs:\/\/([^/]+)\/(.+)$/.exec(uri);
  if (match === null) {
    throw new Error(
      `evidence service returned a non-gs:// content URI: ${uri}`,
    );
  }
  return { bucket: match[1], object: match[2] };
}

export function createLiterature(): LiteraturePort {
  const config = loadEvidenceConfig();
  const transport = createGrpcTransport({
    baseUrl: config.evidenceUrl,
    interceptors: [tracingInterceptor, idTokenInterceptor(config.evidenceUrl)],
  });
  return new LiveLiterature(
    createClient(Literature, transport),
    createObjectStorage(),
    config.corpusBucket,
  );
}
