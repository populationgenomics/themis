# Design: workbench navigation

**Related:** [`frontend-framework.md`](frontend-framework.md) (web tier, BFF, and data-fetching path);
[`document-pane.md`](document-pane.md) (the Analysis page interior: conversation region, tab area, and mirror windows);
[`workspace-model.md`](workspace-model.md) (Projects, Analyses, and the working document);
[`analysis-scenarios.md`](analysis-scenarios.md) (scenario inputs and derived Analysis identity);
[`conversation-view.md`](conversation-view.md) (the conversation stream and steer composer);
[`curation-surface.md`](curation-surface.md) (the curation pages under each Project);
[`splice-lookup.md`](splice-lookup.md) (the splice look-up page, which belongs to no Project).

## Overview

Putting Project selection, Analysis creation, prior-Analysis browsing, and the active Analysis workbench on a single
flat route (`/?project=...&analysis=...`) crowds the workbench with navigation and creation chrome and requires URL
resolve-and-repair logic whenever the two query parameters disagree. Instead, the web surface divides into three routes
that match the workspace hierarchy: a **Projects** page (`/`), a **Project** page (`/project/[projectId]`) that creates
and lists Analyses, and an **Analysis** page (`/analysis/[analysisId]`) that renders the workbench for one Analysis and
nothing that switches away from it.

Making each level its own route turns navigation into standard browser history and lets Next.js server components
authorize and render page-lifetime state (Project lists, Analysis lists, and Analysis identity) before first paint, so
unreachable IDs return `404` immediately. Live state (the event poll and the working document) stays on the Connect
client. Moving between Analyses remounts the workbench, persisting only the curator's layout preferences in IndexedDB
while discarding open corpus papers and closing popped-out mirror windows from the previous Analysis.

A Project accumulates Analyses, and many of them repeat: a family's case analysis is run again after each change to the
agent, and one chronological list scatters those runs among everything else. The Project page therefore lists one
scenario's Analyses at a time, chosen by the selector that also chooses the composer's form. Within a scenario it groups
the Analyses by what they are about, a family or a variant, and it shows who created each one, so that a curator can
narrow the list to their own.

One page stands outside this hierarchy. The splice look-up page, at `/lookups/splice`, compares splice predictions for a
variant that a curator types, and a variant belongs to no Project. The landing page links to it from a single entry
beneath the Projects panel. It is also the one page that a curator enters and leaves by a full page load, because it is
served with a content security policy of its own ([`splice-lookup.md`](splice-lookup.md)).

## Background

In the workspace hierarchy ([`workspace-model.md`](workspace-model.md)), a curator belongs to one or more **Projects**,
each Project scopes a set of **Analyses**, and each Analysis runs an agent session alongside a collaborative working
document inside the workbench ([`document-pane.md`](document-pane.md)).

Previously, the entire surface lived on one route (`/`) parameterized by `?project=` and `?analysis=` query strings
(`searchParams` in Next.js). Combining all three levels onto one route caused three problems:

- **The workbench shared screen space with navigation and creation controls.** The Analysis under review sat beneath a
  Project selector, a prior-Analyses dropdown, and a "New analysis" composer that is used once to start a run and never
  used again during that run.
- **Flat query parameters could contradict each other.** A URL could pair an `analysis` ID from one Project with a
  `project` ID naming another, forcing the page to carry resolve-and-repair rules that exist only because both IDs sit
  in the URL at once.
- **Prior Analyses were crammed into a narrow dropdown.** Reaching an earlier run meant scanning a 340px menu of prompt
  excerpts, which works for toggling between two recent runs you already know by sight but fails when browsing a
  Project's history.

## Non-goals

- **Renaming, archiving, deleting, or pinning Analyses.** Nothing on the Project page changes an Analysis that exists.
  An Analysis is the record of one run, and its name is derived from the inputs it was created from
  ([`analysis-scenarios.md`](analysis-scenarios.md)).
- **Cross-Project Analysis browsing.** The Project is the access boundary, and every Analysis listing a curator
  navigates is scoped to a single Project. The Projects page aggregates counts across the caller's Projects but surfaces
  no individual Analysis rows.
- **Creating an Analysis from the Analysis page.** Starting a new Analysis belongs to the Project page; the composer on
  the Analysis page only steers or interrupts the run already on screen
  ([`conversation-view.md`](conversation-view.md)).
