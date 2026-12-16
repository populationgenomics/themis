import { create } from "@bufbuild/protobuf";
import { timestampDate } from "@bufbuild/protobuf/wkt";
import type { ConversationId } from "@themis/session-storage/transcript";
import { requireInputs } from "@/lib/scenario";
import { ChecklistSchema, Svcv4ClassificationSchema } from "@/models/widgets";
import type { Analysis } from "@/models/workbench";
import { writePayload } from "@/widgets/asset";
import { fbn1Classification } from "@/widgets/svcv4-classification-fixture";
import { kickoffText } from "../../kickoff";
import { DEV_USER_EMAIL } from "./identity";
import { DOC_OCR, DOC_XML, XML_QUOTE } from "./literature";
import { type Call, FixtureSession, ROOT } from "./session";
import {
  AGENT,
  type SeedCommit,
  type SeedFiles,
  WORKING_DOCUMENT_PATH,
} from "./workspace-seed";

// The scripted run of a fixture Analysis. The script is a list of steps, and each step writes into
// the Analysis's session storage (./session.ts) what the agent loop would have stored by then. A
// poll plays one step, so a run advances at the pace it is watched at. A curator's turn is stored
// as a deployment stores it, and the run takes it up where it has got to
// (docs/design/conversation-view.md, "Offline, the same projection drives the surface").

/** The Sources paragraph as the agent first drafts it: the papers named, with neither
 *  the quotes nor the malformed reference the run later corrects it to carry. */
const SOURCES_DRAFT = `### Sources

The finding draws on :paper[${DOC_XML}].
A scanned source :paper[${DOC_OCR}] is also cited.`;

/** The same paragraph after the `edit`. Citation directives (`:paper` / `:quote`) the
 *  document pane renders as clickable citations — a locatable quote, a quote absent from
 *  its paper (the warning chip), and a malformed id (the broken-citation marker). The ids
 *  and quote come from the FixtureLiterature corpus. */
const SOURCES_FINAL = `### Sources

The finding draws on :paper[${DOC_XML}], specifically that :quote[${DOC_XML}, ${XML_QUOTE}].
A scanned source :paper[${DOC_OCR}] is also cited, though the phrase :quote[${DOC_OCR}, a sentence not present in the scan] cannot be located in it.
A malformed reference :paper[not-a-real-id] renders as broken.`;

/** The checklist the corrected document embeds, and where the agent writes it. */
const CHECKLIST_PATH = "assets/curator-checks.binpb";

/** The SVCv4 classification the corrected document embeds, and where the agent writes it. */
const CLASSIFICATION_PATH = "assets/svcv4.binpb";

/** An asset the corrected document names before the agent has written it: a mid-edit state, which
 *  the document pane draws as a placeholder. */
const UNWRITTEN_ASSET_PATH = "assets/pedigree.binpb";

/** What the corrected document adds after its Sources: the SVCv4 classification, the things the
 *  curator confirms, as a checklist widget, and a widget whose asset is still to come. */
const CHECKS_FINAL = `### Evidence assessment

::embed[${CLASSIFICATION_PATH}]

### Curator checks

::embed[${CHECKLIST_PATH}]

::embed[${UNWRITTEN_ASSET_PATH}]`;

/** The Sources paragraph and what follows it once the run corrects them. */
const EDITED_FINAL = `${SOURCES_FINAL}\n\n${CHECKS_FINAL}`;

/** The checklist's asset as the agent's helper writes it: the payload validated, wrapped in an
 *  Any and serialized. */
function checklistAsset(ticked: ReadonlySet<string>): Uint8Array {
  const checklist = create(ChecklistSchema, {
    items: [
      {
        id: "regulatory-finding",
        label: "The regulatory finding holds in the cited paper",
        citation: { docId: DOC_XML, quote: XML_QUOTE },
      },
      {
        id: "scanned-source",
        label: "The scanned source supports the finding",
        citation: { docId: DOC_OCR, quote: "" },
      },
      {
        id: "hello-binding",
        label: "The hello probe resolved this Analysis's own session",
      },
    ].map((item) => ({ ...item, checked: ticked.has(item.id) })),
  });
  return writePayload(ChecklistSchema, checklist);
}

