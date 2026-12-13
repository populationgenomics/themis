import { type Scenario, scenarioParam } from "./scenario";

/** The path of a Project's page. The id comes from the site's ACL, so it is encoded as one
 *  path segment rather than trusted to hold no reserved character. */
export function projectPath(projectId: string): string {
  return `/project/${encodeURIComponent(projectId)}`;
}

/** The query parameter of a Project's page that names the scenario whose Analyses it lists. */
export const SCENARIO_PARAM = "scenario";

/** The path of a Project's page as it lists one scenario's Analyses. */
export function projectScenarioPath(
  projectId: string,
  scenario: Scenario,
): string {
  const query = new URLSearchParams({
    [SCENARIO_PARAM]: scenarioParam(scenario),
  });
  return `${projectPath(projectId)}?${query}`;
}

/** The path of a Project's family list. It names the Project and no family: a URL reaches the
 *  platform's request log, and a family is named in a request's body. */
export function familiesPath(projectId: string): string {
  return `${projectPath(projectId)}/families`;
}

/** The path of a page of a Project's curation: its home with no `segments`, else e.g. `"manage"`,
 *  a worksheet id, or `"compare", variantId`. Each segment is encoded as one path segment. */
export function curationPath(
  projectId: string,
  ...segments: readonly string[]
): string {
  return [
    `${projectPath(projectId)}/curation`,
    ...segments.map(encodeURIComponent),
  ].join("/");
}

/** The path of a Project's curation API route, its segments encoded as `curationPath`'s are. */
export function curationApiPath(
  projectId: string,
  ...segments: readonly string[]
): string {
  return [
    `/api/projects/${encodeURIComponent(projectId)}/curation`,
    ...segments.map(encodeURIComponent),
  ].join("/");
}

/** The path of the splice look-up page. The page is served with a content security policy of its
 *  own, so every link to it is a plain anchor, which loads a new document, and never the app's
 *  client-side link (docs/design/splice-lookup.md). */
export const SPLICE_LOOKUP_PATH = "/lookups/splice";

/** The splice look-up page opened on a variant, written as `chrom-pos-ref-alt` on GRCh38. The
 *  variant goes in the fragment, as on the Broad Institute's page, and so into no request. */
export function spliceLookupHref(variant: string): string {
  return `${SPLICE_LOOKUP_PATH}#variant=${encodeURIComponent(variant)}`;
}
