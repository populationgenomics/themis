---
paths:
  - "apps/harness/**/*"
  - "themis/services/sandbox_worker/**/*"
---

These directories integrate with the Claude API: `apps/harness` sends the agent's Messages API requests through
`pi-ai`'s Anthropic provider, and `themis/services/sandbox_worker` uses the Python `anthropic` SDK (the model exit to
the Messages API, the federation credentials, and the SDK's file tools in the guest).

The Messages API and both libraries diverge from training data and deprecate quickly: model IDs, `thinking` config, beta
headers and request fields all change. Before writing or modifying code here, verify against the installed library
source and the `claude-api` skill rather than recalled patterns.