/** The item a user ticked on a finished run's checklist, after the agent wrote it. */
const TICKED_ITEM = "hello-binding";

/** The document the agent writes at stage 2, before it corrects the Sources paragraph. */
function documentDraft(analysis: Analysis): string {
  return [
    "This working document was produced by the fixture backend to exercise the create → poll → document loop end to end.",
    "### Tool activity",
    "The agent wrote this file to `/workspace/working_document.md` and called the **hello** service over the forward leg in code mode.",
    "### hello result",
    `The **hello** probe resolved the injected session token to its binding — greeting \`${HELLO_GREETING}\`, analysis \`${analysis.id}\`, project \`${analysis.projectId}\`.`,
    SOURCES_DRAFT,
  ].join("\n\n");
}

/** The working document the run produces at its final stage: the draft with the `edit`
 *  applied. Derived rather than written out, so the edit the conversation shows and the
 *  document the pane serves cannot disagree. */
function renderDocument(analysis: Analysis): string {
  const draft = documentDraft(analysis);
  if (!draft.includes(SOURCES_DRAFT)) {
    throw new Error("the scripted edit does not apply to the drafted document");
  }
  return draft.replace(SOURCES_DRAFT, EDITED_FINAL);
}

/** The produced document bodies, v1 first: the draft the `write` lands, then the
 *  revision the `edit` corrects it to. Stage `documentVersion`s index into this. */
const DOCUMENT_VERSIONS: ReadonlyArray<(analysis: Analysis) => string> = [
  documentDraft,
  renderDocument,
];

/** The highest version the whole script produces. */
export const FINAL_DOC_VERSION = DOCUMENT_VERSIONS.length;

const HELLO_GREETING = "hello from the forward leg (note: forward-leg probe)";

/** The `hello` call's stdout: the greeting plus the binding the session token
 *  resolved to — the ids of the analysis actually being run. */
function helloOutput(analysis: Analysis): string {
  return [
    `greeting: ${HELLO_GREETING}`,
    `analysis: ${analysis.id}`,
    `project: ${analysis.projectId}`,
  ].join("\n");
}

const DOCUMENT_PATH = "/workspace/working_document.md";

/** Scratch the scripted agent invents for itself; only the working document is contract. */
const SCRATCH_NOTES_PATH = "/workspace/scratch-notes.md";

const CITATION_SCRIPT_PATH = "/workspace/count_citations.py";

const CITATION_SCRIPT = `import re
import sys

text = open(sys.argv[1], encoding="utf-8").read()
print("papers:", len(re.findall(r":paper\\[([^\\]]+)\\]", text)))
print("quotes:", len(re.findall(r":quote\\[([^\\]]+)\\]", text)))
`;

const CITATION_COMMAND = `python3 "${CITATION_SCRIPT_PATH}" "${DOCUMENT_PATH}"`;

/** What the citation script prints for a document — derived from the same text the run
 *  writes, so the count and the document cannot disagree. */
function citationCounts(markdown: string): string {
  const found = (directive: string) =>
    markdown.split(`:${directive}[`).length - 1;
  return `papers: ${found("paper")}\nquotes: ${found("quote")}`;
}

/** Lines as a file carries them: a trailing newline ends the last line, rather than
 *  opening an empty one after it. */
function lineCount(text: string): number {
  return (text.endsWith("\n") ? text.slice(0, -1) : text).split("\n").length;
}

const HELLO_COMMAND = `python3 - <<'EOF'
from themis.agent import services
from themis.rpc import hello_pb2

reply = services.hello().SayHello(hello_pb2.SayHelloRequest(note="forward-leg probe"))
print("greeting:", reply.greeting)
print("analysis:", reply.analysis_id)
print("project:", reply.project_id)
EOF`;

const FREQUENCY_COMMAND = `python3 - <<'EOF'
from themis.agent import services

print(services.gnomad().joint_frequency(transcript, hgvs_c))
EOF`;

const LITERATURE_BRIEF =
  "Search the corpus for **functional evidence** on this variant — literature sweep only; I own the judgement and the codes.\n\nReturn every paper that reports an assay, and for each:\n\n- the assay type (transactivation, minigene, RNA from patient cells)\n- what it showed, quoting the exact sentence with the measurement\n- whether controls were run";

