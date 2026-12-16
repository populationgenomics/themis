import { type Backend, selectedBackend } from "../backend";
import type {
  AnalysisPorts,
  AuthServicePorts,
  LiteraturePort,
  ProjectFamiliesPort,
  ReadsPort,
  ReferenceGenomePort,
  SplicePort,
} from "../ports";
import * as fixture from "./fixture";
import * as live from "./live";

export { type Backend, selectedBackend };

// A narrow env shape so callers/tests need not supply a full ProcessEnv.
type EnvLike = Record<string, string | undefined>;

/** Build a FRESH data plane and workspace repository. Built together because each backend's pair
 *  shares a part: the live pair one session-bearer deriver, the fixture pair the scripted run, which
 *  is what writes the repository offline. `context.ts` is the sole caller — it memoizes the pair and
 *  wraps it in an `AuthorizedBackend`, so routes never hold an unscoped backend. */
export function createAnalysisPorts(env: EnvLike = process.env): AnalysisPorts {
  return selectedBackend(env) === "live"
    ? live.createAnalysisPorts()
    : fixture.createAnalysisPorts();
}

/** Build a FRESH adapter of the auth service's two ports: what a person may reach, which both the
 *  perimeter and the data seam ask on every request, and the health check that the scheduled ping
 *  sends. Memoized by `admission.ts`. */
export function createAccess(env: EnvLike = process.env): AuthServicePorts {
  return selectedBackend(env) === "live"
    ? live.createAccess(env)
    : fixture.createAccess();
}

/** The email of the one caller admitted to the scheduled ping's path. */
export function pingAccount(env: EnvLike = process.env): string {
  return selectedBackend(env) === "live"
    ? live.pingAccount(env)
    : fixture.pingAccount();
}

/** Build a FRESH family port: a Project's families as the sample registry holds them. Raw, so
 *  `context.ts` is the sole caller: it memoizes the port and hands it to `AuthorizedBackend`. */
export function createProjectFamilies(
  env: EnvLike = process.env,
): ProjectFamiliesPort {
  return selectedBackend(env) === "live"
    ? live.createProjectFamilies(env)
    : fixture.createProjectFamilies();
}

/** Build a FRESH reads port: the aligned reads of a family's samples. Raw, so `context.ts` is the
 *  sole caller: it memoizes the port and hands it to `AuthorizedBackend`. */
export function createReads(env: EnvLike = process.env): ReadsPort {
  return selectedBackend(env) === "live"
    ? live.createReads(env)
    : fixture.createReads();
}

/** Build a FRESH reference genome port, gated on admission (not Project-scoped). Memoized by
 *  `context.ts`. */
export function createReferenceGenome(
  env: EnvLike = process.env,
): ReferenceGenomePort {
  return selectedBackend(env) === "live"
    ? live.createReferenceGenome(env)
    : fixture.createReferenceGenome();
}

/** Build a FRESH literature port — the literature read surface, gated on admission (not
 *  Project-scoped). Memoized by `context.ts`. */
export function createLiterature(env: EnvLike = process.env): LiteraturePort {
  return selectedBackend(env) === "live"
    ? live.createLiterature()
    : fixture.createLiterature();
}

/** Build a FRESH splice port: SpliceAI2's scores for a variant, gated on admission (not
 *  Project-scoped). Memoized by `context.ts`. */
export function createSplice(env: EnvLike = process.env): SplicePort {
  return selectedBackend(env) === "live"
    ? live.createSplice(env)
    : fixture.createSplice();
}
