"""The committed migrations applied to an empty database, and what the resulting schema refuses.

A constraint is a claim about what the database will not hold, and the only way to check the claim
is to hand a real Postgres a row that violates it. Docker-gated, like every other test here that
needs a server.
"""

from __future__ import annotations

import contextlib
import pathlib
from collections.abc import Iterator

import pg8000.dbapi
import pytest

from themis.migrate import cloudsql, migrate
from themis.rpc import auth_pb2
from themis.testing import postgres as postgres_db

_MIGRATIONS_DIR = pathlib.Path(__file__).resolve().parents[1] / 'migrations'

# GRANT needs its grantee to exist; in the deploy these are Cloud SQL IAM users.
_DB_USERS = {
    'AUTH_DB_USER': 'themis-auth@example.iam',
    'WEB_DB_USER': 'themis-web@example.iam',
    'INGEST_DB_USER': 'themis-ingest@example.iam',
    'EVIDENCE_DB_USER': 'themis-evidence@example.iam',
    'SESSION_STORE_DB_USER': 'themis-session-store@example.iam',
}

_VARIANT = (
    'INSERT INTO curation.variants (id, project_id, gene, transcript, hgvs_c, disease_label, mondo_id,'
    " mode_of_inheritance, clinical_context, created_by) VALUES (%s, 'validation', 'FBN1', %s, %s,"
    " 'Marfan syndrome', 'MONDO:0007947', 'AUTOSOMAL_DOMINANT', 'Tall stature.', 'manager@example.org')"
)

_ENTITY = (
    'INSERT INTO curation.variants (id, project_id, gene, transcript, hgvs_c, disease_label, mondo_id,'
    " mode_of_inheritance, clinical_context, created_by) VALUES (%s, 'validation', 'FBN1', 'NM_000138.5',"
    " 'c.7003C>T', 'Marfan syndrome', %s, %s, 'Tall stature.', 'manager@example.org')"
)

_VARIANT_WITH_CLINICAL_CONTEXT = (
    'INSERT INTO curation.variants (id, project_id, gene, transcript, hgvs_c, disease_label, mondo_id,'
    " mode_of_inheritance, clinical_context, created_by) VALUES (%s, 'validation', 'FBN1', 'NM_000138.5',"
    " 'c.7003C>T', 'Marfan syndrome', 'MONDO:0007947', 'AUTOSOMAL_DOMINANT', %s, 'manager@example.org')"
)


@pytest.fixture
def migrated(postgres_image: str) -> Iterator[pg8000.dbapi.Connection]:
    """A throwaway Postgres carrying every committed migration."""
    with postgres_db.container(postgres_image) as postgres:
        conn = pg8000.dbapi.connect(
            user=postgres.username,
            password=postgres.password,
            host=postgres.get_container_host_ip(),
            port=int(postgres.get_exposed_port(5432)),
            database=postgres.dbname,
        )
        try:
            with contextlib.closing(conn.cursor()) as cursor:
                for login in _DB_USERS.values():
                    cursor.execute(f'CREATE ROLE "{login}"')
            conn.commit()
            migrate.run(migrate.discover(_MIGRATIONS_DIR), cloudsql.CloudSqlLedger(conn), substitutions=_DB_USERS)
            yield conn
        finally:
            conn.close()


def test_the_committed_migrations_apply_to_an_empty_database(migrated: pg8000.dbapi.Connection) -> None:
    with contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute('SELECT count(*) FROM schema_migrations')
        assert cursor.fetchall()[0][0] == len(migrate.discover(_MIGRATIONS_DIR))


@pytest.mark.parametrize(
    ('transcript', 'hgvs_c'),
    [
        ('', 'NM_000138.5:c.7003C>T'),
        ('NM_000138.5:c.7003C>T', 'c.7003C>T'),
        ('NM_000138.5', 'NM_000138.5:c.7003C>T'),
    ],
)
def test_a_variant_may_not_pack_a_whole_term_into_one_column(
    migrated: pg8000.dbapi.Connection, transcript: str, hgvs_c: str
) -> None:
    with pytest.raises(pg8000.dbapi.DatabaseError), contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute(_VARIANT, ('probe', transcript, hgvs_c))
    migrated.rollback()


@pytest.mark.parametrize(('transcript', 'hgvs_c'), [('', 'c.7003C>T'), ('NM_000138.5', '')])
def test_a_variant_may_not_leave_an_identity_column_blank(
    migrated: pg8000.dbapi.Connection, transcript: str, hgvs_c: str
) -> None:
    with pytest.raises(pg8000.dbapi.DatabaseError), contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute(_VARIANT, ('probe', transcript, hgvs_c))
    migrated.rollback()


