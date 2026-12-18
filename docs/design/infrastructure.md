# Design: infrastructure and environments

**Related:** [`deployment.md`](deployment.md) (how a stack is deployed, who may deploy it, its state and secrets),
[`data-retention.md`](data-retention.md) (what Themis keeps, for how long, and how an erasure works),
[`security.md`](security.md) (public ingress and exfiltration channels), [`access-control.md`](access-control.md) (IAP,
the ACL, and how the agent reads a Project's dataset), [`services.md`](services.md) (the data-plane gRPC services),
[`cost-monitoring.md`](cost-monitoring.md) (Anthropic spend and its alerts),
[`../runbooks/fresh-environment.md`](../runbooks/fresh-environment.md) (bringing up an environment),
[`../runbooks/claude-api-wif.md`](../runbooks/claude-api-wif.md) (the Anthropic identities each environment needs).

## Overview

Themis runs in three environments. `dev` is shared by the team. It runs synthetic cases and CPG's open datasets, and is
deployed by hand from whichever branch someone is working on. `demo` is where Themis is shown: a presenter runs it in
front of an audience, and interested people from outside the team try it there. It serves one dataset of public and
synthetic cases, which no other environment serves, and it is deployed by hand at a moment its presenters choose. `prod`
is built to hold CaRDinal research data, carries it once the conditions under [Real data in prod](#real-data-in-prod)
hold, and is deployed from `main`. Themis is a research tool in all three.

Each environment is a GCP project of its own, driven by its own stack of one Pulumi program in [`infra/`](../../infra/),
with its own Anthropic workspace and its own Slack app. No resource in one environment names a resource in another. So a
mistake in dev cannot reach prod's data, a person who is let into demo is let into nothing else, and each environment's
spend can be read on its own. The environments share only what sits above them: the Anthropic organization, the site
account that writes each environment's ACL, and the group of operators who may act as the operator account.

An environment runs in one region, `australia-southeast1`, with one exception. The SpliceAI2 model service needs a GPU,
which Cloud Run offers in no Australian region, so it runs in Singapore. A request to it carries one variant and nothing
about a person, and the only data it reads is public reference sequence.

Because every stack runs the same program, every way in which one environment must differ from another has to be a
setting in its stack file. The database tier and the minimum and maximum instance counts are constants in the program,
so they move into stack config, with dev's current values in dev's file. A TLS 1.2 minimum on the load balancer and
deletion protection on the session-token key go into the program for every stack, since dev loses nothing by having
them.

Real data adds controls that dev could do without. Every log entry is stored in Australia, in a regional log bucket the
program creates. Audit logs record who read a secret, an object or a database row, including the values each query
carried. Operational alerts report a failing job before a curator notices stale data. And the site lists a CaRDinal
dataset in prod's ACL only while a short set of conditions holds, among them a decision by CPG's data governance on the
model requests that leave Australia.

This doc covers the cloud resources around the services: the environments, the topology, the per-environment settings,
logs and audit, backups, alerting, budgets and local development. How a stack is deployed is in
[`deployment.md`](deployment.md), and what is kept and how it is erased is in [`data-retention.md`](data-retention.md).

## Background

### The platform

Themis's services run on Cloud Run, as services that answer requests and as jobs that run to completion. Structured data
lives in one Cloud SQL for PostgreSQL instance per environment, and durable blobs (working documents, papers, reference
data) live in GCS buckets. The web app runs behind Identity-Aware Proxy (IAP), a Google-run proxy that admits a request
only once its sender has signed in with a Google account.

The agent loop runs inside our own project. A sandbox worker job, which Cloud Run starts for an Analysis when it has
work, runs the agent's tool calls and the harness, which is the program that runs the loop
([`agent-harness.md`](agent-harness.md), [`sandbox-worker.md`](sandbox-worker.md)). Only the model requests go to
Anthropic. The data-plane services ([`services.md`](services.md)) are the gRPC services that the web app and the sandbox
call to read and write evidence, working documents, transcripts and access decisions. One of them, the session store,
keeps the transcript of each Analysis in Cloud SQL ([`session-store.md`](session-store.md)).

A Pulumi *program* is the code that declares the resources, and a *stack* is one instance of it, with its own state and
its own config file. [`deployment.md`](deployment.md) explains how a stack is bootstrapped and deployed, why committed
config holds secrets only as ciphertext, and why dev cannot stand in as a staging environment for prod
([`deployment.md`](deployment.md#one-program-for-every-environment)).

### Real data

CaRDinal is CPG-managed, consented research data ([`../PRODUCT.md`](../PRODUCT.md)). Several decisions across the design
docs were accepted on the condition that the data is synthetic, and prod breaks that condition:

- The PR preview account can decrypt the stack's secrets, which [`deployment.md`](deployment.md) now accepts on a
  trusted-membership condition instead.
- A destructive migration was allowed while no environment held data worth keeping; [`migrations.md`](migrations.md) now
  requires expand and contract everywhere.
- The log of calls to upstream evidence services names the variant each call is about and is readable by every project
  log viewer; [`security.md`](security.md) restates that acceptance for prod.
- What is kept, and for how long, was left open; [`data-retention.md`](data-retention.md) decides it.
- The residual exfiltration channel through the agent's web tools was accepted with synthetic data in mind;
  [`tool-surface.md`](tool-surface.md) now decides what those tools may do, which is one of the conditions under
  [Real data in prod](#real-data-in-prod).

## Non-goals

- Application code for the web tier and the agent, which [`frontend-framework.md`](frontend-framework.md) and
  [`agent-runtime.md`](agent-runtime.md) cover.
- Authorization, roles and Project membership, which [`access-control.md`](access-control.md) and the application own.
  The infrastructure provides the perimeter, and the site the secret the ACL lives in.
- Multi-tenant isolation, and billing or onboarding for external customers.
- Google Cloud Identity Platform for curators without a Google account. IAP admits any Google account, and a curator
  without one can register a Google account on their existing institutional email address, so a second identity provider
  would add a component without admitting anyone new.

## Design

### One project, one stack and one workspace per environment

The obvious way to stand up a new environment inside CPG is to reuse an existing project, such as a development project
that already has billing and a budget. That would tie Themis's IAM bindings, service accounts and logs to datasets and
workloads Themis has no business with, and nobody could say from Themis's config alone what the environment can reach.

So each environment gets a dedicated project in the CPG organization (`cpg-themis-dev`, `cpg-themis-demo` and
`cpg-themis-prod`) and its own stack. Every resource name is scoped to its project, so the stacks cannot collide, and no
resource points at another project. Each environment owns one of each of the following:

| Per environment                      | Why it is not shared                                                                     |
| ------------------------------------ | ---------------------------------------------------------------------------------------- |
| GCP project                          | IAM, logs, budget and blast radius stay per environment                                  |
| Pulumi state bucket and KMS key      | a credential for one stack's state cannot decrypt the other's secrets                    |
| ACL secret                           | the site writes each environment's Projects and people separately                        |
| Anthropic workspace                  | separate spend limits and federation rules (below)                                       |
| Slack app, spend and alerts channels | a post shows which environment sent it, and dev's token cannot post into prod's channels |

Some things are shared because they sit above the environments. The Anthropic organization holds every workspace. The
site's deploy account, one account at CPG, creates and writes each environment's ACL secret. And one Google group
decides who may impersonate each project's operator account, `themis-clu`, which
[`access-control.md`](access-control.md) argues.

The Anthropic workspace (`themis-dev`, `themis-demo`, `themis-prod`) is where the environment's model requests are made.
It holds the federation rules of the environment's accounts and carries the environment's spend limit. With one
workspace shared between dev and prod, both would draw on one limit, so a runaway run in dev could use up what prod's
curators need, and a dev account's token could make requests that count as prod's. Demo's workspace bounds in the same
way what its visitors can spend. Spend accounting does not depend on the workspace: each caller of the model counts its
own usage into its own project's metrics ([`cost-monitoring.md`](cost-monitoring.md)). Prod's workspace leaves inference
geography at the workspace default; what that means for where a model request is processed is in
[`data-retention.md`](data-retention.md#model-requests-leave-australia).

Each workspace federates the environment's GCP service accounts that call the Messages API: the sandbox job's, for the
agent's model requests, and the convert worker's. Only an org admin can register a federation rule, and both accounts
exist only after the first `up`, so a new environment needs org-admin requests before and after its first deploy;
[`deployment.md`](deployment.md#bringing-up-a-fresh-environment) owns that sequence, and
[`../runbooks/claude-api-wif.md`](../runbooks/claude-api-wif.md) has the names and the procedure.

Prod and demo sit directly under the organization, as dev does, rather than in a folder with stricter org policies (see
Alternatives considered). The organization does not enforce Domain Restricted Sharing on these projects, the org policy
that limits IAM grants to the organization's own domain, and IAP's grant to all authenticated users depends on that.

The cost of this layout is a bootstrap step, two rounds of Anthropic requests and a Slack app for every environment. It
is paid once per environment.

### An environment for showing Themis

The question is where someone shows Themis to an audience, and where a person from outside the team tries it. The
obvious answer is dev. It exists, it costs nothing more, and it has the newest work, which is often what a presenter
wants to show.

Dev fails a presenter in two ways. The first is that nobody decides what dev runs. An operator deploys a branch to dev
whenever they want to try it ([`deployment.md`](deployment.md#deploy-triggers)), so the build a presenter rehearsed on
Monday can be another branch by Tuesday's talk, with a migration of that branch applied to the database for good. The
second is who dev is for. Dev turns on the switches that the team needs for its own work, among them the operator
account's ability to act as any live session ([`deployment.md`](deployment.md#what-only-devs-stack-turns-on)), and its
Projects are the datasets the team tests on, whose cases change as the team works.

The other candidate is prod, which runs only reviewed code. It fails on the same two points from the other side. Prod
deploys every merge, so nobody can hold it still for the week of a conference. And prod is the environment built to hold
CaRDinal data. The ACL would keep a visitor to the Projects they are listed on, but every person let into prod is one
authorization defect away from that data, and their runs would draw on the spend limit that prod's curators depend on.

So demo is a third environment, with a project, a stack and a workspace of its own like the other two. What sets it
apart is its data and the people it admits. The site's ACL for demo lists one Project, a dataset that holds only public
and synthetic cases and that no other environment's ACL lists. At CPG that is the dataset `themis-demo`, the only one in
demo's allowlist ([`access-control.md`](access-control.md#the-agent-reads-its-projects-dataset-as-files)). The two role
lists of that dataset therefore decide who gets into demo, and a person on them gets into nothing else:

```
                         dev                  demo                 prod
project                  cpg-themis-dev       cpg-themis-demo      cpg-themis-prod
datasets in its ACL      open and synthetic   themis-demo only     open and synthetic,
                                                                   CaRDinal once approved
a visitor on the role
lists of themis-demo     not admitted         admitted             not admitted
deployed                 on request,          on request,          every merge to main
                         any branch           a chosen commit
```

Demo's service accounts hold read on that one dataset and on nothing else at the site, so a defect in demo's
authorization can expose only cases that were chosen to be shown.

The cost is a third environment to bring up and to pay for: the standing cost of a database instance and a load balancer
([Budget and standing cost](#budget-and-standing-cost)), a third preview on every pull request, and the bootstrap, the
Anthropic requests and the Slack app that every environment needs. Demo's cases also have to be copied into its dataset
before it can show anything, because it reads no dataset that already holds some.

### What differs between the stacks

The obvious premise for a second environment is that it is the same program with a second stack file: copy dev's config,
change the project, the hostname and the keys, and deploy. For resource names that holds. It fails for the settings that
make an environment production-grade, because those are constants in the program, so prod could only differ from dev by
a program change that would also change dev.

So those settings become stack config, and dev's file holds the values dev runs on:

- **The Cloud SQL tier, availability and maintenance window.** The obvious choice for prod is a dedicated-core tier with
  a standby in a second zone, because a shared-core tier carries no SLA and its CPU can be throttled under sustained
  load. Prod's load does not call for it: a handful of curators, each driving one Analysis at a time, is the load dev
  already carries on its shared-core tier in a single zone. So prod starts on dev's tier and availability. What the tier
  decides is speed and uptime, not whether data survives: backups, point-in-time recovery and deletion protection are
  the same on every tier ([Backups](#backups)). A tier change is an in-place update with a restart of a few minutes, and
  the database saturation alerts ([Alerting](#alerting)) are the signal for it. Prod also sets a maintenance window, so
  that the platform's updates restart the instance at a quiet hour.
- **Minimum instances for the web app and the auth service.** A minimum of one keeps an instance of a service running at
  all times, for about 27 US dollars a month for the web app and 14 for the auth service. Every stack stays at zero, and
  a ping keeps an instance of each in memory for under 20 cents
  ([A ping keeps the web app and the auth service in memory](#a-ping-keeps-the-web-app-and-the-auth-service-in-memory)).
  The setting is there for a stack that wants the guarantee a minimum gives and a ping does not.
- **Maximum instances on the services that hold database connections.** Each service caps its own instance count, and
  each instance keeps a pool of connections. The tier admits a fixed number of connections, so the caps have to be read
  against it. The session store is one of the holders: every read and commit of every running Analysis passes through
  it, so its cap enters the same sum, while the sandbox jobs themselves hold no connection. The caps live in each
  stack's config beside its tier, so a larger tier and the caps it allows change together. The caps that every stack
  starts with do not fit the tier. As an example with those values, three instances of the auth service, two of the web
  app and two of the session store pool 30 connections between them, the evidence service's connections come on top, and
  the shared-core tier admits 25. The instance therefore has room only while the services are not all at their caps at
  once, and a service that scales out beyond that is refused its next connection. The alert on the instance's
  connections ([Alerting](#alerting)) reports when the count comes near the limit. Whether the tier or the caps change
  is open ([`session-store.md`](session-store.md#open-questions)).
- **The trace sample ratio**, which is per stack. Prod and demo start by tracing every request, as dev does, while their
  traffic is small.
- **The settings of the data path.** Each stack reads one tier of the site's datasets, so each states the two naming
  templates as they read for that tier: one for the storage of a Project's dataset and one for the Project's name in the
  sample registry ([`family-data.md`](family-data.md) §"Two templates name a Project's storage and its registry
  project"). Each also states the registry's address and the audience of the identity token that the sample metadata
  service presents to the registry. All four are plain config, because none of them is a credential.

Some opt-ins are also per stack, and only dev turns them on: the public PR-screenshot bucket, the operator account's
ability to derive a live session's bearer, and the CI telemetry account. Why prod and demo keep each off, and the checks
that enforce it on every PR, are in [`deployment.md`](deployment.md#what-only-devs-stack-turns-on). The full-text work
sweep, which finds papers the conversion queue lost, stays unscheduled in every stack and runs by hand
([`evidence-fulltext.md`](evidence-fulltext.md)); its design is about to change, and the other stacks follow dev until
it does.

Demo's stack takes prod's value for each of these settings, since it serves people who expect it to work and it has
prod's small load. It differs from prod only in the data path: it reads the test tier of its dataset, as dev does. At
CPG a dataset's main tier is written by pipelines that run from reviewed commits, and its test tier can be written by
the dataset's analysts directly, which suits a small set of cases that someone picks by hand. Because demo's dataset
holds no participant's data in either tier, the choice of tier decides only how its cases get there.

Where dev loses nothing by a setting, the program changes for every stack. The load balancer's HTTPS proxy gets an SSL
policy with a TLS 1.2 minimum: without one, it gets GCP's default policy, which still admits TLS 1.0. The session-token
KMS key gets deletion protection. A session's bearer token is derived from the session's id with this key when the
session starts, and the dispatcher derives it again each time it asks whether the session needs a worker. A replacement
key derives a different bearer, which no longer matches the one recorded when the session started, so every live session
would be locked out of the data plane.

### Topology

Each environment runs the same set of services and jobs, behind one external HTTPS load balancer. The figure shows one
environment, with the hostname of each.

```mermaid
flowchart TB
  browser["Curator browser"]
  operator["Maintainer laptop<br/>as themis-clu"]
  scheduler["Cloud Scheduler<br/>as the ping account"]
  ma["Anthropic<br/>(Messages API)"]
  slack["Slack"]
  registry["The site's sample registry"]
  datasets[("The site's dataset storage")]
  subgraph gcp["GCP project cpg-themis-dev or cpg-themis-prod"]
    lb["External HTTPS load balancer<br/>themis-dev / themis .populationgenomics.org.au"]
    web["web app<br/>(IAP on the service)"]
    store["session store<br/>(internal only)"]
    disp["dispatcher<br/>(internal only)"]
    auth["auth service<br/>(internal only)"]
    evid["evidence service"]
    sheaf["sheaf service"]
    smd["sample metadata service<br/>(internal only)"]
    hello["hello test service<br/>(internal only)"]
    conv["convert worker<br/>(internal only)"]
    sai["SpliceAI2 model service<br/>(internal only, in asia-southeast1)"]
    tasks["Cloud Tasks queues<br/>(conversion)"]
    wake["Cloud Tasks queue<br/>(wake-ups)"]
    sweep["Cloud Scheduler job<br/>(the sweep, every five minutes)"]
    sandbox["sandbox worker job<br/>one execution per Analysis with work"]
    refresh["gene-disease refresh job"]
    refbuild["reference build job"]
    cost["cost report job"]
    ingest["literature ingest<br/>(Dataflow, launched by hand)"]
    sql[("Cloud SQL")]
    fulltext[("full-text bucket")]
    sheafgcs[("sheaf repository bucket")]
    resources[("resources bucket")]
    mon["Cloud Monitoring"]
  end
  browser -->|"/"| lb
  operator -->|"operator routes, IAP admits themis-clu"| lb
  scheduler -->|"the ping, every five minutes"| lb
  lb --> web
  lb --> evid
  lb --> sheaf
  web -->|"a curator's messages,<br/>reads of the transcript"| store
  store -->|"enqueues a wake-up"| wake
  wake -->|"delivers it as the invoker account"| disp
  sweep -->|"calls as its scheduler account"| disp
  disp -->|"which Analyses have work and no worker?<br/>does this one need a worker?"| store
  disp -->|"starts one execution"| sandbox
  sandbox -->|"the transcript's reads and commits"| store
  sandbox -->|"the agent's model requests"| ma
  web --> auth
  web --> evid
  web --> sheaf
  web --> smd
  web -->|"reads a family's aligned reads for a member"| datasets
  web -->|"reads the reference genome for the reads view"| resources
  sandbox --> evid
  sandbox --> sheaf
  sandbox --> hello
  sandbox --> auth
  sandbox --> smd
  sandbox -->|"a family's files, read-only"| datasets
  sandbox -->|"reference data"| resources
  evid --> auth
  sheaf --> auth
  smd --> auth
  store --> auth
  smd -->|"a family's records"| registry
  smd -->|"phenotype term table"| resources
  auth --> sql
  web --> sql
  evid --> sql
  store --> sql
  web --> fulltext
  sheaf --> sheafgcs
  evid --> fulltext
  evid --> resources
  evid -->|"a variant"| sai
  sai -->|"reads the reference genome"| resources
  evid -->|"enqueues a paper"| tasks
  tasks --> conv
  conv -->|"transcription, own identity"| ma
  conv --> fulltext
  conv -->|"reference stores"| resources
  refresh -->|"weekly dumps"| resources
  refbuild -->|"stores, genomes and the phenotype term table,<br/>built from the mirror"| resources
  sandbox -->|"token usage"| mon
  disp -->|"Analyses with work and no worker"| mon
  conv -->|"token usage"| mon
  cost -->|"reads the spend metrics"| mon
  cost --> slack
  ingest --> sql
  ingest --> fulltext
```

Every public route reaches a Cloud Run service through the load balancer:

- Curators reach the web app at `/`. IAP is enabled on the web app's Cloud Run service, not on the load balancer, and
  admits any signed-in Google account. The auth service then decides what that account may see from the ACL
  ([`access-control.md`](access-control.md)).
- Cloud Scheduler sends a ping to the web app every five minutes, on the path a curator's browser takes
  ([A ping keeps the web app and the auth service in memory](#a-ping-keeps-the-web-app-and-the-auth-service-in-memory)).
- Maintainers reach the evidence and sheaf services on operator routes, where IAP admits only the `themis-clu` operator
  account ([`../runbooks/hand-driving-a-service.md`](../runbooks/hand-driving-a-service.md)). The auth service has no
  route on the load balancer at all; only callers inside the project reach it. The same holds for the sample metadata
  service, the session store, the dispatcher and the SpliceAI2 model service.

Nothing outside the project calls into the agent's run. A sandbox worker starts because the dispatcher asked the session
store whether its Analysis needs one, and two callers make the dispatcher ask
([`session-store.md`](session-store.md#waking-a-worker)). The first is a wake-up. The session store puts each wake-up on
a Cloud Tasks queue of its own, and it is the only account that may. Cloud Tasks delivers the task to the dispatcher
with an identity token of a single-purpose invoker account. A delivery that the dispatcher answers with an error is
tried again a few times with a growing delay, and then Cloud Tasks deletes the task
([`infra/themis_infra/wake.py`](../../infra/themis_infra/wake.py) holds the queue, the schedule and both accounts). The
second is the sweep, which exists because a wake-up can be lost, a deleted task included. A Cloud Scheduler job calls
the dispatcher every five minutes, and the dispatcher then asks about every Analysis that has work and no worker. A
sweep that fails is not delivered again, because the next one follows an interval later. A sweep that finds nothing
waiting is billed as two short requests, because the dispatcher and the session store run with a minimum of zero
instances and request-based billing ([`session-store.md`](session-store.md#the-sweep)). The job calls with the identity
token of a scheduler account that exists for it alone, so its grant can be changed without touching the queue's. Those
two accounts are the only ones that may invoke the dispatcher. Cloud Run's IAM check on the token is the dispatcher's
whole check of its caller, as it is for the convert worker and its queues. The check admits an account to the service
and not to one route, so each account could call the other's route, and it would gain nothing: both routes lead only to
the session store's decision ([`sandbox-worker.md`](sandbox-worker.md#the-dispatchers-wake-route)).

The rules for what may be public at all, and the exceptions, are in
[`security.md`](security.md#ingress-from-the-public-internet). The list of services and what each serves is in
[`services.md`](services.md).

Every service and job in the figure runs in the environment's region, `australia-southeast1`, except the SpliceAI2 model
service. It computes a splice score for a variant that the mirrored score table does not hold
([`evidence-interfaces.md`](evidence-interfaces.md#goal-does-the-variant-disrupt-splicing-and-what-does-the-product-become)),
and for that it needs a GPU, which Cloud Run offers in no Australian region. Its region is a setting of each stack, and
both name `asia-southeast1`. A project starts without GPU quota in a region, so the program also files the quota request
that the service runs under ([`infra/themis_infra/spliceai2.py`](../../infra/themis_infra/spliceai2.py)). Only the
evidence service calls the model service, and the model service reads the reference genome from the resources bucket.
What a request carries across the border, and what the service can reach, is argued in
[`security.md`](security.md#one-service-runs-outside-australia). That section also draws the paths of a splice score on
both sides of the Australian border, which the figure above leaves out
([`security.md`](security.md#the-paths-of-a-splice-score)).

The jobs run to completion and nobody calls them over HTTP. The dispatcher asks the session store about each wake-up it
receives and about each Analysis that a sweep lists, and where the answer is to start a worker, it starts one sandbox
worker execution and hands it the session's token. Cloud Scheduler starts the gene-disease refresh, which writes the
dumps the evidence service loads and the PanelApp Australia snapshot that the sandbox worker serves, and the cost
report, which reads the spend metrics from Cloud Monitoring and posts to Slack. The program also declares a service
account named `themis-cost-exporter`, which nothing runs as and which holds no grant;
[`cost-monitoring.md`](cost-monitoring.md) says why it stays declared. The reference build job starts after a prod
deploy that changed the reference mirror's manifest, or by hand, and builds the reference stores, the genomes and the
phenotype term table from the mirror. The convert worker is a service, but nothing calls it except the Cloud Tasks
queues the evidence service fills. It reads the reference stores straight from the resources bucket when it validates a
paper's variants. Literature ingestion runs as a Dataflow pipeline that an operator launches by hand.

The family data path reaches the site's sample registry and the site's dataset storage, which both lie outside the
project ([`family-data.md`](family-data.md)). The sample metadata service reads a family's records from the registry,
and it loads the phenotype term table from the resources bucket when it starts. A sandbox worker asks the auth service
for its session's Project and data scope. Where the scope lists a family, the worker asks the sample metadata service
for the files of the scope's families. It then reads those files from the site's dataset storage. Whatever the scope
lists, it reads the reference data from the resources bucket: the reference genome and a PanelApp Australia snapshot.

A browser reaches the same two stores on one path. The web app asks the sample metadata service for a Project's families
and for the place of a sample's aligned reads. For a member of the Project it reads the ranges that the reads view asks
for from the site's dataset storage, and for any admitted person those of the reference genome from the resources
bucket, and it streams the bytes to the browser, which reads neither store itself
([`access-control.md`](access-control.md) §"The web tier serves a family's reads to a member of the Project").

### A ping keeps the web app and the auth service in memory

Every request a curator makes passes through the web app and then the auth service, and both scale to zero when nobody
uses them. A curator who opens Themis after a quiet spell therefore waits for the web app to start, and then for the
auth service that the web app calls. Cloud Run records how long each new instance takes to start. On the development
deployment, over the 14 days to 11 December 2026:

| Service      | Instances started | Median start | 95th percentile |
| ------------ | ----------------- | ------------ | --------------- |
| web app      | 157               | 4.2 s        | 6.4 s           |
| auth service | 112               | 6.7 s        | 8.3 s           |

The two starts happen one after the other, so a first request that finds both services stopped waits about eleven
seconds at the medians.

The obvious remedy is a minimum of one instance for each service. Cloud Run then keeps one instance running at all
times, and no other setting promises that. What speaks against it is the price of an instance that sits idle nearly all
day. In the price tier of the Sydney region, an idle minimum instance costs 0.0000035 US dollars for each vCPU-second
and the same for each GiB-second of memory ([Cloud Run pricing](https://cloud.google.com/run/pricing)). The web app's
instance has 1 vCPU and 2 GiB, which comes to about 27 dollars for a month of 30 days. The auth service's has 1 vCPU and
512 MiB, which comes to about 14. That is 41 dollars a month for each environment. Leaving both services at zero costs
nothing and keeps the eleven seconds.

A ping sits between the two. Cloud Run does not stop an instance the moment its last request ends. To avoid cold starts
it "might keep instances idle" after they finish handling requests, for "up to 15 minutes"
([About instance autoscaling](https://docs.cloud.google.com/run/docs/about-instance-autoscaling)). For a service with a
minimum of zero under request-based billing, that waiting is free: "Idle instances that are not minimum instances are
not charged" ([Cloud Run pricing](https://cloud.google.com/run/pricing)). So a request that arrives well inside those
fifteen minutes keeps an instance of each service in memory, and the deployment pays for the fraction of a second that
the request takes. Cloud Scheduler sends one every five minutes, which puts three pings into every fifteen minutes.

Keeping the instances is all the ping does. In particular the auth service does not rely on it to keep its copy of the
ACL current: each instance reads the ACL itself, before any answer for which its last read is more than a minute old
([`access-control.md`](access-control.md#one-copy-of-the-acl-failing-closed)). So after a quiet spell, a curator's first
request to a kept instance waits for one read of the ACL, typically 0.06 seconds, where it would otherwise wait for two
starts.

A ping gives no guarantee, because idle instances "can be shut down at any time"
([Billing settings](https://docs.cloud.google.com/run/docs/configuring/billing-settings)). When Cloud Run stops the
instance anyway, the next ping starts a new one, so a curator meets a cold start only if their request arrives before
that ping, within five minutes. The ping also keeps one instance, so an instance that Cloud Run adds under load still
starts cold. The other services stay as they are, because no other service is on the path of every request.

#### The path of a ping

One ping serves both services, in the order in which a curator's request passes them:

```mermaid
sequenceDiagram
  participant cs as Cloud Scheduler
  participant iap as load balancer + IAP
  participant web as web app
  participant auth as auth service
  cs->>iap: POST /api/ping, every five minutes<br/>authorization: ID token of the ping account,<br/>aud = the OAuth client IAP signs people in through
  iap->>web: the request, with IAP's signed assertion<br/>naming the ping account
  web->>web: verify the assertion,<br/>require the ping account
  web->>auth: grpc.health.v1.Health/Check, over the services VPC,<br/>with the web app's own ID token
  auth-->>web: SERVING
  web-->>cs: 200
```

The obvious layout is one ping for each service, sent straight to it. For the web app that is the first half of the
figure. For the auth service it fails, and the network is not what stops it. Cloud Run counts Cloud Scheduler as an
internal source when the job is in the service's own project and calls its `run.app` URL
([Restrict network endpoint ingress](https://docs.cloud.google.com/run/docs/securing/ingress)), so the auth service's
internal-only ingress would admit the request. What stops it is the protocol. Cloud Scheduler sends an HTTP request and
reads the HTTP status of the answer, and the auth service's one port serves gRPC. The gRPC server library that the
service runs on resets an HTTP/2 request that lacks the `te: trailers` header, answers an HTTP/1.1 request with nothing
an HTTP/1.1 client can read, and answers a call that failed with the HTTP status 200, which is all that Cloud Scheduler
would read. Google documents no gRPC target for Cloud Scheduler, and does not say what a container that serves HTTP/2
receives when the client spoke HTTP/1.1. A second port for plain HTTP is not available either, because a Cloud Run
service exposes a single port.

So the ping needs a caller that speaks gRPC to the auth service, and the web app is one already: it asks the auth
service about every request it serves. The web app relays the ping as a call to the standard gRPC health service. The
auth service serves that service already, because Cloud Run's startup probe calls it, and its admission check exempts it
([`rpc-authorization.md`](rpc-authorization.md)). So the ping adds no rpc to the auth service's contract, and the call
makes the service do nothing but answer. It travels over the connection that the web app uses for a curator's requests,
with the same ID token, so the ping also keeps those two ready.

The relay has a cost. The auth service's ping depends on the web app, so while the web app is down or failing, no ping
reaches the auth service, and the auth service may be stopped. A curator loses nothing by that, since the same curator
cannot reach Themis without the web app. The sandbox worker and the data-plane services call the auth service without
the web app, and they wait for its start as they do today.

#### Who may send a ping

The ping changes none of the ingress rules in [`security.md`](security.md#ingress-from-the-public-internet). It enters
as a browser does, through the load balancer and past IAP. IAP on the web app admits any Google account, service
accounts included, and it accepts a Google-issued ID token from a service account when the token's audience is the OAuth
client that IAP signs people in through
([Programmatic authentication](https://docs.cloud.google.com/iap/docs/authentication-howto)). Cloud Scheduler mints that
token as a service account that exists only for the ping. The account holds no IAM role, on either service or on the
project.

Past IAP, the web app's perimeter decides who is admitted. On every other path it asks the auth service whether the ACL
admits the caller. On the ping's path it requires that IAP's verified assertion names the ping account, and it refuses
every other caller, a person on the ACL included. So the one thing the path lets a caller do is make the web app send a
health check to the auth service, and it admits no caller but that account. Someone who obtained a token of the account
could send pings until the token expires, and each would cost the two services one cheap request.

A ping that IAP refuses raises no alert: nothing but the wait for a cold start depends on the ping. A ping that fails
inside the web app is a 5xx answer like any other. At one every five minutes it stays well under what the web app's
alert for 5xx answers pages on, which is more than five in five minutes, so a failing ping does not page by itself. The
job's own record shows how its last run ended ([`../runbooks/access-control.md`](../runbooks/access-control.md)).

#### What the ping costs

A month of 30 days has 8,640 pings. Each one is a request to the web app and a request to the auth service, and neither
does more than answer, so each is billed the minimum: Cloud Run rounds the time an instance spends on requests up to the
next 100 milliseconds. Active time in the Sydney tier costs 0.0000336 dollars for each vCPU-second and 0.0000035 for
each GiB-second.

| Item                                      | US dollars a month |
| ----------------------------------------- | ------------------ |
| Web app: 864 s at 1 vCPU and 2 GiB        | 0.04               |
| Auth service: 864 s at 1 vCPU and 512 MiB | 0.03               |
| 17,280 requests at 0.40 dollars a million | 0.01               |
| One Cloud Scheduler job                   | 0.10               |
| Total                                     | 0.17               |

That is under 20 cents a month for each environment, against 41 dollars for two minimum instances, and before the
monthly free allowances that Google applies to a billing account. If each ping held both instances for a full second, it
would be 76 cents. Cloud Run also charges for the time an instance takes to start, which the estimate leaves out,
because a start happens only when Cloud Run stopped the instance, and that request would otherwise have been a
curator's.

The figure depends on two settings of each service, and the program's tests hold both
([`infra/tests/`](../../infra/tests/)):

- **A minimum of zero instances.** A minimum instance is charged at the idle rate whether or not a ping arrives, so with
  a minimum of one the ping buys nothing.
- **Request-based billing.** Under instance-based billing, instances "are charged for the entire lifecycle of each
  instance, even when there are no incoming requests", and a ping every five minutes means that the lifecycle does not
  end. At the Sydney tier's instance-based rates that is about 59 dollars a month for the auth service and 68 for the
  web app. This is why the auth service reads its ACL inside requests and on no timer.

### Audit logging

GCP writes every project's logs to a global log bucket named `_Default` unless told otherwise. A global bucket may store
entries outside Australia, while the database and its backups are pinned to Australian regions. Several kinds of log
entry carry case content: the upstream-call log names the variant each call is about, the sandbox worker logs the labels
the agent gives its commands, and the audit entries below carry query values. So the program creates a regional log
bucket in `australia-southeast1` and routes the `_Default` sink into it, in every stack. How long entries stay there is
decided in [`data-retention.md`](data-retention.md). The `_Required` bucket, which holds Admin Activity audit logs,
stays global, because the platform fixes its location. The cost falls on whoever reads logs: the console's log explorer
searches the default buckets unless told otherwise, so a reader selects the regional bucket explicitly.

The bucket decides where an entry is stored. It does not decide where Cloud Logging first receives the entry: "The Log
Router processes logs in the region in which they are received", and it "also stores the logs temporarily"
([Cloud Logging's page on regional log storage](https://docs.cloud.google.com/logging/docs/regionalized-logs)). For a
workload in `australia-southeast1` that region is Australian. The SpliceAI2 model service runs in Singapore, so the
design reads Google's statement to mean that its entries are received and held there before the sink delivers them to
the bucket in Sydney. Those entries hold little. Cloud Run's request log has one entry per call with the RPC's path, the
sizes of the request and the response, the status, the latency and the caller's address, and it has no field for a
request's content. What the service itself logs can name a variant at most, because a request to it carries a variant
and nothing else ([`security.md`](security.md#one-service-runs-outside-australia)).

GCP always writes Admin Activity audit logs, which record every change to a resource's configuration, such as a new IAM
binding or a deleted bucket. The obvious position is that these are enough. They record nothing about reads, though. In
prod, an operator who reads a CaRDinal Analysis's working document out of the sheaf bucket, or a secret out of Secret
Manager, would leave no trace.

So the program gains an audit module, in every stack, that turns on Data Access audit logs for Secret Manager, Cloud
KMS, Cloud SQL and GCS. For Cloud SQL that is not enough on its own, because its Data Access audit logs record calls to
the Cloud SQL Admin API, such as a connection or the issue of a client certificate, and not the queries run once
connected. The module therefore also turns on pgAudit, PostgreSQL's audit extension, for every database role, logging
each statement together with the values bound into it. Without the values, a parameterised read is logged as
`SELECT … FROM analyses WHERE id = $1`, which says that someone read an Analysis but not which one, and a search is
logged without what was searched for.

Logging the values has a consequence: every value a statement carries is copied into the logs. That includes the
clinical context, the prompts and the rationales a curator enters, since the web app writes each of them with an
`INSERT`. It also includes every transcript, since the session store writes each part of a transcript in the same way
and its login is audited like every other ([`session-store.md`](session-store.md#the-audit-log)).
[`data-retention.md`](data-retention.md#what-erasure-does-not-reach) lists the logs among the copies an erasure does not
reach.

The transcript decides the volume of the audit log. What curators type is small, about the same order as the request
logs the load balancer and Cloud Run already write. A transcript is not. The log receives every model reply and every
tool result as the session store writes it. While a reply streams or a command prints, the harness also stores its
progress about once a second for each running conversation, and each of those writes is a statement with its values. So
the audit log grows with what the agents read and write, and holds roughly a second copy of every transcript for as long
as logs are kept. Reads add entries of the other kind: a poll of a transcript is logged as a statement with the ids it
asked for, without the rows it returned. Neither the volume nor its cost has been measured
([Open questions](#open-questions)). Running the module in dev as well means it is exercised before prod depends on it.

The upstream-call log stays in the same bucket as every other log, readable by the project's log viewers; the reasoning
for accepting that in prod is in [`security.md`](security.md).

### Backups

The Cloud SQL instance takes daily backups and keeps a window of write-ahead log for point-in-time recovery
([`infra/themis_infra/sql.py`](../../infra/themis_infra/sql.py) holds the counts). Backups go to a second Australian
region, a separate failure domain from the instance. The location is set explicitly, because leaving it unset lets Cloud
SQL choose the enclosing `asia` multi-region, which would put the backups offshore. The instance also refuses deletion,
both through Pulumi and through the Cloud SQL API.

The buckets that hold working documents and papers keep object versioning on, with soft delete off and a lifecycle rule
that removes an overwritten or deleted version after a fixed window. That window is the recovery window for an
accidental overwrite. GCS's own soft delete would also guard against accidents, but its window cannot be cut short for
an object that is already soft-deleted, so a deliberate delete would stay recoverable for the full window. Versioning
lets a deliberate delete of every version take effect at once. An erasure relies on that: it deletes every version of an
Analysis's objects, so nothing it removes lingers in the bucket ([`data-retention.md`](data-retention.md)). The
resources bucket is not versioned, because nearly all it holds can be regenerated, such as the gene-disease dumps and
reference mirrors. The SpliceAI2 score table and the model's weights can be brought back as well, but only by a person,
because no job of the deployment can read where they come from ([`reference-data.md`](reference-data.md)). The weekly
PanelApp Australia snapshots are the exception: PanelApp serves its current state only, so a deleted snapshot of an
earlier week cannot be crawled again, and the bucket's soft delete is all that covers its loss
([`evidence-interfaces.md`](evidence-interfaces.md#the-refresh-job-also-writes-a-snapshot-of-panelapp-australia)). The
worker serves every session the newest snapshot, so the earlier ones have no reader, and they are kept as the only
record of PanelApp's earlier states ([`sandbox-worker.md`](sandbox-worker.md#reference-data)). The Storage section of
[`infra/README.md`](../../infra/README.md) gives each bucket's policy.

### Alerting

In dev, a failure is noticed by whoever is using dev at the time. In prod, that person is a curator. A gene-disease
refresh that fails every week leaves the evidence service on dumps that grow staler each week, and nothing reports it
until someone sees an old date in an Analysis. The only alerts so far are the spend monitor's
([`cost-monitoring.md`](cost-monitoring.md)) and one on the ACL, raised when the auth service rejects a new ACL version
([`access-control.md`](access-control.md)).

So the program adds Cloud Monitoring alert policies, in every stack, for the failures a curator would otherwise find
first. Every policy reads a metric, never a log line: a log-match alert depends on the exact wording and severity a
process happens to print, which nothing tests.

- A failed run of a Cloud Run job, the sandbox worker and the gene-disease refresh among them.
- An Analysis that has work and no worker. An Analysis has work when a curator's message is unread, when a run was cut
  off, or when a timer of the run is due, and a worker holds a writer lease on its Analysis for as long as it runs. The
  policy opens when an Analysis has had work and no live lease for longer than a threshold. The dispatcher reports the
  metric from each sweep: how many Analyses are in that state, and how long the oldest has been. As an example with the
  values the program starts with, the threshold is 15 minutes
  ([`infra/themis_infra/alerts.py`](../../infra/themis_infra/alerts.py)). A healthy restart after a worker's death takes
  at most one lease, one sweep interval and one start, which is eleven minutes with the session store's starting values,
  so 15 minutes leaves room for one failed start to be tried again before anyone is paged.
  [`session-store.md`](session-store.md#what-happens-when-a-step-fails) owns the condition on an Analysis.
- A sweep that reports nothing. A sweep that has stopped reports no metric, and the policy above reads a missing metric
  as nothing waiting. A policy of its own therefore opens when the metric has not been reported for several sweep
  intervals. The two cannot share one policy, because Cloud Monitoring refuses a policy that holds a PromQL condition
  beside another condition, and a test of the program holds every policy to that. With the values the program starts
  with, the silence is 25 minutes, which is five sweep intervals: the condition looks back over three, and it has to
  hold for two more, because the metric of a new environment is absent until its first sweep and would otherwise open
  the policy at the first deploy.
- A fault of the deployment that a sandbox execution outlives. An execution that cannot get an access token for its
  model requests, or whose token Anthropic refuses, ends with a run that failed and an exit status of 0. So does one
  that could not push its workspace when its run ended. The failed-run policy above sees none of them. The worker counts
  each such failure by kind, and the policy pages on these three kinds. A model request that fails for another reason,
  such as a rate limit, fails the run for its curator and pages nobody
  ([`sandbox-worker.md`](sandbox-worker.md#failures-that-an-execution-outlives-are-counted)).
- Server errors from each service a curator's request or an agent's session passes through. For an HTTP service that is
  its 5xx count, which Cloud Run records. A gRPC service reports an application error as a status inside an HTTP 200, so
  Cloud Run sees only transport failures there. The gRPC services therefore record the standard OpenTelemetry RPC
  metric, each call's duration labelled with its final status, and the alert counts calls that end in a server-side
  fault (`INTERNAL`, `UNKNOWN`, `UNAVAILABLE`, `DATA_LOSS`). A caller's mistake, such as `NOT_FOUND`, does not page.
- Saturation of the Cloud SQL instance: CPU, disk and connections.
- Expiry of the load balancer's certificate.
- A rejected ACL. The auth service records the outcome of every attempt to load a version.
- A failed deploy. A deploy is a GitHub Actions run rather than a Cloud service, so its last step records the run's
  outcome, success or failure, as a metric point under the deploy account.

Latency is deliberately not alerted on yet. For the services that stream (the web app's session events, sheaf's packs)
Cloud Run's latency is a stream's lifetime rather than a measure of health.

The policies are program-managed, since the deploy account holds the monitoring roles. They post to the environment's
operational alerts channel through that environment's Slack app, which keeps operational incidents out of the spend
channel, and the ACL-rejection alert moves to the alerts channel as well. Slack refuses a post from a bot that has not
been invited to the channel, and Cloud Monitoring does not report the refusal, so each channel is checked with a test
notification when it is created.

#### When an incident closes

Cloud Monitoring opens an incident when a policy's condition starts to hold and closes it when the condition stops
holding. A policy whose close means the failure is over posts to Slack on both, so the channel shows whether a failure
still needs someone's attention.

For a condition over a rate, such as a service answering 5xx or a saturated database, a close means that: the incident
closes once the rate falls back. A job's failure is different, because it is an event rather than a rate. The obvious
condition counts failed runs over a window, an hour say, and opens while the count is above zero. The incident then
closes when the hour has passed, whatever happened since. On 4 November a job that ran every five minutes in prod failed
once at 18:00 UTC, its next run at 18:05 succeeded, and the incident stayed open until 19:06. A message on that close
would have said only that an hour had gone by.

So for a job that runs on a schedule, the condition is "the latest run failed": the policy compares the time of the
job's last failed run with the time of its last successful one. The incident opens at a failure and closes after the
next success. The comparison looks back seven and a half days, longer than the gap between two runs of the weekly
gene-disease refresh.

Looking back that far costs speed. Cloud Monitoring evaluates a policy less often the further back its query reads: as
often as every 30 seconds up to 25 hours back, every 5 minutes up to 8 days back, and every hour or more beyond that
([PromQL-based alerting policies](https://docs.cloud.google.com/monitoring/promql/promql-in-alerting)). These policies
stay inside the 5-minute band, so an incident opens within five minutes of the failure that decides it. Monitoring
closes it the larger of 270 seconds and two evaluation intervals after the condition last held, so about ten minutes
after the run that resolves it.

A job that runs on demand has no next run that repairs a failure. A sandbox worker execution serves one Analysis, so the
success of a later execution, which may serve another Analysis, says nothing about the one that lost its worker. Its
policy keeps the event form, with a window just long enough for Monitoring to see the failure, and posts when it opens
only. The run usually recovers without anyone. A worker that dies while it runs leaves its lease to expire, and the
first sweep after the expiry starts another execution ([`session-store.md`](session-store.md#waking-a-worker)). An
execution that fails at its start has not taken the lease, and the sweep has the start tried again a few minutes later.
The session store gives up on an Analysis whose starts keep failing, and that Analysis then stays with work and no
worker, which is the alert above ([`session-store.md`](session-store.md#what-happens-when-a-step-fails)). An operator
who sees a failed-job incident for the sandbox worker therefore checks whether the alert above has opened as well.
Failures of one job within about ten minutes share an incident, and the incident's text says how to list them. The work
sweep, the job that reads the literature store and queues the papers still to convert for the convert worker, has its
schedule paused in every stack, so it runs only by hand and takes the same policy.

A deploy and an ACL load take the "latest" form too. Every deploy records its outcome, so a failed deploy's incident
closes when a later deploy succeeds. With the same seven-and-a-half-day look back, a failed deploy that no later deploy
follows within that time closes without a recovery; since every merge deploys prod, a fix normally follows sooner. The
auth service records, for each outcome of a load, the time it last happened. A value of 1 for "rejected" and 0 for
"loaded" would not do: the auth service scales to zero, and a series that nothing writes any longer would read as the
condition no longer holding. Times survive an instance that has stopped, so the policy can compare the latest refusal
with the latest successful load across all instances.

Cloud Run records two counts per job. The count of finished executions, which looks like the natural one, records only a
few of them: over eight days in prod it saw 14 of the 351 successful runs of a job on a five-minute schedule. The count
of finished task attempts records every attempt, so the policies read that. Every job runs a single task, so an attempt
is a run. That has one consequence for a job that retries: the gene-disease refresh may retry once, so a failed first
attempt opens an incident that its successful retry closes.

### Data prod starts with

Some of what the running system reads is created by neither the bootstrap nor `pulumi up`.

The literature corpus is the largest part: the full-text store of converted papers, the crosswalk that maps a paper's
identifiers to its entry, and the GeneReviews chapters. Prod copies dev's built paper store and rebuilds the crosswalk
from the store's manifests, rather than re-running the ingest, because a re-run would pay for every paper's
transcription a second time. The store holds public literature and no case data, so copying it from dev moves nothing
that dev's looser controls could have touched. Dev's seed dump, from which dev's corpus was ingested, is kept until
prod's corpus exists.

The reference build job loads the reference mirror into each environment's resources bucket, then turns the mirrored
files into the reference stores and genomes that the convert worker validates variants against, beside the mirror in the
same bucket. Each build is named by a digest of its inputs and its builder's version, so the same mirror builds to the
same names in dev and in prod. The worker's code pins the builds it opens, and the worker refuses to start when one of
them is missing.

That makes the order of two changes matter. The job starts only after a successful prod deploy, and runs for hours. A
merge that changed the mirror's manifest and also pinned the builds made from it would deploy a worker whose builds do
not exist yet. That worker fails to start, so the deploy fails, so the job never starts. A new build therefore takes two
merges: the manifest change first, and the pin once prod's job has built it. Until then the worker keeps opening the
builds it already pins, which stay in the bucket because the job only adds builds beside them. The evidence service pins
one mirrored file in the same way, the HGNC complete set that `GeneDisease.DescribeGene` names genes from, so a new
release of that file takes the same two merges. In dev the job runs only when it is dispatched, and a dispatched run
mirrors the manifest of the image that dev runs. A merge to `main` does not deploy to dev, so dev needs a deploy that
carries the new manifest before the dispatch, and the second merge waits for that run as well.

The job also serves the family data path. Its build derives the phenotype term table that the sample metadata service
loads ([`family-data.md`](family-data.md#labels-for-phenotype-terms)). That service pins its table's build and does not
start without it, as the convert worker does with its builds, so a new build of the table takes the same two merges. The
mirror also holds the reference genome that the sandbox worker serves to the guest of every session.

Demo starts with the same data as prod, and a fresh environment can only get the reference data by copy. Its services do
not start without the builds they pin, and the job that makes those builds is itself created by the deploy that starts
the services. So before the first deploy of a fresh environment, an operator copies the mirror and the built stores,
genomes and term table from the bucket of an environment that has them, where the builds keep the names the code pins.
After that the job keeps demo's bucket current as it does dev's: it runs in demo only when it is dispatched, and it
mirrors the manifest of the image that demo runs at that moment. So a deploy to demo of a commit that pins a new build
is preceded by a deploy that carries the new manifest and by a dispatched run of the job.

### Budget and standing cost

Each project has a GCP budget, set in CPG's infrastructure repository rather than in this program, so that the budget
sits with the organization's other budgets. Prod's budget unlinks billing when it is exceeded, as a hard cap on what a
runaway resource can cost. When billing is disabled, GCP stops the project's resources, and Google may delete them if
billing stays disabled, which includes the Cloud SQL instance and its backups. So an operator relinks billing promptly
after the budget trips. The GCP budget also does not cover Anthropic: what prod's agent can spend is capped by the prod
workspace's spend limit, and tracked by the cost monitor ([`cost-monitoring.md`](cost-monitoring.md)).

Cloud Run services and jobs scale to zero when idle in every environment. The ping holds an instance of the web app and
of the auth service in memory, and Cloud Run charges for those two only while they answer it
([What the ping costs](#what-the-ping-costs)). The standing cost is resources that run whether or not anyone uses
Themis, chiefly the Cloud SQL instance and the load balancer, and it is about the same in every environment.

### Real data in prod

The site decides which datasets an environment serves, by listing them in that environment's ACL
([`access-control.md`](access-control.md)). The site lists a CaRDinal dataset in prod's ACL only while each of the
following holds. Each condition is owned by the doc linked from it.

- **CPG's data governance accepts that model requests leave Australia.** Every store is in Australia, the transcript
  included, but each model request carries case content to Anthropic, where it is processed outside Australia and kept
  for as long as the retention agreement in force allows
  ([`data-retention.md`](data-retention.md#model-requests-leave-australia), which owns the decision). A dataset whose
  consent or ethics approval does not allow that cannot be listed.
- **The agent can reach case data only through the designed data path.** In that path, the sample metadata service
  answers the agent from its own Project's registry records, and the trusted sandbox worker serves to its guest,
  read-only, only the files of families within the Analysis's data scope
  ([`access-control.md`](access-control.md#the-agent-reads-its-projects-dataset-as-files),
  [`family-data.md`](family-data.md)). That path is what confines a session to its own Project's data, so a dataset is
  listed only once the path exists and is the agent's only way in.
- **The agent's web tools are the ones the tool policy admits.**
  [`tool-surface.md`](tool-surface.md#web-search-and-web-fetch) decides what the agent's web tools may do, and owns the
  reasons: it admits neither web search nor web fetch.
- **The dataset's participant metadata carries no direct identifiers.** The agent may read the site's participant
  metadata in Metamist, CPG's sample registry, and relies on the convention that identifiers, free-form metadata and
  phenotype notes hold no name, date of birth, medical record number or address. Metamist does not enforce the
  convention, and the metadata changes after any one check. So the convention is the site's ongoing commitment for every
  dataset prod's ACL lists, and someone with read access to the dataset confirms it with a scan before its first
  listing. Of that metadata, the agent is given a chosen list of fields
  ([`family-data.md`](family-data.md#what-crosses-to-the-agent)), and the free text among them is where the convention
  carries the most weight.
- **The external ids of the dataset's families and participants are study codes.** The agent is given these ids as the
  names of a family and its members, beside the registry's own ids, because a curator knows a family by nothing else
  ([`family-data.md`](family-data.md#an-id-is-a-key-and-an-external-id-is-a-name)). They reach the model provider, the
  Analysis's repository and the logs. An Analysis of a family also stores the family's external id with its inputs, in
  the web tier's database, as the name that its card and title show. So a site that registers a dataset with Themis
  commits that these ids are study codes, and never a name, a record number or a date of birth, and the scan before a
  dataset's first listing covers them. CPG has made this commitment for its datasets.
- **The file names of the dataset's annotation tables carry no direct identifiers.** Each file of a family's annotation
  tables keeps the last part of its object's name as its name in the agent's sandbox, so that part reaches the agent and
  the model provider in every description of the family. [`tool-surface.md`](tool-surface.md#residual-risks) owns this
  condition and its reason. The site confirms it with the same scan before the dataset's first listing. Nothing else of
  an object's name reaches the sandbox, and neither does the name of the storage, because the sandbox worker alone turns
  a file's name into an object ([`family-data.md`](family-data.md#the-guest-layout)).

### The agent runtime and the sandbox boundary

The agent loop runs in the sandbox worker job, in our project ([`agent-harness.md`](agent-harness.md),
[`agent-runtime.md`](agent-runtime.md)). An execution of the job serves one Analysis for as long as the Analysis has
work. The worker is the trusted process in it, and it alone holds credentials. The harness runs the loop: it is a
TypeScript program that Bun compiles into one executable, confined to a sandbox with no network and no credential, and
its model requests and its storage calls pass through the worker. The agent's tools run in guests, one isolated guest
per tool call and up to four at once, each with no network and no credential for private data
([`sandbox-worker.md`](sandbox-worker.md)). A guest reaches the data plane only through Unix-socket hatches that inject
the session's token ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)).

The job is sized for all of them at once: the worker, the harness, four guests, and the SQL engine that one guest may
hold. The starting point is 4 vCPUs and 8 GiB, and it has not been measured;
[`sandbox-worker.md`](sandbox-worker.md#the-jobs-memory-and-cpus) owns the memory budget. Cloud Run retries no execution
of the job. The sweep starts another execution for an Analysis that still has work, and the session store counts those
starts ([`session-store.md`](session-store.md#starts-that-keep-failing)). The job's image carries three things beside
the Python worker: the guest's root file system, a root file system for the harness that holds the harness's executable
with the shared libraries it loads, and the agent's skills. The agent's definition ships in the image
([`deployment.md`](deployment.md#the-order-inside-a-deploy)).

The job reaches Anthropic in one way. Its account is federated into the environment's workspace under a rule with the
inference scope, and the worker uses that rule to forward the harness's model requests to the Messages API
([`agent-harness.md`](agent-harness.md#model-access)). An org admin registers the rule against the job's account, and
the stack's config holds the rule's identifiers, with a placeholder in their place until then. A stack with the
placeholder deploys, and its agents fail at their first model request. The rule pins the account's unique id, which
Google never issues a second time, so the program refuses to delete or replace the account. The web app holds no
Anthropic identity. It stores a curator's messages in the session store and reads the transcript from it
([`session-store.md`](session-store.md)).

At the IAM boundary, write permissions are split by who authored the data. The data-plane services are the only writers
of agent-authored content, and they bind every write to its Analysis through the session's token. The web app writes
only the rows it owns: Analyses, per-session grants, and the curator's own uploads. The session store is the only
service with a database login for the transcript's tables, so the worker and the web app reach a transcript through its
typed calls and never through SQL ([`session-store.md`](session-store.md#who-may-call)). In the designed data path, the
sample metadata service and the trusted worker, not the guest, hold the grants to read a Project's dataset
([`access-control.md`](access-control.md)).

### Local development and tests

Running the whole system on a laptop would mean standing up the sandbox job's Linux sandboxes, a credential for model
requests, and local copies of the literature and reference data. That setup would need maintaining and would add little,
because the agent's behaviour is only meaningful against real tools and data. Pull-request CI, on the other hand, has no
cloud access at all, so every test it runs has to be hermetic.

So the web app, the agent and the tests are each developed against a different backend:

- The web app runs locally against the fixture backend, which serves seeded example data from memory, so a UI change
  needs no cloud access ([`apps/web/README.md`](../../apps/web/README.md)).
- The agent and its tools are iterated against dev: a developer deploys their branch to dev, runs an Analysis there, and
  reads the trace.
- Tests run with no cloud access. Every service has a fixture backend that runs in-process
  ([`services.md`](services.md#fixture-isolation-and-fail-loud-seeding)), so the unit-test loop runs even on a machine
  without Docker. Tests that need real PostgreSQL or GCS semantics run against a PostgreSQL container and a fake GCS
  server, and skip cleanly where no Docker daemon is reachable.

Everyone shares the one dev environment, so concurrent changes to its schema, services or agent need coordination. If
shared dev becomes a bottleneck, the remedy is a further stack per developer, each in its own project, rather than
partial isolation inside one project. Schema migrations stay forward-only and reach dev only through the deploy
([`migrations.md`](migrations.md)).

## Alternatives considered

- **Putting prod in a folder with stricter org policies.** A folder would apply organization-wide guardrails to prod
  without anything in this program, which is a better place for a guardrail than code a deploy can change. The usual
  guardrails each forbid something Themis uses. `constraints/sql.restrictPublicIp` forbids the Cloud SQL instance's
  public IP, which exists only so that the Cloud SQL connector can reach it; the instance refuses every direct
  connection. `constraints/iam.allowedPolicyMemberDomains` (Domain Restricted Sharing) forbids IAP's grant to all
  authenticated users, which external curators need. `constraints/compute.vmExternalIpAccess` forbids the Dataflow
  workers' external IPs, which were chosen over a Cloud NAT gateway to avoid its cost; under the folder, Themis would
  pay for the gateway instead. The folder lost because it would need an exception for the first two, and the exceptions
  would then hold the real policy.
- **A Cloud Armor policy in front of the web app.** IAP admits any Google account, so a signed-in account that is on no
  Project in the ACL still reaches the web app. The auth service refuses it at its first call, so it reaches no data,
  but it can still send requests. Rate-based Cloud Armor rules would bound a flood of such requests before it reaches
  Themis code. It lost because what such a flood costs is compute, which the services' instance caps already bound.
- **Copying dev's images into prod instead of rebuilding them.** [`deployment.md`](deployment.md) argues this one.
- **Giving demo the datasets that dev serves, with role lists of its own.** Demo would then show every case dev can, and
  nothing would have to be copied. It lost for two reasons. Those datasets are where the team works, so a case that a
  presenter rehearsed on can change or disappear before the talk, and demo's accounts would hold read on all of them for
  the sake of the few cases that are shown. The site would also have to keep a second pair of role lists for every
  dataset and tell its writer which pair each deployment reads, where a dataset of demo's own needs no change to the
  site's tooling.

## Open questions

- Whether IAP admits Cloud Scheduler's token on the web app. Google documents each half, that Cloud Scheduler mints an
  ID token for a chosen audience and that IAP accepts one whose audience is its OAuth client, and no page describes the
  two together. A deployment settles it with its first ping.
- How often Cloud Run stops an instance that is pinged every five minutes. The count of instance starts on a deployment
  with the ping, against the counts above, answers it, and says whether a shorter period would be worth its cost.
- Whether the organization enables some Data Access audit logs above the project. Dev's project has no audit config of
  its own, and only an org admin can check the organization's. The audit module is needed either way, so that the
  project's coverage does not depend on a setting outside it.
- What the transcript adds to the audit log. Every write of a transcript is logged with its values
  ([Audit logging](#audit-logging)), and the volume, the ingestion cost and the storage over 400 days are unmeasured. It
  is also not known how pgAudit and Cloud Logging treat a statement whose values run to megabytes, as a tool result with
  an image does, given that Cloud Logging limits the size of an entry.
- Whether Cloud Scheduler reaches the dispatcher. The dispatcher takes internal traffic only, and Google counts a Cloud
  Scheduler job and a Cloud Tasks queue of the service's own project as internal. For Cloud Tasks the convert worker
  already depends on that. The sweep's call has not run against a deployed stack.
- What a wake-up for an erased Analysis does to the dispatcher's server-error alert. The dispatcher answers each
  delivery of such a wake-up with an error until the queue gives the task up
  ([`session-store.md`](session-store.md#open-questions)). With the values the program starts with, those are five
  errors within about two and a half minutes, and the alert opens above five in five minutes. One such wake-up therefore
  opens no incident, and it leaves the alert one error of the dispatcher short of opening.
- Whether separate workspaces isolate rate limits. The per-environment workspace assumes they do. If Anthropic applies a
  limit per organization, a busy dev could throttle prod's model requests.
- Whether the `hello` test service ships to prod. It holds no data, but the sandbox job can reach it.
