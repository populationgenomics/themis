# Design: deployment

**Related:** [`infrastructure.md`](infrastructure.md) (the environments, what differs between their stacks, and the
cloud topology a deploy produces); [`access-control.md`](access-control.md) (the ACL, the operator account `themis-clu`
and the group that may act as it); [`migrations.md`](migrations.md) (the forward-only schema runner and its ledger
check); [`review-policy.md`](review-policy.md) (who merges what, which decides what reaches `prod`);
[`cost-monitoring.md`](cost-monitoring.md) (the spend metrics the CI telemetry account writes next to);
[`../runbooks/fresh-environment.md`](../runbooks/fresh-environment.md) (the commands of a first bring-up);
[`../runbooks/claude-api-wif.md`](../runbooks/claude-api-wif.md) (the Anthropic-side identities of each environment).

## Overview

Themis runs three environments, `dev`, `demo` and `prod`. Each is its own GCP project and its own Pulumi stack, and all
three are built from one Pulumi program in [`infra/`](../../infra/). They are used very differently. `dev` is the team's
shared environment, and operators often deploy unreviewed branches to it to try work in progress. `demo` is where Themis
is presented to an audience and tried by people from outside the team, so it has to stay as its presenters left it.
`prod` is meant for research data and runs only reviewed code. This doc decides how code reaches each of them, which
runs are able to make that happen, and how a change to a stack is reviewed before it applies.

The difference in use decides the triggers. Deploying `dev` on every merge would overwrite whatever a teammate is
trying, so `dev` deploys only when an operator asks for it. `demo` deploys on request too, for a reason of its own: a
deploy in the middle of a presentation is what the environment exists to avoid, so an operator picks the commit and the
moment. `prod` deploys every merge to `main`. It waits for the tests of the merged commit, because two pull requests
that each pass on their own can still combine into a broken `main`. Because `dev` usually runs branch code, it cannot
serve as a staging step for `prod` (§"One program for every environment"), so each environment builds its images from
the commit it deploys.

A deploy runs as a service account that can grant itself any role in its project, so this doc has to decide which GitHub
Actions runs can obtain that account. A run obtains cloud credentials by presenting a token that GitHub signs, and the
token states facts about the run, among them the workflow file that started it and the branch that file was read from.
The realistic threat is a compromised third-party action or package running inside some CI job, because any step of a
job that may request credentials can request them for GCP. Binding the deploy account to the branch `main` would admit
every job that runs there, including jobs that never deploy. So each deploy account admits only the deploy workflow file
read from a branch that deploys that environment.

Infrastructure changes are reviewed on their pull request, which carries a `pulumi preview` against each stack. That
preview runs as a separate read-only account. The account can still decrypt the stack's secrets, because Pulumi decrypts
on every operation. We accept that in every environment on the condition that every collaborator with write access is
trusted with `prod`'s research data, and a separate secrets stack is the remedy if that condition stops holding.
Previews are not a required check, so checks that need no cloud access run the program against every stack file and
reject any stack other than `dev`'s that turns on a setting only `dev` may have.

The rest of the doc is the machinery that makes those decisions hold: how IAM grants are written so that review sees
what an identity can do, where state and secrets live given that every tracked file is mirrored to a public repository,
and how a fresh environment is brought up for the first time.

## Background

### The public mirror

Every tracked file on `main` is copied to a public repository. That rules out plaintext secrets, service-account keys
and long-lived credentials anywhere in tracked files. It does not rule out cloud resource identifiers, such as a project
id or a service account's email, or Cloud KMS ciphertext. Knowing either gives an outsider nothing, because using them
requires GCP IAM permissions that only members of the projects hold. Workflow runs, their logs and pull request comments
stay in the private repository.

### One program for every environment

The Pulumi program in [`infra/__main__.py`](../../infra/__main__.py) is the same for every environment. Each environment
has a stack file that gives it its own values: its project, its hostname, its Anthropic identifiers, and the settings in
which the environments differ ([`infrastructure.md`](infrastructure.md) owns those settings).

The obvious way to test a change before `prod` is to run it on `dev` first and treat `dev` as staging. That breaks on
where `dev`'s code comes from. An operator deploys a branch to `dev` to demonstrate it, and that branch carries its own
copy of the infrastructure program and its own migrations. `dev`'s database schema can therefore drift from the one
`main` describes. The image that ran on `dev` was usually built from a branch commit that `main` never received, and a
`main` commit usually never ran on `dev` at all. A green deploy to `dev` says little about what deploying `main` to
`prod` will do, so `prod`'s assurance has to come from checks that run against `main` itself.

`demo` is no staging step either, for the opposite reason. It normally runs a commit that `main` already holds and that
`prod` has already deployed, so it trails `prod` and tests nothing ahead of it.

### How a workflow obtains cloud credentials

No GitHub workflow holds a stored cloud credential. A job that is allowed to request one can ask GitHub for an OIDC
token, a short-lived document that GitHub signs. The token lists facts about the run as claims. A `prod` deploy's token
would carry, among others:

```
repository:    populationgenomics/themis-internal
event_name:    push
ref:           refs/heads/main     (the branch the run is on)
workflow_ref:  populationgenomics/themis-internal/.github/workflows/deploy.yml@refs/heads/main
                                   (the workflow file that started the run, and the branch it was read from)
```

GCP's Workload Identity Federation (WIF) exchanges that token for GCP credentials. Each environment has an identity pool
that trusts tokens from this repository and maps their claims to attributes. Each service account then names the
attribute values that may act as it. This doc calls the result a binding.

A run's `ref` is not only the branch of a push. A run that is scheduled, dispatched by hand, started by another
workflow's completion (`workflow_run`), or started by a pull request against `main` in the context of the base branch
(`pull_request_target`) carries `refs/heads/main` as well. Every workflow that runs on `main` in any of those ways
receives a token with that ref.