const LITERATURE_REPLY =
  "## Functional evidence — two corpus papers\n\n1. **Transactivation assay**: activity reduced to **21% of wild type** in a luciferase reporter; benign and pathogenic controls behaved as expected.\n2. **Minigene splicing assay**: no effect on splicing — the transcript is spliced normally, so the loss of function is not splice-mediated.\n\nNo patient-RNA study exists in the corpus; the abstract-only literature reports none either.";

const FREQUENCY_BRIEF =
  "Pull the gnomAD v4 joint frequency for this variant and say whether it clears the gene's BA1 threshold.";

const FREQUENCY_REPLY =
  "gnomAD v4 joint: 3 alleles in 1,613,730, allele frequency 1.9e-06. That is two orders of magnitude under the 0.001 BA1 threshold, so BA1 does not apply.";

const SPLICE_BRIEF =
  "Read the SpliceAI2 scores for this variant and say whether a splice effect is predicted.";

const VALIDITY_BRIEF =
  "Read ClinGen's gene–disease validity classification for this gene.";

/** The provider's explanation of a response refused under the cyber policy. */
const CYBER_REFUSAL =
  "This request triggered restrictions on violative cyber content and was blocked under Anthropic's Usage Policy. To learn more, see https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback.";

const OVERLOADED = "529 overloaded_error: Overloaded";

/** The request id a fixture kickoff is stored under. */
const KICKOFF_ID = "kickoff";

/** What a step works on. The two sub-agents' conversations are set once the fan-out has started
 *  them. */
interface Play {
  readonly analysis: Analysis;
  readonly session: FixtureSession;
  literature?: ConversationId;
  frequency?: ConversationId;
}

/** One step of a script. It returns the working-document version that the agent has committed by
 *  the end of it, where it commits one. */
interface Step {
  /** The name a seeded run is held after. */
  readonly name?: string;
  play(play: Play): number | undefined;
}

/** A run and what is left of its script. */
export interface ScriptedRun {
  readonly play: Play;
  /** The script's steps that have not played. */
  script: Step[];
  /** The steps in which the agent takes up a curator's turn, which play before the script. */
  takeUps: Step[];
  /** How many of a curator's turns the run has taken up. */
  turnsTaken: number;
  /** A held run plays nothing until a curator sends a turn or stops it. */
  held: boolean;
}

function child(id: ConversationId | undefined): ConversationId {
  if (id === undefined) throw new Error("the sub-agent has not been started");
  return id;
}

const read = (id: string, path: string): Call => ({
  id,
  name: "read",
  input: { file_path: path, view_range: [1, 120] },
});

const start = (name: string, brief: string): Call => ({
  id: `call-${name}`,
  name: "subagent",
  input: { action: "start", name, brief },
});

const editSources: Call = {
  id: "call-edit",
  name: "edit",
  input: {
    file_path: DOCUMENT_PATH,
    old_string: SOURCES_DRAFT,
    new_string: EDITED_FINAL,
  },
};

const startLiterature = start("literature", LITERATURE_BRIEF);
const startFrequency = start("frequency", FREQUENCY_BRIEF);

/** The fan-out: the coordinator's response with both start calls, and the two sub-agents begun. */
function fanOut(play: Play): void {
  const { session } = play;
  session.calls(
    ROOT,
    "Delegating the evidence gathering: one pass over the literature corpus, one population-frequency check.",
    [startLiterature, startFrequency],
  );
  play.literature = session.startsSubagent(
    startLiterature.id,
    "literature",
    LITERATURE_BRIEF,
  );
  play.frequency = session.startsSubagent(
    startFrequency.id,
    "frequency",
    FREQUENCY_BRIEF,
  );
}

