import { STORAGE_FORMAT } from "./format";
import { registerStorageCases, type SessionSource } from "./storage-cases";
import { FakeSessionStore } from "./testing";

const MEBIBYTE = 1024 * 1024;

const overFake: SessionSource = {
  async leased(replyByteBudget = MEBIBYTE) {
    const store = new FakeSessionStore({ replyByteBudget });
    store.createSession();
    const granted = () =>
      store.client({ leaseEpoch: store.grantLease(STORAGE_FORMAT) });
    return { client: granted(), takeOver: async () => granted() };
  },
  async withoutSession() {
    return new FakeSessionStore({ replyByteBudget: MEBIBYTE }).client({});
  },
};

registerStorageCases("SessionStorage over the fake session store", overFake);
