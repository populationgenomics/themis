"""The committed migrations discover and render cleanly."""

from __future__ import annotations

import json
import pathlib

import yaml

from themis.migrate import migrate

_MIGRATIONS_DIR = pathlib.Path(__file__).resolve().parents[1] / 'migrations'
_DEPLOY_WORKFLOW = pathlib.Path(__file__).resolve().parents[3] / '.github' / 'workflows' / 'deploy.yml'


def test_committed_migrations_are_discoverable() -> None:
    # `discover` raises on a malformed filename or a version gap; non-empty rules out a vacuous pass.
    assert migrate.discover(_MIGRATIONS_DIR)


def test_litcache_crosswalk_migration_splits_cleanly() -> None:
    crosswalk = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'litcache_crosswalk')
    assert '${' not in crosswalk.sql  # no substitutions — schema/table/index only
    assert len(migrate.split_statements(crosswalk.sql)) == 3  # CREATE SCHEMA, TABLE, INDEX


def test_grants_migration_renders_and_splits_cleanly() -> None:
    grants = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'grants')
    rendered = migrate.render(grants.sql, {'AUTH_DB_USER': 'themis-auth@cpg-themis-dev.iam'})
    assert '${' not in rendered
    assert 'GRANT SELECT ON session_context TO "themis-auth@cpg-themis-dev.iam"' in rendered
    # The comment block attaches to the single GRANT statement.
    assert len(migrate.split_statements(rendered)) == 1


def test_litcache_crosswalk_grant_renders_and_splits_cleanly() -> None:
    grant = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'litcache_crosswalk_grant')
    rendered = migrate.render(grant.sql, {'INGEST_DB_USER': 'themis-ingest@cpg-themis-dev.iam'})
    assert '${' not in rendered
    assert 'GRANT USAGE ON SCHEMA litcache TO "themis-ingest@cpg-themis-dev.iam"' in rendered
    assert 'GRANT SELECT, INSERT ON litcache.crosswalk TO "themis-ingest@cpg-themis-dev.iam"' in rendered
    assert len(migrate.split_statements(rendered)) == 2  # the two GRANTs


def test_litcache_crosswalk_read_grant_renders_and_splits_cleanly() -> None:
    grant = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'litcache_crosswalk_read_grant')
    rendered = migrate.render(grant.sql, {'EVIDENCE_DB_USER': 'themis-evidence@cpg-themis-dev.iam'})
    assert '${' not in rendered
    # The whole grant set this migration makes, so a privilege added *to it* fails here. The INSERT the
    # ingest needs is 0013's: a migration the ledger has applied is hash-pinned and cannot be edited,
    # so a further grant is a further file (`docs/design/migrations.md`).
    assert [line for line in rendered.splitlines() if line.startswith('GRANT')] == [
        'GRANT USAGE ON SCHEMA litcache TO "themis-evidence@cpg-themis-dev.iam";',
        'GRANT SELECT ON litcache.crosswalk TO "themis-evidence@cpg-themis-dev.iam";',
    ]
    assert len(migrate.split_statements(rendered)) == 2


def test_analyses_migration_renders_and_splits_cleanly() -> None:
    analyses = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'analyses')
    rendered = migrate.render(analyses.sql, {'WEB_DB_USER': 'themis-web@cpg-themis-dev.iam'})
    assert '${' not in rendered
    assert 'GRANT SELECT, INSERT ON analyses TO "themis-web@cpg-themis-dev.iam"' in rendered
    assert 'GRANT INSERT, DELETE ON session_context TO "themis-web@cpg-themis-dev.iam"' in rendered
    # CREATE TABLE analyses + the session_context foreign key + the two GRANTs.
    assert len(migrate.split_statements(rendered)) == 4


def test_project_members_migration_renders_and_splits_cleanly() -> None:
    members = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'project_members')
    rendered = migrate.render(members.sql, {'WEB_DB_USER': 'themis-web@cpg-themis-dev.iam'})
    assert '${' not in rendered
    assert 'GRANT SELECT ON project_members TO "themis-web@cpg-themis-dev.iam"' in rendered
    # CREATE TABLE project_members + the single GRANT.
    assert len(migrate.split_statements(rendered)) == 2