def test_a_variant_split_across_the_two_columns_is_accepted(migrated: pg8000.dbapi.Connection) -> None:
    with contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute(_VARIANT, ('probe', 'NM_000138.5', 'c.7003C>T'))
        cursor.execute('SELECT transcript, hgvs_c FROM curation.variants WHERE id = %s', ('probe',))
        assert list(cursor.fetchall()) == [['NM_000138.5', 'c.7003C>T']]


@pytest.mark.parametrize('mode', ['', 'X_LINKED', 'INHERITANCE_AUTOSOMAL_DOMINANT', 'autosomal_dominant'])
def test_a_variant_is_registered_under_one_of_the_five_modes(migrated: pg8000.dbapi.Connection, mode: str) -> None:
    with (
        pytest.raises(pg8000.dbapi.DatabaseError, match='variants_mode_of_inheritance_check'),
        contextlib.closing(migrated.cursor()) as cursor,
    ):
        cursor.execute(_ENTITY, ('probe', 'MONDO:0007947', mode))
    migrated.rollback()


def test_a_variant_is_registered_under_a_mode(migrated: pg8000.dbapi.Connection) -> None:
    with (
        pytest.raises(pg8000.dbapi.DatabaseError, match='mode_of_inheritance'),
        contextlib.closing(migrated.cursor()) as cursor,
    ):
        cursor.execute(_ENTITY, ('probe', 'MONDO:0007947', None))
    migrated.rollback()


@pytest.mark.parametrize('mondo_id', ['', 'mondo:0007947', 'MONDO:7947', 'Marfan syndrome'])
def test_a_variant_is_registered_against_a_mondo_term(migrated: pg8000.dbapi.Connection, mondo_id: str) -> None:
    with (
        pytest.raises(pg8000.dbapi.DatabaseError, match='variants_mondo_id_check'),
        contextlib.closing(migrated.cursor()) as cursor,
    ):
        cursor.execute(_ENTITY, ('probe', mondo_id, 'AUTOSOMAL_DOMINANT'))
    migrated.rollback()


def test_a_variant_left_without_a_mondo_term_is_refused(migrated: pg8000.dbapi.Connection) -> None:
    """The column has no default to fall back on: a registration states its term or is refused."""
    with pytest.raises(pg8000.dbapi.DatabaseError, match='mondo_id'), contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute(
            'INSERT INTO curation.variants (id, project_id, gene, transcript, hgvs_c, disease_label,'
            " mode_of_inheritance, clinical_context, created_by) VALUES ('probe', 'validation', 'FBN1', 'NM_000138.5',"
            " 'c.7003C>T', 'Marfan syndrome', 'AUTOSOMAL_DOMINANT', 'Tall stature.', 'manager@example.org')"
        )
    migrated.rollback()


def test_a_variant_is_registered_once_per_entity(migrated: pg8000.dbapi.Connection) -> None:
    with contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute(_ENTITY, ('first', 'MONDO:0007947', 'AUTOSOMAL_DOMINANT'))
    migrated.commit()
    with (
        pytest.raises(pg8000.dbapi.DatabaseError, match='variants_registration_key'),
        contextlib.closing(migrated.cursor()) as cursor,
    ):
        cursor.execute(_ENTITY, ('second', 'MONDO:0007947', 'AUTOSOMAL_DOMINANT'))
    migrated.rollback()


def test_a_second_mode_of_one_disease_is_a_registration_of_its_own(migrated: pg8000.dbapi.Connection) -> None:
    with contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute(_ENTITY, ('dominant', 'MONDO:0007947', 'AUTOSOMAL_DOMINANT'))
        cursor.execute(_ENTITY, ('recessive', 'MONDO:0007947', 'AUTOSOMAL_RECESSIVE'))
        cursor.execute('SELECT id FROM curation.variants ORDER BY id')
        assert list(cursor.fetchall()) == [['dominant'], ['recessive']]


@pytest.mark.parametrize('clinical_context', ['', '   ', '\n\t ', 'x' * 10001])
def test_a_clinical_context_blank_or_over_the_bound_is_refused(
    migrated: pg8000.dbapi.Connection, clinical_context: str
) -> None:
    with (
        pytest.raises(pg8000.dbapi.DatabaseError, match='variants_clinical_context_check'),
        contextlib.closing(migrated.cursor()) as cursor,
    ):
        cursor.execute(_VARIANT_WITH_CLINICAL_CONTEXT, ('probe', clinical_context))
    migrated.rollback()


@pytest.mark.parametrize('clinical_context', [' Tall stature and ectopia lentis.\n', 'é' * 10000])
def test_a_clinical_context_within_the_bound_is_accepted(
    migrated: pg8000.dbapi.Connection, clinical_context: str
) -> None:
    """Whitespace around the prose is kept, and the bound counts characters, not bytes."""
    with contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute(_VARIANT_WITH_CLINICAL_CONTEXT, ('probe', clinical_context))
        cursor.execute('SELECT clinical_context FROM curation.variants WHERE id = %s', ('probe',))
        assert list(cursor.fetchall()) == [[clinical_context]]


