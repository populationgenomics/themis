# syntax=docker/dockerfile:1

# The self-hosted sandbox worker image (sandbox-worker.md §"The guest's world is assembled at build
# time"). Build context is the repo ROOT (`docker build -f themis/services/sandbox_worker/Dockerfile .`).
# One trusted process: it holds the session token and the credential for model requests, hosts the harness
# that runs the agent loop, and marshals every tool call into a bubblewrap sandbox whose exits are
# the hello/evidence-forwarding hatch and the two git hatches onto the Analysis repository's mirror.
#
# The stages: worker deps (uv), the SQL engine's `httpfs` extension (fetched in a stage per architecture),
# the curated guest rootfs, the harness and its root file system, then assemble. The guest rootfs is bound
# read-only at runtime by postern (SandboxProfile(rootfs='/opt/guest-root')), with no runtime container engine:
# Docker builds it at *build* time.
# A named stage rather than `COPY --from=<image>`: Dependabot updates images on FROM lines only.
FROM ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0 AS uv
# Same Bun as CI (.github/actions/setup-bun), apps/web/Dockerfile and each workspace member's @types/bun.
FROM oven/bun:1.4.2@sha256:9114c058aeae42162ee16dd5084b95fe9473970bb6bcb5b232ab1630f0546895 AS bun
FROM python:3.13.16-slim-trixie@sha256:cf50a4f6ac4f026458b08d5222023d700ac806410dff5e9ca8728fa44f2b850f AS base
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
# The base image ships the standard library without bytecode, and PYTHONDONTWRITEBYTECODE stops a process caching
# its own; each image compiles its /app tree the same way after its last COPY.
RUN python -m compileall -q /usr/local/lib/python3.13

# --- worker deps: postern[grpc], the SDK's federation credentials and the internal-service client, from the
#     committed lock. ---
FROM base AS build
COPY --from=uv /uv /uvx /bin/
ENV UV_PYTHON_DOWNLOADS=0 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --group sandbox_worker --python 3.13

# --- the SQL engine's `httpfs` extension, which the engine reads a file at an HTTP address with: a session's
#     files reach the guest through the file channel (family-data.md). The engine's wheel is built without the
#     extension and the guest can download nothing, so it comes from DuckDB's extension repository at build, for
#     the engine's version and the image's platform, pinned by SHA-256 for each architecture. Dependabot reads
#     FROM lines only, so a new engine version is a hand edit of both ADD lines and of the fetch in
#     .github/workflows/tests.yml. The repository holds one file for a version and platform and can replace it
#     in place, which fails the build until the checksums are edited. ---
FROM base AS httpfs-amd64
ADD --checksum=sha256:ee6c7d7e60a5da1b6f6bf6156b4298b55ddce0496a5bfe628bd6ab6d47eb8e3e \
    https://extensions.duckdb.org/v2.0.0/linux_amd64/httpfs.duckdb_extension.gz /tmp/httpfs.duckdb_extension.gz
FROM base AS httpfs-arm64
ADD --checksum=sha256:f524888fc7d74cc0c6c4a8f7ed5beedac5b12e71cb426503f882c72ce6afbd43 \
    https://extensions.duckdb.org/v2.0.0/linux_arm64/httpfs.duckdb_extension.gz /tmp/httpfs.duckdb_extension.gz
FROM httpfs-${TARGETARCH} AS httpfs

