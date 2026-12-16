# Design: the sandbox worker

**Related:** [`agent-harness.md`](agent-harness.md) (the harness that runs the agent loop inside this job: where it
runs, its hatch and the model exit); [`session-store.md`](session-store.md) (the writer lease, inbound messages, the
wake-up and the sweep that start an execution, and the exchange that ends one);
[`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) (which RPCs the guest may call through the hatch, and how that set
is declared); [`sheaf.md`](sheaf.md) and [`sheaf-service.md`](sheaf-service.md) (the repository backing `/workspace`,
and the service the worker reaches it through);
[`../runbooks/self-hosted-sandbox.md`](../runbooks/self-hosted-sandbox.md) (operating the sandbox);
[`services.md`](services.md) (the data-plane services the hatch reaches); [`family-data.md`](family-data.md) (the files
of a family that the guest reads through the file channel, and the limits of the guest's SQL engine)

## Overview

An Analysis's agent runs in the sandbox job, a Cloud Run job in CPG's network. The loop that calls the model and decides
which tool runs next is the harness, a process that this job hosts ([`agent-harness.md`](agent-harness.md)). Every tool
call of that loop is carried out in the same job, because tool calls read genomic data and call internal services
([`../PRODUCT.md`](../PRODUCT.md) §9). Running model-written code inside our network requires isolating each session's
execution, bounding what internal and external services that code can reach, and persisting the files it produces after
the container exits.

Rather than splitting a session across an untrusted agent container and a trusted credential-injecting sidecar, the
sandbox worker keeps everything trusted in one container, and one process in it holds the credentials. That process, the
worker, holds the per-session token and the model credential, which is the credential that model requests carry, and it
launches a [bubblewrap](https://github.com/containers/bubblewrap) guest for every tool that runs model commands or
touches the workspace. The guest runs as a dedicated host user ID (`uid`) that owns nothing else on the host, inside an
empty network namespace: a namespace of its own whose only interface is its loopback, which reaches the processes of the
same launch and, on one port, a server on the trusted side. Because no interface of the guest leads out of that
namespace, egress is blocked at the kernel namespace level without an egress firewall, a DNS sinkhole or an internal
load balancer. The guest's only exits lead into trusted code. Three are Unix domain sockets into the worker: a
method-allowlisted gRPC hatch that injects the session token before forwarding calls to internal services, and two git
stream hatches. The fourth is the file channel, a port on the guest's loopback through which the guest reads the files
of its session by name. The server behind that port parses requests that model-written code sends. The worker therefore
runs it in a second process, which it starts for each execution and which is given neither of the two credentials.

The worker confines the harness in the same way. It launches the harness in a sandbox of its own, with no network and no
credential, and both of its exits end in the worker: a hatch on which it asks for tool calls and for its storage, and a
local port that carries its model requests. [`agent-harness.md`](agent-harness.md) owns that placement and both exits.
The two sandboxes differ in weight. The guest's boundary is the control that matters, and the harness's is kept because
it is cheap ([`security.md`](security.md#defended-only-where-it-is-cheap)). This document covers the worker's side of a
tool call. The worker runs each call that the harness forwards in one guest launch, after a check that the session still
resolves, and it runs at most four guests at a time.

The guest's `/workspace` directory is a git clone of the Analysis's sheaf repository, served over those two git hatches
from a bare mirror that the worker maintains at a host-only path. The worker holds no credential for the repository's
storage; its mirror reads and publishes through the `Sheaf` gRPC service using the session token, which scopes every
call to that session's Analysis. The agent commits and pushes its own work—including the working document, which is an
ordinary file in the repository—and any uncommitted changes are discarded when the execution ends.

An execution of the job serves one Analysis for as long as its agent has work, and nothing runs for an Analysis that is
idle. The dispatcher starts an execution when the Analysis has work and no worker, which most often means that a message
is waiting. The worker first proves the sandbox, resolves the session, admits the session's files and restores
`/workspace`. It then takes the Analysis's writer lease from the session store ([`session-store.md`](session-store.md))
and launches the harness. When the harness reports that nothing is left to run, the worker pushes what the agent
committed, gives the lease back, waits for the harness to exit, and exits itself.

## Background

An **execution** is one run of the sandbox job, and it serves one Analysis. When a curator sends a message, the web tier
stores it in the session store as an **inbound message**, and the session store enqueues a **wake-up**: a Cloud Tasks
task that asks whether the Analysis needs a worker. The dispatcher receives the task. If the answer is yes, it starts
one execution and hands it the session's id and its session token, which is minted with a Cloud KMS MAC key (§"The
dispatcher's wake route"). A wake-up can be lost, so a scheduled sweep puts the same question every five minutes for
every Analysis that has work and no worker. [`session-store.md`](session-store.md) defines the messages, the wake-up,
the sweep and the answer. This document covers the dispatcher's two routes and what runs inside the execution once it
starts.

The agent's transcript has one writer, so two workers must never serve one Analysis at the same time. The session store
keeps a **writer lease** for each Analysis, which one worker holds and renews. The lease carries a counter, the epoch,
that rises each time a worker takes it, and the session store refuses every call of a writer that carries an older epoch
([`session-store.md`](session-store.md#one-writer-per-analysis)). What this document decides about the lease is when the
worker takes it and when the worker gives it back.

The agent loop runs in the **harness**, a TypeScript process built on the Pi Durable library
([`agent-harness.md`](agent-harness.md#who-does-what)). The harness calls the model, keeps the transcript, schedules
sub-agents and decides when a tool runs. It executes no tool itself. For each tool call it sends the worker one request
on its hatch, and it reads the call's output and its result from the reply
([`agent-harness.md`](agent-harness.md#a-tool-call-end-to-end)). Four properties of that arrangement shape the worker's
design:

- The harness sends tool calls concurrently. The coordinating agent can ask for several tools in one model response, and
  each of up to eight sub-agents makes calls of its own.
- A call can be cancelled while it runs, which happens when a curator interrupts the run.
- The agent's tools are `shell` and five file tools (`read`, `write`, `edit`, `glob`, and `grep`). The harness declares
  them to the model. The code that carries a call out is the worker's and the guest's.
- The file tools in the guest are the Anthropic SDK's own implementations. They resolve every path against a working
  directory, follow symlinks, and reject any resolved path outside the roots they were given. In the guest the working
  directory is `/workspace`, and the three tools that only read (`read`, `glob` and `grep`) are given the agent's skills
  as a second root that no tool may change. The SDK documents these tools as safe to run without a sandbox on the
  premise that they execute as the same user as the agent's shell, where they can reach nothing that a shell command
  could not already reach.

The guest's working directory is **`/workspace`**. The agent's skills are files of the job's image, and every launch
that serves the agent binds them read-only at `/skills`, which is where the agent's system text says they are
([`agent-runtime.md`](agent-runtime.md)).

To isolate model execution, the worker uses [postern](https://github.com/populationgenomics/postern), our
bubblewrap-based sandbox library. For each command, postern spawns a **guest** process in its own user namespace under a
non-root `uid`, with all Linux capabilities dropped, an empty network namespace, a read-only root filesystem assembled
at image build time, and a seccomp filter that fails closed on an unrecognized architecture. Within the guest,
`/workspace` is the only persistent writable directory. On the host side, postern provides a reference-closed workspace
accessor that resolves one path component at a time so that the trusted process never follows a guest-planted symlink or
special file out of `/workspace`.

Because no interface of the guest leads out of its namespace, its only exits are the ones that postern makes for the
worker: three Unix domain sockets that it binds into the sandbox, and one port that it forwards to a process on the
host. They are:

- The **hatch**, a gRPC server in the worker that refuses any method outside an explicit allowlist. In **code mode**,
  the model calls internal services by writing Python scripts against generated gRPC stubs that dial the hatch rather
  than by chaining discrete tool calls.
- Two **git hatches**, stream sockets through which the guest's `git` binary reaches the worker's **mirror** (a bare
  copy of the Analysis repository kept at a host-only path).
- The **file channel**, a port of the guest's loopback on which reads of the session's files are answered. postern opens
  the port inside the guest's network namespace from the host and hands its listening socket to the file channel's
  process, which the worker starts for the execution (§"A session's files are read through the file channel"). A request
  names a file of the session and a range of its bytes, and that process reads them from storage with the sandbox
  account's token.

Every isolation control in postern aborts the launch rather than degrading quietly if the host kernel cannot enforce it
(for example, when unprivileged user namespaces are disabled), and postern provides a boot self-test that launches a
real guest to verify enforcement before the worker serves traffic. Two adversarial security reviews of postern confirmed
that this namespace isolation holds without an egress firewall or an internal load balancer.

## Non-goals

- **General-purpose pass-through methods on any exit.** The hatch exposes no methods shaped like `fetch(url)` or
  `query(sql)`. When an exposed RPC's answer depends on the session—such as a Project's scope or a session's ClinVar
  mask—the upstream service derives it server-side from the worker-injected session token rather than from a
  guest-supplied argument. A general-purpose method would move that scope decision inside the sandbox. The file channel
  is held to the same rule: a request names a file of the session's own map and never a location
  ([`family-data.md`](family-data.md#the-file-channel-is-a-read-by-name)).
- **Direct guest access to the `Sheaf` service.** The agent reaches its repository using stock `git` against the
  worker's mirror over two stream hatches, each of which splices bytes to a single fixed git command (`upload-pack` or
  `receive-pack`). The `Sheaf` service behind the mirror is reachable only by the worker, and no hatch method forwards
  to it. Any future guest-facing storage API would need to be scoped and size-capped by design rather than added by
  placing the raw `Sheaf` RPCs on the allowlist.
- **Network-layer egress filtering for the guest.** Because the guest runs in an empty network namespace, with no
  interface that leads out of it, this design defines no host or CIDR allowlists and has no firewall policy over guest
  traffic.
- **Running any part of the agent loop in the worker.** The worker carries out whole tool calls and passes on the
  harness's storage calls and model requests. It does not read the transcript, choose a tool or call the model for a
  purpose of its own. That keeps the loop's large dependency tree out of the one process that holds the credentials
  ([`agent-harness.md`](agent-harness.md#where-the-loop-runs)).

## Design

The worker is a single Python package, [`themis/services/sandbox_worker/`](../../themis/services/sandbox_worker). One
execution of the job serves one Analysis, and the writer lease keeps an Analysis to one execution at a time:

```mermaid
flowchart TB
    tasks["a wake-up from Cloud Tasks,<br/>or the sweep from Cloud Scheduler"]
    tasks -->|"dispatcher: asks the session store, then jobs.run<br/>(one execution serves one Analysis)"| worker

    subgraph job["Cloud Run Job: one container"]
        worker["the worker<br/>holds the session token and the model credential"]
        subgraph hsand["the harness's sandbox (postern)"]
            harness["the harness: the agent loop<br/>no network · no credential · a host uid of its own"]
        end
        hatch["the hatch<br/>UDS · method allowlist · session-token injection"]
        mirror["bare mirror + pre-receive hook<br/>host-only path · two git hatches"]
        files["the file channel's process<br/>a port in the guest · the session's file map · storage token<br/>neither the session token nor the model credential"]
        subgraph guest["bubblewrap guests (postern), at most four at once"]
            iso["empty netns (no egress) · no capabilities · seccomp<br/>dedicated host uid · RO rootfs · RW /workspace (a git clone)"]
        end
        harness -->|"the harness's hatch: tool calls,<br/>storage calls, idle, telemetry"| worker
        harness -->|"the model exit:<br/>POST /v1/messages"| worker
        worker -->|"shell and the file tools<br/>run in, one launch per call"| guest
        worker -->|"starts with the file map,<br/>watches, stops"| files
        guest -->|"rpcs out"| hatch
        guest -->|"git clone / fetch / push<br/>(ext:: over the git hatches)"| mirror
        guest -->|"reads of the session's files,<br/>by name and byte range"| files
    end

    files -->|"reads the mapped objects<br/>(the sandbox account's token)"| storage[("dataset storage and<br/>the resources bucket")]
    worker -->|"model requests,<br/>with the model credential added"| anthropic["Anthropic Messages API"]
    worker <-->|"the lease · the harness's reads and commits<br/>(session token added)"| store["the session store"]
    mirror <-->|"ReadRefDoc · FetchPack · Publish<br/>(session token, from a file the hook reads)"| sheaf["themis-sheaf<br/>(internal ingress)"]
    hatch -->|"forwards the allowlisted rpcs<br/>(session-token injected)"| upstreams["the agent-exposed services"]
```

### One trusted process, not two containers

The obvious layout for isolating an agent is a two-container pod: an untrusted container in which the agent loop, the
shell and the file tools run, beside a trusted sidecar that holds credentials and injects them into outbound calls.
Because that layout puts model code inside a container with a network interface, containing its egress from the outside
requires a dedicated network subsystem: a separate VPC, a deny-all egress firewall with an allowance for Anthropic, a
Cloud NAT gateway, a DNS sinkhole, and an internal load balancer to give internal services a host-filterable private IP
address.

Running untrusted code inside an empty network namespace eliminates that entire network stack. The worker runs as a
single trusted process that holds the session token and the model credential, makes every call to Anthropic and to our
services itself, and marshals each tool call into a bubblewrap guest whose only network interface is its own loopback.
Egress containment is enforced by the absence of any interface that leads out of the guest's namespace (which fails
closed) rather than by firewall rules (which fail open when a rule is misconfigured).

The worker is the only process that holds those two credentials. It starts two more processes for each execution, and
neither changes this comparison. The file channel's process is trusted code that answers the guest's reads of files and
is given neither credential (§"The file channel's server runs in a process of its own"). It runs in the worker's
container and reaches storage over the container's own egress, and the guest reaches it through a socket, as it reaches
the worker. The harness is the agent loop, and the worker confines it as it confines a guest: in a sandbox with an empty
network namespace, whose two exits are sockets that the worker serves
([`agent-harness.md`](agent-harness.md#where-the-loop-runs)).

Each component omitted from the infrastructure is a direct consequence of namespace-level containment:

| Not built                                                                                          | Why it is unneeded                                                                                                                                                                                                                                                   |
| -------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| An internal load balancer                                                                          | Its only job is providing a host-filterable private address for a host-filtering egress firewall. Without that firewall, the worker dials each internal service directly at its own `run.app` URL.                                                                   |
| A dedicated VPC, a deny-all egress firewall with an Anthropic allowance, a NAT, and a DNS sinkhole | The guest's empty network namespace blocks all egress at the kernel boundary.                                                                                                                                                                                        |
| A proxy service in front of Anthropic                                                              | The harness's model requests leave through the model exit, a listener in the worker's own process that fixes the host and the path and adds the credential ([`agent-harness.md`](agent-harness.md#the-model-exit)). The agent's guest cannot reach Anthropic at all. |
| A gRPC forwarding sidecar                                                                          | The gRPC forwarders run inside the trusted worker process on a Unix socket bound into the guest.                                                                                                                                                                     |
| A separate container or Cloud Run unit for the agent loop                                          | The harness runs as a child of the worker, in a postern sandbox of its own ([`agent-harness.md`](agent-harness.md#where-the-loop-runs)).                                                                                                                             |
| Custom ID-token audiences on internal services                                                     | The worker dials each service at its own `run.app` URL and mints ID tokens for that URL. Maintainer calls through the load balancer carry tokens for the same URL, which IAP passes through unchanged.                                                               |

The worker container itself has ordinary egress. Its calls to public hosts, Anthropic among them, leave by Cloud Run's
own path to the internet. Its calls to internal-ingress services go over the shared services network, which the worker
attaches to with Direct VPC egress and whose DNS keeps those calls on the VPC
([`security.md`](security.md#routing-of-a-services-outbound-calls)). The agent's guests and the harness's sandbox run
without a network.

### The guest's world is assembled at build time

The worker image builds the guest's root filesystem as a separate multi-stage tree (`/opt/guest-root` in
[`Dockerfile`](../../themis/services/sandbox_worker/Dockerfile)). A launch binds parts of that tree read-only: its
system directories (`/usr`, and the top-level `/bin`, `/sbin`, `/lib` and `/lib64` that are links into it) and, from its
`/etc`, the linker cache, the system `gitconfig` required by its `git` binary, and the `alternatives` directory that
Debian links commands such as `awk` and `which` through. The guest sees none of the worker's userland, dependencies, or
credentials. Besides those binds, its mount namespace contains only a writable `/workspace`, the agent's skills at
`/skills`, a private `/tmp`, the file-tool request directory, and the sockets of its exits. No file of a dataset lies in
it, and neither does the reference data: the guest reads those through the file channel (§"A session's files are read
through the file channel"). The image build checks that every command link on the guest's PATH resolves inside what is
bound ([`guest_links.py`](../../themis/services/sandbox_worker/guest_links.py)), so a link that leads outside fails the
build instead of surfacing as `not found` in a session.

The skills are a directory of the same image, so a skill's text and the guest image that it describes are built from one
commit and cannot disagree. Every launch that serves the agent binds the directory read-only, and the guest can read a
skill and cannot change one. The worker's own git launches are built without the bind, because git reads no skill.

The obvious place for the bind is `/workspace/skills`, beside the files that the agent works on. That path lies inside
the Analysis's repository. A bind needs a directory to mount on, and one that a launch made in the working tree would
stay there after the launch, as an entry of the repository that the agent did not write. So the skills are bound at
`/skills`, a path of their own, and nothing of them lies in the repository. The file tools resolve paths against
`/workspace`, so the launches that serve them are given `/skills` as a second root, which `read`, `glob` and `grep` may
read and no tool may write ([`guest/file_tool.py`](../../themis/services/sandbox_worker/guest/file_tool.py)).

The image holds one more root file system, the harness's. It has one compiled executable and the shared libraries that
the executable is linked against, and nothing of the agent's world: no workspace, no skill, and none of the guest's
tools. Beside that root the build writes a manifest, a small file from which the worker reads the harness's command line
and its storage format ([`agent-harness.md`](agent-harness.md#the-launch)).

Every Python interpreter in the guest runs with the per-user site directory turned off. Python adds that directory to an
interpreter's path and runs the `.pth` files in it. The guest has no home directory, so the directory would resolve
inside `/workspace`, and a file that the agent wrote there would run at the start of every later launch, before the
program that the worker launched.

Before anything else, the worker runs postern's boot self-test (`Sandbox.verify()`) and exits immediately if isolation
is not enforced on the host. On an environment without bubblewrap or unprivileged user namespaces, such as a developer's
laptop, the worker refuses to start rather than running model code unsandboxed, failing to the safe side of a deployment
mistake. The sandbox of this self-test has no port forward. A launch with the forward hands a listening socket to the
file channel's process, and that process starts only once the session's file map is written. The sandbox with the
forward therefore gets a self-test of its own later in the start (§"The start and the shutdown of an execution").

The agent's shell has Debian's standard command-line tools: text and table processing (`gawk`, `jq`, `ripgrep`,
`datamash`), compression and archives, a pager, `sqlite3`, `bedtools`, and reports on processes and on a command's time
and memory. `curl` is among them. The guest's only network is its own loopback, where the file channel answers, and
`curl` can reach nothing else. The image build's check is given the commands of these packages. It fails when one of
them is not on the guest's PATH, or when the permissions of the file or of a directory above it would keep some user
from running it. The check reads the guest root and runs nothing, so it does not show that a command starts.

The SDK's `grep` file tool searches with ripgrep when the guest has it, and with a search of its own in Python
otherwise. Left to its defaults, ripgrep skips hidden files and the files that git ignores, and the Python search reads
both. With those defaults the tool would find nothing in a file that the agent had just written under an ignored
directory. Every launch therefore points ripgrep at a configuration in the image that makes it search those files and
skip the `.git` and `node_modules` directories, as the Python search does.

The launches that serve the file tools use a second configuration, which adds settings for the tool's one form of call.
Results come in path order, because ripgrep's own order changes from run to run and the SDK keeps only the start of a
long result. A long line is cut and marked as cut, so that one line of a minified file cannot fill the model's context.
Every line starts with the path of its file, also when the search is of a single file. A `$` in the pattern matches at
the end of a line that has a Windows line ending, as it does in the Python search. Without that setting, a search for
`TODO$` finds nothing in a file written on Windows and returns no error.

The agent's own `rg` in the shell does not get these settings, because each of them changes what `rg` prints there. With
them, `echo x | rg x` prints `<stdin>:x`. The setting for Windows line endings also ends every line of `rg -l` in a
carriage return, so `rg -l TODO | xargs wc -l` would look for files whose names end in one and find none. The first
configuration therefore changes which files ripgrep searches and nothing in what it prints for them.

The image build runs one search under each configuration, for a match in a hidden directory that an ignore rule covers.
The build fails if the installed ripgrep rejects a configuration, and if a configuration leaves ripgrep skipping hidden
files or ignored ones.

ripgrep still differs from the Python search in what it accepts, in how it fails and in how some lines end. A pattern is
read in ripgrep's dialect, which has neither look-around nor back-references, so a pattern that uses either is an error.
The setting for Windows line endings has a cost in the tool as well. A pattern that contains a carriage return is an
error, and ripgrep's message advises a flag that the tool cannot pass. A line that ripgrep cut, and a last line without
a line feed, reach the model ending in a carriage return and a line feed. ripgrep also reports an unreadable file or a
missing path as an error, where the Python search returns no match. One more cost is known and accepted: the SDK reads
the whole of ripgrep's output into memory before it cuts a long result.

Programs under the GPL are in the image: the shell and the core utilities of the Debian base, `git`, and several of the
tools above. Each is shipped as a separate executable that the agent runs, and no code of this project links one.
Shipping them rests on the image not being distributed outside the site that runs the deployment, because distributing
it would bring the GPL's obligation to offer the source of those programs.

Beyond the Python interpreter, `git`, the gRPC runtime, and the working-document linter (shipped so the agent can check
its own output inside the sandbox), the guest rootfs includes the SQL engine, the tools that read a family's CRAMs and
VCFs, and the **guest SDK** ([`themis/services/sandbox_worker/guest/`](../../themis/services/sandbox_worker/guest),
imported inside the guest as `themis.agent`). The guest SDK provides one stub accessor per exposed service over a single
shared channel to the hatch. Those accessors are generated from the same proto option (`admits_caller = CALLER_AGENT`)
that generates the hatch's method allowlist ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)), so the calls the
guest SDK offers and the calls the hatch admits cannot drift apart.

The guest SDK exists so that model-written Python scripts call internal services through `themis.agent` rather than over
raw gRPC stubs. Each of its three core modules prevents a failure mode that would otherwise cause a script to lose work
it had already completed:

- **Default per-call deadlines (`themis.agent.channel`).** Raw gRPC defaults to an infinite deadline. If an upstream
  service hangs on an unbounded call, the script waits until the `shell` call's time limit ends the whole command, which
  discards the unprinted results of every earlier RPC in the same script. Leaving deadline configuration to each
  model-written snippet provides no protection because the snippet that forgets `timeout=` is the one that hangs. The
  shared channel installs a client interceptor that fills in a 90-second default deadline (`DEFAULT_TIMEOUT_S` in
  [`guest/channel.py`](../../themis/services/sandbox_worker/guest/channel.py)) whenever the caller specifies none, set
  below the default time limit of a `shell` call (§"A shell call has a time limit and streams its output"). An unbounded
  RPC cannot be reached through the SDK, and a wedged upstream fails inside the snippet with margin to print what it got
  and exit rather than hanging until the shell is killed from outside.
- **Whole-response rendering (`themis.agent.display`).** When a snippet prints only the response fields it thought to
  ask for, the field explaining an unexpected result—such as why a lookup returned empty—goes unread. `display.show`
  renders every set field of a protobuf response (including unknown fields from newer service deployments) within a
  20,000-character budget:
  - Any individual string, `bytes`, `google.protobuf.Struct`, or `google.protobuf.Any` field over 2,000 bytes or
    characters is replaced in the rendered output by a size marker (for example, an upstream payload in `resp.raw`
    renders as `<elided: 48210 bytes; 6 key(s): allele_id, clinical_significance, ...>`), while the field's value stays
    intact on the message object.
  - If the whole message still exceeds the character budget, any submessage taking more than a quarter of the budget is
    replaced by a summary marker naming its type, size, and set fields
    (`<elided: 14200 chars of ...; show(resp.<field>) renders it whole>`) so a large record does not push subsequent
    fields past the cutoff.
  - If the rendering still overruns the budget, the head survives: the tail is cut on a line boundary, open braces are
    closed, and a trailing marker states how many characters were cut.
- **Status-aware retries and session-local caching (`themis.agent.retry`).** External biomedical APIs behind the
  evidence services fail intermittently. `retry.call` reissues transient gRPC statuses (`UNAVAILABLE`, `ABORTED`,
  `INTERNAL`, `UNKNOWN`) that indicate the call never reached an answer, while returning settled statuses (`NOT_FOUND`
  for a missing record, `INVALID_ARGUMENT` for a rejected request) immediately so retries do not spend the upstream's
  rate limit. It applies a single wall-clock budget across all attempts and exponential backoff waits in place of the
  channel's per-call default, and supports an opt-in response cache under `/workspace/scratch` (the git-ignored scratch
  directory) to spare repeated calls within the session.

The design in [`family-data.md`](family-data.md) adds to the rootfs and to the guest SDK. The rootfs ships the SQL
engine with which the agent queries a family's annotation tables, and the engine's extension for reading a file over
HTTP. The guest has no route to a place to download that extension from, so the image build fetches it and pins it by
checksum. The rootfs also ships `pysam` for a family's CRAMs and compressed VCFs, with the distribution's `samtools`,
`bcftools` and `tabix` beside it. And the guest SDK has a module, `themis.agent.sql`, whose `connect` opens the engine
with the number of threads, the memory limit, the spill directory and the cap on spilling that fit the job. `connect`
also loads the extension, turns on the engine's cache of Parquet footers and then locks the configuration, so code that
uses the connection cannot raise a limit. A process has one database, and one process in the sandbox holds the engine at
a time ([`family-data.md`](family-data.md) §"The SQL engine is told the job's limits"). A connection that a script opens
by itself gets the engine's defaults, which are sized for a larger machine than the job is.

### The hatch is the capability boundary

The guest's exit to internal services is a gRPC server ([`hatch.py`](../../themis/services/sandbox_worker/hatch.py))
listening on a Unix domain socket inside the sandbox. It admits only the methods on a generated allowlist and rejects
everything else with `PERMISSION_DENIED`. That allowlist is generated directly from RPC options in `.proto` files so it
is never maintained by hand ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)).

The worker serves a second gRPC hatch of the same kind, the harness's hatch, with a servicer and an allowlist of its own
([`agent-harness.md`](agent-harness.md#the-harnesss-hatch)). The two do not overlap. No launch that serves the agent
binds the harness's socket, and the allowlist of the hatch described here holds none of the harness's methods, so
nothing the agent runs can ask for a tool call, write to the transcript or reach the session store. The rest of this
section is about the agent's hatch.

The worker registers one forwarding servicer per exposed service. Each forwarder injects the per-session token as
request metadata and forwards the call over a channel authenticated with the worker's own Cloud Run service identity.
Because the forwarder supplies both the credential and the upstream channel, the guest holds no credential it could
exfiltrate and learns no upstream address it could try to dial directly: the guest names a method, and the trusted
worker decides where it goes. The worker holds one channel per upstream Cloud Run *deployment* rather than one per
service interface, since a single deployment such as `themis-evidence` serves multiple gRPC interfaces
([`services.md`](services.md)). Because a forwarded call can trigger outbound requests from the upstream service to a
third party, an RPC qualifies for exposure only if its outbound calls are destination-fixed and query-only
([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §Security).

Server-streaming RPCs forward the same way, yielding one message at a time as each arrives under a single deadline for
the whole stream; `Literature.ReadMarkdown` uses this path to stream a paper's full markdown text regardless of length
([`literature-evidence-layer.md`](literature-evidence-layer.md#the-stores-read-surface)). If a stream fails partway
through, it terminates with the upstream's status code, while the messages already yielded remain delivered to the
guest. Because a failed stream has handed the guest a prefix rather than the complete answer, the guest-side helper
`themis.agent.fulltext.capture_markdown` ([`fulltext.py`](../../themis/services/sandbox_worker/guest/fulltext.py))
writes streamed chunks to a staging file, verifies the total byte count and SHA-256 digest against the stream's header,
and discards the file unless the entire stream arrives intact. If the guest abandons a stream early, the hatch cancels
the upstream call immediately rather than letting it hold one of the hatch's serving threads until its deadline.

When an upstream RPC fails, the hatch forwards the upstream gRPC status code so the guest can distinguish a settled
answer from a fault, and strips the error's `details` text unless the upstream servicer marked that text as its own
using [`themis/common/authored_status.py`](../../themis/common/authored_status.py) (`x-themis-status-authored` trailing
metadata). When the mark is absent, the guest receives only the status code's bare name (such as `"UNAVAILABLE"`).

This stripping rule is necessary because the gRPC runtime, Cloud Run, and the ID-token metadata plugin synthesize their
own error strings under the same status codes that application servicers use, and those strings name internal
infrastructure the guest must not learn:

- For a failed channel or an exceeded deadline, gRPC writes error details containing the upstream's resolved address.
- For authentication failures, Cloud Run and the ID-token plugin set `UNAUTHENTICATED` or `PERMISSION_DENIED` with
  details naming the target service URL and IAM audience.

Marking a status with `authored_status.abort` is therefore a promise about its text that the hatch trusts without
parsing, and marked text is read both by the agent in the sandbox and by users in the browser. A marked message names
the RPC, the upstream by its public label or host, the status and reason the upstream returned, and what the caller sent
(for example, `"ClinVar returned HTTP 503 for VCV000012345: Service Temporarily Unavailable"`). It must never carry:

- an internal address (a Cloud Run service URL, a Cloud SQL instance name, or a queue path);
- a full URL with its query string;
- a credential or any header value;
- a database or driver's raw error text; or
- the IP address our call left from, which some external upstreams echo back in error responses.

Any diagnostic text that might contain one of those items is written to the worker or service log, and the gRPC status
is left unmarked.

### The workspace is a repository, and the agent's git is the only git in it

`/workspace` is a clone of the Analysis's sheaf repository ([`sheaf.md`](sheaf.md)), and every `git` command that
touches `/workspace` runs inside the bubblewrap guest
([`guest_git.py`](../../themis/services/sandbox_worker/guest_git.py)): the initial clone at the start of an execution,
the agent's own commits and pushes while it runs, and a final push of all branches at teardown so any commit the agent
made and forgot to push survives. Because the guest owns `/workspace` (`.git` included), running `git` from the trusted
worker process in `/workspace` would execute whatever `core.hooksPath` or a clean filter pointed at inside the process
holding the credentials. Two mechanisms prevent any host-side `git` from running in `/workspace`:

- **Filesystem ownership.** The guest owns `/workspace` under a dedicated host `uid`, so any host-side `git` invocation
  in `/workspace` is rejected by git's repository ownership check (§"The guest runs as a uid that owns nothing").
- **Static AST check.** A test over the worker package
  ([`test_git_guard.py`](../../themis/services/sandbox_worker/tests/test_git_guard.py)) asserts that the package passes
  `'git'` only to the guest sandbox or the mirror's stream hatches, and that two of its modules spawn a process and no
  other module does. One of the two is the shim that runs the agent's command. It runs in the guest, and no module of
  the worker may import it. The other starts the file channel's process (§"The file channel's server runs in a process
  of its own"), and the test holds its one spawn to the arguments it has. With those arguments the spawn runs the
  worker's own interpreter on a module of the package, in the root directory, with an environment that is built from
  nothing. It is therefore no route to a `git` binary or to anything in the working tree.

The worker makes no commits on the agent's behalf beyond a single initial commit that seeds `.gitignore` when cloning an
empty repository. The seeded file ignores `scratch/`, the `__pycache__` directories that Python writes beside a module
which a command imports from the workspace, and genome index files. htslib, the library that the genomics tools read
through, saves a copy of a remote file's index in the working directory of the command, and in the guest that directory
is the repository. Without the patterns each copy shows up as an untracked file, and a copy that the agent committed
would be used by a later session in place of the index that the file channel serves. The patterns cover the four index
suffixes that htslib saves and the temporary name under which it first writes a copy
([`guest_git.py`](../../themis/services/sandbox_worker/guest_git.py)). A repository that already has commits keeps the
`.gitignore` it has. Any changes the agent has not committed when the execution ends are lost, and the agent's
instructions state this explicitly. Commits that the agent made and left unpushed are published by the teardown push; if
a branch is refused during that push, the worker pushes each unpushed branch on its own and preserves any branch the
repository still refuses under `refs/stranded/<session-id>/<execution>/<branch>` for a later session to merge. The path
holds the execution as well as the session, because an Analysis has many executions. Two of them can each be left with
unpushed commits on a branch of one name, at tips of which neither descends from the other, and under a path without the
execution the second would have to overwrite the first.

The only host-side `git` processes run against the worker's mirror: a bare repository in a private host directory that
is never bound into the guest ([`git_hatches.py`](../../themis/services/sandbox_worker/git_hatches.py)). The guest's
`git` reaches the mirror over two stream hatches using `ext::` URLs—one splicing to `git upload-pack` and one to
`git receive-pack`. Because each socket is wired to a single git service, the socket itself is the capability, and a
guest holding only the fetch socket cannot push. Before either hatch hands a connection to `git`, it syncs the mirror to
the repository's current state in `Sheaf`, so git's own fast-forward check rejects stale pushes in the common case. A
push then runs the mirror's pre-receive hook, which refuses any push that rewrites history, modifies a protected path
(`scratch` or `.mailmap`), introduces a commit or tag in any identity other than the agent's
(`Themis agent <agent@localhost>`, set in the guest's `/etc/gitconfig` and passed to the hook; [`sheaf.md`](sheaf.md)
§"Protecting what the agent must not write"), adds a path the workbench's git library cannot read, or alters a user's
judgement in a widget asset ([`widget_check.py`](../../themis/services/sandbox_worker/widget_check.py)), and publishes
the rest.

The mirror reads and publishes through the `Sheaf` gRPC service ([`sheaf-service.md`](sheaf-service.md)) rather than
talking to GCS directly. The worker holds no credential for the repository's bucket and makes no `Auth` service call for
it; its only credential for the repository is the session token, which `Sheaf` resolves to the Analysis whose repository
every call acts on. Checks that depend only on the ref document—that a publish matches the current generation, deletes
no ref, and advances the reflog—run inside `Sheaf`. Checks that require inspecting git objects—fast-forward history,
protected paths, and commit identity—run in the worker's pre-receive hook, which is the only place that holds the
unpacked objects. Because `git receive-pack` spawns the hook with a scrubbed environment and parses packfile bytes
composed by the guest, the session token reaches the hook via a file path rather than an environment variable: at the
start of an execution, the worker writes the token to an owner-only file (`0600`, `session-token.json`) inside the
mirror's host-only directory and deletes it with the mirror at teardown. Both the hook's arguments and the sync-state
file it reads contain only the path to that token file, so no guest-visible path and no subprocess environment or
argument list ever holds the token itself. The client implementing this protocol is
[`themis/clients/sheaf/store.py`](../../themis/clients/sheaf/store.py), and the mirror and hook live in
[`themis/sheaf/wire/`](../../themis/sheaf/wire).

The working document is an ordinary file in the repository, committed and pushed by the agent, and the worker keeps no
separate copy of it ([`workbench-workspace.md`](workbench-workspace.md) §"Where things are stored"). An edit to the
working document is therefore durable under the exact same condition as any other file edit: once the agent has
committed it and a push has landed. The worker runs its teardown push on every way out of a run that leaves it the
chance: when the run ends, when the harness or the file channel's process fails, and when Cloud Run sends `SIGTERM`. A
committed but unpushed edit survives all of them (§"The end of an execution"). Only an abrupt exit that gives the worker
no chance to run teardown, such as an out-of-memory kill, loses commits made after the agent's last push.

Treating the repository as the session's deliverable establishes two failure policies:

- **Restore is fail-closed.** If cloning `/workspace` fails at the start, the worker ends the execution before it takes
  the lease or launches the harness. An Analysis with no repository yet clones an empty one and seeds it with
  `.gitignore`; a repository with no working document starts without one for the agent to create.
- **A refused push is the agent's to resolve using git's own error output.** Because repository history is append-only,
  force-pushes and branch deletions are rejected, and a push that has fallen behind the remote tip tells the agent to
  pull and push again. The `Sheaf` service's size ceilings bound what a single push may publish
  ([`sheaf-service.md`](sheaf-service.md) §Deployment), since the pushed bytes come from the guest and a sheaf store
  never reclaims objects.

The skills are the image's and never the repository's. A launch shows them at `/skills`, outside the working tree (§"The
guest's world is assembled at build time"), so no clone holds a skill and an execution on a newer image reads that
image's skills.

### The guest runs as a uid that owns nothing

The worker runs as `root` (uid `0`) in its container, and bubblewrap maps the guest onto whichever host `uid` bubblewrap
itself runs as. If bubblewrap ran as `root`, the guest would map to host uid `0`. Even with all capabilities dropped, a
guest mapped to host uid `0` would still own every root-owned file it could reach by ordinary permissions, and the Linux
kernel exempts uid `0` from the process-count limit (`RLIMIT_NPROC`) that postern sets to stop fork bombs. Worse, a
guest that escaped its mount namespace would run as the same user as the worker process and could read the worker's
environment through `/proc`, including the session token.

To prevent this, the deployment configures a dedicated host `uid` and `gid` (`61000:61000` in
[`infra/themis_infra/sandbox.py`](../../infra/themis_infra/sandbox.py)), and the worker drops privileges to that
identity when launching bubblewrap. Every file the guest creates is therefore owned by a `uid` that owns nothing else on
the host. Running bubblewrap under an unprivileged `uid` requires the host kernel to permit unprivileged user
namespaces; if the host kernel disallows them, the boot self-test fails and the worker exits rather than running the
guest as `root`.

The harness's sandbox runs as a second such `uid`, different from the guests'. Linux counts the process limit per user
across the whole job, so under one shared `uid` a fork bomb in an agent's guest would leave the harness unable to start
a thread ([`agent-harness.md`](agent-harness.md#the-launch)).

This `uid` separation also provides the structural enforcement keeping the worker's `git` out of `/workspace`. Because
`git` refuses to operate on a repository owned by another user (`fatal: detected dubious ownership`, from which `root`
is not exempt), any host-side `git` command in `/workspace` fails immediately unless someone adds a `safe.directory`
override that would be visible in code review. Integration tests
([`test_uid_mapping.py`](../../themis/services/sandbox_worker/tests/test_uid_mapping.py)) clone, commit, and push from
the `uid`-mapped guest and verify that a subsequent host-side `git status` in `/workspace` is refused.

### Every tool that touches the workspace runs in the guest

The obvious place to run the file tools (`read`, `write`, `edit`, `glob`, and `grep`) is directly inside the worker
process, which receives each call from the harness and where the tools add zero per-call launch cost. The SDK documents
these tools as safe without a sandbox on the premise that they run as the same user as the agent's shell. In our worker,
they would not: the worker runs as `root`, while `/workspace` belongs to the guest's dedicated `uid`, which can create
arbitrary files and symlinks inside it. Running the file tools as `root` in `/workspace` breaks in three ways:

1. **A `root` tool cannot always write to the guest's files.** Postern sets `/workspace` to mode `01777` (sticky and
   world-writable) so an unprivileged guest can create files in `/workspace` without replacing files it does not own. In
   a sticky world-writable directory, Linux's `fs.protected_regular` sysctl (enabled by default on Ubuntu and
   Container-Optimized OS) refuses `open(..., O_WRONLY | O_CREAT)` on an existing file when that file belongs to neither
   the opening process nor the directory's owner—and `root` is not exempt. After the guest clones the repository at
   startup, every checked-out file in `/workspace` belongs to the guest's `uid`, so an agent's `edit README.md` from a
   `root` file tool fails with `Permission denied`. Because `fs.protected_regular` is a host kernel setting, the worker
   cannot count on it being off.
1. **The guest cannot update or replace files written by `root`.** A file created by a worker-side tool belongs to
   `root` with mode `0644` inside the sticky `/workspace` directory. The guest can neither overwrite that file in place
   nor unlink and recreate it, so a subsequent `git checkout` or `git pull --rebase` in the guest fails unless the
   worker `chown`s every path created by a tool call down to the guest's `uid`.
1. **Worker-side tools follow guest-planted symlinks as `root`.** Each SDK file tool checks that its resolved target
   path lies inside `/workspace` and then opens the path in a separate step. A guest process running between the check
   and the open could swap a directory on that path for a symlink, redirecting `root`'s read or write to any path in the
   worker container's filesystem (such as `/proc/self/environ`). Tool calls run side by side (§"At most four guests run
   at once"), so a `shell` command in one guest can make the swap while a file tool of another call is between its check
   and its open.

To eliminate all three problems, the worker runs every file-tool call inside the guest under the guest's own `uid`
([`file_tools.py`](../../themis/services/sandbox_worker/file_tools.py)), restoring the single-user model the SDK's file
tools assume. Every file the agent creates or edits then belongs to the guest's `uid` without post-call `chown` steps,
and any symlink inside `/workspace` resolves against the guest's read-only root filesystem, which holds no credentials.

```mermaid
sequenceDiagram
    participant A as harness (the agent loop)
    participant W as worker (root)
    participant G as guest (its dedicated uid)
    A->>W: RunTool: write {file_path: "a/b/note.md", content: "hello"}
    W->>W: request file r-7f3a holds the tool name and input,<br/>in a directory bound read-only into every launch
    W->>G: launch the file-tool entry point with r-7f3a
    G->>G: the SDK's write, as the guest's uid:<br/>creates a/, a/b/ and note.md
    G-->>W: {"result": "wrote 5 bytes to a/b/note.md"}
    W->>W: delete r-7f3a
    W-->>A: wrote 5 bytes to a/b/note.md
```

Inside the guest, the entrypoint ([`guest/file_tool.py`](../../themis/services/sandbox_worker/guest/file_tool.py)) runs
the Anthropic SDK's own tool implementations rather than a custom reimplementation. The model has learned the exact
behavior of those tools—what their error messages say, that `write` through a symlink writes to the target, and that
`read` on an image returns the encoded image—and running the SDK's code directly preserves all of that behavior without
maintaining a copy. The harness declares each tool's schema to the model, and a test holds those schemas to what the
guest's implementation accepts ([`agent-harness.md`](agent-harness.md#a-tool-call-end-to-end)). The cost is shipping the
`anthropic` SDK (with its HTTP client and validation library) inside the guest rootfs and importing it on every
file-tool call. Because the base image omits standard-library `.pyc` bytecode and the guest rootfs is mounted read-only,
an uncompiled image recompiles bytecode on every launch and takes 0.47 seconds to import the entrypoint; precompiling
bytecode into the image at build time reduces that import to 0.26 seconds (measured in Docker on a laptop; on Cloud Run
the measured cost is several times slower—about 0.86 seconds of a ~1.2-second call, mostly `import anthropic`). Because
each tool call already waits seconds on model inference, this per-call import cost is accepted.

Each file-tool call spawns a fresh bubblewrap guest rather than sending a request over a socket to a persistent guest
process. Spawning bubblewrap takes a few milliseconds; the 0.26-second import is what a persistent guest would save.
While a persistent guest running under the guest `uid` would be just as safe against symlink and ownership races,
spawning a fresh guest per call buys three operational simplifications:

- **Each launch reads its mount configuration afresh.** Bubblewrap sets up bind mounts, environment variables, and
  limits at launch time, so the worker can mount something new between one call and the next—such as a file attached to
  the session after it began—without restarting anything. A guest that stays up keeps the mounts it started with.
- **A call's deadline terminates everything the call started.** Because the guest's PID namespace dies with the call, a
  hung tool or stray child process leaves nothing behind for the next call.
- **No guest that serves the agent outlives a tool call.** The teardown has no background daemon of the agent's to stop
  before its final push. The one launch that lasts is the harness's, and it has no workspace
  ([`agent-harness.md`](agent-harness.md#the-launch)).

The worker passes the tool request to the guest as a JSON file in a required read-only bind directory
(`/run/themis/file-tool-requests`) because postern's `run_python` passes code in an environment variable, and Linux caps
a single environment string at 128 KiB (`MAX_ARG_STRLEN`), which would reject a `write` call carrying a larger file.
Marking that bind mount as required ensures that bubblewrap aborts the launch if the directory is missing rather than
failing inside the guest. The entrypoint script resides in the read-only guest rootfs and runs under `python3 -I` so the
guest cannot shadow or replace the code that executes; even if the agent invokes `file_tool.py` directly from `shell`,
it runs under the same guest `uid` and gains no extra capability.

Similarly, the `shell` tool ([`tool.py`](../../themis/services/sandbox_worker/tool.py)) marshals every command into the
guest with no host-side fast path. Each command runs under `/bin/bash` through a shim in the guest rootfs
([`guest/shell.py`](../../themis/services/sandbox_worker/guest/shell.py)), launched with the sandbox's hatches bound,
which exports `$POSTERN_HATCH` into the environment so any `python3` process spawned by the shell command inherits the
hatch socket address and can call internal services in code mode. The same launch has the file channel's port (§"A
session's files are read through the file channel"). The launch's standard output is the shim's alone. On it the shim
passes on what the command prints while the command runs, and it ends with one reply that holds the command's exit
status and the text for the model (§"A shell call has a time limit and streams its output"). The reply also holds how
long the shim took to start and to run the command, which the worker records on the call's span in the session's trace
and does not pass to the model; the file tools' entry point reports the same two durations. The command runs under the
shim's `uid`, and on Linux a process can open the descriptors of another process of its `uid` through `/proc/<pid>/fd`,
so a command could otherwise write a reply of its own there. The shim therefore marks itself non-dumpable before it
starts the command, as postern's init does: the kernel then refuses the guest, which holds no capability, the shim's
descriptors, memory and environment under `/proc`. The worker cannot authenticate the reply with a token instead,
because all it hands a launch is the argument list, which every process in the guest can read. The `shell` tool also
takes an `intent` string, a short model-supplied label for the command, which the workbench renders in the UI and the
worker logs beside the exit code as a worker-side audit trail.

The agent has neither web search nor web fetch. Web fetch is absent because fetching arbitrary URLs printed by tools
would act as an exfiltration channel ([`security.md`](security.md#what-counts-as-an-exfiltration-channel)), and
[`tool-surface.md`](tool-surface.md#web-search-and-web-fetch) gives the reasons for both.

The worker itself writes one thing into `/workspace`. After the clone it makes the `scratch` directory and hands it to
the guest's `uid`, because git tracks no empty directory and no clone brings it
([`sync.py`](../../themis/services/sandbox_worker/sync.py)). The skills are a read-only bind of a directory of the image
at `/skills`, outside the workspace (§"The guest's world is assembled at build time").

With every workspace tool running as the guest `uid`, the isolation boundary does not depend on running one guest at a
time. Two guests running concurrently in `/workspace` under the same `uid` share the `uid`'s process limit and the
container's memory and can only race each other's files, just as two processes of the same user can. That is the ground
on which tool calls run side by side (§"At most four guests run at once").

### A shell call has a time limit and streams its output

A command that hangs has to come back to the model, so every `shell` call has a time limit, and the default is 120
seconds. The shim enforces it. It kills the command and its whole process group a margin before postern's own deadline
for the launch, because postern's kill ends the whole guest at once, and nothing that the command printed could be
reported after it. A command that the shim killed comes back as a failed call whose text names the limit and holds what
the command printed up to that point.

One fixed limit is the obvious design, and it is right for most calls: a lookup, a `git` command or a query of one table
ends in seconds. It breaks on work that is slow for a sound reason. A join over two of a family's annotation tables, or
a decode of many regions of a CRAM, can need several minutes, and under a fixed limit the agent has to cut such work
into pieces that each fit. So the call takes an optional `timeout_s` argument, with which the agent asks for a longer
limit for one command, up to 30 minutes. The default stays short, so a command gets a long limit only where the agent
asked for one. The upper bound exists because a running command holds one of the four places for guests (§"At most four
guests run at once"), and a command that hangs under a long limit holds its place for all of that time.

A file tool's launch has the default limit and no argument to change it, because a read or an edit of a file in
`/workspace` has no sound reason to take minutes.

The other question about a `shell` call is its output. Until a call ends, the model needs nothing of it, but the curator
who watches the run does: a command that takes ten minutes and shows nothing looks the same as one that hangs. The
request that carries a tool call from the harness is a stream, so the worker sends what the command has printed as
chunks while the command runs, and the result at the end
([`agent-harness.md`](agent-harness.md#a-tool-call-end-to-end)). The harness stores the chunks as the call's running
output, which the workbench shows ([`conversation-view.md`](conversation-view.md)).

```mermaid
sequenceDiagram
    participant H as harness
    participant W as worker
    participant G as guest launch
    H->>W: RunTool: shell {command: "python3 join.py", timeout_s: 600}
    Note over W: waits for one of the four places, then checks that the session still resolves
    W->>G: launch the shim with a limit of 600 s
    G-->>W: "read 2,000,000 rows"
    W-->>H: output chunk
    G-->>W: "joined 41,000 rows"
    W-->>H: output chunk
    G-->>W: the reply: exit status 0, the text for the model
    W-->>H: result
```

What the model reads when a call ends is the result, and the worker bounds it for every tool. The texts of a result
share one bound, and a text past it keeps its head and its tail around a line that says how much was left out, so a
command that prints a gigabyte takes no more of the model's context than the bound allows. The result also carries a
remark that it was cut. The images of a result have a bound of their own, and a result whose images exceed it becomes an
error that says so, because an image cannot be cut. Both bounds are in
[`tool_calls.py`](../../themis/services/sandbox_worker/tool_calls.py). They keep a result below what the harness takes
as one reply on its hatch. The running output is thinned as well: a command can print faster than the worker relays, and
a piece of the stream then says how much output the worker left out before it
([`agent-harness.md`](agent-harness.md#a-tool-call-end-to-end)).

Cancellation uses the same stream. When a curator interrupts a run, the harness cancels its open calls, and the worker
kills the launch of each. The guest's process namespace ends with the launch, so nothing that the command started is
left running. A cancelled call that was still waiting for a place leaves the queue and is never launched. What the model
is told about a call that was cut off, and whether a call is run again after a crash, is the harness's decision
([`agent-harness.md`](agent-harness.md#what-a-crash-does-to-a-run)).

### At most four guests run at once

The harness sends tool calls as the model asks for them, and several can be open at once: the coordinating agent's
parallel calls, and the calls of its sub-agents (§Background). The obvious thing for the worker to do is to launch each
call as it arrives. Nothing in the isolation speaks against that. Each launch is a guest of its own under the guests'
`uid` (§"Every tool that touches the workspace runs in the guest"), postern launches guests side by side from one
sandbox, and the file channel serves each launch on a socket of its own (§"A session's files are read through the file
channel").

What breaks it is that the job is one machine with one budget. All guests share the job's memory, and every guest's
`/tmp` lies in that memory. They share the job's CPUs, and they share the process limit of their `uid`. Eight sub-agents
that each start a Python script would put eight interpreters with their data into a job that was sized for far fewer,
and past the job's memory the platform ends the whole execution, harness included (§"The job's memory and CPUs").

So the worker runs at most four guests at once. A call that arrives while four are running waits in a queue in the
worker, and it is launched when a place is free. Places are given out in the order in which the calls asked. The worker
puts no limit on how many calls are open or waiting. Each open call holds one serving thread of the harness's hatch for
its whole length, and the hatch has more threads than the coordinating agent and eight sub-agents use
([`harness_hatch.py`](../../themis/services/sandbox_worker/harness_hatch.py)). Four is a starting point, like the limit
of eight sub-agents, and neither has a measurement behind it.

```
time ──────────────────────────────────────────────────────────────▶

call 1  shell   ████████████████
call 2  read    ███
call 3  shell   ██████████████████████████
call 4  grep    █████
call 5  shell   ░░░██████████████          waits until call 2 ends
call 6  write   ░░░░░███                   waits until call 4 ends

        █ running in a guest    ░ waiting in the worker's queue
```

The queue changes what a call's time limit means, and the overlap changes what a command can meet in the workspace.

A call's time limit counts from its launch. The time that a call waits in the queue does not count against it, so a
command that was given 120 seconds gets them however long it waited. The check that the session still resolves is made
when the call leaves the queue, immediately before its launch, so a call that waited is checked against the session as
it is then (§"The session is resolved again before each launch").

Guests that run side by side can meet in `/workspace`. Two `git commit` commands at the same moment are an instance: git
takes a lock file in the repository, the second command fails with git's own message, and the agent reads that message
and commits again. The worker does not serialise the agent's commands to prevent this, because the agent and its
sub-agents share one working tree by design, and git's error is one the model knows.

The guest's SQL engine is the one resource that is deliberately not shared. One process in the sandbox holds it at a
time, and a second process that asks for it gets an error at once ([`family-data.md`](family-data.md) §"The SQL engine
is told the job's limits"). Two sub-agents' queries therefore do not run side by side, whatever the limit on guests is.

The worker's own git launches, which restore `/workspace` at the start and push at the end, take no place among the
four. They run when no tool call does: before the harness is launched, and after every launch that served the agent has
ended (§"The end of an execution").

### A session's files are read through the file channel

An agent working a case reads the family's sequencing files in the guest. [`family-data.md`](family-data.md) decides
which files those are, what each is called in the guest, what the worker checks before it admits one, and why the guest
reads them through a channel and not from its file system. This section says what that means in the worker.

What a session can read follows from its data scope. When an execution starts, after the isolation self-test and before
it restores `/workspace`, the worker calls the auth service's `ResolveSession` with its session token and learns the
session's Project and data scope, which is a list of families. Where the list holds a family, it then asks the sample
metadata service which files the session may read, on its own behalf as `CALLER_SANDBOX_WORKER`. It asks storage about
the object of each file, checks each file, and writes the session's file map, which holds for each file its name in the
guest, its object, and the version of the object. Whatever the list holds, the worker then enters the deployment's
reference data in the map (§"Reference data"). The map is complete before any guest runs for the session. For a scope
that lists no family the map holds the reference data alone, and the worker asks neither the sample metadata service nor
a dataset's storage.

The file channel is the guest's third kind of exit, beside the hatch and the git hatches. The other two are Unix sockets
that postern binds into a launch. The tools that read a session's files speak HTTP over TCP and cannot use a Unix
socket, so the file channel is a TCP port on the guest's loopback interface, and an HTTP server answers on it for the
length of the execution ([`file_channel.py`](../../themis/services/sandbox_worker/file_channel.py)). The server answers
a read of a file that the map names, whole or as one range of its bytes, and a question about such a file's size. Under
one reserved name it lists the names of the map, and it refuses everything else. For each read it fetches the mapped
version of the object from storage with the sandbox account's token, and it passes the bytes on as they arrive, without
keeping them. The server does not run in the worker. It runs in the file channel's process, which the worker starts for
the execution (§"The file channel's server runs in a process of its own").

A server on the host cannot listen on a port of the guest in the ordinary way, because the guest's network namespace is
its own. The sandbox the agent's commands run in is therefore built with one of postern's port forwards. A forward names
a port in the guest and a Unix socket on the host, the control socket, at which the file channel's process listens. For
each launch of that sandbox, postern holds the guest before its first program runs, opens a listening socket on the port
inside the guest's network namespace from the host side, hands that socket over at the control socket, and then lets the
guest run. The process takes the guest's connections from the socket that it was handed. No process in the guest is part
of the path, and the shim that runs the agent's command starts nothing for it. [`family-data.md`](family-data.md) §"The
worker serves a port of the guest's loopback" gives the argument and the sequence.

Each hand-over carries a token that the worker gave the launch, and the process serves every launch on the launch's own
socket. Launches with the port overlap, because tool calls run side by side (§"At most four guests run at once"), and
the process serves them side by side. The token says under which span of the session's trace the launch started, and it
proves nothing about its sender ([`family-data.md`](family-data.md) §"The worker serves a port of the guest's
loopback"). The control socket therefore lies in a directory that only the worker's user can enter. Whatever could
connect to it could hand the process a socket to serve the session's files on, and no launch needs to reach it.

Because each launch has a socket of its own, the process counts what it served each launch. A process cannot write on a
span that another process started, so the counts do not go on the worker's span of the launch. The process records them
as a span of its own, `sandbox.file_requests`, under the span that the launch's token names, and exports it into the
session's trace under the worker's service name
([`launch_serving.py`](../../themis/services/sandbox_worker/launch_serving.py);
[`../runbooks/reading-a-request-trace.md`](../runbooks/reading-a-request-trace.md) says how to read it). When a launch
ends, the process closes the connections that it took from the launch's socket, the reads behind them, and the socket,
so that the hundreds of launches of a long execution leave no connection and no descriptor behind. The process cannot
end a request to storage whose answer has not begun, so it does not hold the launch's end for one. It counts the
request, and the thread that waits ends when storage answers or the request runs out of time
([`family-data.md`](family-data.md) §"The worker serves a port of the guest's loopback").

The server treats whatever arrives on a connection as bytes that untrusted code wrote. A client often leaves in the
middle of an answer, because the genomics tools end their request at every seek
([`family-data.md`](family-data.md#how-the-tools-read)). The server has to drop such a connection without keeping a
thread or a descriptor for it.

The port is in the launches that run the agent's `shell` commands, and in no other launch. The SDK's file tools refuse
any path outside `/workspace` and `/skills` (§Background), and their launches have no exit at all. The worker's own git
launches, which restore `/workspace` at the start and push at the teardown, are made without the port. Git needs none of
the session's files, and those launches can run code that the agent left in its repository, such as a hook. Only a
launch with the port pays for it, in the hold and in the one short-lived process that opens the port.

postern lets a guest run once its socket is queued at the control socket, whether or not the file channel's process
takes it there or takes connections from it. So each start proves the whole path with one read from a guest
([`family-data.md`](family-data.md#the-worker-checks-every-file)). Before that read, the worker runs postern's self-test
on the sandbox that has the forward. There postern checks that the program that opens the port is of its own version,
which no later launch checks, and the self-test's one launch is the first to hand a socket over.

A launch can fail in the worker before any program of the guest runs, when postern cannot start it, open its port or
hand the socket over. A launch that is asked for after the file channel's process has gone fails in this way, at the
hand-over, so the worker makes no check of the process before a launch. What postern raises then names the worker's own
paths and process ids. The tool call fails, the agent is told that the sandbox could not start the call and that the
fault is the platform's, and the error itself goes to the worker's log
([`launch_failure.py`](../../themis/services/sandbox_worker/launch_failure.py)).

#### The file channel's server runs in a process of its own

The obvious place for the server is the worker's own process. The hatch's rpc server already runs there, a pool of
threads is cheaper than a process, and nothing has to be started, watched or stopped. §Alternatives considered weighs
that design.

It breaks on what else the worker's process holds. The server parses requests that model-written code composed, and the
worker holds the session token and the model credential, in its environment and in its memory. A flaw in the parsing
would lie in the one process that has both. The hatch's server has to stay beside the session token, because adding that
token to each call is its job. The file channel's server needs neither credential, so nothing ties it to the process
that holds them.

So the worker starts one process for each execution and gives it only what the serving of files takes
([`channel_supervisor.py`](../../themis/services/sandbox_worker/channel_supervisor.py)). The process is handed the
session's file map and the path of the control socket. Its environment is built from nothing and is never a copy of the
worker's, so it holds none of the worker's credentials and none of its service addresses. Of the worker's open files and
sockets it inherits its standard three and the one on which it says that it is ready. It does not load the worker's own
module ([`file_channel_process.py`](../../themis/services/sandbox_worker/file_channel_process.py)). The one credential
that it holds is the sandbox account's token, which it gets from the metadata server as any process in the job can,
because it is the process that reads storage.

What the separation buys is bounded by the user that the process runs as. A flaw that discloses the process's memory
yields the file map and the account's token. It yields neither the session token nor the model credential, because
neither is in that memory. A flaw that runs code in the process yields more, because the process runs as the worker's
user. In the worker's image, a process of that user can read the worker's environment through `/proc`, and the
environment holds the session token. It can also read the file in which the worker keeps the session token for the git
mirror. And it can obtain a model credential of its own, because that credential comes from an exchange of the job
account's identity, which any process in the job can ask the metadata server for
([`agent-harness.md`](agent-harness.md#model-access)). Code that ran in the file channel's process could therefore still
come to hold both credentials. A user of its own for the process would close that path, and none is built (§Open
questions).

The cost is a second process in every execution: its start, its memory, and the code in the worker that starts, watches
and stops it. [`family-data.md`](family-data.md#what-the-channel-costs) has the readings.

#### The session is resolved again before each launch

In an execution whose file map holds dataset files, the worker calls `ResolveSession` again before every launch that
serves the agent. This check is the launch gate. A session that no longer resolves gets no launch, and the tool call
fails. Only a launched guest can ask the file channel for anything, and a launch ends with its tool call. A Project that
leaves the ACL therefore loses its files at the agent's next tool call, although they were in the map when the execution
started ([`access-control.md`](access-control.md#the-agent-reads-its-projects-dataset-as-files)). A launch that is under
way is not ended, so a command that was already running keeps its access until it ends, which is 30 minutes at most (§"A
shell call has a time limit and streams its output"). An execution whose map holds the reference data alone makes no
such call, because no session's access decides who reads reference data. The worker's own git launches make none either,
because they have no port of the channel. In both cases the guest can read nothing that the check would protect.

The call can fail in three ways, and the worker can tell them apart. The auth service refuses a token that no longer
resolves, it reports that it cannot read the session's stored record, and a call to an auth service that is down or out
of reach fails or times out. All three mean no launch. The check exists to stop access, so it has to pass before a guest
runs, and a check that let a guest run whenever it could not be made would fail open. The worker reports which of the
three it was, because the first is a decision, the second is a malformed record, and the third is an outage.

A read can still fail after the check has passed. Storage can stop holding the version of an object that the map names,
when a pipeline replaces the object during the execution, and storage can fail or be out of reach. The file channel then
answers the request with an error status and no bytes of another version, and the tool in the guest reports a failed
read to the agent. Where storage fails after the server has begun to pass bytes on, the server ends the connection short
of the length that it announced, so that a client can tell a cut answer from a whole one. What storage said goes to the
job's log and not to the guest, because that text names the object and its storage, which the guest never sees.

The cost is one more internal call in every tool call of such an execution, whose latency has not been measured, and
tool calls that fail while the auth service is down.

#### What the worker knows and holds

From `ResolveSession` the worker learns its session's Project, data scope and Analysis id, where the token that it is
started with is opaque to it. Its account needs the right to invoke the auth service and the sample metadata service.
`ResolveSession` declares no caller, so that right is all that admits the worker
([`rpc-authorization.md`](rpc-authorization.md)).

The account also holds read access to the storage of the deployment's datasets. It can read the whole resources bucket
as well, which holds the reference data and more. The guest cannot borrow either grant. A process in the job gets the
account's token from the metadata server, and the guest runs in an empty network namespace with no route to it. What the
guest can read of a dataset, and of the resources bucket, is therefore exactly what the file map names.

The same holds for the harness. Its sandbox has an empty network namespace too, so it can ask the metadata server for
nothing, and what it can reach is what its two exits carry ([`agent-harness.md`](agent-harness.md#where-the-loop-runs)).
The account's further rights are the worker's alone to use: to invoke the session store, and to exchange its identity
for the credential that model requests carry ([`agent-harness.md`](agent-harness.md#model-access)).

The file channel's process holds the map and the channel's server for the length of the execution, and nothing of a file
besides the bytes that are passing through. It keeps no copy and no cache of what it has served
([`family-data.md`](family-data.md#what-the-channel-costs)). The worker hands it the map once, at its start, and no
later message changes the map. The server reads requests that untrusted code wrote, on the trusted side. For that reason
it runs outside the worker, away from the session token and the model credential (§"The file channel's server runs in a
process of its own"), and its request form is kept small: two kinds of request, one path that is only compared with the
map's keys, at most one range, and a head of bounded size. The server also serves a fixed number of connections at a
time, over all the launches that it is serving. A connection ends with its launch at the latest, so a guest that opens
connections in a loop, or holds them without reading, waits behind that number
([`family-data.md`](family-data.md#what-the-channel-costs)).

#### Reference data

The worker enters the deployment's reference data in the file map of every session, whatever its data scope lists. The
data belongs to no family and no Project, so the scope does not govern it ([`family-data.md`](family-data.md)
§"Reference data is served to every session"). After the files of the scope's families have passed their checks, the
worker asks storage whether it can read the deployment's resources bucket. It then asks each reference resource which
files it has for the session, checks that the bucket holds each of them as an object, and enters each under its name
below `/reference`. The reference genome that a CRAM is decoded against is one resource. Its two files, the FASTA and
its index, lie in one directory of the bucket and have the names `/reference/broad-hg38/genome.fa` and
`/reference/broad-hg38/genome.fa.fai`. A second resource is a snapshot of PanelApp Australia's gene panels, whose three
files lie in `/reference/panelapp-australia/`. The third is the table of Illumina's precomputed SpliceAI2 scores, whose
files lie in `/reference/spliceai2-scores/`. The guest reads reference data through the file channel like any other file
of the map, and the channel serves nothing else of the bucket.

The file channel therefore exists in every execution, and every start proves it before the worker takes the lease. An
execution whose agent opens no file pays for the reference checks, for the start of the file channel's process and for
the proof's one launch all the same. The proof reads a file of the map, so the worker fails a start whose map would hold
no file, as a fault of the reference data.

A resource is told nothing about the session, so what it serves cannot depend on the data scope or on anything else the
session carries.

The PanelApp snapshot is the second resource. The gene-disease refresh job writes a snapshot of PanelApp Australia's
gene panels to the bucket every week, under a stamp of the time it was taken, and changes none afterwards
([`evidence-interfaces.md`](evidence-interfaces.md#the-refresh-job-also-writes-a-snapshot-of-panelapp-australia)). A
session reads one snapshot, and the worker picks it when an execution starts
([`panelapp_australia.py`](../../themis/services/sandbox_worker/panelapp_australia.py)). It lists the complete
snapshots, which are the ones that have a manifest, and takes the newest.

A bucket with no complete snapshot is a fault, and it stops the start of every session. It means that the refresh job
has never finished a run in this deployment, or that what it wrote is gone, and a start that went ahead would hide that:
every agent would work without the panels, and nobody would be told. So the job's first snapshot has to exist before a
worker serves sessions. The bring-up of an environment runs the job once, which writes it
([`../runbooks/fresh-environment.md`](../runbooks/fresh-environment.md#2-first-bring-up-once-per-environment)). Every
session that starts therefore has the panels.

The listing has a limit, and a bucket past it is a fault of the same kind. The worker lists at most 1,000 snapshots. The
job writes one a week and nothing removes one, so a bucket reaches the limit after about nineteen years. The worker does
not carry on with the first 1,000, because a listing that stopped there would not hold every snapshot, and the worker
could then serve an old snapshot as the newest with nobody told. A bucket past the limit stops every start until
snapshots are removed from it or the worker finds them in another way.

The worker makes the choice at the start of every execution and stores nothing about it. A session that goes on after
the weekly job has run therefore reads a newer snapshot than it read before. That is accepted. Holding a session to one
snapshot would need a stored record of which one it read, and a session asks for current data.

The SpliceAI2 score table is the third resource, and the worker has nothing to choose for it. The code pins one build of
the table, the build that the evidence service also reads
([`reference-data.md`](reference-data.md#the-spliceai2-score-table-is-built-outside-themis)), and the worker serves the
files of that build under fixed names. Every session of a deployment therefore reads the same table, and it is the table
behind the answers of `Splice.PredictSpliceAi2`.

A bucket that lacks a file of the pinned build is a fault of the reference data and stops every start, for the reason
given for the snapshots: a start that went ahead would leave every agent without the scores, and nobody would be told.
The repair differs, because no job writes the table. A person copies it in, so the table has to be in an environment's
bucket before the worker that serves it is deployed there.

The table adds 49 files to the checks of every start: its 48 Parquet files and its manifest. The copy's record of where
it came from is not among them. The worker names the files from the pinned build without listing the bucket, and checks
them under the same bound as the other reference files. How long that takes on a deployment has not been measured.

The request about the bucket has a bound of its own, the same as the request about a Project's storage. The listing of
the snapshots and the checks of the reference files share a shorter one. In an execution whose scope lists no family,
the request about the bucket is the worker's first request to storage, so it also waits for the account's token and for
a first connection. Under the shorter bound, a slow token would fail a start that had nothing else wrong with it.

### The start and the shutdown of an execution

An execution has a fixed order. Every step that can fail for a reason of the session or of the platform comes first,
while the worker holds nothing that another execution would have to wait for. The worker then takes the writer lease,
and only a worker that holds the lease launches the harness. The figure follows an execution whose session reads family
`f-7` of [`family-data.md`](family-data.md), with example values.

```mermaid
sequenceDiagram
    participant S as session store
    participant W as worker
    participant F as file channel's process
    participant G as guest launches
    participant H as harness
    Note over W: self-test of a sandbox without the forward
    Note over W: resolves the session and writes the file map: 32 files
    W->>F: start, with the file map on its standard input
    F-->>W: ready: the control socket is bound
    Note over W: builds the hatches, the mirror and the sandboxes
    W->>G: self-test of the sandbox with the forward
    W->>F: that launch's listening socket, with no token
    W->>G: proof: read the first 1,024 bytes of one file
    W->>F: that launch's listening socket, with its token
    G->>F: GET a file of the map, bytes 0-1023
    F-->>G: 1,024 bytes
    Note over W: compares them with its own read from storage
    Note over W: restores /workspace
    W->>S: take the writer lease, as this execution
    S-->>W: the lease, at epoch 7
    W->>H: launch
    Note over W,H: the run: each tool call of the harness is one guest launch
    H->>W: nothing is left to run
    W->>S: renew the lease
    S-->>W: renewed
    Note over W: pushes what the agent committed and left unpushed
    W->>S: release the lease, unless a message is unread
    S-->>W: released
    W-->>H: the lease is released
    Note over H: exits
    W->>F: stop: the end of its standard input
    F-->>W: exit status 0
    Note over W: closes the hatches and the sandboxes
```

The file channel's process starts after the file map is written, because the map is what it serves. The worker writes
the map to the process's standard input once, and nothing that arrives later changes it. The process starts before the
two steps that need it. The self-test of the sandbox with the forward and the proof each make a launch that hands a
socket over at the control socket, and the process says that it is ready only once it has bound that socket. The worker
waits a bounded time for the process to say so, and otherwise fails the start.

During the run the worker serves the harness. It answers the harness's hatch, on which the harness asks for tool calls
and makes its storage calls, and it answers the model exit ([`agent-harness.md`](agent-harness.md#the-harnesss-hatch),
[`agent-harness.md`](agent-harness.md#the-model-exit)). It puts the lease's epoch into the claim of each storage call
that it forwards, it renews the lease, and it watches the two processes that it started.

#### The lease is taken after the restore

The obvious moment to take the lease is the first step of the start, because holding the lease is what makes an
execution the Analysis's worker. The lease would then be held through a start that can take minutes and can fail. That
matters because of what a live lease tells everyone else. While a worker holds one, the session store answers every
wake-up and every sweep for the Analysis with "nothing to start", and the web tier takes the Analysis to have a worker
([`session-store.md`](session-store.md#waking-a-worker),
[`session-store.md`](session-store.md#what-the-web-tier-reads)). Suppose the `Sheaf` service is out of reach for ten
seconds during a restore. A worker that had taken the lease first would fail, and the curator's message would wait
behind a lease that no worker serves, for as long as that lease lasts. A lease that runs out unreleased is also how the
session store recognises a run that was cut off, and this start cut off no run.

So the worker takes the lease after the restore, as the last step before the harness. Nothing earlier needs it. The
start resolves the session, asks storage about files and clones the repository into a directory of its own container,
and it writes nothing that another execution could see. A start that fails has therefore never held the lease, and the
stored state says what happened: the Analysis has work and no worker, and one start was tried (§"What a failure at the
start leads to").

A worker in its start holds no lease, so the lease cannot keep a second execution from starting beside it. The session
store does that in its decision. It records the time of each "start" that it answers, and for a start allowance after
that time it answers "nothing" for the Analysis. The allowance is set from how long a start takes, which is minutes
([`session-store.md`](session-store.md#waking-a-worker)). Two executions therefore run their starts side by side only
when a start outlasts the allowance. Both then ask for the lease, and the session store gives it to one. The other is
told that the lease is held elsewhere, or, if the first has already finished and released, that the Analysis has no work
left ([`session-store.md`](session-store.md#two-executions-for-one-analysis)). It exits without launching the harness.
It has cost a start and changed nothing.

When the worker asks for the lease, it names its execution and the storage format of the harness in its image. The
execution's name is the one that Cloud Run gives it, and the storage format comes from the manifest that the harness's
build wrote into the image ([`harness_manifest.py`](../../themis/services/sandbox_worker/harness_manifest.py)). The
lease records the execution as its holder, so a request whose reply was lost can be sent again and is answered with the
same lease. The session store refuses the lease to a worker whose harness has a lower storage format than one that the
lease was already granted to. That happens to an execution of an earlier image that was still in its start when a deploy
landed ([`agent-harness.md`](agent-harness.md#upgrading-the-library)). The refused worker exits as the loser of two
starts does.

The worker keeps the lease's epoch to itself. It puts the epoch into the claim of every call that it sends to the
session store, the harness's forwarded storage calls among them, and no request has a field for it. The harness is
therefore never given an epoch to choose ([`agent-harness.md`](agent-harness.md#the-harnesss-hatch)). It renews the
lease for as long as the harness runs, and the session store does not renew a lease that has expired. A worker that
stalled past the expiry is therefore refused at its next renewal and ends the execution, also when no other worker has
taken over. If another worker has taken the lease in the meantime, the calls that the stale worker forwards carry an old
epoch and are refused as well. The harness exits on the first refusal
([`session-store.md`](session-store.md#one-writer-per-analysis)).

#### What a failure at the start leads to

Each failure at the start is a verdict or a fault. A verdict is something that a fresh execution would meet again: a
record of the session or a registration of the site is wrong, and someone has to correct it. A fault is the platform's,
and a fresh execution may not meet it again.

In both cases the worker records the reason in the session store before it exits, and the web tier reads it there and
shows it on the Analysis's page. The session store refuses the record when another worker has served the Analysis in the
meantime ([`session-store.md`](session-store.md#a-failed-start-records-its-reason)). Where the session store itself is
out of reach, the reason is in the worker's log alone. A faulty registration is something a curator can get fixed, so
the reason has to reach the curator, and the worker's log is no place for a curator to look. A verdict's message is
written for a curator and is recorded as it is. For a fault the record states the step that failed and the kind of error
and leaves the error's own text in the log, because that text can name the worker's paths or a service's address. The
inbound message that the execution was started for stays unread.

| At the start of an execution                                                                | Outcome                                                  |
| ------------------------------------------------------------------------------------------- | -------------------------------------------------------- |
| An id of the job's federation with Anthropic is still the stack's placeholder               | Verdict, naming the settings                             |
| The auth service refuses the session token, in a status that carries its own mark           | Verdict                                                  |
| The auth service reports that it cannot read the session's stored record                    | Verdict                                                  |
| The platform refuses the worker's call to the auth service, in an unmarked status           | Fault                                                    |
| The resolved session states no data scope                                                   | Verdict                                                  |
| The Project's storage refuses the sandbox account, or does not exist under its name         | Verdict, naming the Project                              |
| The sample metadata service reports a fault in one file set, such as two active CRAMs       | Verdict, naming the fault                                |
| A family has more file sets than the sample metadata service will list                      | Verdict, naming the family                               |
| The scope's families have more files than a session may read                                | Verdict, naming the ceiling                              |
| A file fails one of the worker's checks                                                     | Verdict, naming the check and the file set               |
| Storage cannot be reached, fails in any other way, or does not answer in time               | Fault                                                    |
| The resources bucket refuses the sandbox account, or does not exist under its name          | Fault                                                    |
| The resources bucket lacks a file of the reference data                                     | Fault                                                    |
| The resources bucket holds no complete PanelApp Australia snapshot                          | Fault                                                    |
| A snapshot's manifest lies in a directory whose name is not a stamp                         | Fault                                                    |
| The resources bucket holds more snapshots than the worker lists                             | Fault                                                    |
| The file map would hold no file, of a family or of the reference data                       | Fault                                                    |
| The file channel's process cannot be started, or does not say in time that it serves        | Fault                                                    |
| The self-test of the sandbox with the file channel's port forward does not pass             | Fault                                                    |
| A guest's read of a file through the channel fails, or differs from the worker's own        | Fault, naming how far the read got                       |
| The auth service or the sample metadata service cannot be reached                           | Fault                                                    |
| The sample metadata service is reachable and the registry gives it no usable answer         | Fault, which the sample metadata service reports as such |
| The `Sheaf` service refuses the session token at the restore                                | Verdict                                                  |
| The repository's ref document is corrupt, or names a packfile that is missing               | Verdict                                                  |
| A `git` command of the restore fails in the guest, or the `Sheaf` service cannot be reached | Fault                                                    |
| The harness exits because it cannot use its environment or the deployment's list of models  | Verdict, with the harness's own reason                   |

The sample metadata service's answer to the worker covers file sets and nothing else about a family. It fails for a
fault in a file set that the family's description would list, and for a family with more file sets than it will list. A
fault in what the registry records about a family's members, such as more members than a description may hold, does not
stop the start. The agent meets that fault when it asks for the family's description ([`family-data.md`](family-data.md)
§"One service reads the registry").

The worker's requests to a Project's storage can fail in both ways. Storage refuses the sandbox account when a site has
listed a Project in the ACL and has not yet granted the account read on its storage. Storage finds nothing under the
name when a Project's storage does not follow the site's naming rule. A fresh execution would meet either again, so each
is a verdict. Storage that cannot be reached, or that fails, is a fault. So is an answer that storage does not accept
the worker's own credential, which a fresh execution may not meet again. The worker tells the two verdicts from the rest
by the status that storage answers with, as it does for the session check.

The auth service's two verdicts are told from other failures by the mark that a servicer puts on a status it wrote
(§"The hatch is the capability boundary"). The platform in front of the service answers under the same status codes. It
refuses a caller that may not invoke the service with the code that the service uses for a token it refuses, and such a
status carries no mark. A refusal without the mark says nothing about the session, so it is a fault.

The worker gets its access token for model requests under four ids, of which a stack holds the federation rule and the
service account as the word `placeholder` until an admin of the Anthropic organization has registered them
([`../runbooks/fresh-environment.md`](../runbooks/fresh-environment.md)). The worker checks the four before any other
step. Without the check a run would take the lease and launch the harness, and every model request would then fail at
the token exchange. Every fresh execution meets the same settings until someone sets the registered ids, so this is a
verdict, and the curator reads that model access is not configured for the deployment.

The resources bucket can fail in the same two ways as a Project's storage, and there each is a fault, as a missing file
of the reference data is, and as each fault of the PanelApp snapshots is (§"Reference data"). The bucket, its grant and
the files are the deployment's own, and no session's records can be wrong about them. Every start reads the reference
data, so such a fault stops the start of every session until the deployment is repaired, whatever the session's scope
lists.

What follows a failed start depends on which of the two it was. After a fault the start is tried again without a new
message. The Analysis still has work and no live lease, so the sweep finds it, and once the start allowance has passed
the session store answers "start" again ([`session-store.md`](session-store.md#waking-a-worker)). The fresh execution
has a fresh chance. Take the ten-second outage of the `Sheaf` service from above: the next start, a few minutes later,
restores the workspace and serves the message. A fault that every start meets is bounded by the session store, which
counts the starts of an Analysis since the Analysis last made progress. At a small limit it stops answering "start" and
reports to the web tier that starting was given up.

After a verdict a fresh execution would fail in the same way, until the record or the registration is corrected. Two
more starts would change nothing, and for the ten minutes they take the Analysis's page would show a start that is still
being tried. The worker therefore records a verdict as final, and the session store then gives up starting at once
([`session-store.md`](session-store.md#a-failed-start-records-its-reason)).

In both cases the web tier shows that starting was given up, beside the reason of the last failed start. The Analysis
keeps its work and has no live lease, which is the condition of the deployment's alert
([`session-store.md`](session-store.md#what-happens-when-a-step-fails)). A new message from the curator sets the count
back, so a curator who has had a registration corrected starts the Analysis by writing again.

Each step of the start has a bound, the start of the file channel's process and the two self-tests among them, and the
restore is bounded command by command. The bounds cap each step and not the start as a whole. A start that outlasts the
start allowance gets a second execution beside it, and the two meet at the lease (§"The lease is taken after the
restore").

#### The end of an execution

An execution ends in the ordinary way when the harness has nothing left to run: no open tool call, no sub-agent at work,
no message to answer and no timer that is due soon. A timer is a task that sleeps until a deadline, such as the backoff
before a model request is sent again. The harness waits out a timer that is nearer than about the time a start takes, in
its own process, so a backoff of two seconds does not end an execution that would take minutes to start again
([`session-store.md`](session-store.md#how-a-worker-exits)). When nothing is left, the harness says so on its hatch. The
worker then pushes the workspace, and after the push it asks the session store to release the lease. The session store
releases it only if no inbound message for the Analysis is unread. If a message is unread, the lease stays with the
worker, the worker tells the harness to continue, and the harness takes up that message.
[`session-store.md`](session-store.md#how-a-worker-exits) owns that exchange and the reason for its order: a worker that
holds the lease through its last push keeps every later execution from restoring the workspace before that push has
landed. What follows here is the worker's side of it.

Nothing left to run is the worker's condition for an exit. Whether the agent has finished what the curator asked for is
defined apart from it, as the state of the agent's turn, which a reader computes from the stored records
([`agent-runtime.md`](agent-runtime.md#the-agents-turn)). The turn has usually ended when the harness reports, and the
push and the release follow that end, so a reader that needs the pushed workspace waits for the release as well.

For the push the worker launches `git` in a guest and pushes every branch, so a commit that the agent made and forgot to
push is published (§"The workspace is a repository, and the agent's git is the only git in it"). Every launch that
served the agent has ended by then. The worker waits until the process of each such launch has exited, which can be
later than the closing of its handle, because postern's asynchronous close returns while a guest is still in its
termination grace period, and a guest that is still writing would race the push in `/workspace`. If a call is still open
after a bounded wait, the worker tells the harness that the run is not over, and neither pushes nor asks for the
release. From the push until the session store's answer the worker takes no tool call, so nothing changes the workspace
after the push that the release rests on. The harness and the file channel's process stay up during the push, because a
refused release sends the harness back to work, and its next tool calls need both. A harness that went back to work
reports again when it next has nothing to run, and the worker pushes again before it asks for the release.

The worker pushes branches only while it holds the lease, and the lease it took minutes or hours ago proves nothing
about this moment. It therefore asks the session store for a renewal immediately before each push. A renewal that is
granted says that no other worker has taken over, and so that no other worker has restored the workspace. A renewal that
is refused or gets no answer ends the execution early, and the list of early ends below says what the worker does with
the unpushed branches then.

The push can fail outright, for example because the `Sheaf` service is out of reach. The worker then asks for the
release all the same and records the failed push with it, and the web tier shows that the last run's unpushed changes to
the workspace were not saved ([`session-store.md`](session-store.md#what-the-web-tier-reads)). The other course is to
exit without the release. It would lose the same commits, because the lease would run out and a fresh execution would
restore the workspace without them. It would also start that execution for nothing, since a lease that runs out
unreleased counts as a run that was cut off, and nothing was left to run.

Once the lease is released, the worker's answer on the hatch tells the harness so, and the harness exits by itself. The
worker waits a bounded time for the launch to end and ends it otherwise. It then asks the file channel's process to
stop. The request is the end of the process's standard input. A process whose worker has gone reads the same end and
stops as well. On a stop the process ends the launches that it is still serving, exports their spans and exits. The
worker waits for that exit before it closes anything that a launch used. A process that has not exited within a bound is
killed. If the process had to be killed, or exited with a status other than 0, the worker logs that and exits with a
status other than 0 itself, after the teardown has run.

The push follows the harness's report directly, so a reader of the repository that waits for commits the agent left
unpushed sees them once this push has landed, which is before the lease is released. Commits that the agent pushed
during the run are in the repository as soon as its `git push` completed.

An execution can also end while the harness still has work:

- Cloud Run sends `SIGTERM`, at the job's task timeout or when someone cancels the execution, and `SIGKILL` a short
  grace period later.
- The harness exits while nothing asked it to (§"A harness that exits unasked ends the execution").
- The harness stays up and makes no call on its hatch for five minutes (same section).
- The harness still calls its hatch, and its run has not advanced for fifteen minutes (same section).
- The file channel's process exits while nothing asked it to (§"A file channel process that dies ends the execution").
- The session store refuses to renew the lease, because the lease expired or another worker took it.
- The session store gives no answer when the worker asks for the renewal before a push or for the release. The worker
  then does not know whether it still holds the lease, and it cannot go back to serving tool calls.
- The model exit stops accepting the harness's connections. No further model request can leave the job then, so the loop
  cannot go on although the harness is still running ([`agent-harness.md`](agent-harness.md#the-model-exit)).

The worker treats these causes alike. It cancels the open tool calls and kills their launches, stops the harness if it
is still running, and then asks the file channel's process to stop and pushes. The launches of that push have no port of
the file channel, so the process stops while the push runs. After `SIGTERM` the push has to fit into what is left of the
grace period.

This last push has the same condition as every other: the worker asks for a renewal first, with a short bound, and
pushes the branches only if the session store grants it. A worker whose renewal is refused has lost its lease, and one
that gets no answer cannot tell. Neither pushes the branches themselves. Another worker may hold the lease by then and
may already have restored the workspace, so a push at this point could land after that restore, and the successor would
work on a clone that lacks commits the repository has. The worker preserves each unpushed branch under
`refs/stranded/<session-id>/<execution>/<branch>` instead, where a later session can merge it (§"The workspace is a
repository, and the agent's git is the only git in it"). The same holds inside a push of several branches. The renewals
that run beside it can report a lost lease while it is under way, and the worker then strands the branches that it has
not pushed yet.

The worker does not make the clean release of the lease on any of these paths, because the run is not finished. The
session store then treats the lease as one that ended without a release. The next sweep after the lease has run out
starts a fresh execution, in which the harness reopens the Analysis's session storage and continues the run from its
last commit ([`session-store.md`](session-store.md#waking-a-worker),
[`agent-harness.md`](agent-harness.md#what-a-crash-does-to-a-run)). The execution ends on the first cause that asks. A
later cause is logged and changes nothing, and the worker's exit message and status are those of the first cause.

An exit that gives the worker no chance to run any of this, such as a kill for memory, loses the commits that the agent
made after its last push. The transcript is not lost with them, because the harness committed each step to session
storage as it went. A fresh execution can therefore find a transcript that mentions a file which the restored workspace
does not have ([`agent-harness.md`](agent-harness.md#what-a-crash-does-to-a-run)).

#### A file channel process that dies ends the execution

The worker watches the process from its start to its stop. Suppose the process exits while nothing has asked it to.
postern would then fail every later launch with the port at the hand-over, and the agent would be told of a platform
fault at each `shell` call for the rest of the run. So the worker ends the execution, and it exits with a status other
than 0 and a message that names the process and how it ended. The worker cannot learn the status of an exit that
something else in the worker has waited for first. Such an exit counts as a death in the same way, and the message then
says that the status is unknown, since any number put in its place would be read as the process's own. The worker does
not start a second process. An exit that nobody asked for is a fault that someone has to look at, and an execution that
carried on after it would hide the fault from whoever operates the deployment.

The death of the process never becomes a hard exit of the worker. A thread of the worker waits for the process's exit,
and all it does with one is report it to the event loop. On the loop, the report asks for the end of the execution, as
the handler of `SIGTERM` does, so the teardown push still runs (§"The end of an execution").

#### A harness that exits unasked ends the execution

The worker watches the harness's launch in the same way. If the harness exits while nothing asked it to, the loop is
gone, and the worker ends the execution with a message that says how the harness ended. It does not launch the harness a
second time in the same execution.

Launching it again in place would save a start, since the sandbox is proved and the workspace is restored.
[`agent-harness.md`](agent-harness.md#the-launch) gives the reason against it. What matters for the worker is that the
path which restarts a run after a dead worker handles a dead harness as it stands: the lease runs out unreleased, the
next sweep starts a fresh execution, and the harness there continues from the last commit
([`agent-harness.md`](agent-harness.md#what-a-crash-does-to-a-run)).

One unasked exit leaves a reason for the curator. A harness that cannot start on what the worker told it exits with a
status of its own, and its last line states why: a variable of its environment is missing or malformed, or the
deployment's list offers a model that the catalogue of the pinned `pi-ai` lacks
([`agent-harness.md`](agent-harness.md#model-access)). The harness has done no work by then. The worker holds the lease,
so the session store accepts its record of a failed start
([`session-store.md`](session-store.md#a-failed-start-records-its-reason)), and the worker records the harness's reason
as it stands. It records the failure as final, because every execution launches the same harness on the same settings
(§"What a failure at the start leads to"). Without the record the Analysis's page would show a run in progress and then
that starting was given up, with no reason. An exit with that status and another last line, or with that line and
another status, records nothing.

A harness can also stay up and do nothing more, for example when its loop waits for something that never answers. Its
launch does not end, so the watch on the launch sees nothing. The worker renews the lease whatever the harness does, and
the Analysis would read as working until the job's task timeout, with no waiting session for the sweep or the alert to
find. The worker therefore notes each call that arrives on the harness's hatch. A harness that serves asks for inbound
messages every second, and the longest gap between two of its calls is a forwarded call that the session store leaves
unanswered, which the hatch ends after a minute. When no call has arrived for five minutes, the worker ends the
execution in the same way as after an unasked exit, and the teardown kills a launch that does not end when asked. A
harness that hangs at the same place in every execution does not restart without end. Pi counts a killed harness as a
crash towards its restart limit ([`agent-harness.md`](agent-harness.md#the-restart-limit)), and the session store stops
starting an Analysis whose starts bring no progress ([`session-store.md`](session-store.md#waking-a-worker)).

Two kinds of time are kept out of the count. An export of telemetry is not counted as a call, because the harness
exports on a timer that keeps running beside a loop that hangs. The time in which the worker answers an `Idle` is not
counted as silence, because the harness waits for that answer while the worker pushes the workspace, and a push can take
minutes.

A harness can also keep calling while its run has stopped. The loop asks for inbound messages every second whatever the
run does. Take a run that waits out a pause before it sends a model request again, and suppose the timer of that pause
is lost. The run never goes on, it never ends either, so the harness reports no `Idle`, and the count of silence stays
at zero. The worker therefore keeps a second count, of the time since the run last advanced. A run advances when the
session store takes a commit of the harness, for as long as a tool call or a model request is open, and at an `Idle`. A
read of storage is no advance, which keeps the loop's own polling out of the count. While nothing is open, the longest
that a run waits and still advances is a task's sleep of up to five minutes, which the harness waits out in its own
process ([`session-store.md`](session-store.md#a-timer-that-is-near-is-waited-out)). When the run has not advanced for
fifteen minutes, the worker ends the execution as it does for a silent harness. The harness of the next execution opens
the session and sets the run's timers anew.

#### Failures that an execution outlives are counted

Cloud Run counts an execution that fails, and a policy pages on that count
([`infrastructure.md`](infrastructure.md#alerting)). Some failures leave the execution alive, and its exit status says
nothing of them. A model request that fails at the model exit is an error to the harness, which sends the request again
or fails the run. A run that ends in good order with its workspace not pushed releases the lease, and the worker exits
with 0 (§"The end of an execution"). Take a federation rule that was revoked at Anthropic: every model request of every
run fails at the token exchange, each curator sees a run that ended with an error, and every execution succeeds.

The worker counts each such failure on a counter of its own, by kind
([`survived_failures.py`](../../themis/services/sandbox_worker/survived_failures.py)). The model exit counts a request
by what ended it: no access token, Anthropic out of reach, an answer of 401 to a renewed token or of 403, a 429, another
4xx, a 5xx, a reply that broke off, and a request that the exit refused under its own rules. The end of a run counts a
release that recorded the workspace as not saved. The deployment's policy pages on three of these kinds, which are
faults of the deployment that no retry of the run cures: no access token, access refused, and a workspace that was not
saved. The other kinds are failures of the run, which its curator sees, and they are counted for whoever reads the
metric after an incident.

Pi reports failures of its own, such as a task that faulted. The harness prints each as a line, and Pi counts them
itself in a metric that the harness exports through the worker ([`agent-harness.md`](agent-harness.md)). The worker
counts none of them a second time.

### The job's memory and CPUs

The job is one container with one memory limit, and everything in an execution counts against it: the worker, the file
channel's process, the harness, and up to four guests. A guest's `/tmp` and the workspace lie in that memory as well,
because the file system of a Cloud Run container is held in memory. Past the limit the platform ends the whole
execution. No process is ended alone, so one guest that fills its `/tmp` takes the harness and the other three guests
with it (§Open questions).

The job has 8 GiB of memory and 4 CPUs ([`infra/themis_infra/sandbox.py`](../../infra/themis_infra/sandbox.py)). Both
figures are starting points, and neither has a measurement behind it.

The memory is spent by this budget:

| Line                          | Size | What it covers                                                                           |
| ----------------------------- | ---- | ---------------------------------------------------------------------------------------- |
| The SQL engine's memory limit | 2 GB | What the engine holds, at a limit that the guest's helper sets and locks                 |
| The SQL engine's spill        | 1 GB | The engine's spill directory, which lies in a guest's `/tmp` and is capped by the engine |
| The harness                   | 2 GB | An allowance for the harness's process, which nothing but the job's limit bounds         |
| Everything else               | 1 GB | An allowance for the worker, the file channel's process and the guests' other processes  |

The four lines sum to 6 GB, and the job's 8 GiB are 8.6 GB. The remaining 2.6 GB have no line. They are the room for
what four guests write to their `/tmp` beyond the engine's spill.

[`family-data.md`](family-data.md) §"The SQL engine is told the job's limits" owns the first two lines, and it explains
why they appear once although four guests can run: one process in the sandbox holds the engine at a time. The four lines
are constants beside the engine's settings ([`guest/sql.py`](../../themis/services/sandbox_worker/guest/sql.py)), and a
test of the deployment program holds their sum to the job's memory
([`test_sandbox_job.py`](../../infra/tests/test_sandbox_job.py)), so a larger limit, a larger allowance or a smaller job
fails the build.

The first two lines are limits that the engine enforces. The last two are allowances, which nothing enforces: they are
estimates until a run on a deployment has been measured. The harness holds the state of the root conversation and of up
to eight sub-agents, and postern's cap on a guest's address space is off for it, because a JavaScript runtime reserves
far more address space than it uses ([`agent-harness.md`](agent-harness.md#the-launch)). The line for everything else
and the room without a line together have to cover four guests where each holds an interpreter and whatever its command
wrote to `/tmp`. Unmeasured are what the harness holds over a long run, what four guests hold at once, and the job's
peak.

The CPUs are shared in the same way. On a job that ran one guest at a time, a second CPU cut the wall time of a fixed
workload of reads through the file channel by about a third, because the tool that decodes and the process that carries
its bytes each had a CPU ([`family-data.md`](family-data.md#what-the-channel-costs)). Four guests and the harness add to
that load, and four CPUs are the first guess at what serves it. Cloud Run prices an execution by its CPUs and its memory
for its whole length, which includes the time that the agent spends waiting for the model, so every run pays for the
job's size, whether or not it uses it.

### The dispatcher's wake route

The dispatcher is the one component that can start an execution of the sandbox job. It is a small Cloud Run service
([`themis/services/dispatcher/`](../../themis/services/dispatcher)) with two routes besides its health check. One
receives wake-ups, and the other receives the sweep.

A wake-up is a Cloud Tasks task that names one session and asks whether its Analysis needs a worker. The session store
enqueues it, and no other component can ([`session-store.md`](session-store.md#waking-a-worker)). The figure follows one
delivery, with example values.

```mermaid
sequenceDiagram
    participant T as Cloud Tasks
    participant D as dispatcher
    participant K as Cloud KMS
    participant S as session store
    participant R as Cloud Run Admin API
    T->>D: wake-up for session s-41 (the invoker's identity token)
    D->>K: MAC of "s-41" with the session-token key
    K-->>D: the session token
    D->>S: does this Analysis need a worker? (session token)
    S-->>D: start
    D->>R: run the sandbox job, with s-41 and its token
    R-->>D: an execution was created
    D-->>T: a success status
```

On a delivery the dispatcher works through these steps:

1. It derives the session token from the session's id, with the Cloud KMS MAC key that the web tier derives it with. The
   token is in no task and in no table, so a wake-up carries nothing that would let its reader act for the session.
1. It asks the session store whether to start a worker, and presents the token. The session store scopes the call to the
   Analysis that the token resolves to, and the decision is the session store's alone: it knows whether a live lease
   exists, whether the Analysis has work, and whether a start was asked for a moment ago
   ([`session-store.md`](session-store.md#waking-a-worker)).
1. If the answer is to start, it asks the Cloud Run Admin API for one execution of the job and hands that execution the
   session's id and the token. If the answer is that nothing is to be started, it does nothing.

Cloud Tasks reads the status of the dispatcher's answer as its retry signal. A success status ends the task, and any
other status has the task delivered again after the queue's backoff. The dispatcher therefore chooses its answer by one
question: could a later delivery of this task come out differently?

| What the delivery met                                                            | The answer                      | What Cloud Tasks does |
| -------------------------------------------------------------------------------- | ------------------------------- | --------------------- |
| The session store answered "start", and an execution was created                 | Success                         | Ends the task         |
| The session store answered that nothing is to be started                         | Success                         | Ends the task         |
| A step failed or ran out of its time: the token, the decision or the execution   | Error                           | Delivers again        |
| The body is not a wake-up, or the session id in it is not one a session can have | Success, and an error is logged | Ends the task         |

A failed step is answered with an error because the fault may pass. Cloud KMS or the session store may be out of reach
for ten seconds, and the next delivery then finds them. Delivering twice is harmless, because the second delivery is
answered from the stored state as the first was.

A body that is not a wake-up is dropped, which means that it is answered with a success. No later delivery could change
the body, so an error would have Cloud Tasks deliver the same bytes until the queue's attempts ran out. The dispatcher
logs the drop as an error, so a queue that carries something else does not go unnoticed. A session id counts as
impossible when it is not one component of a git ref name, since the worker keeps refs under the session's id. The
dispatcher derives no token for such an id.

A drop is for what is known to be final, and one case that is final is not known to be. A wake-up for an Analysis that
was erased cannot succeed, and the dispatcher cannot tell it from a deployment fault, so it answers with an error and
the task is delivered until the queue gives it up ([`session-store.md`](session-store.md#open-questions)).

The dispatcher asks for the decision once, because the session store counts a start when it answers "start": a second
ask after a lost answer would be told that a start is under way, and would start nothing. For the same reason the repeat
of a delivery does not help in one case. If the session store answered "start" and the execution could not be created,
the start is already counted, and the repeated delivery gets "nothing" for as long as the start allowance lasts (§"The
lease is taken after the restore"). The sweep asks again after that. So the one step that the dispatcher repeats itself
is the request for the execution. Cloud Run can refuse it for a moment, with 429 or a 5xx, and the dispatcher then asks
again a few times within the delivery, a second or a few apart, before it gives the start up
([`session-store.md`](session-store.md#the-decision)). The request for the execution, with its repeats, also has a time
bound that is separate from the bound on the token and the decision. A slow decision can then not use up the time of the
step that follows it, at a point where the start has been counted and an execution that is never requested would be a
start spent for nothing. The statuses and the bounds are in [`handler.py`](../../themis/services/dispatcher/handler.py)
and [`wake.py`](../../themis/services/dispatcher/wake.py).

#### The sweep's route

A wake-up is a hint, and a hint can be lost. The enqueue can fail, Cloud Tasks can run out of attempts, an execution can
die before it takes the lease, and a worker can die in the middle of a run in which every message was already
acknowledged, so that no message is left to bring a wake-up. The second route therefore does not wait for a hint. A
Cloud Scheduler job calls it every five minutes, and on each call the dispatcher asks the session store which sessions
have work and no live lease ([`session-store.md`](session-store.md#waking-a-worker)).

```mermaid
sequenceDiagram
    participant C as Cloud Scheduler
    participant D as dispatcher
    participant S as session store
    C->>D: sweep (the scheduler account's identity token)
    D->>S: which sessions have work and no live lease?
    S-->>D: s-41, since 14:03 · s-57, since 14:09
    Note over D: records two sessions, the oldest waiting six minutes
    loop for s-41 and s-57, a fixed number at a time
        Note over D,S: the steps of a wake-up: derive the token,<br/>ask for the decision, start an execution on "start"
    end
    D-->>C: a success status
```

The list is the one call to the session store that names no Analysis, so it carries no session token. Its reply holds,
for each listed session, the session's id and the time since which the Analysis has had work without a live lease. It
holds nothing of a transcript or of a message ([`rpc-authorization.md`](rpc-authorization.md#the-session-store)). For
each listed session the dispatcher then does exactly what it does for a wake-up, so the two routes cannot come to
different decisions about one Analysis. A session whose start is under way, or whose starts were given up, is on the
list and is answered with "nothing". Reading the list changes nothing in the session store, so it is the one call that
the dispatcher sends again when the session store was unavailable. The dispatcher's connection sits idle between two
sweeps, and the first call on a connection that has gone stale fails in that way.

The sweep is what restarts a run whose worker died. Take a worker that is killed for memory at 14:02:10, holding a lease
that runs out at 14:03:00. The first sweep after 14:03:00 finds a lease that expired without a release and starts an
execution, so the wait is the rest of the lease and at most five minutes more.

A sweep has to end in bounded time whatever it finds, because the scheduler gives each call a deadline and the next
sweep follows five minutes later. The obvious bound is a timeout around the whole sweep, which cancels what is still
running when it fires. Cancelling is the one thing a sweep must not do. The session store counts a start at the moment
it answers "start", so a sweep that was cut off between that answer and the request for the execution would leave a
start counted and no execution behind it. A few such sweeps would bring an Analysis to its limit of starts without one
worker having run.

So a sweep has a budget in place of a timeout. It reads the whole list first, a page at a time. It then runs the steps
of a wake-up for the listed sessions with a fixed number of them in progress at once, which keeps a long list from
taking the session store's instances for itself. Once the budget is spent, the sweep asks for no further page and begins
no further session, and it lets the sessions that are under way finish. Each of those has the time bounds of a wake-up,
so a sweep ends within its budget plus the bounds on what was under way, and the budget is set so that this fits inside
the scheduler's deadline ([`sweep.py`](../../themis/services/dispatcher/sweep.py) has the values). A session that the
sweep did not begin is on the next sweep's list. The list is in the order of session ids, so a sweep that runs out of
budget leaves out the same tail of the list each time, and those sessions wait until the list is shorter. They are still
counted in the measurement below, which is taken before the first decision.

One session's failure does not end the sweep for the others. The sweep answers with a success when it recorded its
measurement and ran the steps for every listed session. It answers with an error when the list could not be read, when a
session's steps failed, when a session was not begun, or when the measurement was not recorded. Cloud Scheduler's record
then shows a sweep that did not do all of its work. The next sweep reads the list afresh, so nothing depends on the
failed call being repeated.

The dispatcher also records two measurements from the list: how many Analyses have work and no live lease, and how long
the oldest of them has waited. They are the metrics that the deployment's alerts on a waiting Analysis and on a silent
sweep read ([`session-store.md`](session-store.md#what-happens-when-a-step-fails)), and the dispatcher writes them as
two gauges ([`waiting.py`](../../themis/services/dispatcher/waiting.py)). Every sweep writes both, and it writes zero
for each when nothing waits, so a sweep that has stopped shows as a series without new points and not as "nothing is
waiting". The sweep exports the two values inside its own request. Services usually export metrics on a timer, and the
dispatcher's CPU is allocated only while it handles a request ([`session-store.md`](session-store.md#the-sweep)), so a
timer would fire whenever the next request happened to arrive, perhaps minutes after the measurement. Exporting inside
the request also tells the sweep whether its measurement was accepted. A measurement that cannot be recorded does not
hold the decisions back: the sweep still restarts what it can, and it answers with an error.

#### Who may call the routes

The split between the two services keeps two rights apart. The session store can ask for a wake-up and cannot start a
job. The dispatcher can start a job and derive a session token. It can ask the session store whether one Analysis needs
a worker and which sessions have work waiting, and neither answer tells it anything of a transcript
([`session-store.md`](session-store.md#who-may-call)).

The obvious check on a request to either route would be one in the dispatcher's own code, such as a signature over a
task's body. It is not needed, because each caller has a Google identity. The queue delivers each task with an identity
token of a service account that exists for this one purpose, as the conversion worker's queue does
([`evidence-fulltext.md`](evidence-fulltext.md)), and the Cloud Scheduler job calls with the token of a scheduler
account of its own. Cloud Run's IAM check admits those two accounts and no other before a request reaches the container.
The check admits a caller to the service and not to a route, so each account can reach both routes. Nothing is lost by
that: both routes lead only to wake decisions, and the answer to a wake decision depends on the stored state and not on
who asked. The dispatcher admits internal traffic only. Nothing outside the project calls it, so the deployment has no
public route to it and no rule about source addresses for it
([`security.md`](security.md#ingress-from-the-public-internet)).

The dispatcher knows only that an execution was created. It does not learn whether the worker in it reached the lease.
That is why the worker records a failed start, and why the session store, which sees whether a lease was taken, is the
one that counts the starts and gives up after too many (§"What a failure at the start leads to").

### The design is verifiable offline

The worker's test suite ([`themis/services/sandbox_worker/tests/`](../../themis/services/sandbox_worker/tests)) runs
offline without bubblewrap by standing in for the one thing that drives the worker: a test client calls the harness's
hatch as the harness would. The repository path is not faked: tests run the real `Sheaf` servicer in-process over a
local storage backend, connect the bare mirror through the real `Sheaf` client, and run a real `git` binary against the
host-side git hatch sockets, exercising the full production path outside of namespace creation. Because the guest-side
file-tool entrypoint (`guest/file_tool.py`) is a standalone CLI program, its unit tests run it directly against a
temporary directory without a sandbox.

The tests of the worker's wiring put a stand-in in place of the file channel's process, and the process itself is tested
in three layers. The layers exist because the control socket of a port forward is of a socket type that Linux has and
macOS lacks. The handling of requests and the span of each launch run on any host, from hand-overs that the tests build
out of an ordinary listener. The real process behind a real control socket runs wherever the kernel has that socket
type, and CI fails where it is absent. Launches through the forward need bubblewrap, and they run with the isolation
tests of the next paragraph.

Isolation properties that only a real bubblewrap launch can prove—passing the boot self-test gate, running in an empty
network namespace, binding only the hatch sockets, serving the file channel on a port that is opened inside a guest,
mapping the guest to the dedicated host `uid`, and keeping guest-created files writable through the guest file tools—are
gated on bubblewrap being installed on the host, so they run in CI and skip explicitly on a developer's laptop rather
than silently passing against a mock.

## Alternatives considered

- **An untrusted agent container beside a trusted credential-proxy sidecar.** Weighed in §"One trusted process, not two
  containers": containing an untrusted container requires a dedicated VPC, egress firewall, NAT, DNS sinkhole, and
  internal load balancer. Its benefit is that the loop and its tools run in one place, with no launch for each tool call
  and no hatch between them, and that is not worth operating a separate network stack.
- **An egress firewall around the sandbox instead of an empty network namespace.** A firewall fails open whenever a rule
  is missing or misconfigured, whereas an empty network namespace has no interface that leads out and no rule to get
  wrong. A firewall's only advantage—allowing sandboxed code to dial a curated set of external hosts directly—is
  unnecessary here, because the agent reaches external data through allowlisted internal RPCs where that curation
  belongs.
- **A shell-less, trimmed guest root filesystem.** Stripping shell utilities from the guest rootfs adds no real security
  because containment rests on the empty network namespace, dropped capabilities, seccomp filter, and unprivileged
  `uid`, all of which hold regardless of which binaries are present in the read-only image. Trimming the userland would
  only deprive the model of standard command-line tools it expects to use.
- **Running file tools in the worker and `chown`ing created paths down to the guest's `uid`.** This avoids shipping the
  SDK in the guest rootfs and avoids spawning a guest per file-tool call, and it lets the guest modify files that a tool
  created. However, it leaves the other two failures intact: Linux's `fs.protected_regular` still blocks the `root`
  worker from overwriting files the guest created, and worker-side tools still follow guest-planted symlinks as `root`.
- **A `/workspace` owned by the guest's `uid` (mode `0755`) without the sticky bit.** Having postern create a mapped
  workspace owned by the guest with mode `0755` instead of `01777` is a small change in one place, and
  `fs.protected_regular` no longer applies because the directory is no longer sticky and world-writable. However,
  worker-side file tools would still follow the guest's symlinks as `root`, and without the sticky bit the guest could
  also replace a `root`-owned file in `/workspace` with a symlink.
- **Running file tools in an unsandboxed helper process dropped to the guest's `uid`.** Dropping a worker-side helper
  process to the guest's `uid` without bubblewrap avoids per-call sandbox startup and keeps the SDK out of the guest
  rootfs while fixing file ownership. However, a symlink inside `/workspace` would resolve against the worker
  container's root filesystem rather than the guest's, exposing any world-readable file in the worker image and making
  safety depend on auditing that image's permissions.
- **One long-running guest serving file tools over a socket from the worker.** A persistent guest pays the Python import
  cost once per session and serves each file-tool call in a socket round trip with the same `uid` and mount isolation.
  However, its bind mounts are fixed when it starts, a hung call requires detecting the stall and restarting the daemon,
  and session teardown must stop the daemon before pushing (§"Every tool that touches the workspace runs in the guest").
- **The file channel's server in the worker's own process.** The server would run on threads of the worker, as the
  hatch's rpc server does. That design has no second process. Nothing is started at every execution, nothing has to be
  watched, and an execution cannot end because a second process died. It uses less of the job's memory, in the one
  comparison there is ([`family-data.md`](family-data.md#what-the-channel-costs)). The worker could also put a launch's
  counts on its own span of the launch. It lost because the server parses requests that model-written code composed, and
  in the worker a flaw in that parsing lies in the one process that holds the session token and the model credential
  (§"The file channel's server runs in a process of its own").
- **A custom guest-side file-tool implementation instead of the Anthropic SDK's.** Writing our own `read`, `write`,
  `edit`, `glob`, and `grep` scripts would keep the `anthropic` package out of the guest rootfs and eliminate its
  0.26-second import. However, every detail the model relies on—from exact error messages to symlink and image
  handling—would have to be replicated and kept in sync with the SDK by hand.

## Open questions

- **A launch that lasts for hours.** Every launch that serves the agent ends with its tool call, within 30 minutes at
  most. The harness's launch lasts for the whole execution, and no launch of that length has been exercised. The
  harness's hatch and the port forward of the model exit have to serve one launch for hours while other launches come
  and go, and the launch has to end cleanly when the job receives `SIGTERM`
  ([`agent-harness.md`](agent-harness.md#the-launch)). postern is our own library, so what a long launch shows is
  settled there.
- **Bounding a guest's memory with a control group.** The container's memory limit bounds the worker, the file channel's
  process, the harness and the guests together, so one guest that exhausts it ends the execution and takes the loop down
  with it (§"The job's memory and CPUs"). Postern's per-process address-space cap (`RLIMIT_AS`) is left unset. Placing
  each guest in a delegated child control group would let a guest that exceeds its share die alone, if Cloud Run permits
  a job to delegate control groups, which has not been tried. Postern's default per-run process-count cap is also not
  yet exercised by integration tests.
- **The job's size.** 8 GiB and 4 CPUs are starting points, and so are the limits of four guests and eight sub-agents.
  The harness's memory over a long run, the memory of four guests at once and the job's peak are unmeasured (§"The job's
  memory and CPUs"). The first runs on a deployment have to give those readings, and the budget's two allowances and the
  job's size follow from them.
- **A push that outlasts the lease.** The worker asks for a renewal before each push and treats a refusal as the loss of
  its lease (§"The end of an execution"). It keeps no clock of its own on the lease. A renewal that cannot reach the
  session store is tried again, and until one arrives and is refused the worker takes its lease to be held. Suppose the
  session store is out of the worker's reach for several minutes while the `Sheaf` service is not. A push that began
  under a confirmed lease can then still be moving branches after the lease has run out and a successor has restored the
  workspace. The worker could count the lease's expiry itself and strand the remaining branches once it has passed,
  which is not built.
- **Git's background maintenance in the mirror.** The mirror is a cache for one execution, and the worker removes it at
  the teardown. The mirror turns git's automatic garbage collection off
  ([`themis/sheaf/wire/bare.py`](../../themis/sheaf/wire/bare.py)). Current git starts a detached repack after a push
  through a separate maintenance setting, which that configuration does not cover. A repack that is still writing when
  the worker removes the mirror leaves the mirror's directory behind. The execution ends soon after, so the cost is
  bounded, but the mirror's configuration does not do what it states.
- **A user of its own for the file channel's process.** The process runs as the worker's user, so code that ran in it
  could read the worker's credentials (§"The file channel's server runs in a process of its own"). A dedicated user that
  owns nothing else, like the guest's, would close that path. It is more than an argument of the spawn. The interpreter
  starts a child under another user by forking, and the present spawn avoids a fork because the worker has gRPC channels
  open ([`channel_supervisor.py`](../../themis/services/sandbox_worker/channel_supervisor.py)). The control socket's
  directory, which only the worker's user can enter, would also have to admit the new user and still keep the guest's
  user out.
- **A file channel process that is alive and takes no hand-over.** postern lets a guest run once its listening socket is
  queued at the control socket. The proof shows at the start that the process takes a hand-over and answers, and the
  worker notices a process that exits. Nothing notices a process that stays alive and stops receiving during a run. The
  reads of each later launch would then wait until the command's time limit. An acknowledgement of each hand-over by its
  receiver would close the gap, and that is a change to postern.
- **Package location in the repository tree.** The worker lives at `themis/services/sandbox_worker/`, whereas
  [`../repo-structure.md`](../repo-structure.md) reserves `apps/` for deployable applications and defines
  `themis/services/` as gRPC servicers—which the sandbox worker is not.