/** Both sub-agents at work: the literature sweep has read its hits, and the frequency query runs. */
function subagentsWork(play: Play): void {
  const { session } = play;
  const literature = child(play.literature);
  session.calls(
    literature,
    "Searching the corpus for assay reports, then reading each hit.",
    [
      {
        id: "call-grep",
        name: "grep",
        input: { pattern: "transactivation|minigene", path: "/corpus" },
      },
    ],
  );
  session.returns(
    literature,
    "call-grep",
    `/corpus/${DOC_XML}.md\n/corpus/${DOC_OCR}.md`,
  );
  session.calls(literature, undefined, [
    read("call-read-hit", `/corpus/${DOC_XML}.md`),
  ]);
  session.returns(literature, "call-read-hit", XML_QUOTE);
  const frequency = child(play.frequency);
  session.calls(
    frequency,
    "Querying the gnomAD v4 joint callset over the forward leg.",
    [
      {
        id: "call-gnomad",
        name: "shell",
        input: {
          command: FREQUENCY_COMMAND,
          intent: "read the gnomAD v4 joint frequency",
        },
      },
    ],
  );
  session.prints(frequency, "call-gnomad", "querying the joint callset…\n");
}

/** The frequency sub-agent's query returns, and it answers. */
function frequencyAnswers(play: Play): void {
  const { session } = play;
  const frequency = child(play.frequency);
  session.returns(
    frequency,
    "call-gnomad",
    "AC=3 AN=1613730 AF=1.9e-06 popmax=nfe",
  );
  session.answers(frequency, FREQUENCY_REPLY);
  session.reports(frequency, FREQUENCY_REPLY);
}

/** The names of the steps a seeded run can be held after. */
export const HELD_AFTER = {
  fanOutStarted: "fan-out started",
  oneAnswered: "one sub-agent answered",
  editInFlight: "edit in flight",
} as const;

/** The scripted run of a classification, from the kickoff's first response to the final answer. */
function script(): Step[] {
  return [
    {
      play: ({ session }) => {
        session.streams(ROOT, "Starting the run. Reading the workspace");
        return undefined;
      },
    },
    {
      play: ({ session, analysis }) => {
        session.calls(
          ROOT,
          "Starting the run. Reading the workspace and preparing to write the working document.",
          [
            read("call-read", DOCUMENT_PATH),
            {
              id: "call-write",
              name: "write",
              input: {
                file_path: DOCUMENT_PATH,
                content: documentDraft(analysis),
              },
            },
          ],
        );
        session.returns(
          ROOT,
          "call-read",
          `read: ${DOCUMENT_PATH}: No such file or directory`,
          true,
        );
        return undefined;
      },
    },
    {
      play: ({ session, analysis }) => {
        session.returns(
          ROOT,
          "call-write",
          `wrote ${lineCount(documentDraft(analysis))} lines to ${DOCUMENT_PATH}`,
        );
        return 1;
      },
    },
    {
      name: HELD_AFTER.fanOutStarted,
      play: (play) => {
        fanOut(play);
        return undefined;
      },
    },
    {
      play: (play) => {
        subagentsWork(play);
        play.session.streams(ROOT, "While the two delegations run, I'll");
        return undefined;
      },
    },
    {
      name: HELD_AFTER.oneAnswered,
      play: (play) => {
        const { session } = play;
        const literature = child(play.literature);
        session.answers(literature, LITERATURE_REPLY);
        session.reports(literature, LITERATURE_REPLY);
        return undefined;
      },
    },
    {
      play: (play) => {
        const { session } = play;
        frequencyAnswers(play);
        session.calls(
          ROOT,
          "While the two delegations run, I'll check the draft's citations.",
          [
            {
              id: "call-script",
              name: "write",
              input: {
                file_path: CITATION_SCRIPT_PATH,
                content: CITATION_SCRIPT,
              },
            },
            {
              id: "call-citations",
              name: "shell",
              input: {
                command: CITATION_COMMAND,
                intent: "count the citation directives the draft carries",
              },
            },
            {
              id: "call-hello",
              name: "shell",
              input: {
                command: HELLO_COMMAND,
                intent: "call the hello service over the forward leg",
              },
            },
          ],
        );
        session.returns(
          ROOT,
          "call-script",
          `wrote ${lineCount(CITATION_SCRIPT)} lines to ${CITATION_SCRIPT_PATH}`,
        );
        session.prints(ROOT, "call-citations", "papers: 2\n");
        return undefined;
      },
    },
    {
      play: ({ session, analysis }) => {
        session.returns(
          ROOT,
          "call-citations",
          citationCounts(documentDraft(analysis)),
        );
        session.returns(ROOT, "call-hello", helloOutput(analysis));
        return undefined;
      },
    },
    {
      name: HELD_AFTER.editInFlight,
      play: ({ session }) => {
        session.calls(ROOT, undefined, [editSources]);
        return undefined;
      },
    },
    {
      play: ({ session }) => {
        session.returns(
          ROOT,
          editSources.id,
          `applied 1 edit to ${DOCUMENT_PATH}`,
        );
        session.answers(
          ROOT,
          `Wrote the working document, confirmed the **hello** probe over the forward leg, and corrected the Sources paragraph. The regulatory finding is supported by :paper[${DOC_XML}]. The run is now complete.`,
        );
        return 2;
      },
    },
  ];
}

