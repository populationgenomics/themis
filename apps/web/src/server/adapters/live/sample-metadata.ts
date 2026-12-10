import {
  type CallOptions,
  type Client,
  Code,
  ConnectError,
  createClient,
} from "@connectrpc/connect";
import { createGrpcTransport } from "@connectrpc/connect-node";
import {
  type DescribeProjectFamilyResponse,
  type ListProjectFamiliesResponse,
  SampleMetadata,
} from "@/models/sample-metadata";
import {
  RegistryFaultError,
  RegistryUnavailableError,
  ResourceNotFoundError,
} from "../../errors";
import type { ProjectFamiliesPort } from "../../ports";
import { tracingInterceptor } from "../../tracing/connect";
import type { SampleMetadataConfig } from "./config";
import { idTokenInterceptor } from "./id-token";

// A Project's families, as the sample metadata service reads them from the site's sample registry.
// The web tier calls as itself, with its own ID token and no claim: these two rpcs take the Project
// from the request and read no session (docs/design/project-families.md). Each answer is the rpc's
// response as it stands.

/**
 * How long one call may take: past the deadline the service sets its one request to the registry
 * (`REQUEST_TIMEOUT_SECONDS` in themis/services/sample_metadata/metamist.py), with room for the
 * service to start from zero instances first, so that a slow registry is the service's answer and
 * not this deadline's.
 */
export const SAMPLE_METADATA_DEADLINE_MS = 45_000;

export class LiveProjectFamilies implements ProjectFamiliesPort {
  constructor(
    private readonly client: Client<typeof SampleMetadata>,
    private readonly deadlineMs: number = SAMPLE_METADATA_DEADLINE_MS,
  ) {}

  async listProjectFamilies(
    projectId: string,
    signal: AbortSignal,
  ): Promise<ListProjectFamiliesResponse> {
    try {
      return await this.client.listProjectFamilies(
        { projectId },
        this.options(signal),
      );
    } catch (error) {
      throw typed(error, signal);
    }
  }

  async describeProjectFamily(
    projectId: string,
    familyId: string,
    signal: AbortSignal,
  ): Promise<DescribeProjectFamilyResponse> {
    try {
      return await this.client.describeProjectFamily(
        { projectId, familyId },
        this.options(signal),
      );
    } catch (error) {
      throw typed(error, signal);
    }
  }

  private options(signal: AbortSignal): CallOptions {
    return { signal, timeoutMs: this.deadlineMs };
  }
}

/** The service's refusal as the port's typed error. A call the caller abandoned, and every status
 *  the contract does not give these rpcs, propagates as raised: `INVALID_ARGUMENT` among them,
 *  since the BFF checks a request before it sends one. */
export function typed(error: unknown, signal: AbortSignal): unknown {
  if (signal.aborted || !(error instanceof ConnectError)) return error;
  switch (error.code) {
    case Code.NotFound:
      return new ResourceNotFoundError(error.rawMessage);
    case Code.FailedPrecondition:
      return new RegistryFaultError(error.rawMessage);
    case Code.Unavailable:
    case Code.DeadlineExceeded:
      return new RegistryUnavailableError(error.rawMessage, { cause: error });
    default:
      return error;
  }
}

/** A client of the sample metadata service at `sampleMetadataUrl`, calling as the web tier. */
export function sampleMetadataClient(
  sampleMetadataUrl: string,
): Client<typeof SampleMetadata> {
  const transport = createGrpcTransport({
    baseUrl: sampleMetadataUrl,
    interceptors: [tracingInterceptor, idTokenInterceptor(sampleMetadataUrl)],
  });
  return createClient(SampleMetadata, transport);
}

/** The family port over the sample metadata service `config` names. */
export function createProjectFamilies(
  config: SampleMetadataConfig,
): ProjectFamiliesPort {
  return new LiveProjectFamilies(
    sampleMetadataClient(config.sampleMetadataUrl),
  );
}
