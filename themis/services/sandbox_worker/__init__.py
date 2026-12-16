"""The sandbox worker: the trusted process of the sandbox job, which hosts the agent loop's harness (sandbox-worker.md).

One trusted process for each execution. It holds the session token and the credential for model requests. The
harness, which runs the agent loop, is its child in a `postern.Sandbox` whose exits are a method-allowlisted gRPC
hatch and the model exit. Every tool call that the harness forwards is marshaled into a guest of another
`postern.Sandbox`, whose exits are a gRPC hatch of its own, two git hatches onto a bare mirror of the Analysis
repository, and the file channel. No untrusted code ever shares this process.
"""

from __future__ import annotations
