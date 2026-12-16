// Env-driven configuration for the live (self-hosted data-plane) adapter. Every
// value is required where it is read, and validated there; a missing one is a
// fail-closed misconfiguration, never a silent default. Each loader reads only what its
// consumer uses, so a variable fails the paths that need it and no other. The names are
// the env `WebService` sets on the web Cloud Run service (infra/themis_infra/web.py)
// — keep them in lockstep.

type EnvLike = Record<string, string | undefined>;

/** Managed Agents control/data-plane inputs. The four `ANTHROPIC_*` federation
 *  ids drive WIF Path B; `agentId` / `environmentId` are the control-plane
 *  resources a session references. */
export interface AnthropicConfig {
  federationRuleId: string;
  organizationId: string;
  serviceAccountId: string;
  workspaceId: string;
  agentId: string;
  environmentId: string;
  /** The ids of the models the deployment offers for an Analysis, at least one and none twice. The
   *  first is the agent's own model, which is the default. */
  modelIds: readonly string[];
}

/** The Cloud KMS MAC key version the bearer is derived through. Pinned to a
 *  single `.../cryptoKeyVersions/<n>`: a different version derives different
 *  bearers and would strand every live session. */
export interface KmsConfig {
  sessionTokenKeyVersion: string;
}

/** The evidence gRPC service the BFF resolves papers through. `evidenceUrl` is both
 *  the transport base URL and the audience the ID-token interceptor mints for
 *  (Cloud Run IAM authenticates an ID token whose `aud` is the service URL). */
export interface EvidenceConfig {
  evidenceUrl: string;
  /** The single corpus bucket the BFF will read. The evidence service names the object; the BFF holds
   *  the authz boundary and refuses any object outside this bucket — so a service bug can't turn a
   *  paper-content route into a read of another bucket the web SA holds (e.g. per-tenant working docs). */
  corpusBucket: string;
}

/** The evidence service as the splice look-up reaches it: the one address, which is both the
 *  transport base URL and the audience the ID-token interceptor mints for. */
export interface SpliceConfig {
  evidenceUrl: string;
}

/** The sheaf service the BFF relays the browser's workspace-repository calls to. `sheafUrl` is both
 *  the transport base URL and the audience the ID-token interceptor mints for. */
export interface SheafConfig {
  sheafUrl: string;
}

/** IAP JWT audience inputs. IAP is enabled on the Cloud Run service itself, so
 *  the `aud` its assertion carries names that service:
 *  `/projects/<projectNumber>/locations/<region>/services/<serviceName>`. */
export interface IapConfig {
  projectNumber: string;
  region: string;
  serviceName: string;
}

/** The auth service the web tier asks what a person may reach. `authUrl` is both the transport base
 *  URL and the audience the ID-token interceptor mints for. */
export interface AuthServiceConfig {
  authUrl: string;
}

/** The sample metadata service the web tier lists a Project's families through.
 *  `sampleMetadataUrl` is both the transport base URL and the audience the ID-token interceptor
 *  mints for. */
export interface SampleMetadataConfig {
  sampleMetadataUrl: string;
}

/** What the reads view's routes serve a family's aligned reads from: the sample metadata service,
 *  which says where a sample's reads lie, and the rule that names the one storage they may lie in. */
export interface ReadsConfig {
  sampleMetadataUrl: string;
  datasetStorage: DatasetStorageTemplate;
}

const PROJECT_PLACEHOLDER = "{project}";
const STORAGE_SCHEME = "gs://";
/** A Cloud Storage bucket's name. */
const BUCKET_NAME = /^[a-z0-9][a-z0-9._-]*$/;
/** `ProjectGrant.id` (schema/proto/themis/rpc/auth.proto). */
const PROJECT_ID = /^[a-z0-9][a-z0-9-]*$/;

/** The site's rule for naming the storage of a Project's dataset: `gs://<bucket name>`, the name
 *  holding `{project}` once, where the Project's id goes. The rule the sandbox worker reads the same
 *  setting by (themis/services/sandbox_worker/dataset_storage.py). */
export class DatasetStorageTemplate {
  private constructor(
    private readonly before: string,
    private readonly after: string,
  ) {}

