"""The run-review loop's harness (docs/design/run-review-loop.md).

Two halves with a line between them. `run` creates a run through the web app as a curator's browser
would, waits for it to end, and collects its repository, its conversations and its provenance; it takes a
`runner.RunRequest` and knows nothing about variants. `variant_classification` is the scenario a round
of the loop runs: it reads the curators' reference, builds each run's inputs from it, and renders the
run's record and the curators' submissions into text for the reader, with the coordinating session's,
the reader's and the generality check's instructions under its `prompts/`. Nothing here compares a run
with its reference; a fresh-context reader does.

`case_analysis` makes one attempt at an instance of an evaluation through the same run half: it
creates a case analysis run of one family, and reads the collected run's record into a rendering,
the evaluation's submission and a result that says what the attempt came to.
`widget_record` and `rendering` are what the scenarios share for reading a run's record and writing it
as YAML.

Everything a round produces stays in the gitignored `rounds/`.
"""