def test_a_variant_is_registered_with_a_clinical_context(migrated: pg8000.dbapi.Connection) -> None:
    with (
        pytest.raises(pg8000.dbapi.DatabaseError, match='clinical_context'),
        contextlib.closing(migrated.cursor()) as cursor,
    ):
        cursor.execute(_VARIANT_WITH_CLINICAL_CONTEXT, ('probe', None))
    migrated.rollback()


def test_an_analysis_names_its_project_by_an_id_no_table_registers(migrated: pg8000.dbapi.Connection) -> None:
    """Projects live in the site's ACL, so the database holds neither a registry nor a reference to one."""
    with contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute(
            'INSERT INTO analyses (id, session_id, project_id, inputs, created_by) VALUES (%s, %s, %s, %s, %s)',
            ('an_probe', 'sesn_probe', 'unregistered', b'', 'someone@example.org'),
        )
        cursor.execute(
            'INSERT INTO session_context (token_hash, project_id, analysis_id, scope_family_ids, clinvar_mask)'
            ' VALUES (%s, %s, %s, %s, %s)',
            ('0' * 64, 'unregistered', 'an_probe', [], b''),
        )
        cursor.execute("SELECT to_regclass('projects') IS NULL, to_regclass('project_members') IS NULL")
        assert list(cursor.fetchall()) == [[True, True]]
    migrated.rollback()


_IN_PROJECT = (
    'INSERT INTO curation.variants (id, project_id, gene, transcript, hgvs_c, disease_label, mondo_id,'
    " mode_of_inheritance, clinical_context, created_by) VALUES (%s, %s, 'FBN1', 'NM_000138.5', 'c.7003C>T',"
    " 'Marfan syndrome', 'MONDO:0007947', 'AUTOSOMAL_DOMINANT', 'Tall stature.', 'manager@example.org')"
)


@pytest.mark.parametrize('project_id', [None, '', 'Validation', 'cohort/2024', '-validation'])
def test_a_variant_is_registered_in_a_project_whose_id_is_a_lowercase_slug(
    migrated: pg8000.dbapi.Connection, project_id: str | None
) -> None:
    with pytest.raises(pg8000.dbapi.DatabaseError, match='project_id'), contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute(_IN_PROJECT, ('probe', project_id))
    migrated.rollback()


def test_one_entity_is_registered_once_per_project(migrated: pg8000.dbapi.Connection) -> None:
    with contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute(_IN_PROJECT, ('in-validation', 'validation'))
        cursor.execute(_IN_PROJECT, ('in-acute-care', 'acute-care'))
    migrated.commit()
    with (
        pytest.raises(pg8000.dbapi.DatabaseError, match='variants_registration_key'),
        contextlib.closing(migrated.cursor()) as cursor,
    ):
        cursor.execute(_IN_PROJECT, ('again', 'validation'))
    migrated.rollback()


def test_curation_keeps_no_role_table_of_its_own(migrated: pg8000.dbapi.Connection) -> None:
    """Who manages or curates a Project is the ACL's to say."""
    with contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute("SELECT to_regclass('curation.roles') IS NULL")
        assert list(cursor.fetchall()) == [[True]]


_SESSION = (
    'INSERT INTO session_context (token_hash, project_id, analysis_id, scope_family_ids, clinvar_mask)'
    " VALUES (%s, 'validation', 'an_probe', %s, %s)"
)

# A stored mask is the serialized ClinVarMask message of the auth contract; the empty mask is zero bytes.
_A_MASK = auth_pb2.ClinVarMask(
    small_variants=[auth_pb2.ClinVarMask.Interval(chromosome='chr2', start=5200, end=5200)],
    structural_variants=[auth_pb2.ClinVarMask.Interval(chromosome='chr2', start=90000, end=94999)],
).SerializeToString()


@pytest.fixture
def an_analysis(migrated: pg8000.dbapi.Connection) -> pg8000.dbapi.Connection:
    """The database with one Analysis, for session rows to reference."""
    with contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute(
            'INSERT INTO analyses (id, session_id, project_id, inputs, created_by) VALUES (%s, %s, %s, %s, %s)',
            ('an_probe', 'sesn_probe', 'validation', b'', 'someone@example.org'),
        )
    migrated.commit()
    return migrated


@pytest.mark.parametrize('family_ids', [[None], ['f-1', None], [['f-1'], ['f-2']]])
def test_a_data_scope_is_a_flat_list_of_families_with_no_null(
    an_analysis: pg8000.dbapi.Connection, family_ids: list[object]
) -> None:
    with (
        pytest.raises(pg8000.dbapi.DatabaseError, match='session_context_scope_family_ids_check'),
        contextlib.closing(an_analysis.cursor()) as cursor,
    ):
        cursor.execute(_SESSION, ('0' * 64, family_ids, b''))
    an_analysis.rollback()