# --- the guest rootfs: ONLY what sandboxed model code needs — the interpreter, grpcio, the SQL engine, and
#     the guest SDK. This stage's whole filesystem becomes the guest's world, so the guest sees none of the
#     worker's userland or credentials. ---
FROM base AS guest
# The agent's git, and the system gitconfig its clone of the Analysis repository needs: `ext::` is how git reaches
# the stream hatch and is gated behind protocol.ext.allow; the identity is what its commits carry; a pull rebases,
# since the push hook refuses a merge that takes in a user's edit to a widget asset. postern binds only the rootfs's
# /usr, /lib and /bin, so the worker binds this file into the guest's /etc on its own.
#
# samtools, bcftools and tabix are the distribution's, for a family's CRAMs and bgzipped VCFs, which a reader takes
# by HTTP through the file channel (family-data.md): the agent reads those with pysam, installed below, and has the
# command-line tools beside it. The build fails if one of them cannot run here. libcurl4 is the distribution's
# libcurl under the file name pysam's wheel loads it by; the distribution's htslib brings it under another name.
#
# The packages after those are the distribution's standard command-line tools for the agent's shell: text and table
# processing, archives and compression, a pager, a database shell, interval arithmetic, and reports on processes
# and on a command's time and memory. The guest has no network: curl is there for the file channel's loopback
# address. The check in the runtime stage fails the build if the root lacks a command of any package named here.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git samtools bcftools tabix libcurl4 \
        time gawk jq less file bc tree xxd bsdextrautils procps ripgrep patch \
        bzip2 xz-utils zstd zip unzip sqlite3 bedtools datamash curl \
    && rm -rf /var/lib/apt/lists/* \
    && samtools --version \
    && bcftools --version \
    && tabix --version \
    && git config --system protocol.ext.allow always \
    && git config --system pull.rebase true \
    && git config --system user.name 'Themis agent' \
    && git config --system user.email 'agent@localhost'
# Install the guest's grpcio/protobuf from the committed lock (not a floating pip install) so it inherits the
# 7-day age gate and the same pins as the worker. The lock + uv are bind-mounted, not copied, so no build
# tooling lands in the rootfs; --only-group guest + --no-deps install exactly the locked set, and the export
# carries the lock's hashes, which pip holds every file it installs to.
RUN --mount=type=bind,source=pyproject.toml,target=/tmp/uvproj/pyproject.toml \
    --mount=type=bind,source=uv.lock,target=/tmp/uvproj/uv.lock \
    --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    uv export --frozen --no-emit-project --only-group guest --project /tmp/uvproj \
    | pip install --no-cache-dir --no-deps --require-hashes -r /dev/stdin
# pysam is a compiled extension over the htslib its wheel carries: the build fails if it does not load here.
RUN python -c 'import pysam; print(pysam.__version__, pysam.samtools.version().splitlines()[0])'
# Each reader takes a file of a session as an `http://` address, and each gets its HTTP reader from somewhere
# else. The distribution's htslib loads it as a plugin, which `tabix`, linked to a copy of htslib of its own, finds
# only while the package of the shared library is installed. pysam's wheel carries no libcurl and loads
# `libcurl.so.4` when it first opens an address. A reader that lacks its HTTP reader answers such an address with
# "Protocol not supported". So each is given an address on which nothing listens, and the build fails unless it
# got as far as a refused connection, which needs no network. `tee` leaves what each reader said in the build's log.
RUN samtools view http://127.0.0.1:1/absent.cram 2>&1 | tee /dev/stderr | grep -q 'Connection refused' \
    && bcftools view http://127.0.0.1:1/absent.vcf.gz 2>&1 | tee /dev/stderr | grep -q 'Connection refused' \
    && tabix http://127.0.0.1:1/absent.vcf.gz chr1 2>&1 | tee /dev/stderr | grep -q 'Connection refused' \
    && python -c 'import pysam; pysam.AlignmentFile("http://127.0.0.1:1/absent.cram")' 2>&1 \
        | tee /dev/stderr | grep -q 'Connection refused'
# The guest's contract tree (themis/services/sandbox_worker/guest_contract, generated by regen): `python/` is the
# stubs the model dials the hatch with (`from themis.rpc import hello_pb2_grpc` and the per-source equivalents),
# generated from `proto/`, the exposed contracts cut to the rpcs the hatch admits and the types they reach, which
# lands beside them for the model to read. Nothing in either half names a capability the guest lacks.
# `test_guest_rootfs.py` holds the stage to these two directories and to the import closure of everything it
# lands. The clinvar and literature stubs reach the upstream record schemas (`clinvar_proto`, `pubmed_proto`),
# wheels the `guest` group installs above; `themis/rpc` and `themis/evidence/models` take no `__init__.py` and resolve as namespace packages under
# the `themis` package this stage touches into place. Then the code-mode `services`, `retry`, `display`, `fulltext`,
# `widgets`, `sql`, `candidate_diagnoses` and `transcript_map` helpers (shipped under `themis.agent.` — the stable names the agent's prompt imports) with the
# `channel` the accessors ride, the working-document linter, the SVCv4 scoring library, and the widgets library: the
# payload stubs and the asset contract the `widgets` helper writes through and the linter reads through, with the
# buf.validate stub protovalidate reads their rules off (the `protovalidate` wheel ships none), and the payload
# schemas for the model to read. The `sql` helper opens DuckDB, a wheel the `guest` group installs above, and finds
# a session's sets of annotation tables among the names the file channel lists, by the guest layout's own module,
# which the worker checks each name against. It finds the PanelApp Australia snapshot among them by the module of
# the snapshot's names, under which the worker serves it.
COPY themis/services/sandbox_worker/guest_contract/python/ /usr/local/lib/python3.13/site-packages/
COPY themis/services/sandbox_worker/guest_contract/proto/ /usr/local/share/themis/proto/
# A library ships as its modules and data, never as its directory: its `tests/` must not reach the guest.
COPY themis/document_linter/*.py /usr/local/lib/python3.13/site-packages/themis/document_linter/
COPY themis/svcv4/*.py /usr/local/lib/python3.13/site-packages/themis/svcv4/
COPY themis/svcv4/models/*.py themis/svcv4/models/*.pyi /usr/local/lib/python3.13/site-packages/themis/svcv4/models/
COPY themis/svcv4/data /usr/local/lib/python3.13/site-packages/themis/svcv4/data
COPY themis/widgets/*.py /usr/local/lib/python3.13/site-packages/themis/widgets/
COPY themis/widgets/models/*.py themis/widgets/models/*.pyi /usr/local/lib/python3.13/site-packages/themis/widgets/models/
COPY buf/validate/validate_pb2.py buf/validate/validate_pb2.pyi /usr/local/lib/python3.13/site-packages/buf/validate/
COPY schema/proto/themis/widgets/models/*.proto /usr/local/share/themis/widgets/
COPY themis/family_data/__init__.py themis/family_data/guest_paths.py /usr/local/lib/python3.13/site-packages/themis/family_data/
COPY themis/reference_data/__init__.py themis/reference_data/panelapp_australia_snapshot.py \
    themis/reference_data/spliceai2_scores.py /usr/local/lib/python3.13/site-packages/themis/reference_data/
COPY themis/services/sandbox_worker/guest/services.py themis/services/sandbox_worker/guest/channel.py \
    themis/services/sandbox_worker/guest/retry.py themis/services/sandbox_worker/guest/display.py \
    themis/services/sandbox_worker/guest/fulltext.py themis/services/sandbox_worker/guest/widgets.py \
    themis/services/sandbox_worker/guest/sql.py themis/services/sandbox_worker/guest/candidate_diagnoses.py \
    themis/services/sandbox_worker/guest/transcript_map.py \
    /usr/local/lib/python3.13/site-packages/themis/agent/
# The entry point the worker launches for each file-tool call, run by path (worker.py `_GUEST_FILE_TOOL`).
COPY themis/services/sandbox_worker/guest/file_tool.py /usr/local/lib/python3.13/site-packages/themis/agent/
# The shim the worker launches for each `shell` call, run by path (worker.py `_GUEST_SHELL`). It runs the command
# under /bin/bash, so the build fails if the rootfs has no bash there.
COPY themis/services/sandbox_worker/guest/shell.py /usr/local/lib/python3.13/site-packages/themis/agent/
RUN /bin/bash -c '[[ -n $BASH_VERSION ]]'
# The arguments a ripgrep in the guest starts from, at the two paths a launch names one of in RIPGREP_CONFIG_PATH
# (worker.py `_GUEST_RIPGREP_CONFIG` and `_GUEST_GREP_TOOL_RIPGREP_CONFIG`). ripgrep by itself passes over hidden
# files and the files git ignores. The Anthropic SDK's `grep` file tool searches with `rg` when the PATH holds one,
# and the second file is for the launches that serve it.
COPY themis/services/sandbox_worker/guest/ripgreprc themis/services/sandbox_worker/guest/ripgreprc-grep-tool \
    /usr/local/share/themis/
# ripgrep warns and searches without a config it cannot find, and `rg --version` exits 0 under a config it rejects.
# So each config is put to a search whose one match lies in a hidden directory that an ignore rule covers: ripgrep
# exits 1 where it read no config, or one that leaves it passing over hidden files or ignored ones, and 2 where the
# config holds an argument this version does not take. Each fails the build. The rule is in both files ripgrep reads
# one from, since an argument can turn off either file alone, and ripgrep reads `.gitignore` only in a tree that
# holds a `.git`.
RUN mkdir -p /tmp/ripgrep-proof/.hidden /tmp/ripgrep-proof/.git \
    && echo '*' > /tmp/ripgrep-proof/.ignore \
    && echo '*' > /tmp/ripgrep-proof/.gitignore \
    && echo needle > /tmp/ripgrep-proof/.hidden/file \
    && RIPGREP_CONFIG_PATH=/usr/local/share/themis/ripgreprc rg -q -e needle -- /tmp/ripgrep-proof \
    && RIPGREP_CONFIG_PATH=/usr/local/share/themis/ripgreprc-grep-tool rg -q -e needle -- /tmp/ripgrep-proof \
    && rm -r /tmp/ripgrep-proof
RUN touch /usr/local/lib/python3.13/site-packages/themis/__init__.py \
    /usr/local/lib/python3.13/site-packages/themis/agent/__init__.py
# The engine's `httpfs` extension, unpacked to the path the `sql` helper loads it from (`sql.HTTPFS_EXTENSION`) and
# readable by every user, since the guest runs as a user of its own. The engine refuses a file that was built for
# another version or platform, and one its keys do not verify. So the build fails unless the engine installed
# above loads the extension from the path the helper landed above names. `test_guest_rootfs.py` holds the path
# here to the helper's.
RUN --mount=type=bind,from=httpfs,source=/tmp/httpfs.duckdb_extension.gz,target=/tmp/httpfs.duckdb_extension.gz \
    mkdir -p /usr/local/lib/duckdb \
    && gunzip -c /tmp/httpfs.duckdb_extension.gz > /usr/local/lib/duckdb/httpfs.duckdb_extension \
    && chmod 0644 /usr/local/lib/duckdb/httpfs.duckdb_extension \
    && python -c 'import duckdb; from themis.agent import sql; engine = duckdb.connect(); \
        engine.execute(f"LOAD {str(sql.HTTPFS_EXTENSION)!r}"); \
        loaded = engine.execute("SELECT loaded FROM duckdb_extensions() WHERE extension_name = ?", ["httpfs"]); \
        assert loaded.fetchone() == (True,)'
# The modules copied above ship without bytecode and the rootfs is bound read-only, so every guest launch that ran
# Python would recompile what it imports; the base stage compiled the standard library.
RUN python -m compileall -q /usr/local/lib/python3.13/site-packages

# --- the harness: the process that runs the agent loop (apps/harness), built as one executable from the Bun
#     workspace at the repository root, which holds the lockfile and the install settings with the release-age
#     gate. The install reads each member's package.json, and skips a member that is not copied, so the web
#     app's dependencies stay out of this stage. ---
FROM bun AS harness
WORKDIR /repo
COPY package.json bun.lock bunfig.toml ./
COPY apps/harness/package.json apps/harness/package.json
COPY packages/session-storage/package.json packages/session-storage/package.json
RUN --mount=type=cache,target=/root/.bun/install/cache \
    bun install --frozen-lockfile
# Each member's sources by directory, and not the member whole: a checkout that was installed or built holds a
# node_modules and a dist there, which would land over this stage's own.
COPY apps/harness/tsconfig.json apps/harness/tsconfig.json
COPY apps/harness/src apps/harness/src
COPY apps/harness/scripts apps/harness/scripts
COPY packages/session-storage/src packages/session-storage/src
# What the executable carries of the agent's definition beside its own sources: the tool declarations, which the
# harness imports from the worker's tree, the system text, and each skill's name, description and digest, which
# the build reads from the skills' directories.
COPY themis/services/sandbox_worker/tool_declarations.json themis/services/sandbox_worker/tool_declarations.json
COPY agents/system agents/system
COPY agents/skills agents/skills
# The commit that the image is built from, which each session records with the skills' digests
# (agent-runtime.md §"A run reads the definition of the image it runs in"). The deploy gives it
# (.github/images.json, `commit_arg`). It is declared here, behind the install, so that a new commit rebuilds
# the executable and nothing before it.
ARG THEMIS_IMAGE_COMMIT
RUN cd apps/harness && bun run build --commit "${THEMIS_IMAGE_COMMIT:?the build is given the commit of the image}"

# --- the harness's root file system: ONLY what the build put under dist/root, which is the executable and the
#     shared libraries it is linked against. This stage's whole filesystem becomes the root of the harness's
#     sandbox, so the harness sees none of the worker's userland. The executable is run here, where nothing but
#     that root exists: the build fails if it cannot start without a file the root lacks, or cannot load what it
#     embeds (the image processor's WebAssembly). ---
FROM scratch AS harness-root
COPY --from=harness /repo/apps/harness/dist/root/ /
RUN ["/usr/local/bin/themis-harness", "--self-check"]

# --- assemble: bubblewrap + the mirror's git + the worker venv + the themis subtrees + the guest rootfs + the
#     harness's rootfs. ---
FROM base AS runtime
RUN apt-get update \
    && apt-get install -y --no-install-recommends bubblewrap git \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app
COPY themis/rpc ./themis/rpc
COPY themis/evidence/models ./themis/evidence/models
COPY themis/clients/id_token.py themis/clients/anthropic_wif.py ./themis/clients/
# The stubs of the worker's own service for the harness, which it serves on the harness's hatch.
COPY themis/harness ./themis/harness
# The mark the hatch reads to pass a servicer's own failure details on to the guest.
COPY themis/common/__init__.py themis/common/authored_status.py themis/common/trailer.py ./themis/common/
# The trace pipeline the session's spans leave by, and the meter pipeline with the counter of the tokens that the
# model exit reads off each model response and the names of the counter of failures that an execution outlives.
COPY themis/telemetry/__init__.py themis/telemetry/tracing.py themis/telemetry/telemetry_api.py \
    themis/telemetry/metrics.py themis/telemetry/names.py themis/telemetry/operational_names.py \
    themis/telemetry/request_tokens.py ./themis/telemetry/
# The Sheaf service's client, over which the mirror hydrates and the hook publishes; it rides the session client's
# metadata key and target form.
COPY themis/clients/auth/__init__.py themis/clients/auth/session.py themis/clients/auth/metadata.py themis/clients/auth/claim.py ./themis/clients/auth/
COPY themis/clients/sheaf/__init__.py themis/clients/sheaf/store.py ./themis/clients/sheaf/
# The grammar the worker checks each guest path of a dataset file against before it serves the file, and the
# template it names the storage of a Project's dataset by.
COPY themis/family_data/__init__.py themis/family_data/guest_paths.py themis/family_data/naming_template.py ./themis/family_data/
# The names of a PanelApp Australia snapshot, which the refresh job writes under and the worker picks one by, and
# the names and the pinned build of the SpliceAI2 score table, whose files the worker serves.
COPY themis/reference_data/__init__.py themis/reference_data/panelapp_australia_snapshot.py \
    themis/reference_data/spliceai2_scores.py ./themis/reference_data/
# sheaf whole: the mirror and the pre-receive hook git spawns, which imports it from this tree by its baked path.
COPY themis/sheaf ./themis/sheaf
# What the content check the hook imports by name (git_hatches.PROTECTION) reads assets with: the widgets library, its
# payload stubs, the SVCv4 vocabulary stubs a payload names, and the buf.validate stub protovalidate reads their rules
# off.
COPY themis/widgets ./themis/widgets
COPY themis/svcv4/models ./themis/svcv4/models
COPY buf ./buf
COPY themis/services/sandbox_worker ./themis/services/sandbox_worker
# -x skips the venv's site-packages, which uv compiled at install.
RUN python -m compileall -q -x /site-packages/ /app
# Import the worker, the hook's store and the entry module of the file channel's process at build time, so a module
# the COPY set misses, or a wheel the locked group lacks, fails the build rather than the first session. The hook
# and the file channel's process import under this interpreter too.
RUN python -c 'import themis.services.sandbox_worker.worker, themis.clients.sheaf.store, themis.sheaf.wire.hook, themis.services.sandbox_worker.widget_check, themis.services.sandbox_worker.file_channel_process'
# postern binds /opt/guest-root/{usr,lib,...} read-only as the guest's system dirs (copying '/'
# preserves the usrmerge symlink layout). Cloud Run gen2 provides the unprivileged user namespaces
# bubblewrap needs; the worker's verify() gate refuses to serve if they are absent.
COPY --from=guest / /opt/guest-root
# The guest sees only the paths a launch binds from that tree, so a command linked through any other path resolves
# here and is `not found` in a session: Debian links awk and which through /etc/alternatives. Fail the build on any
# command on the guest's PATH whose link chain leaves the bound paths, and on a required bound path the root lacks,
# without which every launch fails. The root, the PATH and the bound paths are the launch's own (worker.py
# `_build_profile`, over postern's system dirs): `--required` the paths bwrap binds with `--ro-bind`, `--if-present`
# those it binds with `--ro-bind-try`. `--commands` are the commands the guest is meant to have, those of the base
# image and of each package the guest stage installs: the build fails on one that is not on the guest's PATH, or
# whose mode or whose directories' modes keep some user from running it. `time` is named by its path:
# `/usr/bin/time` is the standalone program of the `time` package, and a bare `time` in the bash that runs the
# agent's commands is the shell's keyword, which no file on the PATH stands for.
# `--files` are the files the guest is meant to have, held to modes that let every user read them: ripgrep warns
# and searches without its config when the path it is given leads to no file it can read, and the SQL engine fails
# every `connect()` of a session with files on an extension it cannot read. The check reads modes and runs nothing.
# `test_guest_rootfs.py` holds this line to the launch, to the guest stage's packages, to the configs the stage
# lands and to the path the `sql` helper loads the extension from.
RUN python -m themis.services.sandbox_worker.guest_links --root /opt/guest-root --path /usr/local/bin:/usr/bin:/bin \
    --required /usr /etc/alternatives --if-present /lib /lib64 /bin /sbin /etc/ld.so.cache /etc/gitconfig \
    --commands python3 bash git samtools bcftools tabix bgzip /usr/bin/time gawk awk jq less file bc tree xxd \
        column hexdump ps free rg patch bzip2 xz zstd zip unzip sqlite3 bedtools datamash curl \
    --files /usr/local/share/themis/ripgreprc /usr/local/share/themis/ripgreprc-grep-tool \
        /usr/local/lib/duckdb/httpfs.duckdb_extension
# The harness's side of the image, which the worker reads from the environment (worker.py `HARNESS_ROOTFS_ENV`,
# `HARNESS_MANIFEST_ENV`, `SKILLS_DIR_ENV`). postern binds /opt/harness-root/{usr,lib,lib64} read-only as the
# system dirs of the harness's sandbox, and the manifest's command names the executable under /usr. The manifest
# lies outside that root, since the worker reads it and the harness does not. The skills are the directories
# that the worker binds into every guest of the agent, and the ones whose digests the executable carries. These
# lines come last because the commit changes the executable with every build.
COPY --from=harness-root / /opt/harness-root
COPY --from=harness /repo/apps/harness/dist/manifest.json /opt/harness-manifest.json
COPY agents/skills /opt/skills
ENV THEMIS_HARNESS_ROOTFS=/opt/harness-root \
    THEMIS_HARNESS_MANIFEST=/opt/harness-manifest.json \
    THEMIS_SKILLS_DIR=/opt/skills
CMD ["python", "-m", "themis.services.sandbox_worker"]
