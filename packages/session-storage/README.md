# session-storage

The TypeScript side of the session store ([`docs/design/session-store.md`](../../docs/design/session-store.md)). The
agent loop runs on the Pi Durable library, which keeps a session in a `Storage` that its host implements. This package
implements that `Storage` on the rpcs of the session store service
([`session_store.proto`](../../schema/proto/themis/rpc/session_store.proto)), and it holds every rule of the library
that a storage owns, so that the service stores rows and knows none of them.

Two processes use it. The harness opens a `SessionStorage` and is the one writer of its session. The web tier reads a
transcript with one rpc for each poll and turns the reply into the library's records with `replayTranscript`. The
package also holds what the two agree on beyond the library's own records: the sub-agent document, the entry of a
sub-agent's report, and the inbound messages.

## Entry points

| Import                               | Holds                                                                                           |
| ------------------------------------ | ----------------------------------------------------------------------------------------------- |
| `@themis/session-storage`            | `SessionStorage`, the port `SessionStoreClient`, the storage's errors, `STORAGE_FORMAT`         |
| `@themis/session-storage/transcript` | `replayTranscript` and `documentReads`, for the web tier                                        |
| `@themis/session-storage/contract`   | The generated protobuf-es code of `session_store.proto`, with the service descriptor            |
| `@themis/session-storage/subagents`  | The sub-agent document's address and shape, and the entry kind of a sub-agent's report          |
| `@themis/session-storage/provenance` | The provenance document's address and shape: the builds of the job's image that wrote a session |
| `@themis/session-storage/inbound`    | The inbound messages: effort levels, the web tier's request ids, the service's marked statuses  |
| `@themis/session-storage/testing`    | The in-memory fake of the service, the conformance suite's registration, and a scripted harness |

The main entry loads Pi Durable. The transcript entry loads only the delta functions of `@earendil-works/chord`, and the
`subagents` and `inbound` entries load nothing of Pi, so the web tier's server does not load the agent loop to read a
transcript. The transcript entry also exports the types of the library's records and documents that a reader needs.

## What the harness and the web tier agree on

The sub-agent tool and the web tier's inbound messages are Themis's own, so Pi defines nothing about them. Their shapes
are in two modules, which the harness writes through and the web tier reads through
([`docs/design/agent-runtime.md`](../../docs/design/agent-runtime.md),
[`docs/design/conversation-view.md`](../../docs/design/conversation-view.md)).

`subagents.ts` defines the document in which the sub-agent tool records each sub-agent of a conversation: its name, the
tool call that started it, its own conversation and its brief. The workbench draws a sub-agent's card on the row of that
call. The module also defines the kind and the data of the entry that carries a sub-agent's report to its parent. The
data names the sub-agent's conversation and holds its answer apart from the wording that the coordinator's model reads.

`inbound.ts` has what `session_store.proto` leaves open about an inbound message. A kickoff's effort level is one of
five words. Every request id of the web tier starts with `web:`, because the harness hands a message to Pi under its
request id and Pi deduplicates a conversation's submissions by request id. A request id that the harness makes up for a
submission of its own therefore must not start with `web:`.

## The port

The package creates no transport. A caller builds a Connect client of the service over its own channel and passes it in:
`createClient(SessionStore, transport)` has the shape of `SessionStoreClient`, which is that client's type cut down to
the rpcs the package calls. The harness's transport is the Unix socket of its hatch, and the worker behind the hatch
adds the session token and the lease epoch to each call. The web tier builds its own client for `ReadTranscript`,
`AppendInbound` and `FindInbound`, which the package does not call.

## What the storage does

`SessionStorage.open(client, { commitByteBudget })` reads the session's id and sequence counters. From then on the
storage allocates ids and sequence numbers in memory, which is safe because one process writes a session.

A `commit()` call carries a group of the library's commits. The storage reads the stored state that the group touches
(`ReadCommitState`), checks each commit against that state with the earlier commits of the group applied, and stops at
the first one that the library's rules refuse. It sends the accepted commits with the conditional `Commit` rpc. A group
above `commitByteBudget` goes out as several rpcs, each with a whole number of commits, and a single commit above the
budget goes out alone. The budget therefore has to stay below the message limit on the path to the service, and that
limit has to fit the largest single commit. The package cannot know the limit, so the option has no default.

A document copy needs its source's content at a point. The storage sends the commits before the copy first and then
reads the source from the service.

Reads go to the service each time. The one thing the storage keeps is conversation records, which never change. A
fork-aware entry scan walks the chain of ancestors with one `ScanEntries` call for each conversation. A document read
replays the deltas over the latest base, and a long chain of deltas arrives over several `ReadDocument` calls.

## When a call fails

Pi Durable treats any error of its storage as fatal, so the package absorbs what it can.

- A failure without the service's mark (`x-themis-status-authored`) is a fault of the path to the service or of the
  service's database. The call is repeated with a backoff, six attempts of 30 seconds each by default
  (`DEFAULT_RETRY_POLICY`).
- A marked status is the service's answer and is returned at once.
- Each `Commit` rpc carries a token of its own, a random UUID, and a `Commit` whose response is lost is sent again
  unchanged, with the same token. The service recognises the retry of the commit that it applied last by that token and
  answers with success, so no commit is applied twice.
- A marked `FAILED_PRECONDITION` on `Commit` means that the lease epoch or the sequence number is no longer the
  session's, or that the worker has released the lease. `commit()` rejects with `WriterReplaced`, and the storage sends
  no further commit. The harness has to stop without reopening the session.