@pytest.mark.parametrize(
    ('family_ids', 'clinvar_mask'),
    [(None, b''), ([], None)],
    ids=['no data scope', 'no ClinVar mask'],
)
def test_a_session_that_states_no_data_scope_or_no_clinvar_mask_is_refused(
    an_analysis: pg8000.dbapi.Connection, family_ids: list[str] | None, clinvar_mask: bytes | None
) -> None:
    # 23502: not_null_violation. An empty scope is the empty list and an empty mask is zero bytes, so
    # a missing value states nothing.
    with pytest.raises(pg8000.dbapi.DatabaseError, match='23502'), contextlib.closing(an_analysis.cursor()) as cursor:
        cursor.execute(_SESSION, ('0' * 64, family_ids, clinvar_mask))
    an_analysis.rollback()


@pytest.mark.parametrize(
    ('family_ids', 'clinvar_mask'),
    [([], b''), (['f-1'], b''), ([], _A_MASK), (['f-1', 'f-2'], _A_MASK)],
)
def test_a_session_stores_its_data_scope_and_its_clinvar_mask_each_empty_or_not(
    an_analysis: pg8000.dbapi.Connection, family_ids: list[str], clinvar_mask: bytes
) -> None:
    with contextlib.closing(an_analysis.cursor()) as cursor:
        cursor.execute(_SESSION, ('0' * 64, family_ids, clinvar_mask))
        cursor.execute('SELECT scope_family_ids, clinvar_mask FROM session_context WHERE token_hash = %s', ('0' * 64,))
        assert list(cursor.fetchall()) == [[family_ids, clinvar_mask]]
    an_analysis.rollback()


_ANALYSIS_ON_A_MODEL = (
    'INSERT INTO analyses (id, session_id, project_id, inputs, created_by, model_id, effort)'
    " VALUES ('an_probe', 'sesn_probe', 'validation', %s, 'someone@example.org', %s, %s)"
)


@pytest.mark.parametrize(
    ('model_id', 'effort'),
    [(None, None), ('model-a', None), ('model-a', 'high')],
)
def test_an_analysis_stores_no_model_or_a_model_with_or_without_an_effort_level(
    migrated: pg8000.dbapi.Connection, model_id: str | None, effort: str | None
) -> None:
    with contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute(_ANALYSIS_ON_A_MODEL, (b'', model_id, effort))
        cursor.execute("SELECT model_id, effort FROM analyses WHERE id = 'an_probe'")
        assert list(cursor.fetchall()) == [[model_id, effort]]
    migrated.rollback()


def test_an_analysis_stores_an_effort_level_outside_the_provider_s_five_as_stated(
    migrated: pg8000.dbapi.Connection,
) -> None:
    # The level is the provider's word, written after the session exists: a refusal here would leave
    # a session with no Analysis.
    with contextlib.closing(migrated.cursor()) as cursor:
        cursor.execute(_ANALYSIS_ON_A_MODEL, (b'', 'model-a', 'level-of-a-later-year'))
        cursor.execute("SELECT effort FROM analyses WHERE id = 'an_probe'")
        assert list(cursor.fetchall()) == [['level-of-a-later-year']]
    migrated.rollback()


@pytest.mark.parametrize('model_id', ['', '  ', '\n\t'])
def test_an_analysis_on_a_model_with_a_blank_id_is_refused(migrated: pg8000.dbapi.Connection, model_id: str) -> None:
    with (
        pytest.raises(pg8000.dbapi.DatabaseError, match='analyses_model_id_check'),
        contextlib.closing(migrated.cursor()) as cursor,
    ):
        cursor.execute(_ANALYSIS_ON_A_MODEL, (b'', model_id, None))
    migrated.rollback()


@pytest.mark.parametrize('effort', ['', '  ', '\n\t'])
def test_an_analysis_at_a_blank_effort_level_is_refused(migrated: pg8000.dbapi.Connection, effort: str) -> None:
    with (
        pytest.raises(pg8000.dbapi.DatabaseError, match='analyses_effort_check'),
        contextlib.closing(migrated.cursor()) as cursor,
    ):
        cursor.execute(_ANALYSIS_ON_A_MODEL, (b'', 'model-a', effort))
    migrated.rollback()


def test_an_analysis_at_an_effort_level_with_no_model_is_refused(migrated: pg8000.dbapi.Connection) -> None:
    with (
        pytest.raises(pg8000.dbapi.DatabaseError, match='analyses_effort_with_model_check'),
        contextlib.closing(migrated.cursor()) as cursor,
    ):
        cursor.execute(_ANALYSIS_ON_A_MODEL, (b'', None, 'high'))
    migrated.rollback()
