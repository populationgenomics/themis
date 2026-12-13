"""The contract of the SpliceAI2 score table: its names, its build id, and its two documents."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable

import pytest

from themis.reference_data import spliceai2_scores

_BUILD_ID = '0123456789abcdef'
_FILE = spliceai2_scores.TableFile(rows=3, size=700, md5='0123456789abcdef0123456789abcdef')
_OBJECT = spliceai2_scores.SourceObject(
    url='gs://example-bucket/GRCh38/snv/chr1.tsv.gz',
    generation=1700000000000001,
    digest='fedcba9876543210fedcba9876543210',
    digest_algorithm='md5',
    size=4096,
)


def _manifest() -> spliceai2_scores.Manifest:
    return spliceai2_scores.Manifest(
        release='2.0',
        assembly='GRCh38',
        score_cutoff=0.05,
        gene_set='GENCODE v48',
        recipe=1,
        sources=dict.fromkeys(spliceai2_scores.source_names(), _OBJECT),
        hgnc_release='2026-01-02',
        hgnc=dataclasses.replace(_OBJECT, url='https://example.org/hgnc.tsv', generation=None),
        snvs=dict.fromkeys(spliceai2_scores.SNVS.chromosomes, _FILE),
        indels=dict.fromkeys(spliceai2_scores.INDELS.chromosomes, _FILE),
        genes=_FILE,
        genes_without_hgnc=2,
    )


def _provenance() -> spliceai2_scores.Provenance:
    return spliceai2_scores.Provenance(
        source='gs://example-bucket/tables/spliceai2/',
        manifest=dataclasses.replace(_OBJECT, url='gs://example-bucket/tables/spliceai2/manifest.json'),
    )


def test_a_copy_has_a_file_for_each_chromosome_of_each_score_table_and_no_indel_file_for_chry() -> None:
    names = spliceai2_scores.file_names()
    assert len(names) == 50
    assert (names[0], names[-1]) == ('provenance.json', 'manifest.json')
    assert 'snv/chrY.parquet' in names
    assert 'indel/chrX.parquet' in names
    assert 'indel/chrY.parquet' not in names
    assert spliceai2_scores.table_file_names()[-1] == 'genes.parquet'


def test_a_table_is_made_from_illuminas_file_of_each_chromosome_and_its_gene_table() -> None:
    names = spliceai2_scores.source_names()
    assert len(names) == 48
    assert 'snv/chrY.tsv.gz' in names
    assert 'indel/chrY.tsv.gz' not in names
    assert names[-1] == 'protein_coding_genes.tsv'


def test_a_score_table_has_no_file_name_for_a_chromosome_the_release_lacks() -> None:
    with pytest.raises(ValueError, match="no file for 'chrY'"):
        spliceai2_scores.INDELS.file_name('chrY')


def test_the_build_id_is_a_digest_of_the_manifests_bytes() -> None:
    assert spliceai2_scores.build_id(b'{"release": "2.0"}') == '4a961516a62bdd39'
    assert spliceai2_scores.build_id(b'{"release": "2.1"}') != '4a961516a62bdd39'


def test_every_object_of_a_copy_lies_under_the_copys_prefix() -> None:
    prefix = spliceai2_scores.prefix(_BUILD_ID)
    assert prefix == 'reference-spliceai2-scores/illumina/2.0_GRCh38/0123456789abcdef'
    assert spliceai2_scores.object_name(_BUILD_ID, 'snv/chr1.parquet') == f'{prefix}/snv/chr1.parquet'


@pytest.mark.parametrize(
    'build_id', ['', '0123456789abcde', '0123456789ABCDEF', '0123456789abcdef0', '../789abcdef01234']
)
def test_a_text_in_another_form_is_no_build_id(build_id: str) -> None:
    with pytest.raises(ValueError, match='is not a build id'):
        spliceai2_scores.prefix(build_id)


def test_a_copy_has_no_object_of_another_file_name() -> None:
    with pytest.raises(ValueError, match=r"no file 'snv/chrM\.parquet'"):
        spliceai2_scores.object_name(_BUILD_ID, 'snv/chrM.parquet')


def test_a_score_table_has_the_variants_columns_and_illumina_s_twelve_for_each_effect() -> None:
    assert list(spliceai2_scores.SCORE_COLUMN_TYPES.items()) == list(
        {
            'chrom': 'VARCHAR',
            'pos': 'INTEGER',
            'ref': 'VARCHAR',
            'alt': 'VARCHAR',
            'strand': 'VARCHAR',
            'donor_gain_delta_score_0': 'DOUBLE',
            'donor_gain_delta_score_1': 'DOUBLE',
            'donor_gain_delta_score_2': 'DOUBLE',
            'donor_gain_ref_score_0': 'DOUBLE',
            'donor_gain_ref_score_1': 'DOUBLE',
            'donor_gain_ref_score_2': 'DOUBLE',
            'donor_gain_alt_score_0': 'DOUBLE',
            'donor_gain_alt_score_1': 'DOUBLE',
            'donor_gain_alt_score_2': 'DOUBLE',
            'donor_gain_dist_0': 'INTEGER',
            'donor_gain_dist_1': 'INTEGER',
            'donor_gain_dist_2': 'INTEGER',
            'donor_loss_delta_score_0': 'DOUBLE',
            'donor_loss_delta_score_1': 'DOUBLE',
            'donor_loss_delta_score_2': 'DOUBLE',
            'donor_loss_ref_score_0': 'DOUBLE',
            'donor_loss_ref_score_1': 'DOUBLE',
            'donor_loss_ref_score_2': 'DOUBLE',
            'donor_loss_alt_score_0': 'DOUBLE',
            'donor_loss_alt_score_1': 'DOUBLE',
            'donor_loss_alt_score_2': 'DOUBLE',
            'donor_loss_dist_0': 'INTEGER',
            'donor_loss_dist_1': 'INTEGER',
            'donor_loss_dist_2': 'INTEGER',
            'acceptor_gain_delta_score_0': 'DOUBLE',
            'acceptor_gain_delta_score_1': 'DOUBLE',
            'acceptor_gain_delta_score_2': 'DOUBLE',
            'acceptor_gain_ref_score_0': 'DOUBLE',
            'acceptor_gain_ref_score_1': 'DOUBLE',
            'acceptor_gain_ref_score_2': 'DOUBLE',
            'acceptor_gain_alt_score_0': 'DOUBLE',
            'acceptor_gain_alt_score_1': 'DOUBLE',
            'acceptor_gain_alt_score_2': 'DOUBLE',
            'acceptor_gain_dist_0': 'INTEGER',
            'acceptor_gain_dist_1': 'INTEGER',
            'acceptor_gain_dist_2': 'INTEGER',
            'acceptor_loss_delta_score_0': 'DOUBLE',
            'acceptor_loss_delta_score_1': 'DOUBLE',
            'acceptor_loss_delta_score_2': 'DOUBLE',
            'acceptor_loss_ref_score_0': 'DOUBLE',
            'acceptor_loss_ref_score_1': 'DOUBLE',
            'acceptor_loss_ref_score_2': 'DOUBLE',
            'acceptor_loss_alt_score_0': 'DOUBLE',
            'acceptor_loss_alt_score_1': 'DOUBLE',
            'acceptor_loss_alt_score_2': 'DOUBLE',
            'acceptor_loss_dist_0': 'INTEGER',
            'acceptor_loss_dist_1': 'INTEGER',
            'acceptor_loss_dist_2': 'INTEGER',
        }.items()
    )
    assert tuple(spliceai2_scores.SCORE_COLUMN_TYPES) == spliceai2_scores.SCORE_COLUMNS


@pytest.mark.parametrize(
    ('effect', 'field', 'rank'),
    [('donor_gain', 'summary', 0), ('jxn_gain', 'delta_score', 0), ('donor_gain', 'delta_score', 3)],
    ids=['another-field', 'another-effect', 'a-fourth-rank'],
)
def test_a_site_has_no_column_outside_the_four_effects_four_fields_and_three_ranks(
    effect: str, field: str, rank: int
) -> None:
    with pytest.raises(ValueError, match='no column for the field'):
        spliceai2_scores.site_column(effect, field, rank)


def test_a_manifest_is_read_back_as_it_was_written() -> None:
    written = _manifest()
    assert spliceai2_scores.parse_manifest(spliceai2_scores.encode_manifest(written)) == written


def _part(document: dict[str, object], name: str) -> dict[str, object]:
    part = document[name]
    assert isinstance(part, dict)
    return part


def _without_the_cutoff(document: dict[str, object]) -> None:
    del document['score_cutoff']


def _with_another_field(document: dict[str, object]) -> None:
    document['summary'] = 'none'


def _without_a_chromosomes_file(document: dict[str, object]) -> None:
    del _part(document, 'snvs')['chr7']


def _with_an_indel_file_for_chry(document: dict[str, object]) -> None:
    _part(document, 'indels')['chrY'] = _part(document, 'indels')['chr1']


def _without_a_source(document: dict[str, object]) -> None:
    del _part(document, 'sources')['indel/chr3.tsv.gz']


def _with_a_generation_as_text(document: dict[str, object]) -> None:
    _part(_part(document, 'sources'), 'snv/chr1.tsv.gz')['generation'] = '1700000000000001'


def _with_hgnc_as_text(document: dict[str, object]) -> None:
    document['hgnc'] = 'hgnc-complete-set'


def _with_rows_as_text(document: dict[str, object]) -> None:
    _part(document, 'genes')['rows'] = '3'


def _with_a_negative_size(document: dict[str, object]) -> None:
    _part(document, 'genes')['size'] = -1


def _with_a_checksum_that_is_no_md5(document: dict[str, object]) -> None:
    _part(document, 'genes')['md5'] = 'ABCDEF'


def _with_a_cutoff_that_is_a_truth_value(document: dict[str, object]) -> None:
    document['score_cutoff'] = True


def _with_a_digest_of_an_unknown_kind(document: dict[str, object]) -> None:
    _part(document, 'hgnc')['digest_algorithm'] = 'sha999'


def _with_a_digest_that_is_not_hexadecimal(document: dict[str, object]) -> None:
    _part(document, 'hgnc')['digest'] = 'not a digest'


def _with_a_release_of_spaces(document: dict[str, object]) -> None:
    document['release'] = '  '


def _with_more_genes_without_hgnc_than_genes(document: dict[str, object]) -> None:
    document['genes_without_hgnc'] = 4


@pytest.mark.parametrize(
    ('damage', 'refusal'),
    [
        (_without_the_cutoff, r"manifest\.json lacks the fields \['score_cutoff'\]"),
        (_with_another_field, r"has the unknown fields \['summary'\]"),
        (_without_a_chromosomes_file, r"snvs lacks the fields \['chr7'\]"),
        (_with_an_indel_file_for_chry, r"indels lacks the fields \[\] and has the unknown fields \['chrY'\]"),
        (_without_a_source, r"sources lacks the fields \['indel/chr3\.tsv\.gz'\]"),
        (_with_a_generation_as_text, "generation is '1700000000000001', not a count"),
        (_with_hgnc_as_text, "hgnc is 'hgnc-complete-set', not an object"),
        (_with_rows_as_text, "genes: rows is '3', not a count"),
        (_with_a_negative_size, 'genes: size is -1, not a count'),
        (_with_a_checksum_that_is_no_md5, 'not 32 hexadecimal digits'),
        (_with_a_cutoff_that_is_a_truth_value, 'score_cutoff is True, not a number'),
        (_with_a_digest_of_an_unknown_kind, "is not a digest of 'sha999'"),
        (_with_a_digest_that_is_not_hexadecimal, "'not a digest' is not a digest of 'md5'"),
        (_with_a_release_of_spaces, "release is '  ', not a text"),
        (_with_more_genes_without_hgnc_than_genes, 'genes_without_hgnc is 4, more than the 3 rows'),
    ],
)
def test_a_malformed_manifest_is_refused(damage: Callable[[dict[str, object]], None], refusal: str) -> None:
    document = json.loads(spliceai2_scores.encode_manifest(_manifest()))
    damage(document)
    with pytest.raises(ValueError, match=refusal):
        spliceai2_scores.parse_manifest(json.dumps(document).encode())


@pytest.mark.parametrize('data', [b'', b'{', b'[]', b'"manifest"', b'\xff'])
def test_bytes_that_are_no_json_object_are_no_manifest(data: bytes) -> None:
    with pytest.raises(ValueError, match=r'manifest\.json'):
        spliceai2_scores.parse_manifest(data)


def test_a_manifest_that_states_a_field_twice_is_refused() -> None:
    written = spliceai2_scores.encode_manifest(_manifest()).decode()
    twice = written.replace('"recipe": 1,', '"recipe": 1, "recipe": 2,')
    assert twice != written
    with pytest.raises(ValueError, match='a field is stated twice'):
        spliceai2_scores.parse_manifest(twice.encode())


def test_a_manifest_whose_cutoff_is_not_a_finite_number_is_refused() -> None:
    written = spliceai2_scores.encode_manifest(_manifest()).decode()
    infinite = written.replace('"score_cutoff": 0.05', '"score_cutoff": NaN')
    assert infinite != written
    with pytest.raises(ValueError, match='NaN is not a number a document may state'):
        spliceai2_scores.parse_manifest(infinite.encode())


def test_a_manifest_cannot_be_written_with_a_cutoff_that_is_not_finite() -> None:
    with pytest.raises(ValueError, match='not finite'):
        spliceai2_scores.encode_manifest(dataclasses.replace(_manifest(), score_cutoff=float('nan')))


@pytest.mark.parametrize('encoding', ['utf-8-sig', 'utf-16'])
def test_a_manifest_in_another_encoding_than_plain_utf8_is_refused(encoding: str) -> None:
    written = spliceai2_scores.encode_manifest(_manifest()).decode()
    with pytest.raises(ValueError, match='not JSON in UTF-8'):
        spliceai2_scores.parse_manifest(written.encode(encoding))


def test_a_manifest_that_lacks_a_chromosomes_file_cannot_be_written() -> None:
    snvs = dict.fromkeys(spliceai2_scores.SNVS.chromosomes[:-1], _FILE)
    with pytest.raises(ValueError, match=r"snvs lacks the fields \['chrY'\]"):
        spliceai2_scores.encode_manifest(dataclasses.replace(_manifest(), snvs=snvs))


def test_a_manifest_states_no_generation_for_a_source_that_is_not_an_object() -> None:
    sources = {**_manifest().sources, 'snv/chr1.tsv.gz': dataclasses.replace(_OBJECT, generation=None)}
    read = spliceai2_scores.parse_manifest(
        spliceai2_scores.encode_manifest(dataclasses.replace(_manifest(), sources=sources))
    )
    assert read.sources['snv/chr1.tsv.gz'].generation is None


def test_a_provenance_is_read_back_as_it_was_written() -> None:
    written = _provenance()
    assert spliceai2_scores.parse_provenance(spliceai2_scores.encode_provenance(written)) == written


def _without_the_source(document: dict[str, object]) -> None:
    del document['source']


def _with_a_manifest_that_lacks_its_size(document: dict[str, object]) -> None:
    del _part(document, 'manifest')['size']


@pytest.mark.parametrize(
    ('damage', 'refusal'),
    [
        (_without_the_source, r"provenance\.json lacks the fields \['source'\]"),
        (_with_a_manifest_that_lacks_its_size, r"manifest lacks the fields \['size'\]"),
    ],
)
def test_a_malformed_provenance_is_refused(damage: Callable[[dict[str, object]], None], refusal: str) -> None:
    document = json.loads(spliceai2_scores.encode_provenance(_provenance()))
    damage(document)
    with pytest.raises(ValueError, match=refusal):
        spliceai2_scores.parse_provenance(json.dumps(document).encode())


def test_the_pinned_build_is_the_one_the_module_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spliceai2_scores, 'PINNED_BUILD_ID', '00112233445566ff')
    assert spliceai2_scores.pinned_build_id() == '00112233445566ff'


def test_what_the_module_pins_is_no_build_or_a_build_id() -> None:
    # A pin in another form would pass every test that sets its own, and fail every start of a deployment.
    pinned = spliceai2_scores.PINNED_BUILD_ID
    assert pinned is None or spliceai2_scores.pinned_build_id() == pinned


def test_a_module_that_pins_no_build_says_what_to_set_and_where(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spliceai2_scores, 'PINNED_BUILD_ID', None)
    with pytest.raises(RuntimeError, match='no build of the SpliceAI2 score table is pinned') as unpinned:
        spliceai2_scores.pinned_build_id()
    message = str(unpinned.value)
    assert 'set PINNED_BUILD_ID in themis/reference_data/spliceai2_scores.py' in message
    assert 'reference-spliceai2-scores/illumina/2.0_GRCh38/<build id>' in message


def test_a_pin_that_is_no_build_id_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spliceai2_scores, 'PINNED_BUILD_ID', 'the newest')
    with pytest.raises(ValueError, match='is not a build id'):
        spliceai2_scores.pinned_build_id()


def test_a_session_reads_the_tables_files_and_the_manifest_in_one_guest_directory() -> None:
    names = spliceai2_scores.guest_file_names()
    assert len(names) == 49
    assert names[-2:] == ('genes.parquet', 'manifest.json')
    assert spliceai2_scores.guest_path('snv/chr1.parquet') == '/reference/spliceai2-scores/snv/chr1.parquet'
    assert spliceai2_scores.guest_path('manifest.json') == '/reference/spliceai2-scores/manifest.json'


def test_a_session_has_no_guest_path_for_the_provenance_of_a_copy() -> None:
    with pytest.raises(ValueError, match=r"no file 'provenance\.json'"):
        spliceai2_scores.guest_path('provenance.json')