- When the retries run out, the call rejects with `SessionStoreUnreachable`. For a commit the outcome is then unknown,
  and the storage sends no further commit. The request may still arrive. If a storage is opened again under the same
  lease and that request arrives first, the service refuses the new storage's commit over the same sequence numbers, and
  `commit()` rejects with `WriterReplaced`.

A read that the library defines as an invalid request (an unknown conversation, a cursor of another scan, history that a
document does not keep) throws the library's `StorageRequestError`, which fails that read only.

The service bounds the strings that its tables index, and the library does not: a request id has at most 512 bytes, a
task kind and a document kind 256, a document key 1024. The storage does not repeat those rules. A commit with a longer
string is answered with a marked `INVALID_ARGUMENT`, which fails the storage, so the harness keeps the strings it
chooses within the bounds.

## The storage format

`STORAGE_FORMAT` is the number that a worker states when it takes the writer lease. The service refuses the lease to a
worker with a lower format than the session's, and `replayTranscript` refuses a session with a higher one. The library's
records are stored as they are, so an upgrade of Pi Durable can change the format. `src/format.test.ts` fails until
`PI_DURABLE_VERSION` names the installed version, which is the moment to decide whether the format rises.

The harness has to depend on the same version of `@earendil-works/pi-durable` as this package, so that both load one
copy: the library recognises a `StorageRequestError` by its class.

## How an app consumes the package

The package is a member of the Bun workspace at the repository root ([`package.json`](../../package.json)), with
`apps/web` beside it. The workspace has one lockfile and one release-age gate, both at the root. An app consumes the
package by depending on `"@themis/session-storage": "workspace:*"`, as `apps/web` does.

The package ships TypeScript source and has no build step. Bun runs it directly. A Next.js app that imports it lists it
under `transpilePackages`, and `apps/web` already sets `turbopack.root` and `outputFileTracingRoot` to the repository
root, where the workspace installs.

The other two mechanisms were ruled out, with Bun 1.4.2 and Next.js 16.4.5:

- A `file:` dependency does not work. Bun installs a folder dependency as one symbolic link for each file, and Turbopack
  refuses to read a `package.json` that is a link.
- A path mapping in `tsconfig.json` was not tried. The package's own imports would resolve from the package's directory,
  so the app would load a second copy of `@bufbuild/protobuf` and `@connectrpc/connect`.

## Tests

`bun test` runs Pi Durable's conformance suite (`@earendil-works/pi-durable/testing`) against `SessionStorage` over the
fake, twice: once with room for whole replies, and once with a fake that cuts every reply after its first item and a
byte budget that splits every group. The package's own tests cover what the suite does not: the split by size, a lost
response, a stale epoch, a storage opened again while a commit of the one before it is on its way, a document read in
pages, and the web tier's read. The storage's cases among them are written against any session store
(`src/storage-cases.ts`), and `src/storage.test.ts` runs them over the fake.

`bun run test:service` runs the conformance suite and the storage's cases against the service itself. It needs Docker
and `uv`. The command starts a rig of the service's test support
([`storage_package_rig.py`](../../themis/services/session_store/tests/storage_package_rig.py)). The rig starts the
Postgres of the Python test suite, applies the committed migrations, and serves the servicer behind its auth interceptor
over the Cloud SQL backend. For each case it stores an Analysis, appends a kickoff and takes the writer lease, all
through the service's rpcs except the Analysis row. `src/over-service.test.ts` calls the service over gRPC with the
headers that the rig hands out for the session, which stand for what the worker adds to a harness's calls. The suite
runs twice there as well, the second time against a service whose replies have one byte of room. The rig fails the run
if the tests asked it for no session, so a run in which every test was skipped does not pass.

Plain `bun test` needs no Docker: without the rig's address in `THEMIS_SESSION_STORE_RIG_URL`, the file registers one
skipped test. To keep the service up while working on a case, start the rig without a command from the repository root
(`uv run --group test python -m themis.services.session_store.tests.storage_package_rig`). It prints the variable to set
and serves until it is stopped.

The fake (`src/testing/fake-session-store.ts`) follows the proto's comments. It keeps the typed fields of each row,
never parses a record, and validates each request against the proto's rules. It stores inbound messages and answers the
web tier's three rpcs, so the web tier's adapter is tested against it.

`openScriptedHarness` (`src/testing/scripted-harness.ts`) opens a Pi Durable harness on a fake with pi-ai's scripted
model. A test of a reader uses it to get entries and documents that Pi wrote. `subagentToolDouble` stands in for the
sub-agent tool and follows the contract above.

To run the conformance suite against another implementation of the service, pass a different client:

```ts
registerSessionStorageConformance({ describe, expect, it }, "over the service", withWriterClient, options);
```

`withWriterClient` calls its callback once with a client of a session that has a row, no record and a held lease.

## Generated code

`src/gen/` is written by `tools/schema/regen.py` with this package's own `protoc-gen-es`. It is the repository's one
TypeScript copy of the session store's contract: the web app's pass leaves the proto out.

## Develop

```bash
bun install           # installs the whole workspace, from here or from the repository root
bun test
bun run test:service  # the same suite against the service and a Postgres; needs Docker and uv
bun run lint          # biome check; `bun run format` fixes
bun run typecheck
```

The root [`bunfig.toml`](../../bunfig.toml) carries the 7-day release-age gate, and every version in this package's
`package.json` is exact.

## Licences

Parts of the storage are ported from Pi Durable's reference storages, which are MIT-licensed. The notice is in
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