- **Pagination.** `ListAnalyses` returns all of a Project's Analyses in one response. The Project's family list is not
  paged either: it loads one compact listing under a ceiling ([`project-families.md`](project-families.md) §"One compact
  listing, and a clinical record on demand").
- **Defining how an Analysis is named.** Each scenario derives the identifying line of its Analyses, what they are
  grouped by, and the text of a row ([`analysis-scenarios.md`](analysis-scenarios.md)). This design places those into
  the page and the chrome.

## Design

### Routes and page hierarchy

Each level of the workspace hierarchy maps to its own route under [`apps/web/src/app/`](../../apps/web/src/app):

| Route                           | Renders                                                                          |
| ------------------------------- | -------------------------------------------------------------------------------- |
| `/`                             | The landing page: the Projects panel, and the entry for the splice look-up page. |
| `/project/[projectId]`          | One Project: a scenario selector, the composer, and that scenario's Analyses.    |
| `/project/[projectId]/families` | The Project's families ([`project-families.md`](project-families.md)).           |
| `/analysis/[analysisId]`        | The workbench for one Analysis.                                                  |
| `/pane`                         | A mirror window's tab area ([`document-pane.md`](document-pane.md)).             |
| `/lookups/splice`               | The splice look-up page ([`splice-lookup.md`](splice-lookup.md)).                |

```
/ (LandingPage)
├── AppBar: [Logo "Themis"] ─────────────────────────────────────── [user@example.org]
├── ProjectsPanel (apps/web/src/workbench/projects-panel.tsx)
│   └── ProjectCard ──links to──► /project/[projectId]
└── The entry "Splice look-up" ──a plain anchor, so a page load──► /lookups/splice

/project/[projectId] (ProjectPage)
├── AppBar: [Logo "Themis" | ← Projects  ● Project ID] ──────────── [user@example.org]
│     right slot: Families ──► /project/[projectId]/families, Curation ──► /project/[projectId]/curation
├── Scenario selector (one tab per scenario, with its count) and the button that opens the composer
├── Composer (the selected scenario's form, while it is open)
│     ──on create──► router.refresh() + router.push("/analysis/<id>")
└── The selected scenario's Analyses, in groups ──each row links to──► /analysis/[analysisId]

/analysis/[analysisId] (AnalysisPage -> Workbench key={analysis.id})
├── AppBar: [Logo "Themis" | ← Project ID  Scenario · Time / Title  ⋯] ── [Dock | user@example.org]
└── ConversationSplit: ConversationPane (+ SteerComposer)  |  TabArea (+ /pane mirror windows)

/lookups/splice (the splice look-up page)
├── AppBar: [Logo "Themis", a plain anchor | Page title] ─────────── [user@example.org]
└── The look-up: the form, and one results area with the score tables and the genome view
```

A Project ID never appears in an Analysis URL. Because every `Analysis` record carries its owning `project_id`,
`/analysis/<analysisId>` is self-contained and the cross-parameter pairing rules disappear with the flat URL.

Routes under `/project/[projectId]/curation` belong to the curation surface
([`curation-surface.md`](curation-surface.md)), and the Project page links to them. The page at
`/project/[projectId]/families` lists the Project's families, and the Project page links to it in the same way
([`project-families.md`](project-families.md)). The landing page
([`apps/web/src/app/page.tsx`](../../apps/web/src/app/page.tsx)) renders the Projects panel
([`apps/web/src/workbench/projects-panel.tsx`](../../apps/web/src/workbench/projects-panel.tsx)), which resolves its own
caller context and fetches its own data. Beneath it the landing page renders the entry for the splice look-up page
(§"Tools that belong to no Project").

### Projects page (`/`)

The Projects panel renders one card per Project the caller belongs to, linking to `/project/<projectId>`. Each card
shows the Project's ID, how many Analyses it holds, and when the most recent Analysis was created — without the count
and latest timestamp, a Project card would be as opaque as a bare identifier. A caller who belongs to no Projects sees
an explicit default-deny notice (`"You are not a member of any Project."`) rather than an empty grid. A Project's ID is
the name of its dataset, and datasets have no display names, so every page shows a Project by its ID
([`access-control.md`](access-control.md)).

To populate the counts and latest timestamps without issuing $N$ queries for $N$ Projects, the panel calls
`listAllAnalyses()` on [`AuthorizedBackend`](../../apps/web/src/server/authorized-backend.ts), which delegates to
`listAnalysesIn(projectsOf(caller))` on [`AnalysisDataPlane`](../../apps/web/src/server/ports.ts). Even though the panel
also calls `listProjects()` to get the Project IDs, it does not pass that Project list into `listAllAnalyses()`.
Accepting a caller-supplied scope parameter on `listAllAnalyses()` would weaken the chokepoint rule that every method on
`AuthorizedBackend` derives its own scope from `ProjectMembership` ([`workspace-model.md`](workspace-model.md)). Keeping
`listAllAnalyses()` parameterless costs one extra indexed membership lookup per render of `/`.

`listAllAnalyses()` also fetches full `Analysis` rows — including scenario inputs of up to 10,000 characters of clinical
context or prompt prose — only for `/` to count them and take `max(created_at)`. Pushing that aggregation into SQL will
require a dedicated summary method on `AnalysisDataPlane` rather than narrowing `listAllAnalyses()`, which is defined by
the `Analysis` rows it returns.

### Tools that belong to no Project

Everything else that these pages show belongs to a Project. A tool that looks up a public fact about a variant belongs
to none. It reads no dataset, so nothing on it depends on which Projects its user is a member of. The splice look-up
page is such a tool ([`splice-lookup.md`](splice-lookup.md)): a curator types a variant and compares what several splice
predictors say about it.

The landing page shows one entry for the page, beneath the Projects panel. The entry is titled "Splice look-up", has one
line that says what the page shows, and leads to `/lookups/splice`. It stands under no group heading, because a heading
over a single entry groups nothing. A heading such as "Look-ups" comes with the second tool of this kind. The entry is
drawn for every caller whom the deployment admits, because the page behind it checks admission to the deployment and no
membership of a Project.

The obvious home for such a link is the app bar, which stays in view on every page, so that a curator who reads an
Analysis could look a variant up without leaving it behind. The app bar's `right` slot holds controls that act on the
current view (§"Shared chrome (`AppBar`)"), and a look-up acts on no view. Following the link from an Analysis would
also unload the workbench, since this one page is entered by a full page load. So the link is on the landing page. A
case analysis has a second way in: its Candidates widget draws a link beside a variant's SpliceAI2 score, which opens
the look-up of that variant in a new tab and leaves the Analysis as it is.

The entry and the widget's link are plain anchors and not the app's client-side link, so following either loads a new
document. The look-up page is served with a content security policy that no other page has, and a browser keeps a policy
with the document that it was delivered with. A navigation inside the running app would bring the curator to the look-up
page under the landing page's policy, or back to an Analysis under the look-up page's
([`splice-lookup.md`](splice-lookup.md) §"One document carries the wider policy"). For the same reason every link on the
look-up page is a plain anchor, the logo of its app bar included.

### Project page (`/project/[projectId]`)

The Project page (under [`apps/web/src/app/project/`](../../apps/web/src/app/project)) is where a curator starts an
Analysis and where they find one again. It renders the Project ID in the app bar, a scenario selector, the "New
analysis" composer, and the Project's Analyses of the selected scenario. Submitting the composer creates the Analysis
and immediately navigates to `/analysis/<newId>`; because the new Analysis is the composer's only outcome, the Project
page never has to display a run in progress.

```
/project/ds-a?scenario=case_analysis

 ← Projects  ● ds-a                                    Families  Curation │ john.doe@example.org
 ──────────────────────────────────────────────────────────────────────────────────────────────
  Variant classification 12    Case analysis 236    Free-form 3
                               ═════════════════                        [ + New case analysis ]
 ──────────────────────────────────────────────────────────────────────────────────────────────
  [ Search by family id      ]   [ ] My analyses                                   41 families

  fam-19   registry id f-7       2 hours ago    jane.roe@example.org
  3 analyses                     yesterday    ■ john.doe@example.org
                                 12 Nov       ■ john.doe@example.org
 ──────────────────────────────────────────────────────────────────────────────────────────────
  fam-20   registry id f-8       3 days ago   ■ john.doe@example.org
```

The list is laid out as the family list is ([`project-families.md`](project-families.md) §"The page"): what a group's
Analyses share stands down the left edge, and the Analyses stand in rows beside it. A curator who looks for a family or
a variant reads down one column. The signed-in person's own Analyses carry a mark, shown as `■` above.

#### One scenario at a time

The obvious list holds every Analysis of the Project, newest first. For a Project with a dozen Analyses that list is the
right one, because the whole history fits on a screen and a curator chooses nothing before reading it.

It stops working once one scenario is run at volume. Take a Project with 40 families on which a case analysis has been
run six times per family, as happens when each change to the agent is checked against the same families. The Project
then holds 240 case analyses. A curator who looks for the variant classification that they started last week scrolls
past all of them, because a chronological list interleaves every scenario.

So the page shows one scenario's Analyses at a time. A selector at the top of the page lists the scenarios, each with
the number of Analyses that the Project holds for it. The selected scenario decides which form the composer shows and
which Analyses are listed beneath it.

One control decides both because the two choices go together. A curator who is about to start a case analysis for a
family wants to see the case analyses that the family already has, and a curator who came to find a classification is
looking at the form that starts the next one. Two controls could also be set against each other, with the composer on
one scenario and the list on another, and no task needs that state.

The cost is that the page has no view of everything. A curator who remembers an Analysis but not its scenario looks in
each view in turn, and the counts on the selector tell them how much each view holds.

The selection is part of the URL, as the `scenario` query parameter, so a bookmark and a link sent to a colleague open
the same view. The back link of an Analysis page names the scenario of that Analysis, so a curator who returns from an
Analysis lands in the list that contains it. A URL without the parameter opens on the scenario of the Project's newest
Analysis, which is where a returning curator most likely left off. A Project with no Analyses opens on the selector's
first scenario.

During a deploy, the page can hold an Analysis whose scenario its build does not know
([`analysis-scenarios.md`](analysis-scenarios.md) §"Identity is derived"). Such an Analysis belongs to no view, so every
view lists these Analyses in a last group of their own, which says that a newer version of Themis created them.

#### A composer that is closed until it is asked for

The obvious composer shows its form at all times, above the list, and a curator who came to start an Analysis types
straight into it. That works while the form is short. The form of a case analysis holds the family field and the
editable instructions, and it fills most of a laptop's screen. The list of Analyses then starts below the fold, on the
page whose other purpose is to find an Analysis again.

So the composer is one button beside the scenario selector, which says what it starts ("New case analysis") and opens
the form of the selected scenario. The form closes again from the same place, and what was entered is kept while it is
closed. Starting an Analysis costs one more click than before.

A Project that holds no Analysis has nothing to find, so its page shows the form open from the start.

#### Groups

Within one scenario the obvious order is again newest first. That order breaks because Analyses repeat. A family's case
analysis is run again when the family's data changes or the agent does, and two colleagues may each classify the same
variant. In a chronological list the six case analyses of `fam-19` are scattered among those of 39 other families, and
each of the six shows the same name.

Each scenario therefore states what its Analyses are grouped by:

- **A family scenario groups by family.** The key is the registry's id of the family, which every Analysis of a family
  stores. The external id cannot be the key, because an Analysis stores it as its creator stated it, and two Analyses of
  one family can store different names or none ([`project-families.md`](project-families.md) §"A family is shown by its
  external id"). The group's heading shows the family as the group's newest Analysis names it. A row whose Analysis
  stores a different name shows that name, so the title of the Analysis that the row leads to is expected.
- **Variant classification groups by variant**: the transcript and the coding change as the Analyses store them. Two
  Analyses share a group only where both strings are identical, so `NM_001382309.1:c.332del` and the same change written
  against `NM_001382309.2` are two groups. Deciding that two names mean one variant is the variant service's work, and
  drawing this page asks no service anything.
- **Free-form does not group.** An instruction has no key that a second Analysis could share, so the view is a list of
  Analyses, newest first.

A group shows what its Analyses share once, as a heading, and a group of several Analyses says how many it holds.
Beneath the heading, each Analysis has one row with what differs between runs: when it was created, who created it, and
whatever else the scenario adds. A variant classification adds its clinical context, because each run states its own. A
free-form row shows its instruction, and a case analysis adds nothing. A row also shows the model and the effort level
that the Analysis ran on, where the Analysis records them ([`analysis-scenarios.md`](analysis-scenarios.md) §"Choosing
the model and the effort"). Each row links to its Analysis.

Groups are ordered by their newest Analysis, and the rows of a group are ordered newest first. "Newest" means the time
of creation, which is the only time an Analysis records. A curator who steers last week's Analysis today therefore does
not move its group up (§"Alternatives considered" weighs ordering by last activity).

A long group shows its newest five Analyses, and a control beneath them shows the rest. Showing every row works until a
tool runs one family again and again: a family with 23 case analyses fills a screen with rows that differ in their time
alone, and the families after it are pushed out of sight. The newest Analyses are the ones a curator most often wants,
so those stay. The cost is that an older Analysis is one click further away, which matters most for a curator's own
Analysis behind a tool's runs. The control therefore says how many of the hidden Analyses are the reader's own, and "My
analyses" lists them without the tool's. A group of six is shown whole, since cutting it would hide a single row. A
scenario that does not group is not cut, because its list is all there is to read.

The page asks each scenario for its group key and its row text through
[`scenario.ts`](../../apps/web/src/lib/scenario.ts) and knows no scenario by name, so adding a scenario requires no
change to the page.

#### Search

A field above the list narrows it to the groups whose ids contain the typed text, whatever the case of either. For a
family scenario the field reads both ids of a family: the registry's id, and every external id that an Analysis of the
group stores. A curator who holds `fam-19` from a referral and a maintainer who holds `f-7` from a log line both find
the family. For variant classification the field reads the variant, and for free-form it reads the instruction.

The browser filters the list that the page already holds. The obvious alternative puts the query into the URL and lets
the server filter, which would make a filtered view linkable. A URL reaches the platform's request log, however, and the
family list keeps family ids out of URLs for that reason ([`project-families.md`](project-families.md)). What a curator
types into the field therefore stays in the page's state, and a reload clears it.

The field finds only families that have an Analysis of the selected scenario. The family list at
`/project/[projectId]/families` is where every family of the Project is found.

#### The creator of an Analysis

Each row shows who created the Analysis, as the email address that the web tier verified from the sign-in when the
Analysis was created ([`access-control.md`](access-control.md)). `Analysis.created_by` in
[`workbench.proto`](../../schema/proto/themis/workbench/models/workbench.proto) carries it. Themis holds no other name
for a person, so the address is what the row shows. An Analysis that a tool created shows the address of the account
that the tool ran as.

Every member of a Project therefore sees the addresses of the co-members who created Analyses in it. That is accepted,
because the members of a Project already read each other's Analyses and work on the same data.

A "My analyses" switch beside the search field narrows the list to the Analyses that the signed-in person created. The
page narrows before it groups: with the switch on, a group's count and its place in the order come from the curator's
own Analyses, and a family that only a colleague has run disappears from the list. The counts on the scenario selector
follow, so they still say how much each view holds.

The switch is a preference about how a curator works, so the browser keeps it across visits. The obvious place is the
browser store that holds the workbench's layout (§"Persisting layout arrangement, not open papers"). That store can only
be read after the page has been drawn, so a curator with the switch on would see the whole list for a moment before it
narrowed, and they would see it on every return from an Analysis. The preference is therefore a cookie, which reaches
the server with the request, and the server draws the list already narrowed. The cookie holds the one setting and
nothing that identifies a person or a Project.

### Analysis page (`/analysis/[analysisId]`)

The Analysis page (under [`apps/web/src/app/analysis/`](../../apps/web/src/app/analysis)) renders the workbench: the
conversation region and the tab area ([`document-pane.md`](document-pane.md)). Nothing on the page switches to another
Project or Analysis.

Its app bar carries a back link to `/project/<projectId>`, the Analysis's scenario-derived identity (the scenario label
and creation time above the one-line identifying title, with the full clinical context or prompt in a hover tooltip; see
[`analysis-scenarios.md`](analysis-scenarios.md)), and the conversation-dock control. Beside the title, a menu copies
the Analysis ID and, for an Analysis whose conversation is in session storage, the session ID
([`conversation-view.md`](conversation-view.md#an-analysis-without-session-storage)). A maintainer debugging a run needs
the session ID, because the Analysis's session storage and the refs of its workspace repository are kept under it.
Showing it to a Project member is safe because it is not a credential: a session's bearer token is a KMS MAC over the ID
([`rpc-authorization.md`](rpc-authorization.md)), and the key never leaves KMS. At the bottom of the conversation
region, the steer composer ([`conversation-view.md`](conversation-view.md)) provides the page's only two mutations:
appending a curator turn (`Steer`) and halting the agent's current step (`Interrupt`).

### Shared chrome (`AppBar`)

[`AppBar`](../../apps/web/src/components/app-bar.tsx) renders the elements shared across every route — the logo and
wordmark linking to `/` on the far left, and the verified caller's email on the far right — and exposes `left` and
`right` slots that each page populates:

| Page                     | `left` slot                                                    | `right` slot                |
| ------------------------ | -------------------------------------------------------------- | --------------------------- |
| `/`                      | —                                                              | —                           |
| `/project/[projectId]`   | Back link to `/`; Project ID                                   | Links to families, curation |
| `/analysis/[analysisId]` | Back link to the Project page; Analysis name; identifiers menu | Conversation-dock control   |
| `/lookups/splice`        | The page's title                                               | —                           |

The two slots behave differently under horizontal compression:

- **`left` names where the curator is** (the back link and the title of the current Project or Analysis) and is the only
  flex child allowed to shrink (`min-w-0`), so a long Project ID or variant identifier truncates with an ellipsis rather
  than pushing the bar wider than the viewport. The Analysis page's identifiers menu sits here too, beside the title
  whose identifiers it copies. The menu keeps its size, so the title still truncates first.
- **`right` holds controls that act on the current view** (sitting just inboard of the verified caller) and never
  shrinks (`shrink-0`), ensuring interactive controls are either wholly visible or absent. When a slot is empty, its
  vertical divider is omitted with it.

On `/lookups/splice` the logo is a plain anchor, where on every other page it is the app's client-side link, so that
leaving the look-up page loads a new document (§"Tools that belong to no Project").

The conversation-dock control lives only on `/analysis/[analysisId]` because the conversation region exists only there.
The Project page's `right` slot holds the links to the Project's family list and its curation. A Project's list of
Analyses can be hundreds of rows long, and links beneath it would be out of reach, while the app bar stays in view. The
old app-bar Project selector is removed rather than relocated: `/` is the Project selector.

Every back affordance (`BackLink`) is an `<a href="...">` to a known route, never `history.back()`. A curator opening a
shared or bookmarked `/analysis/<id>` link arrives with no prior history entry, and the back link's destination must be
the Project page regardless of how the page was reached. The link carries the scenario of the Analysis as the Project
page's `scenario` parameter (§"One scenario at a time"), which the Analysis's own record states, so it too depends on
nothing that came before.

### Server-rendered page data and client freshness

Data that changes while a page is open — the 2.5-second event poll and the working document — stays on the Connect
client with TanStack Query ([`apps/web/src/lib/queries.ts`](../../apps/web/src/lib/queries.ts); see
[`frontend-framework.md`](frontend-framework.md)). Everything else these pages render is fixed for the lifetime of the
page visit (the caller's Projects on `/`, the Project metadata and Analysis list on `/project/[projectId]`, and the
Analysis identity and owning Project ID on `/analysis/[analysisId]`). Each route's async server component reads that
state directly from [`AuthorizedBackend`](../../apps/web/src/server/authorized-backend.ts) via `userContext`. Only three
client islands mount across the three pages:

1. The scenario selector, the create composer and the list of Analyses on `/project/[projectId]`, as one island. The
   server reads the Project's Analyses and derives each one's group and row text. The island holds the selection, the
   search text and the "My analyses" switch, and narrows and groups the list in the browser, so none of the three costs
   a request. The composer calls `CreateAnalysis` over Connect and navigates to the new Analysis.
1. The workbench on `/analysis/[analysisId]`.
1. Every rendered timestamp, via [`ReaderTime`](../../apps/web/src/components/reader-time.tsx) (which is the only client
   component on `/`).

The family list is one exception to this split. The page at `/project/[projectId]/families` fetches the list and draws
it in the browser ([`project-families.md`](project-families.md)). The splice look-up page is the other: the browser
fetches every number that the page shows ([`splice-lookup.md`](splice-lookup.md)). A group or a title that shows an
Analysis of a family stays inside the split, because the family's name is part of the Analysis's stored inputs and the
server derives it with the rest of the Analysis's identity.

#### Deterministic timestamp hydration (`ReaderTime`)

Timestamps must be formatted in the reader's local timezone and locale, which only the browser knows, and relative
elapsed labels (`"4 min ago"`) must tick forward while the page remains open. Both behaviours live in
[`ReaderTime`](../../apps/web/src/components/reader-time.tsx) (backed by
[`apps/web/src/lib/format.ts`](../../apps/web/src/lib/format.ts)).

If the server and the browser both ran `Intl.DateTimeFormat` on the same ISO timestamp — even with a fixed locale and
`UTC` timezone — hydration could still mismatch because `Intl` output tracks the host's ICU data version, and the
Node.js runtime and the curator's browser are versioned independently. Instead, the server formats the pinned UTC label
once and passes that string to `ReaderTime` as `pinnedLabel`. `ReaderTime` uses `pinnedLabel` verbatim for its initial
render and then re-derives the relative label and hover tooltip on the browser's clock inside `useEffect` (updating
every 20 seconds). Hydration therefore compares identical strings without re-running `Intl`. The absolute instant
appears only once mounted on the reader's clock, and `<time dateTime={iso}>` always carries the machine-readable
instant.

#### Cache invalidation on create and co-member staleness

Moving Project and Analysis listings from TanStack Query to server components removes the client-side query invalidation
that `CreateAnalysis` previously triggered. Without an explicit cache refresh, Next.js's client-side Router Cache would
serve the pre-create RSC payload when a curator creates an Analysis and then clicks the back link to
`/project/[projectId]`. To keep the curator's own navigation fresh, the composer calls `router.refresh()` immediately
before `router.push('/analysis/<newId>')`. The only other workbench mutations (`Steer` and `Interrupt`) modify no
server-rendered listing data and get their freshness from the live event poll.

A co-member's create is not covered by client-side invalidation, and that staleness is accepted rather than solved.
Because a Project has several members ([`GLOSSARY.md`](../../GLOSSARY.md)), a colleague starting a run changes what
`/project/[projectId]` lists and what `/` counts with no signal to other browsers. Those pages are therefore current as
of the navigation that rendered them; a curator who wants a colleague's newest run navigates or reloads. Closing that
would mean polling every listing page, or a shared invalidation channel, for a page a curator arrives at fresh and
leaves — a cost the staleness does not justify.

#### Pre-render authorization and backend port methods

Because each server component resolves its subject before rendering, an unknown ID or an ID outside the caller's
Projects triggers Next.js `notFound()` (`404`) before any page shell mounts. Visiting `/analysis/[analysisId]` for an
unreachable Analysis returns `404` immediately instead of mounting a workbench that polls a dead ID behind blank chrome.
Visiting `/project/[projectId]` for an unreachable Project likewise returns `404` before rendering a composer that would
offer to create inside a forbidden Project; looking up `projectId` in `backend.listProjects()` checks membership and
retrieves the Project in a single read.

Two methods on [`AnalysisDataPlane`](../../apps/web/src/server/ports.ts) and
[`AuthorizedBackend`](../../apps/web/src/server/authorized-backend.ts) support these server reads without adding RPCs to
[`workbench.proto`](../../schema/proto/themis/workbench/rpc/workbench.proto):

- **`getAnalysis(analysisId)` replaces `projectOfAnalysis(analysisId)`.** An `Analysis` row already carries its
  `project_id`, so point-access authorization fetches the full row once, verifies that the caller belongs to
  `analysis.projectId` (raising `ResourceNotFoundError` on failure to preserve existence-hiding), and returns the row.
  Downstream methods such as `pollEvents(analysis)` accept that `Analysis` row rather than re-querying by ID; otherwise
  every 2.5-second poll tick would read the row twice (once to authorize and once to read `session_id`).
- **`listAllAnalyses()`** exposes the batched cross-Project read (`listAnalysesIn(projectsOf(caller))`) on
  `AuthorizedBackend`, authorized by construction because the caller's membership set defines the query scope.

### Persisting layout arrangement, not open papers

Previously, a single `workbench:layout` browser-store record persisted the main window's panes and tabs, the tabs open
in popped-out mirror windows, and the reopen stack. Switching from one Analysis to another would rehydrate the previous
Analysis's cited papers (`paper:<docId>` and `supp:<docId>:<name>`) into the new Analysis's workbench.

On `/analysis/[analysisId]`, the server page renders `<Workbench key={analysis.id} ... />`. Keying on `analysis.id` is
required because the Next.js App Router reconciles the client subtree by position when route parameters change; without
the key, navigating between two Analyses would carry the first Analysis's open panes, tabs, and `BroadcastChannel` into
the second, and the unmount cleanup below would never run.

Across Analysis mounts, [`useWorkspaceModelController`](../../apps/web/src/components/workbench/use-workspace-model.ts)
persists only how the curator arranges the workbench in IndexedDB
([`apps/web/src/lib/browser-store.ts`](../../apps/web/src/lib/browser-store.ts)). The line between persisted and
ephemeral state is a principle for future state, not a consequence of the routing split: **the workbench persists how a
curator works, never what they were working on.**

| Persisted across Analyses (global browser-store keys)     | Scoped to one Analysis mount (never persisted) |
| --------------------------------------------------------- | ---------------------------------------------- |
| Conversation dock edge (`left`, `right`, `top`, `bottom`) | Open corpus paper and supplementary file tabs  |
| Horizontal and vertical outer split ratios                | Popped-out mirror windows and their tab lists  |
| Per-pane-side tab-strip label mode (`a`, `b`)             | Closed-tab reopen stack                        |
| Inner two-pane split ratio                                | Active pane selection and secondary pane split |

How the panes are divided is a preference a curator sets once and wants everywhere; which papers were open is a property
of one Analysis, and restoring it earns nothing — a returning curator is reading the conversation, from which any paper
is one click away. Anything scoped to an Analysis therefore belongs to that Analysis's session, not to the browser.
Every Analysis therefore opens in the curator's saved arrangement with a single tab — that Analysis's working document
(`doc:working`, which names the current Analysis's working document rather than a specific corpus item). Because only
one tab is present on load, there is no second pane to restore; the saved inner two-pane ratio is applied the next time
a citation reveal splits the tab area.

Open papers are not persisted per Analysis either. Re-opening a cited paper is a single click from the conversation or
working document, whereas storing per-Analysis tab records in IndexedDB would accumulate unbounded entries over the life
of a browser profile — and browser storage eviction under quota pressure operates per origin, which would wipe the
curator's global layout preferences along with the tab records. Dropping tab persistence also removes asynchronous paper
rehydration on mount.

### Tearing down mirror windows on route leave

Popped-out mirror windows (`/pane`) close themselves when the main window broadcasts `{ kind: "main-closing" }` from its
`beforeunload` listener ([`document-pane.md`](document-pane.md)). However, client-side navigation away from
`/analysis/[analysisId]` (for instance, clicking the back link to `/project/[projectId]`) does not unload the browser
tab. Without a second teardown trigger, any popped-out mirror windows would outlive the workbench that fed them and stay
open on a dead `BroadcastChannel`.

To close mirror windows on route leave as well as tab close, the cleanup function of the channel-installation effect in
[`useWorkspaceWindow`](../../apps/web/src/components/workbench/use-workspace-window.ts) posts `{ kind: "main-closing" }`
and calls `handle.close()` on every tracked child window before closing the `BroadcastChannel`.

Putting window teardown in that effect's cleanup imposes two invariants on `useWorkspaceWindow`:

1. **The effect must remain strictly mount-scoped.** Every dependency of the channel effect (`channelId` initialized via
   `useState`, and `handleChildClosing` wrapped in a `useCallback` with no changing dependencies, reading latest state
   through refs) must remain referentially stable for the lifetime of the `<Workbench>` mount. If any dependency changed
   identity mid-session, React would re-run the effect cleanup and close all of the curator's popped-out windows while
   the Analysis is still open.
1. **Teardown must live in the channel effect's own cleanup, not a separate `useEffect`.** React runs effect cleanups in
   declaration order on unmount; a second effect declared after the channel effect would try to post `main-closing` into
   a `BroadcastChannel` that the first effect's cleanup had already closed.

## Alternatives considered

- **Keep the flat `/` URL and render the navigator when `?analysis=` is absent.** This requires a smaller routing
  change, but leaves the landing view as the absence of a query parameter rather than its own route and keeps the
  `project`/`analysis` parameter pairing and repair rules alive.
- **Render one cross-Project list of Analyses, tagging each card with its Project.** This saves a click for curators who
  switch frequently across Projects, and `listAnalysesIn` already accepts multiple Project IDs. We rejected it because
  the Project is the authorization and data-access boundary; giving Projects their own navigation level keeps that
  boundary prominent, whereas a flat cross-Project list demotes it to a badge on each card.
- **Derive an Analysis's title from run progress (such as the working document's first heading, run status, or last
  activity).** Using produced output as the identifying line makes an Analysis's name change mid-run and leaves an
  unstarted Analysis unnamed. Scenario inputs name the Analysis from what it was asked to do from the moment it is
  created ([`analysis-scenarios.md`](analysis-scenarios.md)). Surfacing run status alongside that title remains useful,
  but requires `ListAnalyses` to carry run state, which it does not today.
- **An "All" entry on the scenario selector.** One more entry would list every Analysis of the Project, and a curator
  who has forgotten the scenario of an Analysis would find it in one place. It lost because the selector also chooses
  the composer's form, and "All" names no form: the composer would need a selection of its own, which is the pair of
  controls that §"One scenario at a time" argues against. The groups of different scenarios also share no heading, so
  the view would fall back to the chronological list that this design replaces.
- **Order groups by last activity.** A family whose Analysis a curator steered this morning would come first, which is
  closer to "what I worked on last" than the time of creation is. An Analysis records no such time. Recording one means
  a write on every steer and every turn of the agent, to a row that is written once today, and the agent's turns are
  written by the agent loop and do not pass through the web tier. The time of creation costs nothing and is right for
  the common case, in which an Analysis is started, runs and is read.
- **Groups that open and close.** Each group would be one line until a curator opens it, and a Project's families would
  fit on one screen. It lost because the rows are what a curator came for, and a closed group puts every Analysis two
  clicks away. Rows of one line each keep a group of six Analyses to seven lines, and a longer group is cut to its
  newest five (§"Groups"), so its newest Analyses still take one click.
- **A card per Analysis under each group's heading.** A card has room for several lines of an Analysis's prose, which
  suits a free-form instruction. Under a family's heading every card would repeat the family's name, and a family with
  six Analyses would fill two rows of cards where six rows of one line do.
- **Keep a navigator sidebar on the Analysis page.** A persistent sidebar allows one-click switching between Analyses,
  but restores the global navigation chrome this design removes from the workbench and consumes horizontal space needed
  by the conversation region and two-pane tab area.
- **Nest the Analysis route under its Project (`/project/[projectId]/[analysisId]`).** Nesting makes the URL path mirror
  the workspace hierarchy and lets a user navigate up by editing the URL path. We rejected it because an `Analysis`
  already records its `project_id`: putting both IDs in the path reintroduces the possibility of a valid `analysisId`
  paired with the wrong `projectId`, requiring the same resolve-and-repair logic that removing `?project=` eliminated.
  The app bar's back link already navigates up to `/project/<projectId>` without needing the second ID in the URL.
- **Redirect `/` to `/project/<id>` when the caller belongs to exactly one Project.** This saves one click for
  single-Project curators on initial entry, but breaks the Project page's back link: clicking "Projects" on
  `/project/<id>` would navigate to `/` and immediately bounce back to `/project/<id>`, forcing the app bar chrome to
  become conditional on how many Projects the caller belongs to. Rendering `/` unconditionally keeps navigation
  predictable.
