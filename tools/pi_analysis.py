r"""Create an Analysis whose run is driven outside the workbench, and derive its session token.

The workbench mints a session id for each Analysis, and the platform's agent loop keeps the Analysis's
conversation in session storage under that id. A harness evaluation drives a loop of its own outside the
platform, so the Analysis it works in has no session storage. Everything else that hangs on the session id
still works, because the id is only ever a string: the bearer is a KMS MAC over it, and `session_context`
resolves the hash of that bearer to the Analysis whose repository the Sheaf service then serves. So this
writes the same two rows the BFF writes, with a session id of a form the web tier does not mint, and it
stores no kickoff, so no worker is started for the Analysis.

The prefix is the contract: the workbench reads it to know that the Analysis has no session storage
(`apps/web/src/lib/harness.ts`), shows its working document without a conversation, and refuses a steer or
an interrupt for it. Nothing enforces the agreement across the two languages, so this tool is the only
thing that should be minting such ids.

Run:

    uv run --group tools_sheaf python -m tools.pi_analysis \\
        --project <gcp-project> --project-id <project> --prompt "..." --session-token-file <path>

`--dry-run` prints the ids and the statements without reaching KMS or the database. The caller needs
membership of the `themis-clu` group, and the signing key's `signerVerifier`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import pathlib
import uuid

from google.auth import exceptions

from themis.clients.auth import derive
from themis.clients.sheaf import store as remote_mod
from themis.rpc import sandbox_options_pb2
from themis.services.auth import backend as auth_backend
from themis.workbench.models import workbench_pb2
from tools import clu, clu_database, session_token

# What the workbench reads to know that an Analysis has no session storage; keep in step with
# `UNMANAGED_SESSION_PREFIX` in apps/web/src/lib/harness.ts.
UNMANAGED_SESSION_PREFIX = 'pi_'


async def sign(key_version: str, session_id: str, service_account: str) -> str:
    """The session bearer: the KMS MAC of `session_id`, signed as `service_account`."""
    signer = derive.kms_deriver(key_version, credentials=clu.impersonated(service_account))
    return await signer(session_id)


def new_ids() -> tuple[str, str]:
    """A fresh `(analysis_id, session_id)`: the analysis is ordinary, the session is ours."""
    return f'an_{uuid.uuid4()}', f'{UNMANAGED_SESSION_PREFIX}{uuid.uuid4()}'


def inputs_for(prompt: str) -> bytes:
    """The serialized `AnalysisInputs` the row carries — a free-form scenario, as the curator stated it.

    Raises:
        SystemExit: If the prompt is blank, which the proto's own validation refuses.
    """
    if not prompt.strip():
        raise SystemExit('the prompt must contain a non-whitespace character')
    inputs = workbench_pb2.AnalysisInputs(free_form=workbench_pb2.FreeFormInputs(prompt=prompt))
    return inputs.SerializeToString()


def insert(
    *,
    analysis_id: str,
    session_id: str,
    project_id: str,
    inputs: bytes,
    created_by: str,
    token_hash: str,
    project: str,
    service_account: str,
) -> None:
    """Write the analysis and the session binding, in one transaction.

    Both or neither: a binding without its analysis violates the foreign key, and an analysis whose
    binding is missing is a repository nothing can reach. The binding states the empty data scope, the
    default of a free-form Analysis, so the run reads nothing from the sample registry. It states the
    empty ClinVar mask as well.

    Raises:
        SystemExit: If the write is refused — a duplicate id, or an unknown Project.
    """
    with clu_database.connect(project, service_account) as conn:
        try:
            with contextlib.closing(conn.cursor()) as cursor:
                cursor.execute(
                    'INSERT INTO analyses (id, session_id, project_id, inputs, created_by) VALUES (%s, %s, %s, %s, %s)',
                    (analysis_id, session_id, project_id, inputs, created_by),
                )
                cursor.execute(
                    'INSERT INTO session_context'
                    ' (token_hash, project_id, analysis_id, scope_family_ids, clinvar_mask)'
                    " VALUES (%s, %s, %s, '{}', %s)",
                    (token_hash, project_id, analysis_id, b''),
                )
            conn.commit()
        except Exception as exc:  # the driver's errors are its own hierarchy
            raise SystemExit(f'the write was refused: {type(exc).__name__}: {exc}') from exc


def main() -> None:
    """Mint the ids, derive the token, write the rows, and leave a token file behind."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--project-id', required=True, help='the Themis Project the Analysis lands in')
    parser.add_argument('--prompt', required=True, help='what the Analysis was asked to do')
    parser.add_argument(
        '--session-token-file', required=True, type=pathlib.Path, help='where to write the token file (mode 0600)'
    )
    parser.add_argument('--created-by', default=None, help='the creator recorded on the row (default: the caller)')
    parser.add_argument('--project', required=True, help='GCP project, e.g. cpg-themis-dev')
    parser.add_argument('--key-version', default=None, help='the signing key version (default: the themis MAC key)')
    parser.add_argument(
        '--as',
        dest='impersonate',
        metavar='SERVICE_ACCOUNT',
        default=None,
        help='impersonate this service account for the database and KMS (default: themis-clu in --project)',
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='print the ids and statements; reach neither KMS nor the database',
    )
    args = parser.parse_args()

    analysis_id, session_id = new_ids()
    inputs = inputs_for(args.prompt)
    try:
        created_by = args.created_by or clu.caller_email()
    except clu.GoogleCallError as exc:
        raise SystemExit(f'{exc}; pass --created-by') from exc
    except exceptions.DefaultCredentialsError as exc:
        raise SystemExit(str(exc)) from exc

    if args.dry_run:
        print(f'analysis_id  {analysis_id}')
        print(f'session_id   {session_id}')
        print(f'project_id   {args.project_id}')
        print(f'created_by   {created_by}')
        print(f'inputs       {len(inputs)} bytes of AnalysisInputs(free_form)')
        print()
        print('INSERT INTO analyses (id, session_id, project_id, inputs, created_by) VALUES (…);')
        print(
            'INSERT INTO session_context (token_hash, project_id, analysis_id, scope_family_ids, clinvar_mask)'
            ' VALUES (…);'
        )
        print()
        print('the token hash needs the KMS signature, so it is not derived on a dry run')
        return

    service_account = args.impersonate or clu.service_account(args.project)
    try:
        key_version = args.key_version or session_token.signing_key_version(args.project)
        bearer = asyncio.run(sign(key_version, session_id, service_account))
    except (session_token.TokenError, clu.GoogleCallError, exceptions.DefaultCredentialsError) as exc:
        raise SystemExit(str(exc)) from exc

    insert(
        analysis_id=analysis_id,
        session_id=session_id,
        project_id=args.project_id,
        inputs=inputs,
        created_by=created_by,
        token_hash=auth_backend.hash_token(bearer),
        project=args.project,
        service_account=service_account,
    )

    args.session_token_file.parent.mkdir(parents=True, exist_ok=True)
    remote_mod.write_credentials(
        args.session_token_file,
        remote_mod.Credentials(session_token=bearer, bearer=None, calling_as=sandbox_options_pb2.CALLING_AS_SELF),
    )
    print(f'created {analysis_id} (session {session_id}) in {args.project_id}')
    print(f'wrote its session token to {args.session_token_file}')
    print(
        'next: uv run --group tools_sheaf python -m tools.sheaf_remote '
        f'--project {args.project} --analysis-id {analysis_id} --session-token-file {args.session_token_file}'
    )


if __name__ == '__main__':
    main()