def test_projects_migration_renders_and_splits_cleanly() -> None:
    projects = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'projects')
    rendered = migrate.render(projects.sql, {'WEB_DB_USER': 'themis-web@cpg-themis-dev.iam'})
    assert '${' not in rendered
    assert 'GRANT SELECT ON projects TO "themis-web@cpg-themis-dev.iam"' in rendered
    # CREATE TABLE projects + three ALTER (foreign keys) + the single GRANT.
    assert len(migrate.split_statements(rendered)) == 5


def test_analysis_inputs_migration_runs_in_the_only_order_that_works() -> None:
    inputs = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'analysis_inputs')
    assert '${' not in inputs.sql  # no substitutions — the web SA's grants already cover the table
    statements = migrate.split_statements(inputs.sql)
    # Order, not just presence: session_context clears before analyses or the FK rejects the delete,
    # and both clear before the NOT NULL column is added or every surviving row fails it. A count and
    # unordered substrings pass on either inversion and the migration still fails at runtime.
    assert [_command(s) for s in statements] == [
        'DELETE FROM session_context',
        'DELETE FROM analyses',
        'ALTER TABLE analyses DROP COLUMN prompt',
        'ALTER TABLE analyses ADD COLUMN inputs bytea NOT NULL',
    ]


def test_curation_vocabulary_migration_snapshots_before_it_drops() -> None:
    vocabulary = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'curation_vocabulary')
    assert '${' not in vocabulary.sql  # no substitutions — the web SA reads no snapshot
    # Order, not just presence: the variant copy is taken for the column the drop after it removes, so
    # an inversion leaves the only record of that column nowhere. A count passes on the inversion.
    assert [_command(s) for s in migrate.split_statements(vocabulary.sql)][:4] == [
        'CREATE TABLE curation.assessments_v1 AS SELECT * FROM curation.assessments',
        'CREATE TABLE curation.drafts_v1 AS SELECT * FROM curation.drafts',
        'CREATE TABLE curation.variants_v1 AS SELECT * FROM curation.variants',
        'ALTER TABLE curation.variants DROP COLUMN inheritance',
    ]


def test_curation_vocabulary_migration_keeps_the_trigger_body_whole() -> None:
    """The function body is a single-quoted string carrying `;` of its own.

    The splitter has no error path, so a body split at one of them would surface only when the deploy
    sends the fragments; the trigger then has to follow the function it names.
    """
    vocabulary = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'curation_vocabulary')
    trailing = [_command(s) for s in migrate.split_statements(vocabulary.sql)][4:]
    assert [' '.join(c.split()[:2]) for c in trailing] == ['CREATE FUNCTION', 'COMMENT ON', 'CREATE TRIGGER']
    assert trailing[0].endswith("END'")


def test_curation_registration_mode_migration_backfills_before_it_requires_a_mode() -> None:
    registration = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'curation_registration_mode')
    assert '${' not in registration.sql  # no substitutions — the web SA's grants cover the new column
    # Order, not just presence: NOT NULL ahead of the backfill fails on every existing row, and ahead of
    # the check it refuses a row the mapping missed without naming it. The check's body carries `;` of
    # its own and has to arrive whole.
    commands = [_command(s) for s in migrate.split_statements(registration.sql)]
    assert commands[0].startswith('ALTER TABLE curation.variants ADD COLUMN mode_of_inheritance ')
    assert commands[1].startswith('UPDATE curation.variants ')
    assert commands[2].startswith("DO '")
    assert commands[2].endswith("END'")
    assert commands[3] == 'ALTER TABLE curation.variants ALTER COLUMN mode_of_inheritance SET NOT NULL'