  /** Raises for a template that does not hold the placeholder exactly once, or that is not
   *  `gs://` and a bucket name with nothing below it. */
  static parse(template: string): DatasetStorageTemplate {
    const parts = template.split(PROJECT_PLACEHOLDER);
    const name = template.slice(STORAGE_SCHEME.length);
    if (
      parts.length !== 2 ||
      !template.startsWith(STORAGE_SCHEME) ||
      !BUCKET_NAME.test(name.replace(PROJECT_PLACEHOLDER, "p"))
    ) {
      throw new Error(
        `a dataset storage template is ${STORAGE_SCHEME}<bucket name> with ${PROJECT_PLACEHOLDER} once in the name and nothing below the bucket (got ${JSON.stringify(template)})`,
      );
    }
    return new DatasetStorageTemplate(
      parts[0].slice(STORAGE_SCHEME.length),
      parts[1],
    );
  }

  /** The bucket that holds the dataset of Project `projectId`. Raises for an id that is no Project
   *  id of the auth contract's form. */
  bucketOf(projectId: string): string {
    if (!PROJECT_ID.test(projectId)) {
      throw new Error("a Project id is a lowercase slug");
    }
    return `${this.before}${projectId}${this.after}`;
  }
}

function required(env: EnvLike, name: string): string {
  const value = env[name];
  if (value === undefined || value === "") {
    throw new Error(`${name} is not set — cannot build the live adapter`);
  }
  return value;
}

/** Read + validate the IAP audience inputs. Every request but the exempt one reads them, at the
 *  perimeter and again at the data seam. */
export function loadIapConfig(env: EnvLike = process.env): IapConfig {
  return {
    projectNumber: required(env, "THEMIS_PROJECT_NUMBER"),
    region: required(env, "THEMIS_REGION"),
    serviceName: required(env, "THEMIS_WEB_SERVICE_NAME"),
  };
}

/** The email of the account Cloud Scheduler sends the ping as (`THEMIS_PING_ACCOUNT`), the one
 *  caller admitted to the ping's path. Only that path reads it. */
export function loadPingAccount(env: EnvLike = process.env): string {
  const account = required(env, "THEMIS_PING_ACCOUNT");
  // The verified email it is compared with is lowercase; an address with capitals would admit nobody.
  if (account !== account.toLowerCase() || !account.includes("@")) {
    throw new Error(
      `THEMIS_PING_ACCOUNT must be a lowercase email address (got ${JSON.stringify(account)})`,
    );
  }
  return account;
}

/** An `https` URL. */
function requiredHttpsUrl(env: EnvLike, name: string): string {
  const value = required(env, name);
  if (!value.startsWith("https://")) {
    throw new Error(
      `${name} must be an https URL (got ${JSON.stringify(value)})`,
    );
  }
  return value;
}

/** Read + validate the auth service URL. */
export function loadAuthServiceConfig(
  env: EnvLike = process.env,
): AuthServiceConfig {
  return { authUrl: requiredHttpsUrl(env, "THEMIS_AUTH_URL") };
}

/** Read + validate the sample metadata service URL. Only the family methods read it, on their
 *  first call. */
export function loadSampleMetadataConfig(
  env: EnvLike = process.env,
): SampleMetadataConfig {
  return {
    sampleMetadataUrl: requiredHttpsUrl(env, "THEMIS_SAMPLE_METADATA_URL"),
  };
}

/** Read + validate the Managed Agents inputs. Rejects a set `ANTHROPIC_API_KEY` /
 *  `ANTHROPIC_AUTH_TOKEN` — neither is read, and neither may be present: the SDK
 *  suppresses its env read for an explicit `profile` but not for `credentials`, so
 *  only the pinned `apiKey`/`authToken` nulls in `client.ts` keep a static
 *  credential from outranking WIF. This is the backstop for those. */
export function loadAnthropicConfig(
  env: EnvLike = process.env,
): AnthropicConfig {
  if (env.ANTHROPIC_API_KEY || env.ANTHROPIC_AUTH_TOKEN) {
    throw new Error(
      "ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN must be unset for WIF Path B " +
        "(a static credential outranks federation and silently wins)",
    );
  }
  return {
    federationRuleId: required(env, "ANTHROPIC_FEDERATION_RULE_ID"),
    organizationId: required(env, "ANTHROPIC_ORGANIZATION_ID"),
    serviceAccountId: required(env, "ANTHROPIC_SERVICE_ACCOUNT_ID"),
    workspaceId: required(env, "ANTHROPIC_WORKSPACE_ID"),
    agentId: required(env, "THEMIS_ANTHROPIC_AGENT_ID"),
    environmentId: required(env, "ANTHROPIC_ENVIRONMENT_ID"),
    modelIds: requiredModelIds(env, "THEMIS_ANTHROPIC_AGENT_MODEL_IDS"),
  };
}

