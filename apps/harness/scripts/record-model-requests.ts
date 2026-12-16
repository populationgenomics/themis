/**
 * Record the shapes of the requests that the harness sends to the model exit:
 *
 *   bun run record-model-requests
 *
 * It rewrites `src/testing/model-requests.json`. Run it after an upgrade of pi-ai changed what a
 * request holds, and read the diff: a new field, block or beta feature has to be on the model
 * exit's lists before the harness may send it (`tests/test_harness_model_requests.py`).
 */

import { join } from "node:path";
import { recordedShapes } from "../src/testing/model-requests";

const path = join(import.meta.dir, "../src/testing/model-requests.json");
await Bun.write(path, `${JSON.stringify(await recordedShapes(), null, 2)}\n`);
console.log(`recorded ${path}`);
process.exit(0);