/** The steps in which the agent takes up the curator's turn `text`, the `ordinal`th of the run:
 *  a note of it, and then a reply. The reply ends the run where the script has nothing left. */
function takeUp(text: string, ordinal: number, last: () => boolean): Step[] {
  const callId = `call-direction-${ordinal}`;
  return [
    {
      play: ({ session }) => {
        session.calls(ROOT, undefined, [
          {
            id: callId,
            name: "write",
            input: {
              file_path: SCRATCH_NOTES_PATH,
              content: `## Curator direction ${ordinal}\n\n${text}\n`,
            },
          },
        ]);
        return undefined;
      },
    },
    {
      play: ({ session }) => {
        session.returns(
          ROOT,
          callId,
          `wrote direction ${ordinal} to ${SCRATCH_NOTES_PATH}`,
        );
        const reply = `Taking that up: **${firstLine(text)}**\n\nRecorded in the scratch notes \`${SCRATCH_NOTES_PATH}\` and folded into the next pass over the working document.`;
        if (last()) session.answers(ROOT, reply);
        else session.says(ROOT, reply);
        return undefined;
      },
    },
  ];
}

/** A turn's opening line, for the reply that quotes it back. Bounded so a pasted paragraph does
 *  not become the whole narration. */
function firstLine(text: string): string {
  const line = text.trim().split("\n", 1)[0] ?? "";
  return line.length > 120 ? `${line.slice(0, 119)}…` : line;
}

/** A new run for `analysis`, with its kickoff stored and no worker started. Raises for an Analysis
 *  without a model, which is one that no run drives. */
export function newRun(analysis: Analysis): ScriptedRun {
  if (analysis.modelId === undefined || analysis.createdAt === undefined) {
    throw new Error(`analysis ${analysis.id} states no model to run on`);
  }
  const session = new FixtureSession(
    analysis.modelId,
    timestampDate(analysis.createdAt).getTime(),
  );
  session.appendInbound(KICKOFF_ID, {
    kind: "kickoff",
    text: kickoffText(requireInputs(analysis)),
  });
  return {
    play: { analysis, session },
    script: script(),
    takeUps: [],
    turnsTaken: 0,
    held: false,
  };
}

/** Whether the run has nothing left to play: no worker holds it and no message waits. */
export function isSettled(run: ScriptedRun): boolean {
  const { session } = run.play;
  return !session.holdsLease() && session.nextUnread() === undefined;
}

function queueTakeUps(run: ScriptedRun, turns: readonly string[]): void {
  for (const text of turns) {
    run.turnsTaken += 1;
    run.takeUps.push(
      ...takeUp(text, run.turnsTaken, () => run.script.length === 0),
    );
  }
}

/** Play one step, as one poll does: a worker starts where the session has work and none holds it,
 *  a waiting message is taken, the agent takes up a turn, or the script goes on. Returns the
 *  working-document version committed by the step, where it commits one. */
