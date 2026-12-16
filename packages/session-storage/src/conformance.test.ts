import { describe, expect, it } from "bun:test";
import { STORAGE_FORMAT } from "./format";
import {
  FakeSessionStore,
  registerSessionStorageConformance,
  type WriterClientProvider,
} from "./testing";

const MEBIBYTE = 1024 * 1024;

function overFake(replyByteBudget: number): WriterClientProvider {
  return async (use) => {
    const store = new FakeSessionStore({ replyByteBudget });
    store.createSession();
    await use(store.client({ leaseEpoch: store.grantLease(STORAGE_FORMAT) }));
  };
}

registerSessionStorageConformance(
  { describe, expect, it },
  "SessionStorage over the fake session store",
  overFake(4 * MEBIBYTE),
  { commitByteBudget: 4 * MEBIBYTE },
);

// One byte of room makes the store cut every reply after its first item and the storage send
// every commit of a group in an rpc of its own, so each case also runs through the paged reads
// and the split write.
registerSessionStorageConformance(
  { describe, expect, it },
  "SessionStorage over a fake that pages every reply, with every commit split",
  overFake(1),
  { commitByteBudget: 1 },
);