### What exists before Pulumi runs

Pulumi needs some things to exist before it first runs: the bucket that holds its state, the KMS key that encrypts the
stack's secrets, and the identity pool and service accounts that CI authenticates as.
[`infra/bootstrap/bootstrap.sh`](../../infra/bootstrap/bootstrap.sh) creates them, run once per environment by an
operator with Owner on the project. Everything else is the Pulumi program.

## Non-goals

- The environments themselves, what differs between their stacks, the cloud topology, audit logging and alerting. These
  are in [`infrastructure.md`](infrastructure.md).
- The command-by-command procedure of a first bring-up, which is
  [`../runbooks/fresh-environment.md`](../runbooks/fresh-environment.md).

## Design

### Deploy triggers

The deploy is one workflow file that carries every environment's triggers. The trigger decides a run's environment, and
the environment decides the stack, the state bucket, the identity pool, the deploy account, the image registry and the
concurrency group, so no step names a project directly.

```
dev, demo                                          prod
─────────                                          ────
operator pushes a commit to deployed/dev  ─┐       merge to main (push) ──────┐
  (for demo, to deployed/demo)             │       operator dispatches on main ┤
operator dispatches deploy on main,        │                                  ├─► lint, tests, web, harness, storage
  naming the environment ──────────────────┤                                  │   package and schema checks on that
                                           │                                  │   same commit (all must pass)
                                           └──────────────┬───────────────────┘
                                                          ▼
                       1. check the migration ledger against the tree
                       2. build images from the commit, push to this environment's registry
                       3. pulumi up (its plan is printed in the log before it applies)
                       4. apply pending migrations
```

#### `dev` deploys on request

The obvious trigger is to deploy on every merge to `main`. That breaks for `dev`, because the team shares it and it
often runs an unreviewed branch. Merging an unrelated pull request would overwrite what a teammate is trying, without
warning. So `dev` has two explicit triggers, and a merge is neither.

- An operator force-pushes a commit to the `deployed/dev` branch. Because the push is what triggers the deploy,
  `deployed/dev` always names what is live in `dev`, and the running revision's image tag matches that commit.
- An operator dispatches the workflow on `main` to deploy reviewed code without moving a branch.

#### `demo` deploys on request, at a commit its operator chooses

`demo` runs reviewed code, so the trigger that suits `prod` looks right for it: deploy every merge. It breaks on what
`demo` is for. A merge that lands during a presentation would roll the services under the presenter, and one that lands
the evening before would change what they rehearsed. A person from outside the team who was shown a feature on Monday
would find another interface on Tuesday. `demo` needs somebody to decide when it changes.

So `demo` has `dev`'s two triggers, with a branch of its own. An operator force-pushes a commit to `deployed/demo`, or
dispatches the workflow on `main` and names `demo`. The two differ in which commit they deploy. A dispatch deploys the
head of `main` at that moment. The branch can name any commit, so an operator can deploy the commit that `prod` ran
without trouble last week even though `main` has moved on since.