export function advance(run: ScriptedRun): number | undefined {
  if (run.held) return undefined;
  const { session } = run.play;
  const unread = session.nextUnread();
  if (!session.holdsLease()) {
    if (unread !== undefined) session.workerStarts();
    return undefined;
  }
  if (unread !== undefined) {
    if (unread.turn.kind === "interrupt") {
      session.interrupts(unread.requestId);
      // What the interrupt cut off never plays.
      run.script = [];
      run.takeUps = [];
      return undefined;
    }
    const placed = session.deliver(unread.requestId);
    // The kickoff's run is the script. A later turn that starts a run is taken up at once, behind
    // the turns that an interrupt left held.
    if (unread.turn.kind === "steer") queueTakeUps(run, placed);
    return undefined;
  }
  const [takeUpStep] = run.takeUps;
  if (takeUpStep !== undefined) {
    run.takeUps = run.takeUps.slice(1);
    return takeUpStep.play(run.play);
  }
  if (session.holdsInputToPlace(ROOT) && !session.inRound(ROOT)) {
    queueTakeUps(run, session.placeHeld(ROOT));
    return undefined;
  }
  const [step] = run.script;
  if (step !== undefined) {
    run.script = run.script.slice(1);
    return step.play(run.play);
  }
  if (session.running().length === 0) session.workerExits();
  return undefined;
}

/** Play the run until the step named `name` has played, and hold it there. Returns the highest
 *  working-document version committed on the way. */
export function holdAfter(run: ScriptedRun, name: string): number {
  let version = 0;
  for (;;) {
    const next = run.script[0];
    if (next === undefined) {
      throw new Error(`the script has no step named ${name}`);
    }
    version = Math.max(version, advance(run) ?? 0);
    if (next.name === name && run.script[0] !== next) break;
  }
  run.held = true;
  return version;
}

/** Play the run to its end. Returns the highest working-document version committed. */
export function finish(run: ScriptedRun): number {
  let version = 0;
  while (!isSettled(run)) version = Math.max(version, advance(run) ?? 0);
  return version;
}

/** A curator's turn, stored as a deployment stores one. It releases a held run. */
export function steer(run: ScriptedRun, requestId: string, text: string): void {
  run.play.session.appendInbound(requestId, { kind: "steer", text });
  run.held = false;
}

/** A stored interrupt, which releases a held run too. */
export function interrupt(run: ScriptedRun, requestId: string): void {
  run.play.session.appendInbound(requestId, { kind: "interrupt" });
  run.held = false;
}

/** A run whose kickoff waits while its worker's start has failed: once, with another start to
 *  come, or so often that no further one is tried. */
export function startFailedRun(
  analysis: Analysis,
  givenUp: boolean,
): ScriptedRun {
  const run = newRun(analysis);
  run.play.session.startFails(
    "The worker could not restore the workspace: the sheaf service did not answer within 60 s.",
    givenUp,
  );
  run.held = true;
  return run;
}

/** A run whose kickoff the agent loop could not take. */
export function undeliveredKickoffRun(analysis: Analysis): ScriptedRun {
  const run = newRun(analysis);
  run.play.session.failInbound(
    KICKOFF_ID,
    "This deployment's agent does not know the model that the Analysis was created with.",
  );
  run.script = [];
  return run;
}

/** A run that ended in refusals: the literature sub-agent's response was refused, the frequency
 *  sub-agent answered, and then the coordinator's own response was refused. */
export function refusedRun(analysis: Analysis): ScriptedRun {
  const run = newRun(analysis);
  holdAfter(run, HELD_AFTER.fanOutStarted);
  const { session } = run.play;
  const refused = {
    stopReason: "error",
    errorMessage: CYBER_REFUSAL,
    refusal: true,
  } as const;
  subagentsWork(run.play);
  session.ends(child(run.play.literature), undefined, refused, true);
  frequencyAnswers(run.play);
  session.placeHeld(ROOT);
  session.ends(ROOT, undefined, refused, true);
  session.workerExits();
  run.script = [];
  run.held = false;
  return run;
}

/** A run held in the middle of its work, with every state of the conversation region on show: a
 *  response that failed and was retried, a compaction, four sub-agents (answered, running, stopped
 *  and failed), an answer being streamed, a turn that waits and one that was not delivered. */
