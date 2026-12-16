import { loadSqlConfig } from "../../pg";
import type {
  AnalysisPorts,
  AuthServicePorts,
  ProjectFamiliesPort,
  ReadsPort,
  ReferenceGenomePort,
  SplicePort,
} from "../../ports";
import { createAccess as buildAccess } from "./access";
import { AnthropicClient } from "./client";
import {
  loadAnthropicConfig,
  loadAuthServiceConfig,
  loadKmsConfig,
  loadPingAccount,
  loadReadsConfig,
  loadResourcesBucket,
  loadSampleMetadataConfig,
  loadSheafConfig,
  loadSpliceConfig,
} from "./config";
import { DataPlane } from "./data-plane";
import { KmsSessionTokenDeriver, MemoizedBearerDeriver } from "./derive";
import { LiveReads, LiveReferenceGenome } from "./reads";
import {
  createProjectFamilies as buildProjectFamilies,
  sampleMetadataClient,
} from "./sample-metadata";
import { createSplice as buildSplice } from "./splice";
import { Sql } from "./sql";
import { createObjectStorage } from "./stored-file";
import { createWorkspace } from "./workspace";

// The `THEMIS_BACKEND=live` composition: the raw `AnalysisDataPlane` over the
// self-hosted data plane — Anthropic session control, KMS-derived bearer, Cloud SQL
// persistence — and the workspace repository over the sheaf
// service, which names each Analysis by a bearer the same deriver derives. Authorization is the AuthorizedBackend
// decorator's job; this layer trusts the (user, project) its caller resolved.

// One SQL pool + Cloud SQL connector. Memoized on `globalThis` so Next's dev HMR does not leak
// a fresh pool per reload.
function sharedSql(): Sql {
  const holder = globalThis as typeof globalThis & {
    __themisLiveSql?: Sql;
  };
  if (!holder.__themisLiveSql)
    holder.__themisLiveSql = new Sql(loadSqlConfig());
  return holder.__themisLiveSql;
}

export function createAnalysisPorts(): AnalysisPorts {
  const deriver = new MemoizedBearerDeriver(
    new KmsSessionTokenDeriver(loadKmsConfig()),
  );
  const anthropic = loadAnthropicConfig();
  return {
    dataPlane: new DataPlane(
      new AnthropicClient(anthropic),
      deriver,
      sharedSql(),
      anthropic.modelIds,
    ),
    workspace: createWorkspace(loadSheafConfig(), deriver),
    documents: null,
  };
}

/** The auth service's access answers and its health check, over one transport
 *  (`THEMIS_AUTH_URL`). */
export function createAccess(
  env: Record<string, string | undefined> = process.env,
): AuthServicePorts {
  return buildAccess(loadAuthServiceConfig(env));
}

/** The account admitted to the ping's path (`THEMIS_PING_ACCOUNT`). */
export function pingAccount(
  env: Record<string, string | undefined> = process.env,
): string {
  return loadPingAccount(env);
}

/** A Project's families, read through the sample metadata service (`THEMIS_SAMPLE_METADATA_URL`). */
export function createProjectFamilies(
  env: Record<string, string | undefined> = process.env,
): ProjectFamiliesPort {
  return buildProjectFamilies(loadSampleMetadataConfig(env));
}

/** A family's aligned reads, located through the sample metadata service and read from the
 *  Project's dataset storage (`THEMIS_DATASET_STORAGE_TEMPLATE`). */
export function createReads(
  env: Record<string, string | undefined> = process.env,
): ReadsPort {
  const config = loadReadsConfig(env);
  return new LiveReads(
    sampleMetadataClient(config.sampleMetadataUrl),
    createObjectStorage(),
    config.datasetStorage,
  );
}

/** The reference genome, in the resources bucket (`THEMIS_RESOURCES_BUCKET`). */
export function createReferenceGenome(
  env: Record<string, string | undefined> = process.env,
): ReferenceGenomePort {
  return new LiveReferenceGenome(
    createObjectStorage(),
    loadResourcesBucket(env),
  );
}

/** SpliceAI2's scores, asked of the evidence service (`THEMIS_EVIDENCE_URL`). */
export function createSplice(
  env: Record<string, string | undefined> = process.env,
): SplicePort {
  return buildSplice(loadSpliceConfig(env));
}

export { createIdentity } from "./identity";
export { createLiterature } from "./literature";
