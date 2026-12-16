# Reading a request's trace

A request can pass through several Cloud Run services: the web tier calls a backend service, and sheaf calls auth to
resolve the session a call names. Each service's request log says how long that service took in total, but not where the
time went inside it. A trace answers that. The web tier, sheaf, sample metadata and auth each record a span around every
piece of work that leaves the process (a database query, a KMS call, a GCS request, a request to the sample registry, an
outgoing rpc) and export the spans to Cloud Trace, which assembles the spans of one request into one tree.

Every outgoing call carries the trace, but only a service that records spans adds its part of the tree. The evidence and
hello services record none, so a call from the web tier to evidence shows as the web tier's client span with nothing
under it.

The sandbox worker is the exception to "one trace per request": no request reaches it, so it starts a trace of its own
for each session, listed under `themis-sandbox`. The root span covers the session from the isolation self-test, which is
the first thing the worker does, to the final push. Under it are the steps of the worker's start, each tool call the
agent made, and each request the worker sent to the Anthropic API, so a slow call shows on the session's timeline
together with what it was waiting for. [Reading a session's trace](#reading-a-sessions-trace) walks through them. The
trace stops at the worker: the calls it makes onward start traces of their own. Each of the worker's calls to the
session store is one such trace, listed under `themis-session-store`. The server span of each of them has the Analysis's
id as the attribute `themis.analysis.id`, so a filter on that attribute finds the session store's spans of one Analysis.

The convert worker records two kinds of trace, both listed under `themis-convert-worker` or
`themis-convert-bulk-worker`. A request the worker runs is one: the span `POST /convert` continues the trace Cloud Run
started for the request, and each step the worker runs for the paper is a span beneath it, named for the step,
`litcache.transcription` say. The spans carry the paper's document id and the attempt id of the paper's job log, and a
failed one names the type of its error and never the message, which can quote the paper.

A cold start is the other, since no request reaches an instance until its startup has finished: a slow start delays the
first conversion and, past the startup probe's budget, fails a deploy. The root span, `startup`, begins once the trace
pipeline is installed. The bucket check, the open of the reference stores and the metrics pipeline are spans beneath it,
and each store and genome opened is a `reference.open` span beneath the open, so the timeline shows which one the time
went to. A start that Cloud Run kills leaves at most part of its trace, because a span is exported only after it ends;
the instance's log has a line for each step it finished.

The pipeline itself lives in [`themis/telemetry/tracing.py`](../../themis/telemetry/tracing.py) for the Python services
and [`apps/web/src/server/tracing/`](../../apps/web/src/server/tracing/) for the web server.

## Finding a trace

Cloud Run writes the trace id on every request log entry it records, and each service continues the trace id it
receives, so the request logs of all the hops a request made carry the same id. The quickest way in is from one of those
entries: open the request in the Logs Explorer, and the entry's `trace` field links to the trace in Cloud Trace.

The request logs live in the environment's regional log bucket, `themis-logs`, which the Logs Explorer does not search
by default: under **Refine scope**, choose **Log view** and select `themis-logs/_AllLogs`.

To look for traces directly, open the
[Trace Explorer](https://console.cloud.google.com/traces/explorer?project=cpg-themis-dev) and filter on the span name
(an rpc's spans are named for its method path, such as `/themis.rpc.sheaf.Sheaf/ReadRefDoc`) or on the service name
(`themis-web`, `themis-sheaf`, `themis-sample-metadata`, `themis-auth`). Viewing traces needs `roles/cloudtrace.user` on
the project.

Spans are exported in batches every few seconds, so a trace can take ten seconds or so to fill in after the request
returns.

## Reading the tree

Here is the shape of a sheaf `ReadRefDoc` call, indented by parent:

```
/themis.rpc.sheaf.Sheaf/ReadRefDoc            themis-sheaf   server span: the whole rpc
  auth.verify_caller                          themis-sheaf   the caller's ID token checked
  /themis.rpc.auth.Auth/ResolveSession        themis-sheaf   client span: the call to auth
    /themis.rpc.auth.Auth/ResolveSession      themis-auth    server span
      cloudsql.query                          themis-auth    the session_context lookup
        cloudsql.checkout                     themis-auth    a connection taken from the pool, the wait for one included
          cloudsql.connect                    themis-auth    a new IAM-authed connection, if the pool has none idle
  gcs.get_blob                                themis-sheaf   the ref document's metadata
  gcs.download                                themis-sheaf   its bytes, pinned to that generation
```

The time in a span that none of its children covers is the service's own work, or waiting for a thread to pick the work
up. The gap between a client span and the server span under it is the network plus Cloud Run's front end. In the web
tier, Next.js opens the server span for each request, and the BFF's spans sit under it: `pg.<method>` for each database
read (with a `pg.connect` child for taking a connection from the pool, which is where the time goes when the pool has to
open one), `kms.macSign` the first time an instance derives a session's bearer, `gcs.*` for the working document, and a
client span for each call to a backend service.

A server span sometimes has a parent that the trace does not contain. Cloud Run puts a span of its own between every two
hops and records it for at most one request every ten seconds per instance, so on most requests the parent that the
server span names was never written. The span still belongs to the trace, since it carries the trace id, and it still
starts inside the client span that made the call.

In the sample metadata service, a request to the registry is the span `metamist.graphql`. Under it are
`metamist.id_token` for the request's identity token and, where the request opens a connection, `metamist.connect_tcp`
and `metamist.start_tls`. Any of these spans that failed has an error status and the exception's type as `error.type`,
and nothing of the error's text. The server span of a failed call holds the status code and the status's details, which
can name a record by its registry id. It also holds `exception` events, whose stack trace includes the message of each
error behind the failure.

## Reading a session's trace

Here is the shape of a session whose guest reads a family's files and that makes one `write` call and one `shell` call,
indented by parent:

```
sandbox session                                   the execution, from the self-test to the final push
  sandbox.self_test                               one launch that proves isolation, without the file channel's port
  sandbox.resolve_session                         the call to auth for the session's Project and data scope
  sandbox.probe_dataset_storage                   one request that shows the Project's storage can be read
  sandbox.list_file_locations                     the call to sample metadata for the session's files
  sandbox.check_dataset_files                     one request to storage per file
  sandbox.probe_resources_bucket                  one request that shows the resources bucket can be read
  sandbox.check_reference_files                   the snapshot listing, then one request per reference file
  sandbox.start_file_channel                      the file channel's process started, until it says that it serves
  sandbox.self_test_port_forward                  the self-test again, for the sandbox with the file channel's port
  sandbox.prove_file_channel                      one launch with the file channel's port, which reads one file
    sandbox.file_requests                         what the file channel's process served that launch
  sandbox.restore                                 the workspace cloned from the Analysis repository
    sandbox.sync_mirror                           the worker's mirror brought up to the store
    git.clone                                     each git command in the guest
    git.remote
    git.rev-parse
  POST /v1/environments/{id}/work/{id}/ack        the work item acknowledged
  sandbox.sdk_start                               the SDK retrieving the session and downloading its skills
  GET /v1/sessions/{id}
  GET /v1/skills/{id}/versions/{id}               one skill's version looked up
  GET /v1/skills/{id}/versions/{id}/content       and its archive requested
  sandbox.event_stream                            one connection of the event stream, from its request to its end
    GET /v1/sessions/{id}/events/stream           the attachment to the session's event stream
  GET /v1/sessions/{id}/events                    the events from before the attachment listed
  POST /v1/environments/{id}/work/{id}/heartbeat  the work item's lease renewed, again and again
  execute_tool write                              one tool call
    sandbox.launch_gate                           the session resolved again before the launch
    sandbox.launch                                the guest, from its spawn to its exit
  POST /v1/sessions/{id}/events                   the call's result posted
  execute_tool shell                              one command of the agent's
    sandbox.launch_gate
    sandbox.launch                                a guest that has the file channel's port
      sandbox.file_requests                       what the file channel's process served that launch
  POST /v1/sessions/{id}/events
  POST /v1/environments/{id}/work/{id}/stop       the work item stopped once the session has ended
  sandbox.teardown                                the final push
    git.push                                      every branch pushed at once
    git.fetch                                     the store's branches fetched
    git.for-each-ref                              the local branches listed
    git.symbolic-ref                              HEAD checked for being detached
    git.rev-list                                  one per branch, for commits the store lacks
```

A session whose data scope lists no family reads no file of a dataset, so its trace has no
`sandbox.probe_dataset_storage`, `sandbox.list_file_locations` or `sandbox.check_dataset_files` span, and its tool calls
have no `sandbox.launch_gate`. It still has `sandbox.probe_resources_bucket`, `sandbox.check_reference_files`,
`sandbox.start_file_channel`, `sandbox.self_test_port_forward` and `sandbox.prove_file_channel`, because every session's
guest reads the reference data. The container's start and the interpreter's imports come before the first span and are
in no trace: the job execution's log entries carry those times. A teardown that finds a branch with commits the store
lacks pushes that branch again on its own, so its trace has further `git.push` spans.

The worker serves no file itself. It starts one process for the execution, the file channel's process, which serves the
session's files to the guest on a port that the launches of `shell` calls have. `sandbox.start_file_channel` covers that
start: the worker spawns the process, hands it the session's file map, and waits for up to 30 seconds for the process to
say that it serves. The process exports its own spans into the session's trace, under the worker's service name. Its log
lines are in the job execution's log beside the worker's, and the lines about its start and its end come from the logger
`file_channel_process`.

Each tool call adds three to five spans to the trace (the call's, its launch's, the gate's when the session reads a
family's files, the file requests' under the launch of a `shell` call, and the request that posts its result), and the
heartbeat adds one about every 30 seconds for the length of the session.

The steps of the start carry counts where a count explains the time: `themis.sandbox.file_sets.count` and
`themis.sandbox.files.count` on the list and the checks, and `themis.sandbox.refs.count` on the mirror's sync. A git
span is named for its subcommand and carries the command's exit status as `process.exit.code`. A step that failed has an
error status and the exception's type as `error.type`. None of the worker's spans carries a storage location, a family
or sample id, a file name, a shell command or an error's message, because those are the session's data; the worker's log
has them.

A tool span has an error status only when the tool itself failed, for example because its guest did not start. A call
whose result the model was given as an error, such as a read of a missing file or a command that exited non-zero, keeps
an unset status and carries `themis.tool.result.is_error`, and every `shell` span that ran its command to an end carries
the command's exit status as `process.exit.code`. The `sandbox.launch` span under it describes the launch: its
`process.exit.code` is 0 whenever the guest program returned a reply, whatever the command's own status was, and
`themis.sandbox.launch.output.size` is the size in bytes of what the launch printed, of which the reply is nearly all. A
launch that timed out, printed more than the worker accepts or exited non-zero has an error status, with `timed_out`,
`output_truncated` or `nonzero_exit` as its `error.type`.

A command reads the session's files through the file channel, and it can make thousands of requests, so those are
counted for each launch and have no spans of their own. The counts of one launch are the attributes of a span named
`sandbox.file_requests`, which the file channel's process records and exports. Its parent is the span under which the
launch started: the `sandbox.launch` span of a `shell` call, or the `sandbox.prove_file_channel` span for the proof's
launch. The `sandbox.launch` span itself carries none of these attributes.

The `sandbox.file_requests` span starts when the process receives the launch's listening socket and ends when the
process has settled the launch's counts. The process settles them once the sandbox library has closed the launch's
control connection, which the library does after the guest has exited, so the span can end shortly after its parent
does. A launch that handed no socket over has no such child. That is a launch that failed in the worker before the
hand-over, or a launch whose guest bubblewrap could not set up. The launch of `sandbox.self_test_port_forward` hands a
socket over without naming a span, so the process serves it and records nothing for it. The process exports a launch's
span as soon as it has ended. A process that is killed loses the spans of the launches that it was still serving, so in
such an execution a `shell` call's `sandbox.launch` span without the child does not show that nothing was read. The span
has an error status, with the error's type as `error.type`, when the launch's listening socket failed in the process.

The `sandbox.file_requests` span carries the number of requests as `themis.sandbox.file_requests.count`, the bytes that
the channel sent as `themis.sandbox.file_requests.size`, and `themis.sandbox.file_requests.duration`, the seconds the
requests took, each up to the write of the last bytes of its answer. The requests run side by side, so that sum can
exceed the launch's own time. Three more counts say how many of the requests asked for a name that is no file of the
session, how many the channel refused for another reason, and how many storage or the process failed. A request is in at
most one of them.

- `themis.sandbox.file_requests.not_found.count` is the number of requests for a name that is no file of the session,
  which the channel answers with `404`. The ordinary cause of a value above zero is a genome tool that looks for a
  file's index under several names. htslib asks for a `.csi` index first, under two names (`<file>.vcf.gz.csi` and
  `<file>.vcf.csi`). So the first open of a compressed VCF whose index is a `.tbi` adds 2 with `bcftools` or `tabix` and
  4 with pysam's `VariantFile`, measured with htslib 1.21 and 1.24. The open of a compressed VCF whose index is a `.csi`
  adds none, and the open of a CRAM adds none, because htslib finds those indexes under the first name it asks for.
  Nothing is logged for these requests.
- `themis.sandbox.file_requests.refused.count` is the number of requests that the channel refused for another reason
  than their name. The process refuses some requests for their form, before it looks up a name: a malformed request or a
  request with a body, which includes a request with `Transfer-Encoding: chunked` (`400`), a method other than `GET` and
  `HEAD` (`405`), a request line or fields longer than the process reads (`431`), a transfer coding other than `chunked`
  or a `Transfer-Encoding` field that is sent twice (`501`), and an HTTP version other than 1.1 (`505`). The `501` and
  the `505` are counted here although they are 5xx statuses, because the request was at fault and neither storage nor
  the process failed. The count also has the requests for a file of the session that were answered with `412` or `416`,
  because the file does not meet the request's condition or its range.
- `themis.sandbox.file_requests.failed.count` is the number of requests that storage or the process failed. These are
  the requests answered with `410` because storage no longer holds the file in the version that the session reads, the
  requests answered with `502` because storage failed the read before its first byte, the requests whose answer broke
  off because storage ended the read early, the requests whose answer the process did not write as valid HTTP, and the
  requests that the process was answering when another fault in its own code came. The process closes the connection of
  such a request where the fault came, so the command gets no answer, or the answer as far as the process had written
  it. The job execution's log has an ERROR line from `file_channel` for each of these five cases. The lines for an
  answer that was not valid HTTP and for a fault in the process's own code have a traceback and no file name. The line
  for each of the other three cases has the file's name in the guest, and the log has it once for each file and failure
  in an execution, however many requests failed in that way.

The `sandbox.file_requests` span under `sandbox.prove_file_channel` carries the same attributes for the proof's one
read. The counts are of that launch alone: each launch has a listening socket of its own in its guest, and the process
counts on that socket. They are read once the launch's connections have ended, so a request that was cut off by the end
of its launch is in them, with the bytes that its connection took, and it is no failure. A request that was still
waiting for storage's answer when its launch ended is in them too, with no bytes. The process cannot end that wait, so
it does not hold the launch for it, and the job execution's log has an INFO line from `file_channel` that says how many
reads of the launch were waiting. Each of those keeps one of the channel's connections until storage answers or the
request runs out of time (`REQUEST_BUDGET_S` in the worker's `object_storage.py`).

The same spans say where the requests' seconds went. The process passes a file's bytes on in pieces of a fixed size
(`_CHUNK_BYTES` in the worker's `file_channel.py`), and for each piece it first waits for storage and then writes to the
command's connection.

- `themis.sandbox.file_requests.pieces.count` is the number of pieces that the process passed on.
- `themis.sandbox.file_requests.storage.duration` is the seconds the requests waited for storage: for the start of its
  answer to each read, and then for each piece.
- `themis.sandbox.file_requests.storage.longest.duration` is the longest single one of those waits.
- `themis.sandbox.file_requests.send.duration` is the seconds that the process's writes to the command's connections
  took. A write carries one piece of a file, or a whole answer that has no piece, such as a `404`. The sum has every
  write of an answer that ended short, and every write except the last of an answer that reached its end. A write takes
  long when the command reads slowly or has paused.
- `themis.sandbox.file_requests.send.longest.duration` is the longest single write.

Both sums stop where `themis.sandbox.file_requests.duration` stops, so together they are at most that value, and the
rest is the process's own work. For an answer that reached its end, the write of its last piece is in neither sum, so a
request that was answered whole in one piece shows no time for writing. A sum that is large while its longest value is
small means a slow rate throughout, for example 100 seconds of waiting for storage over 400 pieces with a longest wait
of half a second. A longest value close to its sum means one stall.

Further counts say how many answers ended before their last byte, and in which way. An answer that is in one of them is
not in `themis.sandbox.file_requests.failed.count` for that reason, because that count is about storage and the process.

- `themis.sandbox.file_requests.reader_left.count` is the number of answers that ended because the command closed its
  connection or its launch ended. The genomics tools close a connection at every seek, so this number is often large,
  and nothing is logged for it.
- `themis.sandbox.file_requests.stalled.count` is the number of stalled answers. An answer is counted as stalled when
  the process has bytes of it to write, the command's connection takes none of them for 30 seconds or longer
  (`_STALLED_S` in the worker's `file_channel.py`), and the command then, without taking another byte, closes its
  connection or ends with its launch. The 30 seconds are counted within one write. They start when the process begins to
  write a piece, and they start again each time the connection takes bytes of that piece. The time that the process
  waits for storage between two pieces is not counted, because the command can take nothing while the process has
  nothing to write. For example, a command takes the first piece, storage then holds the second piece for 40 seconds,
  the write of the second piece waits 25 seconds, and the command closes its connection. That answer is in
  `themis.sandbox.file_requests.reader_left.count`, because its write waited 25 seconds and not 65. A command that
  pauses for longer than 30 seconds and then reads on is not counted either, and the process never cuts a slow reader
  off. The job execution's log has an INFO line from `file_channel` with the file's name in the guest, the seconds for
  which the command's connection had taken nothing, and the bytes of the answer's body that it took before.
- `themis.sandbox.file_requests.send_failed.count` is the number of answers that ended because a write failed with an
  error that is neither the command's close nor the end of its launch. Such an answer is counted here and not as
  stalled, however long the command's connection had taken nothing before the error. The log has an ERROR line from
  `file_channel` with the file's name, the type of the error, the seconds for which the command's connection had taken
  nothing, and the bytes of the answer's body that the connection took.

The log has such a line once for each file and kind of ending in an execution, however often the ending happens again.

An answer that ended short is in the other attributes as far as it got. `themis.sandbox.file_requests.size` has the
bytes of its body that the command's connection took, and `themis.sandbox.file_requests.pieces.count` has the pieces
that the connection took whole. Its part of `themis.sandbox.file_requests.duration` and of the two `send` attributes
runs to the moment it ended. So a stalled answer shows its wait as a long write in
`themis.sandbox.file_requests.send.longest.duration`, also when it had one piece. An answer without a body has one write
too, for its status and fields, when the process got as far as looking up the request's name: the answer to a `HEAD`, a
`404` for a name that is no file of the session, a `416` or `412` for a range or a condition that the file does not
meet, and a `410` or `502` for a read that storage failed before its first byte. So a `404` whose write stalled adds 30
seconds or more to `themis.sandbox.file_requests.send.duration` and no piece. The process answers some requests before
it looks up a name, because they are outside what it serves, such as a malformed request (`400`), a method other than
`GET` and `HEAD` (`405`), or an HTTP version other than 1.1 (`505`). It writes such an answer with a timeout of one
second and then closes the connection. That write is in neither `send` attribute, and an answer that it leaves
unfinished is in none of the three counts of answers that ended before their last byte.

The process does not see what a command reads. It sees what the kernel takes for the command's connection, and the
kernel takes bytes ahead of the command: 2.7 MB for a reader that read nothing, in a measurement on Linux 6.8. So a
command can have read fewer bytes than the size says, and an answer that fits in the kernel's buffers is counted as
whole even if the command never read it. The kernel also takes bytes for a slow reader in steps, of 47 kB to 95 kB in
that measurement, so a command that reads slower than a few kB per second looks like one that takes nothing.

A launch can also fail in the worker before the guest runs, when the sandbox library cannot start it, open the file
channel's port in the guest or hand the port's socket to the file channel's process. The `sandbox.launch` span then has
an error status with the type of what the library raised as its `error.type`, such as `postern._sandbox.IsolationError`
or `builtins.ConnectionError`, and the span of the tool call has the type of the error that the agent was given in its
place. The message, which names the worker's own paths, is in the job execution's log with its traceback, once, in the
ERROR line from `launch_failure` that says the launch failed in the worker. The SDK's own line for the same call, which
says that the tool raised, has only the error that the agent was given.

The worker runs the sandbox library's self-test twice. The launch of the `sandbox.self_test` span has no port of the
file channel, so that span shows whether the library can start a guest here and nothing about the port. A failure in it
stops the execution before it resolves the session. The `sandbox.self_test_port_forward` span is the same self-test for
the sandbox that has the port, once the file channel's process serves. There the library also checks the version of its
program that opens the port, and its launch is the first that has the port. So a failure to open the port or to hand its
socket over at the start of an execution is in that span, which has the type of what the library raised as its
`error.type`. The worker then exits with a line that starts "self-test of the file channel's port forward", before the
proof, the restore and the ack. A proof that fails after it marks `sandbox.prove_file_channel`, and the error ends the
worker's process, so the job execution's log has its message and traceback.

When the file channel's process cannot start, the `sandbox.start_file_channel` span has an error status with
`FileChannelStartError` in its `error.type`, and the error ends the worker's process before the ack. Its message says
whether the process could not be spawned, did not say that it serves within 30 seconds and was killed, or ended first,
and with which status. The process's own ERROR line from `file_channel_process` says what stopped it.

One failure of that span starts no process. A file map that is too long for the line that carries it to the process
makes the worker raise `MalformedFileMapError` before it starts anything, and the span has that type as its
`error.type`. The error is the worker's own. Its traceback in the worker's log names `file_channel_process` because that
module defines the error, and the log then has no line that the process wrote.

When the file channel's process ends under a running session, while nothing had asked it to stop, no later launch could
read a file. The worker then ends the execution as it does on SIGTERM: it cancels the session's loop, pushes the
session's work, and exits with a status other than 0. Where the process ends before the ack, the same exit leaves the
work item for a fresh sandbox. The session's span has `FileChannelDiedError` in its `error.type`. The worker's log has
an ERROR line and the worker's exit line, which both say "the file channel's process", then the process's exit status or
the signal that ended it, then "while nothing had asked it to stop". Where something else in the worker has reaped the
process, the two lines say "ended with an unknown status" in place of the status, and an ERROR line from
`channel_supervisor` says that the process was reaped elsewhere.

The worker cancels the session's loop once, for whichever of SIGTERM and the process's end comes first, and its exit
line is the one for that cause. The other one, where it follows, leaves a line that ends "the execution was ending
already" and changes nothing else. A cancellation that arrives while the worker acknowledges the work item leaves a
WARNING line with "was acknowledged as a cancellation arrived": the session's loop then never starts, so the worker
stops the work item itself before it exits.

The process's own last lines say why it ended: an ERROR line from `file_channel_process` for a fault, and then its last
line, an INFO line with its exit status, the number of hand-overs it received and the peak of its resident memory. The
status is one of four:

- 0 is a stop that was asked for, of which every step was made.
- 3 is any failure before the process says that it serves, and the process's ERROR line names the failure. Examples are
  a file map that it refused, a log level that it does not know, a platform that states no peak of its memory, a trace
  pipeline or a storage client that it could not build, a command line that it could not read, a readiness descriptor
  that it could not open, and a control socket that it could not bind.
- 4 is a fault while it served: a launch token that it could not read, a control socket that failed, bytes on its
  standard input after the file map, or a standard input that it could not read.
- 5 is a stop that was asked for, of which a step failed.

A process that a signal killed writes no last line, and the worker's line names the signal. A `shell` call that is made
after the process has ended fails before its guest runs, with `builtins.ConnectionError` on its `sandbox.launch` span,
and the agent is told that the sandbox could not start the call.

The worker asks the process to stop when the session's loop has ended, and waits for its exit after the push. A process
that then exits with another status than 0, which is the 5 of a stop that failed, or that the worker kills because it
has not exited after 30 seconds of that wait, or whose status the worker cannot read because something else in the
worker reaped it, leaves an ERROR line of the worker's with "did not stop cleanly". The worker then exits with a status
other than 0, after the push and its cleanup, unless something else had ended the session first.

Each request to the Anthropic API is a client span named for its method and its route, with every id in the path
replaced by `{id}`. When the SDK retries a failed request, each attempt is a span of its own: the failed attempt has an
error status and its status code as `error.type`, the retry carries the number of attempts before it as
`http.request.resend_count`, and the gap between the two spans is the time the SDK waited. A request that got no
response has the SDK's error type instead of a status code, and one the SDK gave up waiting for, such as a heartbeat
that outlasted its interval, has `asyncio.exceptions.CancelledError`. A span marked `themis.http.response.streamed` ends
when the response's headers arrive, because the SDK reads such a body afterwards: for the event stream that is the time
it took to attach, and for a skill's archive the download itself falls inside `sandbox.sdk_start`. A stream that drops
after it attached leaves the span of its request without an error status, so a second
`GET /v1/sessions/{id}/events/stream` span in a session is the SDK attaching again. The span above each of them,
`sandbox.event_stream`, says how that connection ended
([How a connection of the event stream ended](#how-a-connection-of-the-event-stream-ended)). The SDK posts a tool call's
result after the call has returned, so the post is the next `POST /v1/sessions/{id}/events` under the session span,
after the tool span has ended.

### How a connection of the event stream ended

The worker learns of every tool call from the session's event stream, which is one long response that the SDK reads for
as long as the session runs. When a connection of that stream ends, the SDK attaches again and lists the events it
missed, and a tool call that the model asked for in between waits until then. The span of the request ends when the
response's headers arrive, so it cannot say what happened to the connection afterwards. The span `sandbox.event_stream`
covers one connection from its request to the end of its body, with the request's span as its child. A session that
attached three times has three of them, one after another. A span is exported only after it ends, so a worker that is
killed while a connection is open leaves no span for that connection.

`themis.sandbox.event_stream.end` says how the connection ended.

- `server_end` means that the server ended the response in the regular way.
- `error` means that a read failed, and the span has an error status. `error.type` is the type of the exception that the
  SDK was given. `themis.sandbox.event_stream.error.chain` lists that type and the types of the exceptions behind it,
  for example `httpx2.ReadError < httpcore2.ReadError < anyio.BrokenResourceError < builtins.ConnectionResetError`.
  `themis.sandbox.event_stream.error.errno` is the error number of the first of them that is an error of the operating
  system. A TLS error carries a code of the TLS library in the same place, which would read as some other error number,
  so the worker passes it over and the chain alone names it. On Linux, 104 (`ECONNRESET`) is a reset of the connection.
  110 (`ETIMEDOUT`) is a connection that the kernel gave up on. The SDK sets its connections to probe after 60 seconds
  without traffic and then every 60 seconds, five times in all, so 110 would follow about six minutes of silence. That
  number follows from the settings and has not been observed.
- `cancelled` means that a read was cancelled, because the worker was shutting down or the SDK ended the session's loop.
- `client_close` means that the SDK closed the stream before a read had ended it. A connection ends this way when its
  session ends, because the SDK leaves the stream at the event that says the session has terminated. It ends the same
  way when the SDK leaves the stream on an exception of its own, either because the stream carried an `error` event or
  because the SDK failed while it handled an event. The span has no error status in either case, so a `client_close`
  does not show by itself that the session ended. A further `sandbox.event_stream` span after it shows that the SDK
  attached again.
- `not_attached` means that the request got an error status or no response, so there was no stream. The span has the
  `error.type` of the request's span under it and none of the attributes below.
- `uncounted` means that the worker did not count the body, and the span has none of the attributes below. In one case
  the request was answered without a body that was still to be read, which the SDK's own client does not do, and the job
  execution's log has a WARNING line from `event_stream_tracing`. In the other case the worker failed while it set the
  response up for counting, and the log has an ERROR line with the traceback. The SDK got the response as the client
  returned it in both cases.

A fault can also keep the worker from starting the span. That connection has no `sandbox.event_stream` span, its
request's span is in the trace without one above it, and the log has an ERROR line from `event_stream_tracing`. The
request itself is not affected.

The other attributes say what arrived on the connection. The worker measures at the point where the HTTP client hands on
the bytes of the response's body, before anything decodes them, so it sees bytes that the SDK drops.

- `themis.sandbox.event_stream.duration` is the seconds from the response's headers to the end.
- `themis.sandbox.event_stream.chunks.count` is the number of pieces of the body that the client handed on, and
  `themis.sandbox.event_stream.size` is their bytes.
- `themis.sandbox.event_stream.events.count` is the number of events. The server's keepalive is a comment line, which is
  bytes and no event, and an event named `ping` is not counted either. A body with a content encoding has neither this
  attribute nor the time since the last event, because its bytes are not the text of the events. The stream that was
  measured on 2026-11-17 had no content encoding.
- `themis.sandbox.event_stream.since_last_chunk.duration` is the seconds at the end since a read last returned bytes of
  any kind, a keepalive included.
- `themis.sandbox.event_stream.since_last_event.duration` is the seconds at the end since a read last returned the end
  of an event. Both durations are counted from the response's headers when nothing of their kind arrived.
- `themis.sandbox.event_stream.last_read.duration` is the seconds that the read in progress at the end had waited. It is
  absent when the stream ended between two reads. The SDK's session loop closes a stream only between two of its reads,
  so the `client_close` spans of a session have none.
- `themis.sandbox.event_stream.last_chunk_read.duration` is the seconds that the read which returned the last bytes had
  waited for them. It is absent when no bytes arrived.

The worker stamps bytes when a read returns them, and it learns that a connection has ended only when a read returns or
raises. Both can be later than the moment on the wire, because bytes and a reset that come while the SDK is busy wait
until the SDK reads again. So the seconds since the last bytes are the silence of the connection only under two
conditions, which the two read durations show.

The first condition is that the SDK was reading for the whole of that time. This holds when `last_read.duration` is
nearly equal to the seconds since the last bytes. When the last read waited much less, the SDK was busy for the
difference, the connection may have ended at any moment of it, and the seconds since the last bytes say nothing about
the connection.

The second condition is that the stamp of the last bytes is the time they arrived. This holds when
`last_chunk_read.duration` shows a wait, because the read was then already waiting as the bytes came. When it is about
0, the read found the bytes already there, and they had arrived at some earlier time that the span does not hold. The
connection was then silent for at least the seconds since the last bytes, and possibly for longer.

For example, a keepalive arrives while the SDK is busy for 1.0 second, the SDK then reads it, and the connection is
reset 0.3 seconds later. The span has 0.3 seconds since the last bytes and 0.3 seconds for the last read, exactly as it
would after 0.3 seconds of silence, while the connection had been silent for up to 1.3 seconds. Only the
`last_chunk_read.duration` of 0.0 seconds shows that 0.3 is a lower bound. The first read of a connection is where this
is most likely, because the SDK lists the session's events between attaching and reading.

For a connection that ended in an `error`, compare the seconds since the last bytes with two intervals. The server sent
a keepalive comment every 30.0 seconds on an idle session's stream, as measured on 2026-11-17. That interval is a
measurement and no documented guarantee, so it can change. The SDK's first TCP keepalive probe goes out after 60 seconds
without traffic. The readings below take the seconds since the last bytes as the connection's silence, so both
conditions above have to hold. Where the silence is only a lower bound, read "about" as "at least".

- About 60 seconds since the last bytes is consistent with two causes, which the span cannot tell apart. One is a
  connection that had gone dead somewhere on the path, in a way that answers the next packet with a reset: the client's
  first probe was that packet. The other is a far side, or a device on the path, that closes a connection after 60
  seconds without traffic. In both, one keepalive was missed at 30 seconds, and the next one was due at the same moment
  as the probe. A path that silently drops packets gives a different span: nothing happens at 60 seconds, and the error
  comes after about six minutes with error number 110.
- About 30 to 35 seconds means that the far side went silent, missed one keepalive, and then reset the connection.
- Less than about 31 seconds since the last bytes, with a much longer time since the last event, means that the far side
  kept the connection alive with keepalives and stopped forwarding events on it. This holds only if the session's event
  log has events from that time.

### Where a slow tool call spent its time

From the agent's side a tool call lasts from the moment the model asks for it until the result is posted, which is
longer than the `execute_tool` span. Reading the timeline from left to right gives the parts.

The first tool call of a session cannot start before the worker has. If the `execute_tool` span starts late, the time is
in the steps before it: slow answers from storage for a session with many files, a slow answer from auth or sample
metadata, the clone, or the skills download in `sandbox.sdk_start`.

Inside the tool span, `sandbox.launch_gate` is the call to auth that every launch waits for when the session reads a
family's files, and it is long when the auth service had scaled to zero. `sandbox.launch` is the guest. The tool span
carries two durations that the guest program measured itself, in seconds, and they divide the launch further:
`themis.guest.startup.duration` runs from the program's first statement to the start of the tool or the command, and is
mostly the program's imports; `themis.guest.run.duration` is the tool or the command itself. What is left of the launch
after subtracting both is bubblewrap setting up the guest, the interpreter starting, and the exit. A `write` whose
launch took four seconds, with a start-up of three seconds and a run of twenty milliseconds, spent most of that time on
the guest program's imports. Time in the tool span that no child covers is the worker waiting for a thread or reading
the reply. Where a `shell` call's launch is long and its command reads files, the launch's counts of file requests say
how much of that time the reads took, and how much of it the reads waited for storage or for the command to take the
bytes.

After the tool span, look at the `POST /v1/sessions/{id}/events` that follows it. A post that took seconds, or a failed
post followed by a retry, means that the sandbox had finished and the call was waiting for the API.

## Sampling

Each stack sets the fraction of requests it traces as `themis:traceSampleRatio`, and the program passes it to every
traced service as `THEMIS_TRACE_SAMPLE_RATIO`. Dev traces every request. Every service decides from the trace id alone,
using the same rule, so a request is traced in all its hops or in none of them. Offline, with the fixture backends, no
service reads the ratio and nothing is exported.
