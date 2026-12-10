import { loadSqlConfig } from "../../pg";
import type {
  AccessPort,
  AnalysisPorts,
  ProjectFamiliesPort,
} from "../../ports";
import { createAccess as buildAccess } from "./access";
import { AnthropicClient } from "./client";
import {
  loadAnthropicConfig,
  loadAuthServiceConfig,
  loadKmsConfig,
  loadSampleMetadataConfig,
  loadSheafConfig,
} from "./config";
import { DataPlane } from "./data-plane";
import { KmsSessionTokenDeriver, MemoizedBearerDeriver } from "./derive";
import { createProjectFamilies as buildProjectFamilies } from "./sample-metadata";
import { Sql } from "./sql";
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

/** The auth service's access answers (`THEMIS_AUTH_URL`). */
export function createAccess(
  env: Record<string, string | undefined> = process.env,
): AccessPort {
  return buildAccess(loadAuthServiceConfig(env));
}

/** A Project's families, read through the sample metadata service (`THEMIS_SAMPLE_METADATA_URL`). */
export function createProjectFamilies(
  env: Record<string, string | undefined> = process.env,
): ProjectFamiliesPort {
  return buildProjectFamilies(loadSampleMetadataConfig(env));
}

export { createContent } from "./content";
export { createIdentity } from "./identity";
export { createLiterature } from "./literature";