export function showcaseRun(analysis: Analysis): ScriptedRun {
  const run = newRun(analysis);
  const { session } = run.play;
  session.workerStarts();
  session.deliver(KICKOFF_ID);
  session.calls(
    ROOT,
    "I'll start from the ClinVar record, then the frequencies.",
    [read("call-read", DOCUMENT_PATH)],
  );
  session.returns(
    ROOT,
    "call-read",
    `read: ${DOCUMENT_PATH}: No such file or directory`,
    true,
  );
  session.ends(
    ROOT,
    undefined,
    { stopReason: "error", errorMessage: OVERLOADED },
    false,
  );
  session.compacts(
    ROOT,
    "The curator asked for a classification of the variant. The ClinVar record has three submissions, two with criteria, and the working document does not exist yet.",
  );
  const startSplice = start("splice", SPLICE_BRIEF);
  const startValidity = start("validity", VALIDITY_BRIEF);
  session.calls(ROOT, "Delegating the evidence gathering to four sub-agents.", [
    startLiterature,
    startFrequency,
    startSplice,
    startValidity,
  ]);
  run.play.literature = session.startsSubagent(
    startLiterature.id,
    "literature",
    LITERATURE_BRIEF,
  );
  run.play.frequency = session.startsSubagent(
    startFrequency.id,
    "frequency",
    FREQUENCY_BRIEF,
  );
  const splice = session.startsSubagent(startSplice.id, "splice", SPLICE_BRIEF);
  const validity = session.startsSubagent(
    startValidity.id,
    "validity",
    VALIDITY_BRIEF,
  );
  subagentsWork(run.play);
  session.answers(child(run.play.literature), LITERATURE_REPLY);
  session.reports(child(run.play.literature), LITERATURE_REPLY);
  session.streams(splice, "The scores for the acceptor site are");
  session.ends(
    validity,
    undefined,
    { stopReason: "error", errorMessage: OVERLOADED },
    true,
  );
  session.calls(
    ROOT,
    "The minigene assay settles the splice question, so I'll stop that sub-agent.",
    [
      {
        id: "call-stop-splice",
        name: "subagent",
        input: { action: "stop", name: "splice" },
      },
    ],
  );
  session.aborts(splice);
  session.returns(ROOT, "call-stop-splice", "Stopped splice.");
  session.placeHeld(ROOT);
  session.streams(
    ROOT,
    "The transactivation assay shows activity reduced to 21% of wild type, with controls, so the functional evidence",
  );
  session.appendInbound("showcase-undelivered", {
    kind: "steer",
    text: "Use the attached pedigree for the segregation evidence.",
  });
  session.failInbound(
    "showcase-undelivered",
    "The message refers to an attachment, and this deployment's agent takes text alone.",
  );
  session.appendInbound("showcase-queued", {
    kind: "steer",
    text: "Also check the splice predictions.",
  });
  run.script = [];
  run.held = true;
  return run;
}

/** The markdown for a produced document version (1-based). Throws on a version the
 *  run never produces. */
export function documentMarkdown(analysis: Analysis, version: number): string {
  const render = Number.isInteger(version)
    ? DOCUMENT_VERSIONS[version - 1]
    : undefined;
  if (render === undefined) {
    throw new Error(`no such document version: ${version}`);
  }
  return render(analysis);
}

/** The files the agent's commit of a document version (1-based) writes: the working document, and
 *  each asset that version embeds and the agent has written. Throws on a version the run never
 *  produces. */
export function documentFiles(analysis: Analysis, version: number): SeedFiles {
  const markdown = documentMarkdown(analysis, version);
  return version === FINAL_DOC_VERSION
    ? {
        [WORKING_DOCUMENT_PATH]: markdown,
        [CHECKLIST_PATH]: checklistAsset(new Set()),
        [CLASSIFICATION_PATH]: writePayload(
          Svcv4ClassificationSchema,
          fbn1Classification(),
        ),
      }
    : { [WORKING_DOCUMENT_PATH]: markdown };
}

/** A finished run's history: the agent's commit of each document version, then a user's tick on
 *  its checklist, committed as the workbench commits one. */
export function finishedHistory(analysis: Analysis): SeedCommit[] {
  const agent = Array.from({ length: FINAL_DOC_VERSION }, (_, i) => ({
    files: documentFiles(analysis, i + 1),
    author: AGENT,
    message: `Working document, version ${i + 1}`,
  }));
  return [
    ...agent,
    {
      files: { [CHECKLIST_PATH]: checklistAsset(new Set([TICKED_ITEM])) },
      author: { name: DEV_USER_EMAIL, email: DEV_USER_EMAIL },
      message: `Tick items[${TICKED_ITEM}].checked in ${CHECKLIST_PATH}`,
    },
  ];
}