The operator normally points `deployed/demo` at a commit of `main`. Nothing checks that: the branch accepts whatever
commit an admin pushes, as `deployed/dev` does, and `demo`'s deploy runs none of the checks that `prod`'s runs. An
unreviewed branch pushed there would deploy. Whether the workflow should refuse such a commit is an open question
([Open questions](#open-questions)).

Pointing the branch back at an older commit restores that commit's program and images, but not its schema. The database
keeps every migration that a later deploy applied, and the ledger check lets the older tree pass
([`migrations.md`](migrations.md#checking-the-ledger-against-the-tree)), so the older services then run against a schema
that is ahead of them. A migration only adds to the schema, so this usually works, but nothing tests it.

#### `prod` deploys every merge, after its tests

For `prod` the obvious trigger is the right one: a deploy on every push to `main`, plus a dispatch on `main` to
redeploy. Nobody tries unreviewed work on `prod`, and an environment that lags `main` until someone remembers to deploy
hides which change broke it.

The trigger alone is not enough, because `main`'s required checks are not strict. GitHub does not require a pull request
to be tested against the latest `main` before it merges, so two pull requests can each pass and still combine into a
broken `main`. Suppose pull request A renames a function and updates every caller, while pull request B, opened before A
merged, adds a new call to the old name. Each passes its tests on its own base. Once both merge, `main` no longer
builds. A conflict between migrations has a check of its own: if both pull requests had added a migration numbered
`0013`, the ledger check would refuse the tree ([`migrations.md`](migrations.md#checking-the-ledger-against-the-tree)).
A conflict in the code has no such check, and an ungated deploy would roll out the broken images before anyone saw the
failing tests.

GitHub can also stop the broken `main` from forming at all. Its branch rule "require branches to be up to date" makes
every pull request re-run its checks against the latest `main` before it may merge. It is available on the Team plan,
but each merge then sends every other open pull request back through CI, which serialises merges, and an admin's bypass
merge skips the rule anyway. A merge queue tests each pull request against the queue ahead of it without that churn, but
it needs the Enterprise plan for a private repository. Neither guards the deploy itself.

So `prod`'s deploy tests the commit it is about to deploy. It calls the lint and test workflows, the workflows of the
web app, the harness and the storage package, and the two schema workflows, as reusable workflows on that commit
([`deploy.yml`](../../.github/workflows/deploy.yml)). Its deploy job depends on all of them. A broken `main` then fails
before anything reaches `prod`, and stays undeployed until a fix merges. The cost is that those checks run twice on
every merge, once on their own and once inside the deploy. The standalone runs stay, because they report the status of
every `main` commit, including ones whose deploy was replaced by a later merge.

Deploys of one environment run one at a time. While a `prod` deploy runs, GitHub keeps at most one more queued, and a
newer merge replaces it. That loses nothing, because every deploy applies the whole of `main` at its commit, including
the migrations of any merge it skipped over.

#### The order inside a deploy

Every deploy first checks the database's migration ledger against the repository tree. It then builds and pushes the
images, updates the stack, and applies pending migrations. One image needs a step before its build: the deploy copies
the SpliceAI2 model's weights out of the resources bucket and checks them
([One image carries model weights](#one-image-carries-model-weights)).

No step of a deploy calls Anthropic. The agent's definition is its system text, its tool declarations and its skills,
and all of it is files in the sandbox job's image ([`agent-runtime.md`](agent-runtime.md)). So the definition is built
from the deployed commit like every other image, and it reaches the environment in the stack update. The build of that
image is also told which commit it is built from, because each session records the commit of the image it ran in
([`agent-runtime.md`](agent-runtime.md#a-run-reads-the-definition-of-the-image-it-runs-in)).

That placement settles one of two ways in which a skill could meet a build it was not written for. A skill imports
scoring modules that ship in the guest's root file system, such as `themis.svcv4.frequency`. The skills and that file
system are parts of one image, so an execution of the sandbox job always runs skills and modules from the same commit.

The other way remains. A skill also calls backend rpcs by name, such as `Splice.PredictSpliceAi2`, and the services are
revisions of their own. An execution of the job keeps the image it started with, and an execution can run for hours.
After a deploy, the executions that were already running therefore call the new services with the previous skills, until
each of them ends. Adding an rpc is safe in one deploy, because the previous skills never call it. Renaming or removing
one takes two deploys: the first serves both names and moves the skills to the new name, and the second removes the old
name once no execution from before the first deploy is still running.

An Analysis outlives its executions, so a long-lived Analysis meets a deploy as well. Its next execution runs the new
image, with the new system text and skills, and continues the stored conversation under them.

#### Costs of the `dev` triggers

- `main` and `dev` drift apart until someone deploys. Migrations merged to `main` stay pending on `dev` until the next
  deploy, which is safe because the migration runner is forward-only and idempotent.
- Deployers share one `dev` stack and overwrite each other. Runs are serialised, so two deploys never interleave, but
  the second still replaces the first.
- Deploying a branch also applies that branch's infrastructure program, so an unreviewed infrastructure change reaches
  the stack. A broken one can wedge it. For example, a branch whose change leaves two resources in the state under one
  name makes every later `pulumi up` fail, whichever commit it deploys, until an operator repairs the state by exporting
  it, removing the duplicate and importing it again.
- A branch deploy applies its migrations to `dev`'s database for good. Redeploying a good commit restores the stack and
  the images but not the schema. The ledger also keeps the branch's migration number, and if another branch later uses
  that number for a different migration, the ledger check blocks deploys until the two agree
  ([`migrations.md`](migrations.md#recovering-from-a-ledger-mismatch)).

### Images are rebuilt for each environment

The obvious way to give `prod` tested images is to promote them: copy the image that ran on `dev` into `prod`'s
registry, so that `prod` runs exactly the bytes that were exercised. That breaks for the reason §"One program for every
environment" gives: a `main` commit usually has no `dev` image, and where one exists, it was exercised against a stack
whose program and schema may differ from `main`'s. Making promotion work would need every `main` commit built and pushed
into `dev`'s registry, and an identity that reaches both projects' registries, which would join the two environments at
their most privileged point.

So each environment builds its images from the commit it deploys, into its own registry. The cost is that two builds of
one commit are not byte-identical. Base images are pinned by digest, so they match, but the sandbox worker's image
installs operating-system packages without pinning their versions, so a rebuild can pick up a newer package.

Every image is built with the repository root as its context ([`.github/images.json`](../../.github/images.json) lists
them). The Python images install from the one Python lockfile. The TypeScript code is one Bun workspace at the
repository root, whose members are the web app, the harness and the storage package that both use, and it has one
lockfile as well. The web app's image and the sandbox worker's image, which builds the harness, each install from that
lockfile and copy only the members they build, so the harness and the web tier run the same version of the storage
package and of every dependency they share.

The deploy is also the only place where an image is built. No workflow builds the images of a pull request, or of a
`main` commit that does not deploy. Before the merge, three checks stand in for what a build would show. One test walks
each image's entry point and fails where a module that it imports, the repository's own or a third party's, is missing
from the image as its Dockerfile assembles it ([`tests/test_image_contents.py`](../../tests/test_image_contents.py)).
That test follows Python imports, so it covers neither the web app's image nor the harness inside the worker's image. A
second test holds the list of images to the Dockerfiles in the tree and to the image settings that the program reads
([`tests/test_images_manifest.py`](../../tests/test_images_manifest.py)). The third is for the harness, which the
worker's image holds as one compiled executable in a root file system of its own: the harness's workflow compiles that
executable as the image's build does and starts it far enough to load everything it embeds
([`harness.yml`](../../.github/workflows/harness.yml)). What only a real build shows, such as an instruction that fails
or a base image that is gone, shows at the deploy. The deploy builds every image before it updates the stack, so a
failed build stops it with nothing rolled out. For `prod` that happens after the merge, and the repair is another merge.

#### One image carries model weights

The image of the SpliceAI2 model service is the one image that holds something from outside the commit: the model's two
checkpoint files, each a little over 100 MB.

The obvious way to give a service a large file is to let each instance read it from the bucket when it starts. The image
would then hold nothing from outside the commit, and the model service's account may read the resources bucket anyway
([`security.md`](security.md#one-service-runs-outside-australia)). It loses because every cold start would first read
both files from another region. What an instance runs would also depend on what the bucket holds at that moment, whereas
an image fixes the weights together with the code, so a rollback to an earlier revision brings its weights back too. So
the weights are part of the image.

The Dockerfile does not fetch them itself, because a fetch inside the build would put a bucket's name and the handling
of a credential into the Dockerfile. The deploy fetches them. Its job is signed in as the deploy account before it
builds, so it copies the two objects from the environment's resources bucket into a directory of the runner and compares
each with the SHA-256 that the reference manifest pins
([`reference-data.md`](reference-data.md#the-models-weights-are-placed-by-hand)). The build receives that directory as a
named build context, and the last stage of the Dockerfile copies the weights out of it. A build that lacks the context
fails at that stage, so an image without weights cannot be pushed.

The weights are placed in each environment's bucket by a person, so a deploy to an environment that lacks them fails at
the digest check. That check runs before any image is pushed and before `pulumi up`, so such a deploy changes nothing.

The image is also the one image that runs in another region than its registry. Each environment has one registry, in
`australia-southeast1`, and the model service runs in `asia-southeast1`. A second registry beside the service is the
obvious arrangement, and Cloud Run makes it unnecessary: "Cloud Run imports the container image. Cloud Run keeps this
copy while a serving revision uses it, so new Cloud Run instances start without pulling the image from your container
repository" ([Deploying container images](https://docs.cloud.google.com/run/docs/deploying)). The image therefore
crosses regions once for each deploy, and never when an instance starts. Every deploy builds every image under the tag
of its commit, so every deploy makes a new revision of the model service and one such import, also where nothing of the
model changed. A second registry would need its own permissions, build cache and deploy steps to save that one transfer.
The cost of the single registry falls on the deploy. The image is several gigabytes, because PyTorch brings the GPU
libraries, and how long Cloud Run takes to import it into the other region has not been measured. A regional repository
in one region serves a deploy in another, which Google does not document for this case: dev's model service in
`asia-southeast1` runs the image from the registry in `australia-southeast1`.

### Who may obtain the deploy account

Each environment has a deploy account, `themis-deploy`, which every deploy runs as. It holds the role that administers
the project's IAM policy, so it could grant itself any role. Whoever can act as it in effect owns the project, and in
`prod` the research data in it. The program never uses that reach to raise its own roles. A custom IAM role, which the
deploy account has no permission to create, is created by an operator with Owner instead: the sandbox job's role during
the first bring-up, and the preview account's lookup role by `bootstrap.sh`.

#### The threat

The binding does not guard against collaborators. They are trusted, and a maintainer is an Owner of the projects anyway,
so no rule in CI could constrain one, compromised or not. The realistic threat is code that runs inside a CI job without
anyone having reviewed it: a third-party action, or a package that a job installs, whose publisher has been compromised.
In 2025 the widely used `tj-actions/changed-files` action was taken over in this way, and its altered release dumped CI
secrets from the runs of thousands of repositories.

Every step of a job runs with that job's permissions. If the job may request tokens, any of its steps can request one
for any audience, GCP's included, and present it to every account whose binding admits the job. So the question this
section answers is which jobs' code can act as the deploy account.

#### Binding to the deploy workflow

The obvious binding is by branch: the account admits any token whose `ref` is `refs/heads/main`, and for `dev` also
`refs/heads/deployed/dev`. That keeps out pull requests and pushed feature branches. But every workflow that runs on
`main` carries that ref (§"How a workflow obtains cloud credentials"). In this repository that admits, besides the
deploy, the job that copies `main` to the public mirror and the scheduled job that tends the docs. Neither needs the
deploy account, yet every action and package either of them pulls in could take it.

So each deploy account binds to the token's `workflow_ref` claim instead, which names the workflow file that started the
run and the branch it was read from. `prod`'s deploy account admits the deploy workflow read from `main`, such as
`populationgenomics/themis-internal/.github/workflows/deploy.yml@refs/heads/main`, and nothing else. `dev`'s admits that
value and the same file read from `deployed/dev`, and `demo`'s admits that value and the same file read from
`deployed/demo`. So a branch pushed to `deployed/dev` cannot deploy to `demo`, although one workflow file serves both.
The mirror and docs jobs start from other files and are refused. A feature branch's copy of the deploy workflow names
its own branch and is refused too, and so is a workflow that calls the deploy workflow as a reusable one, because the
claim names the file that started the run, which is the caller's.

A re-run of an earlier deploy run keeps that run's commit and claims, so the binding admits it, and it deploys that
commit again. Re-running takes write access, which §"The threat" trusts, so the deploy does not refuse it. The cost is
that a mis-click on an old run in the Actions list rolls the environment's program and images back to that commit. The
migration ledger check does not stop it: a migration that a later deploy applied stays applied, the check lets a tree
that lacks it pass ([`migrations.md`](migrations.md#checking-the-ledger-against-the-tree)), and the older services then
run against the newer schema.

One workflow file deploys every environment. That is safe, because the copy on `main` is reviewed code, and it alone
decides which environment a run on `main` deploys. A copy on a `deployed/*` branch can name any environment, but only
the account of that branch's own environment admits it. Inside a deploy run, the jobs that run the test suites get no
permission to request tokens, so the deploy job is the only one that can. The binding value contains an `@`, which the
implementation confirms GCP accepts by exchanging a real token.

Moving `dev`'s account from the branch binding to this one is additive: the new member joins the old ones, and the old
ones go once a deploy has succeeded under the new.

The binding leaves one path open. The deploy job's own actions and packages can still act as the account, because the
job needs them to deploy. Packages wait out the repository's seven-day release-age gate before a lockfile can take them.
Actions are pinned to moving major tags, such as `@v3`, which their publisher can point at a new commit at any time, so
a compromised action reaches the deploy job on its next run. That exposure is accepted. The preview account carries a
larger one of the same kind (§"Previews against every stack"), so hardening the deploy binding further would buy little.

#### Protecting the deploying branches

The bindings admit the deploy workflow as read from `main` and from the `deployed/*` branches, so each of those branches
must be write-protected in GitHub. `main` requires a pull request. `deployed/*` is covered by a ruleset that restricts
creating, updating and deleting those branches, and whose bypass list holds only the repository-admin role. Naming a
role rather than people keeps the list of deployers out of tracked files, and expresses "admins only" even though
GitHub's token carries no claim about the actor's role. Organisation owners inherit the admin role. Gating them would
buy nothing, since they can rewrite the repository and its rulesets anyway. What the ruleset keeps to admins is pushing
unreviewed code to the shared environment, and deciding what `demo` runs and when. That is a guard on what reaches `dev`
and `demo`, not a judgement that collaborators with write access are untrusted: the preview account rests on trusting
every one of them (§"Previews against every stack").

The order of enabling an ad-hoc branch matters. If `deployed/dev` is admitted by the binding before the ruleset covers
it, any collaborator with write access can push that branch and become the deploy account in the meantime. The same
holds for `deployed/demo`, which the same ruleset covers. A ruleset that restricts creation also does nothing for a
branch that already exists, so no `deployed/*` branch may exist before the ruleset does.
[`../runbooks/fresh-environment.md`](../runbooks/fresh-environment.md) orders those steps. `prod` has no ad-hoc branch,
and its binding admits the deploy workflow on `main` alone.

#### The other CI accounts

The deploy account is one of the accounts that CI runs take in each project, each through its own binding:

| Account               | Who may obtain it                                                    | What it can do                                                                                      |
| :-------------------- | :------------------------------------------------------------------- | :-------------------------------------------------------------------------------------------------- |
| `themis-deploy`       | the deploy workflow, read from a branch that deploys the environment | everything a deploy does: change the stack, read and write state, decrypt secrets                   |
| `themis-preview`      | the preview workflow, whatever triggers it                           | read the stack's state, decrypt its secrets, and make the program's lookups; change nothing         |
| `themis-ci-telemetry` | any run of the repository, in a stack that opts in                   | write metric points and list the project's time series ([`cost-monitoring.md`](cost-monitoring.md)) |

None of these accounts is an Anthropic identity. No Anthropic federation rule names the deploy account, and the deploy
holds no Anthropic key, because nothing of the agent is kept at Anthropic for a deploy to update. The accounts that are
federated into an environment's Anthropic workspace are runtime accounts: the sandbox job's and the convert worker's
([`../runbooks/claude-api-wif.md`](../runbooks/claude-api-wif.md)). The deploy account reaches Anthropic only as it
reaches everything else in its project, by being able to run a workload as one of those accounts.

### Previews against every stack

Every pull request that is ready for review gets a `pulumi preview` against each stack, each posted as a comment. A
preview shows what the pull request's version of the program would change in that stack: which resources it would
create, replace or delete. For `prod` it is the only point at which a person sees an infrastructure change before it
applies, because merging deploys it. `prod`'s state can still move between a pull request's preview and its deploy, when
another pull request merges first. The previews of `dev` and `demo` compare against whatever those stacks last deployed,
so each also shows the changes of every merge since then.

Each preview runs as its stack's preview account. The obvious binding admits any run that a pull request starts, and it
admits too much for the same reason binding the deploy account to a branch did: the review and follow-up workflows also
run on pull requests, with third-party actions and an agent reading the pull request's content, and none of them needs
to decrypt a stack. So the preview account admits only the preview workflow file, whatever triggers it. A pull request's
token names the workflow file followed by the pull request's own merge ref, so the identity pool maps the file name
without its ref, and the binding matches that. The binding does not also require a pull request. Giving the preview
workflow another trigger takes write access, and anyone with write access can already reach the account by opening a
pull request, which is the path the condition below accepts. The account reads the stack's state from its bucket and
decrypts with the stack's KMS key. While the program runs, it also makes a few lookups: the project's number, the image
each service and each job is running now, and the KMS key ring. The obvious grant for those lookups is `roles/viewer` on
the project. It reads far more, including the project's logs, and with them the log of calls to upstream evidence
services, whose entries carry the variants being looked up. So the account holds a custom role with only the permissions
of those lookups, which `bootstrap.sh` creates.

Decrypt cannot be narrowed in the same way. Pulumi's KMS secrets provider decrypts the stack's data key on every
operation, preview included, so a preview without decrypt fails outright instead of showing a partial plan. A pull
request also runs its own copy of the preview workflow and its own lockfile, so any code that runs in its preview job
can decrypt the stack's secrets. That code could come from a malicious release of a dependency the pull request bumps,
the threat §"Who may obtain the deploy account" describes. It would reach every encrypted value in the stack: the
sign-in client's secret, the Slack app's bot token, the literature APIs' keys and the list of model ids.

We accept that in every environment on one condition: the repository is private, forking is disabled, and every
collaborator with write access is trusted with `prod`'s research data. The dependency release-age gate narrows the
dependency path without closing it. This is a larger exposure than the one the deploy binding leaves open: the deploy
account reaches more, but only the deploy workflow's own actions and packages can act as it, while any pull request's
copy of the preview workflow, with the dependencies that pull request bumps, can act as the preview account. The preview
account is the one `prod` credential that any pull request can obtain. If the condition stops holding, for example once
collaborators join who have no reason to reach `prod`, the remedy is a separate secrets stack (§"Alternatives
considered").

Previews are skipped for drafts and are not a required check, so they cannot be what keeps a broken `prod` config out of
`main`. Checks that need no cloud access do that instead. The test that runs the program under Pulumi's mocks, which
already enforces the rule on IAM grants below, runs once for each stack file, so a key missing from any stack's file
fails the pull request. A second check reads every stack file but `dev`'s and fails if one turns on a setting that only
`dev` may have: the public bucket for PR screenshots ([`pr-screenshots.md`](pr-screenshots.md#a-stack-opts-in)), the
operator's ability to derive session bearers, or the CI telemetry account (§"What only `dev`'s stack turns on"). Both
checks cover whichever stack files exist, so they start covering an environment on the pull request that commits its
file.

### What only `dev`'s stack turns on

Some per-stack switches exist because `dev` needs something that no other environment may have.

The CI telemetry account is the identity the Claude Code workflows write their token usage to Cloud Monitoring as. Any
run of the repository may obtain it, whatever its branch or event, and all its writers report to `dev`. In `prod` the
account would serve no workflow, and any pull request could use it to write `prod` metrics, including the spend metrics
that `prod`'s alerts read. The same holds for `demo`. So the account exists only in a stack that opts in, and `dev`'s is
the only one that does.

`themis-clu` is the operator account used to call a deployed service by hand
([`access-control.md`](access-control.md#programmatic-callers) owns who may act as it). In `dev` it may also derive the
bearer token of any live session, which lets an operator act as that session while debugging. That reach is acceptable
over the team's own sessions on synthetic cases and not over research data, so it is a per-stack switch, off in `prod`.
`demo` keeps it off as well. Its cases are public or synthetic, but its sessions belong to people outside the team, and
a defect seen there can be reproduced in `dev`, where the switch is on.

The public bucket for PR screenshots belongs to code review, which happens against `dev`
([`pr-screenshots.md`](pr-screenshots.md#a-stack-opts-in)).

### Capability-based IAM grants

The obvious way to write IAM in Pulumi is to create IAM binding resources directly in each service's module. That makes
review error-prone, because a binding says which role a principal holds on a resource, such as
`roles/cloudkms.signerVerifier` on a KMS key. What that role lets the holder do in the system ("can act as any live
session against every service that is scoped to sessions") is left for the reviewer to work out.

So the program never creates a raw IAM binding. Every grant is a component in
[`infra/themis_infra/grants.py`](../../infra/themis_infra/grants.py) whose docstring states what the holder can do and
how far that reaches, and whose children are the bindings that implement it. Call sites name the holder and the target,
so the program reads as a list of who holds which capability. A test runs the program under mocks and fails if any IAM
binding is not a child of such a component, so a new grant has to reuse a documented capability or define a new one.

The same capture renders `dev`'s grants into the three diagrams below, and a test fails whenever a diagram lags the
program. `dev`'s stack turns on every opt-in, so a grant that only some stacks hold still appears. Splitting the graph
into three views keeps each one readable:

- Rectangles are principals: service accounts, Google groups, identity-pool principal sets, or `allUsers`.
- Double-edged boxes are Cloud Run services and jobs.
- Cylinders are resources: buckets, secrets, queues, keys, or project-wide APIs.
- Solid arrows are capabilities, labelled with the capability's name.
- Dotted `runs as` arrows connect each workload to its runtime account, so a reader can follow reach across hops. For
  example, the wake-up queue's invoker account can call the dispatcher, the dispatcher runs as its account to start a
  sandbox job, and the sandbox job's account can call the sheaf service.

The deploy account is drawn as one edge in the Platform view, although it holds every role a deploy needs, among them
the ability to rewrite any service, run as any account, read any secret and change any key's policy. Every edge in all
three diagrams lies within its reach even though none is drawn for it.

Calls, meaning who may call or impersonate what:

![Calls: who may call what](grants/calls.svg)

Data, meaning who may read or write which store, secret, key or metric:

![Data: who may read or write which store, secret, key or metric](grants/data.svg)

Platform, meaning who may build or run workloads on the project itself:

![Platform: who may build or run on the project itself](grants/platform.svg)

### State, secrets and confidential configuration

Each environment keeps its Pulumi state in a private, versioned bucket in its own project, so one stack can never read
another's state. Only that environment's deploy account (read and write), its preview account (read) and authorised
operators can reach it. The shared project file cannot name a state backend without forcing one bucket on every stack,
so CI and operators select the backend per environment.

Stacks encrypt their secrets with Pulumi's Cloud KMS secrets provider rather than a passphrase. A passphrase would have
to be shared and rotated, and the ciphertext it produces in a tracked stack file could be attacked offline by anyone who
copies it from the public mirror. With KMS, decryption is an IAM permission on the same plane as deploys, every
decryption is logged by Cloud Audit Logs, and the wrapped data key in the stack file is useless without access to the
key.

Workloads authenticate with short-lived credentials wherever a federation path exists. Services reach Anthropic by
exchanging their GCP identity for a short-lived Anthropic token
([`../runbooks/claude-api-wif.md`](../runbooks/claude-api-wif.md)), so no Anthropic API key is stored. They reach Cloud
SQL with IAM database logins, so no database password exists, and other GCP services with credentials from the Cloud Run
metadata server. The sample metadata service reaches the site's sample registry with an identity token that the metadata
server mints for the service's own account, so no credential for the registry is stored.

A value that no federation path covers, such as a literature API's key or the Slack app's bot token, is encrypted config
in the stack file. Where a workload reads it at run time, Pulumi creates a Secret Manager secret, its version and its
reader's grant together, so a fresh `pulumi up` fills Secret Manager with no manual step. Rotating one means changing
the encrypted config and running `pulumi up`. Some encrypted values feed a deploy-time setting instead, such as the
sign-in client's secret, which goes to IAP's settings. The ACL is the exception to all of this: the site creates its
secret and writes it, and the stack only names the secret in its config
([`access-control.md`](access-control.md#the-site-owns-the-acls-secret)).

The exact id of a model that powers the agent is not a credential, but we treat it as confidential. Tracked files never
name the id of a model that the agent runs. A deployment offers a list of models for its Analyses, and the list of their
ids is encrypted stack config with two readers, each of which reads it at run time from Secret Manager, as a workload
reads a stored credential. The web tier reads it because it offers the ids to whoever creates an Analysis and refuses an
id that is not among them ([`agent-runtime.md`](agent-runtime.md) §"The model and effort of an Analysis"). The sandbox
job reads it because the harness checks at its start that it knows every model on the list. The agent's definition in
the job's image is a tracked file and carries no id. A signed-in member of a Project therefore sees the ids, in the
create composer and on each Analysis. The design accepts that, because a deployment's users are people whom its site
admits, and they cannot choose a model without seeing the choices. The ids stay hidden from readers of the tracked
files, which the mirror publishes. A deployment's own monitoring may hold them as well: a metric label or a trace
attribute with a model's id is read by the deployment's operators and is published nowhere.

The site's rule for naming a dataset's storage and its registry project needs no such treatment. It is two templates in
plain stack config, like the other site values that a stack file holds, because neither is a credential and neither
names a dataset. The deploy passes each as an environment variable to the workloads that read it
([`family-data.md`](family-data.md) §"Two templates name a Project's storage and its registry project"). The sample
metadata service reads the registry's template. The storage template has two readers: the sandbox worker, which reads a
family's files by it, and the web app, which checks by it that a sample's aligned reads lie in the Project's storage
before it reads them from there ([`access-control.md`](access-control.md) §"The web tier serves a family's reads to a
member of the Project"). At a site that runs Metamist, the sample metadata service reads two more settings: the address
of the registry, and the audience that its identity tokens are minted for. Neither is a credential, and both are plain
stack config like the templates. The deploy passes each to the service as an environment variable.

Publishing every stack file on the mirror is safe because a stack's config holds no credential in plain text and no
object path of any dataset. It names the stack's own environment: its project, its accounts, its hostname and its
Anthropic identifiers. It also holds values of the site in plain text: the address of the site's sample registry, the
audience of the token that the sample metadata service presents to the registry, and the two naming templates. None of
these is a credential. `prod`'s config names no dataset. Which datasets `prod` serves comes from the ACL secret, and
where a family's files live comes from the site's sample registry at run time
([`access-control.md`](access-control.md#the-agent-reads-its-projects-dataset-as-files)). The naming templates name no
dataset either. A tracked file holds them in plain text, so the mirror shows the site's rule for naming a dataset's
storage and its registry project, which is accepted, and it shows no name that the rule yields.

| Artifact                                       | Where it lives                                                                        |
| :--------------------------------------------- | :------------------------------------------------------------------------------------ |
| The program, the project file, each stack file | Tracked and mirrored publicly; secret values appear only as KMS ciphertext            |
| State                                          | A private bucket in each environment's own project                                    |
| Credentials with no federation path            | Secret Manager at run time, sourced from encrypted stack config                       |
| Anthropic, Cloud SQL and GCP access            | Short-lived WIF and IAM credentials; nothing stored                                   |
| The ids of the models that the agent may run   | Encrypted stack config; Secret Manager at run time; never plaintext in a tracked file |
| The site's two naming templates                | Plain stack config, passed at deploy to the workloads that read them                  |
| The registry's address and token audience      | Plain stack config, passed at deploy to the sample metadata service                   |
| The ACL                                        | Secret Manager in each environment's project, written by the site                     |
| The secrets encryption key                     | Cloud KMS in each environment's project, gated by IAM and logged                      |

### Bringing up a fresh environment

A first bring-up of an empty project cannot run through CI. The deploy builds and pushes images before it runs
`pulumi up`, but the image registry is one of the resources `pulumi up` creates. The program also defines a custom IAM
role for the sandbox job, which the deploy account cannot create. So an operator with Owner on the project runs the
first bring-up once, and CI takes over afterwards.

The obvious procedure is a first `pulumi up` with a public placeholder image, leaving CI to deploy the real ones. It
fails on an empty project. The program uses each service's currently running image unless told otherwise, and there is
no running service to look up. Giving every service the placeholder does not rescue it either: the gRPC services probe
the gRPC health service at startup, the placeholder serves plain HTTP, and they never become ready. The evidence service
adds an ordering constraint, because it checks at startup that the gene-disease dumps are in the bucket and fails its
startup probe if they are missing, and the job that writes them runs weekly. The same job writes the PanelApp Australia
snapshots, and the sandbox worker starts no session while the bucket holds none
([`sandbox-worker.md`](sandbox-worker.md#reference-data)). The SpliceAI2 score table binds both services in the same
way, and no job writes it: a person copies it into the bucket
([`reference-data.md`](reference-data.md#the-spliceai2-score-table-is-built-outside-themis)).

So the first bring-up is a script, run once per environment, that builds the environment from the registry outwards:

1. A targeted `pulumi up` of the image registry, the project's baseline it depends on, and the resources bucket. Pulumi
   evaluates the whole program even then, so every image override is set to a placeholder, though no service is created.
1. A stop while the bucket lacks something that a person brings into it. The image build copies the SpliceAI2 model's
   weights out of the bucket ([One image carries model weights](#one-image-carries-model-weights)), so the script names
   each missing file and where it goes. The SpliceAI2 score table is needed only later, at the full `up`, but the script
   asks for it at this stop too, so that the operator is asked once for everything they bring. It looks for the manifest
   of the pinned build, which the copy writes last, and gives the command that copies the table in. The script is run
   again once the files and the table are there.
1. Build and push every image from a `main` commit into that registry.
1. A targeted `pulumi up` of the gene–disease refresh job, with the job's real image, then one execution of the job.
1. A full `pulumi up` with the real images.
1. The migrations.

The script asks for none of the reference builds, although the full `up` fails without them: four services pin builds
that only the reference build job makes, and that job is created by the same `up`
([`infrastructure.md`](infrastructure.md#data-prod-starts-with)). The operator copies them into the bucket before the
run, from an environment that has them.

The full `up` can fail once more for a reason outside the script. A project starts without GPU quota in the model's
region. The `up` files the request for it and then creates the SpliceAI2 model service, and Cloud Run does not create
the service until Google has granted the request. The script is run again after that.

The script runs on an operator's machine, but the images and the migrations do not. Container builds on a laptop depend
on its network and its CPU architecture, and an institution's TLS-intercepting proxy, for one, breaks them unless every
image is taught the proxy's certificate. The migrations run as the deploy account, which an Owner cannot act as without
granting themselves a token-creator role. Both are what the deploy workflow already does, as the deploy account, from a
`main` commit. So the script dispatches that workflow for the environment instead: once to build and push the images,
and once, after the full `up`, for a whole deploy, which runs the migrations. Until the bring-up has succeeded, the
environment's deploy runs only when dispatched; deploying every merge starts afterwards, so that no merge meets an
environment that does not exist yet.

Four accounts come before all of that. The site's deploy creates the ACL secret, writes the ACL into it, and grants read
on it to the auth service's account. It grants read on the datasets to the sandbox job's account and to the web app's,
which reads a family's aligned reads for the reads view, and read on its sample registry to the account the sample
metadata service will run as. Google Cloud refuses a grant to an account that does not exist, and the site makes all of
these grants in one deploy. So the program declares the four accounts on their own, outside the components of their
services, where a targeted `up` can create them before anything else exists, and the first targeted `up` does. The
bring-up then waits for the site's first version, because the auth service refuses to start without a valid ACL
([`access-control.md`](access-control.md#the-site-owns-the-acls-secret)).

An account declared inside its service's component cannot come first. Pulumi registers a component only after everything
the component waits for, and the web service's component waits for the database, the auth service, the session store and
sheaf. The auth service in turn does not start without the ACL. With the web app's account inside that component, the
site's deploy would wait for the full `up` and the full `up` for the site's deploy.

Some config values name things only the first `up` creates. Anthropic federation rules pin GCP service accounts, and the
sandbox job's and the convert worker's accounts are created by the program. Only an Anthropic org admin can create those
rules, so the org-admin requests come in two rounds. The first creates the environment's workspace, whose id the stack's
config names. The second, after the first `up`, creates the two rules against the new accounts. The first `up` runs with
placeholders for the values the second round produces, and a second `up` applies the real ones. No deploy waits for
either round, because a deploy does not call Anthropic. Until a rule exists, the workload it is for cannot reach the
model, so no Analysis's agent runs before the sandbox job's rule is registered.

`bootstrap.sh` requires the project it bootstraps and has no default, so an operator cannot bootstrap `dev` while
meaning `prod`. It ignores only errors meaning "already exists" or "not found", so that re-running it is safe, and
reports any other failure, such as a failed deletion of the default network.

### Operator tools name their project

Every operator tool that acts on a project, such as the tools that act as `themis-clu`, the resource mirror and the
literature deposit tool, requires the project as an argument instead of defaulting to `dev`'s. The same people can act
as `themis-clu` in every project, so a silent default is the likeliest way to run a command meant for `dev` against
`prod`.

## Alternatives considered

- Terraform or OpenTofu instead of Pulumi. Terraform has the larger ecosystem and community. It lost because its
  configuration language, HCL, adds a second language outside our Python toolchain, its licence (BUSL since 2023) is
  more restrictive than Pulumi's Apache-2.0, and it writes secret values into state in plaintext, relying on the
  bucket's permissions alone. OpenTofu encrypts state on the client, but has a smaller ecosystem still. GCP coverage is
  the same either way, because Pulumi's GCP provider is built from Terraform's. If running state in our own bucket
  becomes a burden, Pulumi's managed service is an upgrade path.
- Imperative `gcloud` scripts or manual runbooks. They need no new tool, but they are not reproducible across
  environments, cannot detect drift, and are not safely idempotent across updates and deletions. `gcloud` scripting is
  kept to `bootstrap.sh`, for what has to exist before Pulumi first runs.
- No preview account in `prod`, so that no pull request job can obtain any `prod` credential. That removes the decrypt
  exposure entirely. It lost because it also removes `prod`'s plan from review: with no second approver either, a `prod`
  infrastructure change would be seen only in the deploy log, after it had applied.
- A separate secrets stack per environment, holding the secret versions, the Slack notification channel (whose token
  Cloud Monitoring needs when the channel is created) and the list of model ids, with its own KMS key, applied only by
  the deploy and never previewed. The main stack would then hold nothing secret, which a test would enforce, and the
  preview account's decrypt would expose nothing. It is the remedy if the trusted-membership condition stops holding. It
  is deferred because it is a second stack to operate and bring up in every environment, changes to it get no preview on
  their pull request, and while the condition holds, the exposure it removes is accepted.

## Open questions

- Whether `demo`'s deploy should refuse a commit that `main` does not hold. `demo` is meant to run reviewed code, and
  today that rests on what an operator pushes to `deployed/demo`. The deploy workflow could check that the pushed commit
  is an ancestor of `main` and stop otherwise, which would turn the habit into a property at the cost of one fetch. It
  could also run `prod`'s checks on that commit, although a commit that `prod` has deployed has passed them already.
  Neither is built, because `demo` starts with `dev`'s mechanics and an admin is the only one who can push the branch.
- A second approver for `prod` deploys. Under the review policy, a maintainer merges their own implementation pull
  request after their own read of it ([`review-policy.md`](review-policy.md)), and the merge deploys to `prod` without a
  second person seeing the change or its plan. The options are accepting that, or an admin-only promotion branch for
  `prod`, guarded by a ruleset in the way `deployed/dev` already is, which would put a person between the merge and the
  deploy. GitHub's own required reviewers for deployments would do the same, but on a private repository they need the
  Enterprise plan, and the organisation is on Team.
