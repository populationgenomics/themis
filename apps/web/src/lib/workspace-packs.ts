// Where the browser's copy of a workspace repository downloads a pack from: one route on the
// workbench's own origin, for every backend. The copy builds the path itself, so no response names
// a URL for it to follow.

/** A pack's id: the lowercase hex SHA-256 of its bytes. */
export const PACK_ID = /^[0-9a-f]{64}$/;

/** The path of `app/api/workspaces/[analysisId]/packs/[packId]` for one pack of one Analysis. */
export function packPath(analysisId: string, packId: string): string {
  return `/api/workspaces/${encodeURIComponent(analysisId)}/packs/${encodeURIComponent(packId)}`;
}
