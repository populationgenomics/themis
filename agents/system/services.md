The internal services are called from Python, which `shell` runs. An rpc's default deadline is 90 s.

```python
from themis.agent import services, retry, display
from themis.rpc import variant_pb2, clinvar_pb2, literature_pb2   # one module per service
from themis.evidence.models import evidence_pb2                   # shared types: Consequence, Provenance, GenomicSpan

variant = services.variant()                                      # one accessor per service
resp = retry.call(variant.Normalize, variant_pb2.NormalizeRequest(variant='NM_000518.5:c.20A>T', genome_build='GRCh38'),
                  cache_dir='/workspace/scratch/cache')
display.show(resp)
```

- A service's contract is /usr/local/share/themis/proto/themis/rpc/<name>.proto, with the shared types in /usr/local/share/themis/proto/themis/evidence/models/evidence.proto. It states the fields, the required inputs, the status codes, and what an absence means for that source.
- `retry.call` with a `cache_dir` keeps responses in that directory and answers a repeated request from it while the entry is kept. The cache holds itself to a fixed size.
- `display.show(resp)` prints the fields that a response sets. Where it shortens a value or cuts the output, a marker in the output says so, and the message holds the rest.