/** The ids of the models the deployment offers: a JSON list of one or more non-blank strings, none
 *  with whitespace around it and no two equal. No error quotes the value or an entry of it,
 *  because a model id is confidential and the message is logged. A JSON parser's own message can
 *  repeat its input, so it is not passed on either. */
function requiredModelIds(env: EnvLike, name: string): readonly string[] {
  let parsed: unknown;
  try {
    parsed = JSON.parse(required(env, name));
  } catch (error) {
    if (!(error instanceof SyntaxError)) throw error;
    throw new Error(`${name} is not JSON`);
  }
  if (!Array.isArray(parsed) || parsed.length === 0) {
    throw new Error(`${name} must be a non-empty JSON list of model ids`);
  }
  const modelIds: string[] = [];
  for (const [index, entry] of parsed.entries()) {
    if (typeof entry !== "string" || entry.trim() === "") {
      throw new Error(
        `entry ${index + 1} of ${name} is not a non-blank string`,
      );
    }
    if (entry !== entry.trim()) {
      throw new Error(
        `entry ${index + 1} of ${name} has whitespace around the id`,
      );
    }
    const earlier = modelIds.indexOf(entry);
    if (earlier !== -1) {
      throw new Error(
        `entries ${earlier + 1} and ${index + 1} of ${name} are the same model`,
      );
    }
    modelIds.push(entry);
  }
  return modelIds;
}

/** Read + validate the KMS MAC key version the session bearer derives through. */
export function loadKmsConfig(env: EnvLike = process.env): KmsConfig {
  return {
    sessionTokenKeyVersion: required(env, "THEMIS_SESSION_TOKEN_KEY_VERSION"),
  };
}

/** Read + validate the evidence service URL. Content reveal + resolution run
 *  through it on the pane's requests, independent of the data-plane wiring. */
export function loadEvidenceConfig(env: EnvLike = process.env): EvidenceConfig {
  return {
    evidenceUrl: required(env, "THEMIS_EVIDENCE_URL"),
    corpusBucket: required(env, "THEMIS_FULLTEXT_BUCKET"),
  };
}

/** Read + validate the evidence service URL for the splice look-up, which reads no bucket: a
 *  deployment that lacks the corpus bucket's name still answers a look-up. */
export function loadSpliceConfig(env: EnvLike = process.env): SpliceConfig {
  return { evidenceUrl: requiredHttpsUrl(env, "THEMIS_EVIDENCE_URL") };
}

/** Read + validate the sheaf service URL. */
export function loadSheafConfig(env: EnvLike = process.env): SheafConfig {
  return { sheafUrl: required(env, "THEMIS_SHEAF_URL") };
}

/** Read + validate what the family reads are served from. Only the reads routes read it, on their
 *  first call. */
export function loadReadsConfig(env: EnvLike = process.env): ReadsConfig {
  const name = "THEMIS_DATASET_STORAGE_TEMPLATE";
  let datasetStorage: DatasetStorageTemplate;
  try {
    datasetStorage = DatasetStorageTemplate.parse(required(env, name));
  } catch (error) {
    if (!(error instanceof Error)) throw error;
    throw new Error(`${name}: ${error.message}`);
  }
  return {
    sampleMetadataUrl: loadSampleMetadataConfig(env).sampleMetadataUrl,
    datasetStorage,
  };
}

/** The resources bucket, which holds the reference genome the reads view reads. */
export function loadResourcesBucket(env: EnvLike = process.env): string {
  const bucket = required(env, "THEMIS_RESOURCES_BUCKET");
  if (!BUCKET_NAME.test(bucket)) {
    throw new Error(
      `THEMIS_RESOURCES_BUCKET is not a bucket name (got ${JSON.stringify(bucket)})`,
    );
  }
  return bucket;
}
