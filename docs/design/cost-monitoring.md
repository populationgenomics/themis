# Cost monitoring

**Related:** [Agent harness](agent-harness.md) (where the agent's model requests are made, and the model exit that every
one of them passes), [Session store](session-store.md) (session storage, which holds each Analysis's own usage),
[Agent runtime](agent-runtime.md) (the models and effort an Analysis can run on),
[Evidence full-text](evidence-fulltext.md) (the PDF convert worker, the other caller of the Messages API),
[Claude API WIF runbook](../runbooks/claude-api-wif.md) (how workloads exchange GCP identities for Anthropic tokens),
[Deployment](deployment.md) (the CI accounts, and why a model's id may appear in monitoring),
[PR screenshots](pr-screenshots.md) (why Pulumi grants use predefined IAM roles rather than custom roles)

## Overview

Themis spends money on Anthropic in three places. The agent's model requests are made by the sandbox job, which runs the
agent loop for one Analysis per execution ([`agent-harness.md`](agent-harness.md)). The PDF convert worker calls the
Messages API for page transcription and for the steps that read a paper's variants, figures and pedigrees. Claude Code
runs in GitHub Actions for the review bot, the doc garden and merge follow-ups. Without telemetry of our own, only the
monthly invoice sees all three together. Anthropic's usage and cost endpoints do not fill the gap for an automated
service, because the credential that reads them has administrative reach over every workspace in the organization.

So each producer counts its own usage in the process that incurs it, and exports it to Cloud Monitoring in the
environment's GCP project through OpenTelemetry. The sandbox worker and the convert worker each see every model response
of their producer as it arrives, with the tokens of each attempt and the model that ran it. In the sandbox job the
worker sees them at the model exit, through which it forwards every model request of the agent
([`agent-harness.md`](agent-harness.md#the-model-exit)). Both add those tokens to one counter,
`themis_anthropic_request_tokens`. A response carries no price, so the Pulumi program multiplies the token counts by a
static price table when it renders its queries
([`infra/themis_infra/cost_prices.py`](../../infra/themis_infra/cost_prices.py),
[`infra/themis_infra/cost_promql.py`](../../infra/themis_infra/cost_promql.py)). The two producers write the same metric
name, and the queries tell them apart by the `job` label that Cloud Monitoring puts on every series, so conversion spend
and agent spend stay separate figures. Claude Code is the exception to pricing by table: it reports list-price dollars
in a counter of its own, and that figure cannot be rebuilt from its token totals, so we export it as it is.

A counter in a job has one weakness that a counter in a service does not show as often. A job execution that is killed
before its last export loses what it counted since the export before, which for the sandbox job is about a minute of one
Analysis's requests. [What a counter in a job loses](#what-a-counter-in-a-job-loses) puts a size on that. The exact
record of what one Analysis used is elsewhere: the library that runs the loop stores every response's usage in the
Analysis's session storage, and [Cost per Analysis](#cost-per-analysis) reads it from there.

From the Cloud Monitoring series, the Pulumi program ([`infra/themis_infra/cost.py`](../../infra/themis_infra/cost.py))
builds three operator surfaces. A dashboard
([`infra/themis_infra/cost_dashboard.py`](../../infra/themis_infra/cost_dashboard.py)) covers all three producers. Three
alert policies ([`infra/themis_infra/cost_alerts.py`](../../infra/themis_infra/cost_alerts.py)) page Slack on a spend
spike, on token usage that no row of the price table prices, and on a failed morning report. A daily Cloud Run job
([`infra/themis_infra/cost_report.py`](../../infra/themis_infra/cost_report.py)) posts a chart and a summary of the last
24 hours to Slack whenever the workspace spent money in them.

## Background

### Why Themis does not read Anthropic's billing API

Anthropic's Admin API has usage and cost endpoints for a whole organization. The current ones are its analytics usage
and cost endpoints, and the older usage and cost report endpoints are legacy. They accept two credentials. One is an
organization-admin key (`sk-ant-admin...`), which is a long-lived secret. The other is an OAuth token with the
`org:admin` scope, and that token can be short-lived: an organization admin creates a federation rule in the Console
that targets an admin service account, and a workload then exchanges its GCP identity for a token, as Themis's workloads
do for inference ([Claude API WIF runbook](../runbooks/claude-api-wif.md)). So reading the endpoints does not require a
stored secret.

What rules them out is the reach of the credential. In either form it acts for the whole organization, with
administrative reach across every workspace. A Themis environment is one workspace. A service of that environment that
could mint an `org:admin` token would hold that reach in order to read its own spend.

Workloads in Themis authenticate to Anthropic by exchanging a GCP service account identity for a short-lived workspace
token with the `workspace:inference` scope. Such a token can run models inside one workspace and cannot read the
organization's reports. Observing spend without giving a workload reach over the organization therefore means counting
usage in the callers themselves.

### The three Anthropic spenders

Themis makes billable Anthropic calls from three places:

1. **The agent, in the sandbox job** ([`agent-harness.md`](agent-harness.md)). One execution of the job runs the agent
   loop for one Analysis: a harness process sends one request to the Messages API per round of tool calls, through the
   worker's model exit, for the coordinating agent and for each of its sub-agents. Anthropic bills the agent for tokens
   and for nothing else. No hosted container runs for it at Anthropic, because the loop and the tools run in our own
   Cloud Run job, whose compute is on the GCP bill. The agent also has no server-side tool, such as web search, that
   Anthropic would bill per use ([`tool-surface.md`](tool-surface.md#web-search-and-web-fetch)).
1. **The literature cache's workers** ([`evidence-fulltext.md`](evidence-fulltext.md)). The PDF convert worker's page
   transcription is [`themis/litcache/anthropic_ocr.py`](../../themis/litcache/anthropic_ocr.py); the spending steps
   that read a paper's variants ([`variant-extraction.md`](variant-extraction.md)), figures
   ([`figure-annotation.md`](figure-annotation.md)) and pedigrees ([`pedigree-extraction.md`](pedigree-extraction.md))
   are the others. Each calls `client.messages.stream(...)`.
1. **Claude Code in GitHub Actions**. Outside the Python codebase,
   [`.github/workflows/internal-review.yml`](../../.github/workflows/internal-review.yml) and companion workflows run
   Claude Code in GitHub Actions. Claude Code ships with built-in OpenTelemetry support that emits two cumulative
   counters per process, `claude_code.token.usage` (labelled by `model` and `type`) and `claude_code.cost.usage`
   (labelled by `model`, in USD). They are configured so that resource attributes such as the workflow namespace stay on
   `prometheus_target` and are not duplicated onto metric labels.

### What a model response reports

The first two spenders see the same thing at the end of each request: a final message with `usage` (`input_tokens`,
`output_tokens`, `cache_read_input_tokens` and `cache_creation_input_tokens`), a `stop_reason`, and the id of the model
that wrote the reply. A stream that is interrupted partway has no final message. The producer then records the tokens it
saw so far under a stop reason of its own, `unfinished`.

A cache write is priced by how long the cache keeps it. A request asks for five minutes or for an hour, and Anthropic
bills a write that it keeps an hour at twice the input price, where a write that it keeps five minutes costs 1.25 times
the input price. The agent's requests use both lifetimes
([`agent-harness.md`](agent-harness.md#how-long-the-prompt-cache-lives)). `cache_creation_input_tokens` is the writes of
both lifetimes together, and `usage` has a second member, `cache_creation`, that says how many of them are kept five
minutes and how many an hour. A streamed response states that split in its first event alone.

The model that wrote the reply is not always the model the request asked for, and one response can stand for more than
one billed attempt. The agent's requests leave server-side fallback switched on
([`agent-harness.md`](agent-harness.md#model-access)). With it, a request that the requested model's safety classifier
declines is answered by another model from a list the request names. Nothing else triggers a fallback: a rate limit, an
overload or a server error comes back as it is.

Suppose an Analysis runs on model A, and A's fallback is model B. A's classifier declines one request after A has
streamed 300 output tokens, and B answers it. Anthropic bills each attempt at the rates of the model that ran it, and it
can bill a declined attempt too, which it does for a decline in mid-stream. The response reports B as its model, and its
top-level `usage` covers B's attempt alone. The record of both attempts is `usage.iterations`, which has an entry for
A's and an entry for B's. For about an hour afterwards Anthropic sends the run's later requests straight to B, and each
of those is an ordinary response from B with one attempt. Anthropic's documentation says that this routing does not
apply under zero data retention.

### Cloud Monitoring's ingestion constraints

All three producers write to Cloud Monitoring through Google Cloud's OTLP endpoint
(`https://telemetry.googleapis.com:443` in [`themis/telemetry`](../../themis/telemetry/__init__.py)), which maps each
OpenTelemetry counter onto `prometheus.googleapis.com/<metric_name>/counter` and attaches the `prometheus_target`
monitored resource. That resource carries `project_id`, `location`, `cluster`, `namespace`, `job` and `instance`. The
`job` label is the producer's service name, and `instance` identifies one process of it.

Cloud Monitoring enforces two limits per time series, where a series is one combination of metric labels and resource
labels:

1. **Minimum 5-second sampling period**: Writing two points to the same time series less than 5 seconds apart fails with
   `INVALID_ARGUMENT`, and the exporter drops the entire metric batch containing the offending point.
1. **25,000-series cardinality ceiling per metric name**: A fresh `instance` value for every short-lived process leaves
   a dead time series behind after each exit, which consumes the metric's cardinality budget.

## Non-goals

- **Exact reconciliation with the Anthropic invoice**: Metrics reflect list prices and ignore enterprise discounts,
  credits, and tax. The goal is catching runaway loops and tracking relative spend across the agent, the workers, and CI
  workflows within a few percent.
- **Automated budget cutoffs**: Alerts page Slack when spend spikes. Interrupting a running Analysis or disabling a
  workflow is an operator decision.
- **GCP infrastructure billing**: Cloud Run, Artifact Registry, Secret Manager, and Cloud Storage costs sit on the GCP
  billing account (covered by standard GCP billing budgets). That includes the compute of the sandbox job, which is
  where the agent loop runs.
- **A series per Analysis**: A label that names the Analysis would add a set of series for every Analysis ever run, with
  no bound. The monitor carries workspace-wide spend by producer and model. What one Analysis used is read from its
  session storage ([Cost per Analysis](#cost-per-analysis)).
- **Runaway alerting per Analysis**: One looping run shows in the workspace's spend spike alert and in the morning
  report. The job's task timeout does not stop such a run, because an execution that reaches it is followed by another
  that continues the run ([`agent-harness.md`](agent-harness.md#what-a-crash-does-to-a-run)). An interrupt stops it: a
  curator sends one from the workbench, and the run-review loop sends one to each of its runs at a deadline
  ([`run-review-loop.md`](run-review-loop.md)). The workspace's spend limit at Anthropic caps the total
  ([`infrastructure.md`](infrastructure.md#budget-and-standing-cost)).
- **Cross-workspace aggregation**: Workspaces are per environment
  ([`../runbooks/claude-api-wif.md`](../runbooks/claude-api-wif.md)), and so is the Pulumi program; each environment's
  stack monitors its own project.

## Design

```mermaid
flowchart LR
  subgraph Producers
    SJ["Cloud Run job:\nthemis-sandbox\n(one execution per running Analysis)"]
    CW["Cloud Run:\nthemis-convert-worker,\nthemis-convert-bulk-worker"]
    CI["GitHub Actions:\nClaude Code workflows"]
  end

  SJ -->|"counter:\nthemis_anthropic_request_tokens\njob = the sandbox job"| CM[("Cloud Monitoring OTLP\nprometheus.googleapis.com/*")]
  CW -->|"counter:\nthemis_anthropic_request_tokens\njob = a convert worker"| CM
  CI -->|"counters:\nclaude_code.cost.usage\nclaude_code.token.usage"| CM
  SJ -.->|"each reply's usage,\ncommitted with the transcript"| SS[("Session storage\n(Cloud SQL)")]

  CM -->|"PromQL"| DB["Spend dashboard\n(Cloud Monitoring)"]
  CM -->|"PromQL + Job execution filter"| AL["Alert policies\n(spend spike, unpriced usage,\nreport failed)"]
  CM -->|"PromQL HTTP API\ndaily morning run"| CR["Cloud Run Job:\nthemis-cost-report"]
  AL -->|"page"| SL["Slack"]
  CR -->|"24h summary + PNG chart"| SL
```

### Observing each producer

The obvious place to read spend is the party that bills it. Anthropic's billing endpoints are ruled out for the reason
given in the Background, so each producer is observed where its usage is incurred:

- **The agent, by a counter in the sandbox worker**. Every model request of the agent leaves the job through the model
  exit, a port that the worker serves and forwards to Anthropic ([`agent-harness.md`](agent-harness.md#the-model-exit)).
  The worker reads the usage out of each response while it streams the response back to the harness, and adds it to the
  request-token counter ([`themis/telemetry/request_tokens.py`](../../themis/telemetry/request_tokens.py)). It counts
  per attempt: the five token types, the stop reason, the model that ran the attempt, and whether the attempt's prompt
  was over 100,000 tokens. For a response with one attempt that is the top-level `usage`. Where a fallback answered, it
  is each entry of `usage.iterations`, and the attempt that the classifier declined is counted under the stop reason
  `refusal`. A stream that ends without its final message, because the harness aborted the request or the connection
  dropped, is counted under `unfinished` with the tokens that the stream had reported by then. A stream reports its
  prompt's tokens when it starts and its output tokens in its last event, so an unfinished response is counted with its
  whole prompt and almost none of its output.
- **The convert worker, by the same counter**. The worker
  ([`themis/litcache/anthropic_ocr.py`](../../themis/litcache/anthropic_ocr.py)) increments the counter after every
  stream. It records `stop_reason` from the final message on completion, or `stop_reason='unfinished'` if the stream
  fails partway through. It also records whether the request's prompt was over 100,000 tokens, because one model's list
  price depends on that (see [pricing by prompt length](#pricing-a-model-by-prompt-length)).
- **Claude Code, by its built-in OpenTelemetry in CI**. Each Claude Code workflow in GitHub Actions
  ([`.github/workflows/internal-review.yml`](../../.github/workflows/internal-review.yml)) authenticates to GCP via
  Workload Identity Federation (`google-github-actions/auth`) and configures Claude Code's native OTLP exporter to send
  `claude_code.cost.usage` and `claude_code.token.usage` directly to Cloud Monitoring on its default export cadence,
  attaching the workflow name as `service.namespace` and the workflow run attempt as `service.instance.id`.

For the agent, the obvious place to count is the harness, which receives every response and whose library keeps usage
already ([Cost per Analysis](#cost-per-analysis)). The worker counts because of what the count is then worth. The
harness is confined as code that may be faulty ([`agent-harness.md`](agent-harness.md#where-the-loop-runs)), and a count
that it reported would be a number that such a fault could misstate. The worker reads Anthropic's own response on the
trusted side of that boundary, so the count does not depend on anything the harness says. It also includes a response
whose harness died before it stored the reply, which session storage never holds.

That independence covers the agent's figure, which reads only the series that the sandbox worker wrote
([One counter, two producers](#one-counter-two-producers)). The workspace total is built differently, because it reads
the counter's series of every producer. The harness exports metrics of its own through the worker, and the worker sends
them on under a service name that belongs to the harness ([`agent-harness.md`](agent-harness.md#telemetry)). A faulty
harness that exported a metric with the counter's name would therefore add series of the counter under the harness's
`job` value, and the workspace total and the spend spike alert would include them. Such series can only add to the
total, since the total is a sum of increases. A fault of this kind could raise a spike alert for spend that did not
happen, and it could not hide spend that did. The design accepts that and adds no filter on the metric names a harness
may export.

The counter's `model` label is the model that ran the attempt. Take the declined request from the Background, in an
Analysis that runs on model A with fallback B. The worker counts A's attempt under A, with its prompt and its 300 output
tokens, and B's attempt under B. A counter that read the top-level `usage` alone would miss A's attempt, which Anthropic
billed. A counter that labelled every response with the requested model would price B's reply at A's rates. The requests
of the following hour, which B answers, are counted under B, so the dashboard shows that B served part of the run. The
convert worker labels in the same way: it records the id that the response reports.

### One counter, two producers

The sandbox job and the convert worker write the same metric name with the same labels. A second metric name for the
agent would be the obvious way to keep the two apart, and it would work. It would also double the vocabulary: the names
in [`themis/telemetry/names.py`](../../themis/telemetry/names.py), their copy in the Pulumi program, the price queries
and the unpriced-usage alert would each exist twice for what is the same measurement, tokens of one Messages API
response.

Cloud Monitoring already records who wrote a series. Every series of the counter carries the `job` label of its
`prometheus_target` resource, which is the service name the producer exports under. So the queries distinguish producers
by `job`:

- The agent's spend is the counter's priced increase over the series of the sandbox job.
- Conversion spend is the priced increase over the series of the two convert workers.
- The workspace total takes the counter's priced increase over every `job`. A producer that starts writing the counter
  before any section of the dashboard names it still counts towards the total and the spend spike alert.

The cost is that a producer's identity in the queries is the name it exports under. Renaming a service changes its `job`
value, so the rename and the query's matcher have to change in one deploy, or the producer's figure reads as zero while
the workspace total stays right.

### Pricing tokens, and using provider dollars where they exist

A uniform pricing model would multiply every producer's token series by a static model price table in PromQL. That works
for the two producers of the request-token counter, because each counts every request itself. It records the id of the
model that ran each attempt and whether the attempt's prompt was over 100,000 tokens. A list price depends on the model
and, for one model, on that prompt length.

The counter has a token type for each kind of token that has a price of its own: uncached input, output, cache reads,
cache writes that are kept five minutes, and cache writes that are kept an hour. A producer takes the hour-long writes
from the response's split and counts the rest of `cache_creation_input_tokens` as five-minute writes. Take a response
that reports 300 tokens written to the cache, 220 of them kept an hour. The counter gains 220 under the hour-long type
and 80 under the five-minute type, and every rate card has a price for each.

A response can report cache writes without the split, which the API allows. All its writes are then counted as
five-minute writes, because five minutes is the lifetime of a write whose request asks for none. If such writes were in
fact kept an hour, the dashboard would show five eighths of their price. The sandbox worker logs a warning for each such
response and forwards it like any other, since a model request never fails over its accounting.

A static table misprices Claude Code. `claude_code.token.usage` aggregates tokens by model across the process lifetime
without recording the prompt length of individual turns, whereas `claude_code.cost.usage` computes each turn's dollar
cost at the moment the turn finishes and sums the resulting dollars.

We therefore use Claude Code's own dollar figure (`claude_code.cost.usage`), and apply our static price table to the
request-token counter when the Pulumi program renders PromQL
([`infra/themis_infra/cost_promql.py`](../../infra/themis_infra/cost_promql.py)). Baking the prices
([`infra/themis_infra/cost_prices.py`](../../infra/themis_infra/cost_prices.py)) into the rendered PromQL rather than
into a producer's container means a price update or a new model row in `cost_prices.py` takes effect on `pulumi up`
without redeploying a producer, and reprices the full historical token series on the dashboard.

The table needs a row for every model that can answer a request: each model a deployment offers for its Analyses, each
model on their fallback lists, and each model the convert worker calls. The table is a tracked file, and tracked files
never name the id of a model that the agent runs
([`deployment.md`](deployment.md#state-secrets-and-confidential-configuration)). The table stays inside that rule
because it names no model as the agent's. Each row is a line of Anthropic's public price list under the id that the API
reports, and neither the table nor anything beside it says which caller a row is for. So a row that is added because a
deployment offers a new model carries no comment that says so, and neither does the commit that adds it.

Nothing checks at deploy that every model a deployment offers has a row. The unpriced-usage alert is what catches a
missing row: the model's tokens raise it, and the alert's incident carries the model's id, which a deployment's own
monitoring may hold. The alert can fire only once the model has answered a request. From then until a deploy adds the
row, the dashboard prices that model's tokens at nothing and the spend spike alert does not see them. Whether a check at
deploy should close that window is an [open question](#open-questions).

#### Pricing a model by prompt length

Most models have one list price per token type, whatever the request. Claude Haiku 5.5 has two. A request whose prompt
is over 100,000 tokens pays five times as much per token as a shorter one, and it pays that on every token of the
request, the output included. The prompt is everything the request sent: the uncached input, the cache reads and the
cache writes.

A counter that only sums tokens cannot recover which price applied. Suppose the counter shows 200,000 input tokens for
Haiku 5.5 in an hour. Four requests of 50,000 tokens cost 2 cents at list price. One request of 200,000 tokens costs 10
cents. The sum is the same in both cases, so the query has nothing to tell them apart.

Each producer therefore says which side of the boundary each request fell on. It reads the three prompt counts off the
same `usage` it already counts, and writes the request's tokens under a `prompt_length` label of `upTo100k` or
`over100k`. A producer applies this to every model, because it does not know which models are priced this way. The price
table holds that knowledge. A model with one list price keeps one row, and its queries sum the tokens of both lengths. A
model priced by prompt length has one rate card per label value, and each card prices only the tokens counted under its
value.

The response does not report which price it was billed at, so the counter's code holds the 100,000-token boundary as a
constant of its own. That is the only prompt-length boundary on Anthropic's price list, which is why the label has two
values. If Anthropic prices another model at a different boundary, the label needs a further value.

Tokens that carry no `prompt_length` cannot be assigned to either card afterwards. A producer that does not write the
label produces them. For a model priced by prompt length those tokens count as unpriced usage, and the alert below
reports them, instead of being priced at one card by default.

### Metric instruments and resource identity

The custom metric names and label schemas are defined in [`themis/telemetry/names.py`](../../themis/telemetry/names.py)
(mirrored for Pulumi in [`infra/themis_infra/cost_metrics.py`](../../infra/themis_infra/cost_metrics.py), alongside
Claude Code's built-in OTLP counter names in
[`infra/themis_infra/claude_code_metrics.py`](../../infra/themis_infra/claude_code_metrics.py)) and queried in
[`infra/themis_infra/cost_promql.py`](../../infra/themis_infra/cost_promql.py). Our custom instruments encode their unit
suffix directly in the instrument name and pass no OpenTelemetry `unit=` argument so Cloud Monitoring's OTLP mapper does
not append a duplicate suffix.

Every instrument is a cumulative counter. Each producer accumulates events inside one process, where a total only
increases until the process exits. Recording that as a cumulative counter lets PromQL's `increase()` sum the growth of
each process's series, across process restarts and across processes that run at the same time.

To satisfy Cloud Monitoring's 5-second sampling floor and its cardinality ceiling, each producer sets the `instance`
label of its series to match the life of its process:

| Producer                                              | Process lifecycle                                                              | `instance` strategy                                                         | Export cadence                                                                                                             | Why this avoids collisions                                                                                                                                                                   |
| ----------------------------------------------------- | ------------------------------------------------------------------------------ | --------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The sandbox job                                       | One Cloud Run job execution per running Analysis, several at once, up to hours | The execution's own id                                                      | Every 60 seconds while the execution runs, and once more in its teardown                                                   | Two executions that run at the same time write distinct series, and one execution's exports are a minute apart. A shared, stable `instance` would have several processes writing one series. |
| `themis-convert-worker`, `themis-convert-bulk-worker` | Autoscaled Cloud Run services (`max > 1`)                                      | Process-unique replica ID from `GoogleCloudResourceDetector`                | Buffered by `PeriodicExportingMetricReader` to every 60 seconds ([`themis/telemetry`](../../themis/telemetry/__init__.py)) | Concurrent replicas write to distinct `instance` series so they never collide, and the 60-second buffer prevents rapid back-to-back calls inside one replica from writing within 5 seconds.  |
| Claude Code in GitHub Actions                         | Ephemeral CI runner per job                                                    | `<github.run_id>-<github.run_attempt>` (with `namespace=<github.workflow>`) | Default 60-second periodic export plus `PeriodicExportingMetricReader.onForceFlush` on `process.exit`                      | Two concurrent PR reviews have distinct `run_id` values so their exports never collide.                                                                                                      |

A Cloud Run job sets none of the markers from which the GCP resource detector reads a region and an instance, so the
sandbox job states both itself ([`themis/telemetry/metrics.py`](../../themis/telemetry/metrics.py)).

An `instance` per execution costs series. One execution writes a series for each combination of model, token type, stop
reason and prompt length that it meets, which is a few dozen, and those series stop when the execution ends. A CI run
leaves its series behind in the same way. How such ended series count against the 25,000 ceiling decides how many
executions the counter can take, and that is an [open question](#open-questions). In return the series of one execution
are the spend of one stretch of work on one Analysis, which is what the drill-down in the
[Appendix](#appendix-drill-down-by-execution) reads.

### Querying counters in PromQL

All PromQL expressions for the dashboard, alerts, and daily report are generated by
[`infra/themis_infra/cost_promql.py`](../../infra/themis_infra/cost_promql.py).

Each process writes its own cumulative series, identified by `instance`. PromQL therefore evaluates
`increase(metric[W])` per series first, which handles a series that appears or ends inside the window, and then `sum`s
across `instance`. A short-lived series is the normal case here, because every execution of the sandbox job starts one.
The first point of a new series must count in full, although no earlier point exists to subtract from it. It does on
this backend: a cumulative counter's points carry the time the counter started, so `increase()` measures the first point
against zero at that start time.

### What a counter in a job loses

A counter lives in its process's memory between exports. The convert worker is a service whose instances the platform
stops in order, and a stopping instance exports what its last interval recorded. An execution of the sandbox job also
ends in order in the normal case: the worker's teardown exports once more, so an execution that ran to its end has
exported everything it counted.

An execution that is killed has not. The platform kills an execution that exceeds the job's memory, and it kills one
that is still running when the grace period after a termination signal ends. Neither reaches the teardown. Cloud
Monitoring is then missing:

- Responses that ended after the last periodic export. They were counted in memory and never exported.
- Responses that were still streaming. A response is counted when it ends, so a response cut off by the kill is never
  counted. The design assumes that Anthropic bills the tokens it had produced by then. Its documentation says so only
  for a response that a classifier declines in mid-stream.

Both are bounded. The first is at most one export interval of one Analysis's requests, which is 60 seconds. The second
is at most one response for each conversation that was running. To put a size on it, take a model priced at 50 cents per
million cache-read tokens and 2,500 cents per million output tokens, and a request late in a long run that reads 400,000
prompt tokens from the cache and writes 4,000 output tokens. That request costs 30 cents: 20 for the prompt and 10 for
the output. A coordinating agent that finished two such requests in its last minute and had a third in flight loses up
to 90 cents. The worst case has the coordinating agent and eight sub-agents, the most that run at once, each in that
position: 27 requests, or about $8. Sub-agents start with empty contexts, so their requests are smaller than this, and a
typical loss is under a dollar.

This is accepted, for reasons that add up:

- A killed execution is a failed run of the sandbox job, which pages on its own
  ([`infrastructure.md`](infrastructure.md#alerting)). Each loss is therefore a visible event that can be counted, and a
  job that is killed often is a fault to fix whatever it does to the spend figures.
- The loss makes the monitor read low by an amount inside its stated tolerance. The monitor exists to catch runaway
  spend, and a run that is killed has stopped spending.
- The record of what the Analysis used is kept elsewhere and does not depend on an export
  ([Cost per Analysis](#cost-per-analysis)).

A smaller loss of the same kind can occur at an orderly end. If the teardown's export lands within 5 seconds of the last
periodic export, Cloud Monitoring rejects it, and what the execution counted in those seconds is missing. At teardown
the harness has reported that nothing is running, so those seconds normally hold no response.

A harness that dies while the worker lives costs the counter nothing. The worker has counted every response that it
forwarded, and it ends the execution in order, with the teardown's export.

### Cost per Analysis

The monitor answers what the workspace spends and which producer and model drive it. It cannot say what one Analysis
cost, because it carries no series per Analysis ([Non-goals](#non-goals)). That figure is read from the Analysis's
session storage, which the session store service keeps in Cloud SQL
([`session-store.md`](session-store.md#session-storage)).

The library that runs the loop, Pi Durable, keeps a usage document for each conversation and adds the usage of every
model request to it, including requests that failed or were aborted. An Analysis has one conversation for the
coordinating agent and one for each sub-agent, so the Analysis's usage is the sum of those documents. Suppose the
coordinating agent made 40 requests and three sub-agents made 25 between them. Four documents then hold the tokens of 65
requests, and their sum is what the Analysis used, whichever job executions those requests ran in.

The usage document groups tokens by the model that was requested. Where a fallback model answered, the reply's own
record in the transcript holds the answering model beside that reply's usage. A split by answering model therefore reads
the replies in the transcript, and the documents give the total.

This record is unlike the monitor's counter. It is complete for every response that the harness stored, because the
library commits a reply and its usage to storage together, with no export in between. Two things can be in the counter
and missing here. One is a response whose harness died before the commit. The other is a declined attempt that Anthropic
billed: the library records one usage for each reply, and whether it reads the per-attempt record of a reply that a
fallback model wrote has not been checked. It lasts as long as the Analysis does, and an erasure deletes it with the
transcript ([`data-retention.md`](data-retention.md)), which leaves the monitor's counters untouched. And its dollar
figure has another source: the library's model client, pi-ai, prices each reply from its own catalogue of list prices,
while the monitor uses the Pulumi price table, so the two can show different dollars for the same tokens. pi-ai reads
the same split of the cache writes and prices an hour-long write at twice the input rate, as the Pulumi table does. The
tokens are the record. A reader who needs dollars that agree with the dashboard prices the stored tokens with the Pulumi
table.

Nothing sums session storage across Analyses on a schedule ([Alternatives considered](#alternatives-considered)), and
which caller reads one Analysis's usage is an [open question](#open-questions).

### Identity and failure posture

Each producer authenticates with the narrowest identity that its platform and target API allow:

- **The sandbox job**: Runs as the sandbox job's service account, which holds the grant to write metric points beside
  its grant to write trace spans ([`infra/themis_infra/grants.py`](../../infra/themis_infra/grants.py)). The same
  account reaches Anthropic through a federation rule with the `workspace:inference` scope
  ([`agent-harness.md`](agent-harness.md#model-access)). The monitor adds no Anthropic identity: counting a response
  needs nothing beyond the response.
- **Convert worker (`themis-convert-worker` and `themis-convert-bulk-worker`)**: Both services run as the worker's
  existing Cloud Run service account, which already holds `grants.ServiceTelemetry`.
- **Claude Code in GitHub Actions**: Authenticates to GCP through the repository's GitHub Workload Identity Pool as a
  dedicated CI telemetry service account
  ([`infra/themis_infra/ci_telemetry.py`](../../infra/themis_infra/ci_telemetry.py)). Unlike the Pulumi deploy service
  accounts (which are restricted to specific branches and environments in [`deployment.md`](deployment.md)), the CI
  telemetry service account's WIF binding allows any workflow run in the repository on any ref or trigger event, because
  Claude Code runs on pull requests and issue comments as well as on `main`. Its only project grant is
  `grants.TelemetryWriter` (`roles/monitoring.metricWriter` and `roles/serviceusage.serviceUsageConsumer`; see
  [PR screenshots](pr-screenshots.md) for why we use predefined roles rather than a custom role).
  - *Accepted cost*: Any workflow run on any branch in the repository can impersonate the CI telemetry service account
    and write points to `prometheus.googleapis.com/*` metrics in the project. It cannot read secrets, buckets, or
    artifacts, and cannot modify infrastructure.

Every producer fails open on a telemetry error, so that a monitoring fault never fails the work it measures. In the
sandbox job and the convert worker, the periodic export runs off the request path and logs a Cloud Monitoring error
without raising into the caller, so a run or a conversion continues. In GitHub Actions, the `google-github-actions/auth`
step for telemetry sets `continue-on-error: true`, so a GCP WIF outage skips metric export for that run without failing
the pull request check.

Failing open has a cost that the design does not yet cover. A producer whose exports all fail, for example because its
account lost the metric-writing grant, spends money while its figure reads as zero, and no alert tells that apart from a
quiet workspace. Session storage still holds the agent's usage in that case, which is what a check would compare against
([Open questions](#open-questions)).

The Pulumi program declares one more service account beside these, `themis-cost-exporter`, which no workload runs as and
which holds no grant ([`infra/themis_infra/cost.py`](../../infra/themis_infra/cost.py)). No producer and no surface of
the monitor uses it. It is declared because a stack's state can hold the account under Pulumi's guard against deletion,
and Pulumi refuses any update that would delete a guarded resource. The program declares the account without the guard,
so an update clears the guard in the stack's state and deletes nothing. The declaration can be removed once the state of
every stack holds the account unguarded.

### Operator surfaces: dashboard, alerts, and daily Slack report

#### Dashboard

[`infra/themis_infra/cost_dashboard.py`](../../infra/themis_infra/cost_dashboard.py) provisions a 12-column Cloud
Monitoring mosaic dashboard with four sections (`Workspace`, `Agent`, `Convert worker`, and `CI (Claude Code)`). Each
section has a header and a short text that says what its figures are made from:

```
+-- Workspace ---------------------------------------------------------------------------------------+
| Spend, last 24 h                | Spend, last 7 d                 | Spend, last 30 d               |
|        [scorecard]              |        [scorecard]              |        [scorecard]             |
| Spend per rolling hour, by producer (agent, convert worker, CI)                                    |
+-- Agent -------------------------------------------------------------------------------------------+
| Spend per rolling hour, by model                 | Spend per rolling hour, by execution (top 10)   |
| Tokens per rolling hour, by type                 | Tokens per rolling hour, by model               |
| Tokens per rolling hour, by stop reason                                                            |
+-- Convert worker ----------------------------------------------------------------------------------+
| Tokens per rolling hour, by type                 | Tokens per rolling hour, by model               |
| Spend per rolling hour, by model                 | Tokens per rolling hour, by stop reason         |
+-- CI (Claude Code) --------------------------------------------------------------------------------+
| Tokens per rolling hour, by workflow and type    | Spend per rolling hour, by workflow and model   |
+----------------------------------------------------------------------------------------------------+
```

The scorecards and the workspace chart answer whether total workspace spend is normal and which of the three producers
is driving it. The scorecards read the workspace total, so they include a producer of the request-token counter that the
chart below them does not draw ([One counter, two producers](#one-counter-two-producers)). The dashboard fixes no time
range. A viewer who wants another window than the scorecards' three picks it in the console, and every chart is redrawn
from the series.

The `Agent` section splits the agent's spend by the model that ran each attempt, so a run that fell back to another
model shows, and by execution, so one runaway run stands out from many ordinary ones. Its token charts separate cache
reads from uncached input and output, which is where a prompt-caching fault would first show. Its chart of tokens by
model is where a model without a price row is visible, because the spend charts draw nothing for it.

#### Alerts

[`infra/themis_infra/cost_alerts.py`](../../infra/themis_infra/cost_alerts.py) and
[`infra/themis_infra/cost_report.py`](../../infra/themis_infra/cost_report.py) declare three Cloud Monitoring alert
policies wired to the environment's Slack notification channel:

1. **Spend spike (`themis-cost-spike`)**: Sums trailing workspace spend (`workspace_cents`) across the agent, the
   convert worker, and Claude Code in CI over the stack's configured spike window (`themis:costSpikeWindowMinutes` in
   [`infra/Pulumi.dev.yaml`](../../infra/Pulumi.dev.yaml)). When combined spend exceeds the stack's threshold
   (`themis:costSpikeAlertCents` in [`infra/Pulumi.dev.yaml`](../../infra/Pulumi.dev.yaml)), the policy pages Slack.
1. **Unpriced usage (`themis-cost-unpriced-usage`)**: Fires when `unpriced_request_tokens('7d') > 0`, that is, when
   `themis_anthropic_request_tokens` records positive token usage in the last 7 days under a `model` label not listed in
   [`infra/themis_infra/cost_prices.py`](../../infra/themis_infra/cost_prices.py). It covers both producers of the
   counter. A model upgrade in the convert worker, a model newly offered for Analyses, or a fallback model that answers
   for the first time therefore cannot leave spend off the dashboard and out of the spike alert without a page. The
   alert also fires in two cases for a model priced by prompt length, because no rate card selects the tokens in either.
   In the first case the tokens carry no `prompt_length` label, which happens when a producer that does not write the
   label counted them. The incident then has no `prompt_length` label either. In the second case the tokens carry a
   value that the model has no rate card for, such as a later `over200k`, and the incident carries that value. The price
   table itself has no staleness guard: this alert catches a model ID outside the table, whereas a list price changed by
   Anthropic for an existing model ID goes unnoticed until someone edits the row (accepted because Anthropic ships a new
   model ID at a new price rather than repricing an existing ID, and list price is already an approximation of the
   invoice). The window is seven days so that the incident stays open until a deploy adds the missing row, rather than
   closing an hour after the last unpriced call. Tokens counted without a prompt length stay unpriced whatever is
   deployed later, so an incident for those closes seven days after the last such call.
1. **Morning report job failure (`themis-cost-report-failed`)**: Fires when the latest run of `themis-cost-report`
   failed, and closes when a later run succeeds ([`infrastructure.md`](infrastructure.md#when-an-incident-closes)).
   Because `themis-cost-report` intentionally stays silent on days with zero spend, a missing morning Slack message
   cannot by itself distinguish a quiet day from a crashed job; alerting on its failed runs closes that gap.

#### Morning Slack report

[`infra/themis_infra/cost_report.py`](../../infra/themis_infra/cost_report.py) provisions a Cloud Scheduler job that
triggers the `themis-cost-report` Cloud Run Job
([`themis/services/cost_exporter/report.py`](../../themis/services/cost_exporter/report.py)) every morning
(`08:00 Australia/Sydney`). The job authenticates to Cloud Monitoring via ADC and posts to Slack using a bot token from
Secret Manager (`slack-bot-token`). That token is the one secret the monitor holds, kept on the deployment's secret path
([`deployment.md`](deployment.md)). It uses a bot token rather than an incoming webhook because the chart is a file
upload, which only the Slack Web API can perform.

On each run, `report.py` queries Cloud Monitoring's PromQL HTTP API across the trailing 24 hours: an instant query over
`24h` for total spend by producer (the agent, with its breakdown by model, the convert workers and CI) and a 1-hour step
range query over `24h` for the hourly series. If no counter moved in the prior 24 hours, the job exits cleanly without
posting so idle environments do not clutter Slack. Otherwise, it renders a 24-hour stacked hourly bar chart as a PNG and
uploads the chart and a text breakdown in a single Slack `files.uploadV2` call.

### Trade-offs and limitations

- **A killed execution's last minute**: An execution of the sandbox job that is killed loses the usage it counted since
  its last export ([What a counter in a job loses](#what-a-counter-in-a-job-loses)).
- **A producer that cannot export reads as zero**: Telemetry fails open, and no alert yet separates a producer whose
  exports fail from a quiet one ([Identity and failure posture](#identity-and-failure-posture)).
- **An aborted request is counted without its output**: A response that ends before its last event is counted with its
  prompt and almost none of its output ([Observing each producer](#observing-each-producer)). An interrupt aborts the
  requests that are in flight, so each interrupt leaves up to one response per running conversation counted that way.
- **Hand-maintained pricing**: `cost_prices.py` is edited by hand when a caller starts using a model, and it needs a row
  for every model an Analysis can run on or fall back to. No check at deploy holds the table to a deployment's list of
  models, so a missing row shows only when the unpriced-usage alert fires. Because the price multipliers are embedded in
  query expressions, editing a row reprices historical queries retroactively, and the table has no staleness guard
  against Anthropic changing the list price of an existing model ID. The 100,000-token boundary has no such guard
  either. The counter's code holds it as a constant, and tokens are counted under one side of it for good, so a boundary
  that Anthropic moved would not recount earlier requests.
- **Two price tables**: The dollars in session storage come from pi-ai's catalogue and the dollars on the dashboard from
  `cost_prices.py` ([Cost per Analysis](#cost-per-analysis)). Nothing holds the two to each other.
- **CI exit-flush collision and hard-killed steps**: In GitHub Actions, Claude Code exports periodically every 60
  seconds and flushes a final batch via `onForceFlush` on `process.exit`. The chance that `process.exit` lands within 5
  seconds of the preceding periodic export tick, causing Cloud Monitoring to reject the exit flush and drop the last
  turn's usage, is roughly `5s / interval`: at the default 60-second cadence about 1 run in 12 loses its last turn,
  whereas shortening the interval to 10 seconds would raise that to 1 in 2. In addition, if a runner step is hard-killed
  (`SIGKILL`) on job cancellation, turns since the last 60-second periodic export are not flushed.

## Alternatives considered

### Polling Anthropic's organization usage and cost endpoints

Anthropic's analytics usage and cost endpoints return token and dollar totals for an organization, bucketed on
Anthropic's side. The figures are the biller's own, they need no price table of ours, and a killed process of ours loses
nothing from them. The credential need not be a stored secret either, because a federation rule can mint a short-lived
`org:admin` token. It lost on that credential's reach. Whatever holds it has administrative reach over every workspace
in the organization, and an environment's spend monitor would hold that in order to read the spend of one workspace
([Why Themis does not read Anthropic's billing API](#why-themis-does-not-read-anthropics-billing-api)).

### Running the loop at Anthropic and polling its session records

With the agent loop hosted by Anthropic's Managed Agents, each session carries a cumulative list-price figure that
Anthropic computes, and a scheduled job can list every session of the workspace and export the totals. That figure is
the provider's own, it covers a session whatever happened to our processes, and no price table of ours is involved. It
is not available to this design, because the loop runs in our sandbox job
([`agent-harness.md`](agent-harness.md#alternatives-considered) argues that placement) and no session exists at
Anthropic to list. The polling design also has costs of its own. Listing sessions needs a credential with the
`workspace:developer` scope, which can also create sessions and run models. Polled totals are gauges, which need a
differencing query with a staleness window and an alert on a silent poller. And a hosted session adds a runtime charge
per session-hour to the tokens.

### Summing session storage on a schedule

Session storage holds every response's usage exactly, so a scheduled job could sum it across Analyses and export the
totals, and nothing would be lost when an execution is killed. We rejected it because of what the job would be. The
session store scopes every call to the one Analysis that the caller's session token names
([`session-store.md`](session-store.md#who-may-call)), so a job that reads every Analysis is a new kind of caller with
reach into every transcript. Its totals would be gauges that step down when an erasure deletes an Analysis, which needs
the differencing and freshness machinery that counters avoid. And it would report spend minutes late, where a counter in
the job reports it within an export interval. The in-process counter gives up exactness on a kill, and the monitor does
not need that exactness.

### A separate metric for the agent's tokens

A second metric name would separate agent spend from conversion spend without relying on the `job` label. We rejected it
because the measurement is the same, and a second name duplicates the vocabulary, the price queries and the
unpriced-usage alert ([One counter, two producers](#one-counter-two-producers)).

### Pricing Claude Code from its token counter

We considered ignoring `claude_code.cost.usage` and pricing every producer from its token series via `cost_prices.py`.
`claude_code.token.usage` aggregates across turns without recording each turn's prompt length, whereas
`claude_code.cost.usage` prices each turn accurately before summing.

### Pricing a model with two list prices at one of them

We considered giving Claude Haiku 5.5 a single row, like every other model, at either its lower or its higher list
price. That needs no `prompt_length` label on the counter. We rejected it because the error is five-fold, and a caller
can sit on both sides of the boundary. One that sends a whole paper in one request crosses 100,000 tokens on a long
paper and stays under it on a short one, so a large share of its tokens falls on each side. At the lower price the spend
spike alert would see a fifth of the cost of the long requests. At the higher price the dashboard would show five times
the cost of the short ones.

### Writing the price table as a runtime metric series

We considered having a job write the per-model price table as a gauge series on a schedule and joining it to token
series in PromQL, which would record the rate in force at each point in time. We rejected it because it turns a static
constant into a runtime write and couples every dollar figure on the dashboard and alerts to that job being alive.

### Log-based metrics for the convert worker

We considered having the convert worker emit one structured log line per conversion and configuring Cloud Monitoring to
extract a log-based counter metric from it, avoiding a metric client in the worker and doubling as an audit trail. We
rejected it because log-based metrics are bespoke to Cloud Monitoring, produce a delta metric rather than a cumulative
counter, add roughly ten minutes of ingestion lag on top of the alert window, and turn a log line's field layout into a
monitoring contract.

### Parsing Claude Code's execution file in a CI post-step

`anthropics/claude-code-action` writes a structured JSON output file (`execution_file`) at the end of a run containing
the run's exact total token usage and USD cost. A workflow post-step could parse that file and emit a single OTLP point
after Claude Code exits, avoiding any `<5s` collision between a periodic export tick and the exit flush. We keep this
approach in reserve as a fallback because it requires maintaining a custom CI script coupled to the action's execution
file format, whereas Claude Code's built-in OpenTelemetry exporter works out of the box with zero custom emitter code.

### Routing CI telemetry through a self-hosted OTLP collector

We considered running an OpenTelemetry Collector on Cloud Run for GitHub Actions workflows to push OTLP metrics to. That
would add an internet-facing Cloud Run service and its own authentication layer for work that Google Cloud's native OTLP
ingestion endpoint (`https://telemetry.googleapis.com:443`) performs directly from the GitHub runner using a
WIF-federated service account with `roles/monitoring.metricWriter`.

### Sending the daily report from a Cloud Monitoring notification channel

Cloud Monitoring alert policies only fire when a threshold is crossed and cannot attach a rendered 24-hour PNG chart or
format a multi-query producer breakdown. Running a lightweight daily Cloud Run Job (`themis-cost-report`) keeps the
query logic, chart rendering, and Slack upload testable in Python.

## Open questions

- **How ended series count against the cardinality ceiling**: Each execution of the sandbox job leaves a few dozen
  series of the counter behind. If Cloud Monitoring counts ended series against the 25,000 ceiling for as long as it
  keeps them, a deployment that starts twenty executions a day reaches the ceiling within weeks. This has to be measured
  on dev before prod depends on the counter. If ended series do count, the counter has to be written by a process with a
  bounded number of instances instead of by each execution.
- **Detecting a producer that spends without exporting**: A check that compares the sandbox job's finished executions
  with the growth of its counter, or the counter with session storage, would catch a job whose exports all fail. Neither
  is designed.
- **A check at deploy that every offered model has a price row**: The Pulumi program reads a deployment's list of models
  when it deploys the stack, so it could refuse a list with a model that has no row. Such a check would not cover the
  fallback models, which come from the library's catalogue and not from the list, and its error must not quote the id,
  because the list is confidential. Until it is decided, the unpriced-usage alert is the only guard, and it fires after
  the first tokens of the model are counted.
- **What Anthropic bills for an aborted request**: The counter records almost no output for a response that the harness
  aborted. Whether Anthropic bills the output it had produced by then is not documented, so the size of that gap is
  unknown.
- **Which caller reads an Analysis's usage**: The session store admits the sandbox worker, the web tier and the
  dispatcher ([`session-store.md`](session-store.md#who-may-call)). Of these the web tier is the one that reads a
  transcript for display, and its read does not include the usage documents. Until a reader exists, the per-Analysis
  figure is in storage and has no surface.
- **Claude Code exit-flush tail loss in CI**: How often `onForceFlush` on `process.exit` falls within 5 seconds of the
  prior 60-second periodic export tick in practice is measured by comparing exported `claude_code_cost_usage_USD_total`
  series against workflow runs' `execution_file` totals. If tail loss is material, we will switch the CI workflows to
  the execution-file post-step fallback described in
  [Alternatives considered](#parsing-claude-codes-execution-file-in-a-ci-post-step).
- **Alert thresholds and evaluation windows**: The spike threshold and spike window (`themis:costSpikeAlertCents` and
  `themis:costSpikeWindowMinutes` in [`infra/Pulumi.dev.yaml`](../../infra/Pulumi.dev.yaml)) are operational tuning
  parameters refined as live workspace traffic baselines settle.

## Appendix: drill-down by execution

When the dashboard or the `themis-cost-spike` alert shows a spike in the `Agent` section, an operator finds the
executions behind it from the counter itself, because each execution of the sandbox job writes its own series. This
query lists the ten executions that used the most tokens in the last day:

```promql
topk(10, sum by (instance) (increase(themis_anthropic_request_tokens{job="themis-sandbox"}[24h])))
```

The `instance` value is the execution's id. The execution's page in the Cloud Run console links to its log and its
trace, and both carry the session id of the Analysis it ran for. What that Analysis used in total, across all its
executions, is in its session storage ([Cost per Analysis](#cost-per-analysis)).