def test_curation_case_retired_migration_keeps_its_check_whole() -> None:
    retired = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'curation_case_retired')
    assert '${' not in retired.sql  # no substitutions — the web SA's grants already cover both tables
    # The check's body carries `;` of its own; split at one, it would surface only at deploy.
    check = _command(migrate.split_statements(retired.sql)[0])
    assert check.startswith("DO '")
    assert check.endswith("END'")


def test_projects_retired_migration_drops_the_references_before_the_tables() -> None:
    retired = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'projects_retired')
    assert '${' not in retired.sql  # no substitutions — the grants go with the tables
    # Order, not just presence: Postgres refuses to drop `projects` while a foreign key references it.
    assert [_command(s) for s in migrate.split_statements(retired.sql)] == [
        'ALTER TABLE analyses DROP CONSTRAINT analyses_project_id_fkey',
        'ALTER TABLE session_context DROP CONSTRAINT session_context_project_id_fkey',
        'DROP TABLE project_members',
        'DROP TABLE projects',
    ]


def test_analysis_model_migration_is_one_statement() -> None:
    model = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'analysis_model')
    assert '${' not in model.sql  # no substitutions — the web SA's grants cover the new columns
    statements = migrate.split_statements(model.sql)
    assert len(statements) == 1  # one ALTER TABLE: the two columns and the three checks over them
    assert _command(statements[0]).startswith('ALTER TABLE analyses ADD COLUMN model_id text,')


def test_session_store_migration_grants_to_one_login_and_refers_to_analyses_last() -> None:
    store = next(m for m in migrate.discover(_MIGRATIONS_DIR) if m.name == 'session_store')
    # Rendering raises on a placeholder without a value, so the one key here is the only login the file names.
    rendered = migrate.render(store.sql, {'SESSION_STORE_DB_USER': 'themis-session-store@cpg-themis-dev.iam'})
    assert '${' not in rendered
    commands = [_command(s) for s in migrate.split_statements(rendered)]
    # CREATE SCHEMA, 9 tables and their 19 indexes, 13 GRANTs, and the foreign key to analyses.
    assert len(commands) == 43
    assert commands[0] == 'CREATE SCHEMA session_store'
    assert [c.split()[0] for c in commands[1:29]] == ['CREATE'] * 28
    # Order, not just presence: a GRANT ahead of its table fails at deploy.
    assert [c.split()[0] for c in commands[29:42]] == ['GRANT'] * 13
    assert {c.rsplit(' TO ', 1)[1] for c in commands[29:42]} == {'"themis-session-store@cpg-themis-dev.iam"'}
    # Last, so that the one statement that locks `analyses` is the one the transaction ends on.
    assert [c for c in commands if 'public.analyses' in c and not c.startswith('GRANT')] == [commands[42]]
    assert commands[42].startswith('ALTER TABLE session_store.sessions ADD FOREIGN KEY (analysis_id) REFERENCES')


def test_deploy_provides_every_migration_substitution() -> None:
    """A `${VAR}` in a committed migration has an entry in every `THEMIS_MIGRATE_SUBSTITUTIONS` deploy passes."""
    workflow = yaml.safe_load(_DEPLOY_WORKFLOW.read_text('utf-8'))
    # Keys are literal in the workflow; only the values are `${{ … }}` expressions.
    substitution_maps = [
        step['env']['THEMIS_MIGRATE_SUBSTITUTIONS']
        for job in workflow['jobs'].values()
        for step in job.get('steps', [])
        if 'THEMIS_MIGRATE_SUBSTITUTIONS' in step.get('env', {})
    ]
    assert substitution_maps  # the migrate step passes the map; an empty scan means the pairing is unverified
    for raw in substitution_maps:
        provided = dict.fromkeys(json.loads(raw), 'login')
        for migration in migrate.discover(_MIGRATIONS_DIR):
            migrate.render(migration.sql, provided)  # raises on a ${VAR} the deploy does not provide


def _command(statement: str) -> str:
    """The SQL of a statement, without the comment lines that precede it."""
    body = [ln for ln in statement.splitlines() if not ln.strip().startswith('--')]
    return ' '.join(' '.join(body).split())
