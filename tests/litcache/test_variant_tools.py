"""The agent's recording tools: what a call may leave in the mention set, and what it must refuse."""

from __future__ import annotations

import base64
import collections
import hashlib
import io
from typing import cast

import PIL.Image
import pytest

from themis.litcache import pdf, variant_reference, variant_tools
from themis.litcache.models import variants_pb2
from themis.testing import litcache_variants

_MARKDOWN = 'Methods\nThe patient carried exon 3 deletion in FWD.\n'


@pytest.fixture(scope='module')
def references(tmp_path_factory: pytest.TempPathFactory) -> variant_reference.References:
    return litcache_variants.build_references(tmp_path_factory.mktemp('variant-tools-refs'))


def _toolbox() -> variant_tools.Toolbox:
    # Recording without dismissals never reads the stores.
    return variant_tools.Toolbox(
        cast(variant_reference.References, object()),
        rendering=_MARKDOWN,
        reads_rendering=True,
        pdf_bytes=None,
        hits=None,
    )


def _entry(**fields: object) -> dict[str, object]:
    entry: dict[str, object] = {
        'verbatim': 'exon 3 deletion',
        'gene': 'FWD',
        'line': 2,
        'context': 'observed',
        'disposition': 'not_writable',
        'reason': 'an exon-level deletion with no breakpoints',
        'candidates': [],
        'partner': None,
        'dismissed_accessions': [],
    }
    entry.update(fields)
    return entry


def test_a_mention_first_recorded_with_no_candidates_can_be_recorded_again_as_what_it_is() -> None:
    toolbox = _toolbox()
    toolbox.call('record_mentions', {'mentions': [_entry(disposition='has_candidates', reason='')]})
    assert toolbox.unwritten()

    toolbox.call('record_mentions', {'mentions': [_entry()]})

    assert not toolbox.unwritten()
    [mention] = toolbox.mention_set.mentions
    assert mention.disposition == variants_pb2.DISPOSITION_NOT_WRITABLE


@pytest.mark.parametrize('kind', ['transcript_fit', 'version_update', 'transcript_spread', 'printed_partner'])
def test_a_rewrite_kind_only_the_validation_step_makes_is_refused(kind: str) -> None:
    rewrite = {'kind': kind, 'declared': False, 'note': 'moved'}
    candidate = {'hgvs': 'NM_000001.1:c.2A>G', 'flanking': None, 'rewrites': [rewrite]}
    entry = _entry(disposition='has_candidates', reason='', candidates=[candidate])
    with pytest.raises(variant_tools.ToolInputError, match='kind'):
        _toolbox().call('record_mentions', {'mentions': [entry]})


def test_a_float_where_an_integer_belongs_is_refused_as_input_the_agent_can_correct() -> None:
    with pytest.raises(variant_tools.ToolInputError, match='line'):
        _toolbox().call('record_mentions', {'mentions': [_entry(line=2.0)]})


def test_a_value_the_proto_cannot_hold_is_refused_and_records_nothing_of_its_call() -> None:
    # Pages are offered, so an entry may be read from a figure on a page; the page is past int32's range.
    toolbox = variant_tools.Toolbox(
        cast(variant_reference.References, object()),
        rendering=_MARKDOWN,
        reads_rendering=True,
        pdf_bytes=b'%PDF',
        hits=None,
    )
    text = _entry(page=None, box=None)
    toolbox.call('record_mentions', {'mentions': [text]})
    before = toolbox.mention_set.SerializeToString(deterministic=True)
    box = {'left': 0.1, 'top': 0.1, 'right': 0.5, 'bottom': 0.5}
    figure = _entry(verbatim='exon 5 duplication', line=None, page=2**40, box=box)

    with pytest.raises(variant_tools.ToolInputError, match='nothing in this call was recorded'):
        toolbox.call('record_mentions', {'mentions': [figure]})

    assert toolbox.mention_set.SerializeToString(deterministic=True) == before
    # The rolled-back entry can be recorded again, corrected, as a mention of its own.
    toolbox.call('record_mentions', {'mentions': [{**figure, 'page': 3}]})
    assert len(toolbox.mention_set.mentions) == 2


def test_a_call_that_would_leave_an_invalid_mention_set_records_nothing() -> None:
    toolbox = _toolbox()
    toolbox.call('record_mentions', {'mentions': [_entry()]})
    before = toolbox.mention_set.SerializeToString(deterministic=True)
    declarations = {'references': [], 'builds': [{'build': '', 'sentence': 'on GRCh38'}], 'conventions': []}

    with pytest.raises(variant_tools.ToolInputError, match='nothing in this call was recorded'):
        toolbox.call('record_declarations', declarations)

    assert toolbox.mention_set.SerializeToString(deterministic=True) == before


def test_an_entry_the_markdown_prints_is_cited_by_its_line_not_also_its_page() -> None:
    toolbox = variant_tools.Toolbox(
        cast(variant_reference.References, object()),
        rendering=_MARKDOWN,
        reads_rendering=True,
        pdf_bytes=b'%PDF',
        hits=None,
    )
    with pytest.raises(variant_tools.ToolInputError, match='exactly one'):
        toolbox.call('record_mentions', {'mentions': [_entry(page=1, box=None)]})
    assert not toolbox.mention_set.mentions


def test_every_listed_species_has_its_enum_name_and_its_scientific_name() -> None:
    names: collections.defaultdict[int, set[str]] = collections.defaultdict(set)
    for name, value in variant_tools.SPECIES.items():
        names[value].add(name)
    listed = {v for v in variants_pb2.Species.values() if v != variants_pb2.SPECIES_UNSPECIFIED}
    assert set(names) == listed
    assert all(any(' ' in n for n in ns) and any(' ' not in n for n in ns) for ns in names.values())


@pytest.mark.parametrize(
    ('species', 'known', 'printed'),
    [
        (None, variants_pb2.SPECIES_HUMAN, ''),
        ('mouse', variants_pb2.SPECIES_MOUSE, ''),
        ('Mus  musculus', variants_pb2.SPECIES_MOUSE, ''),
        ('Xenopus laevis', variants_pb2.SPECIES_UNSPECIFIED, 'Xenopus laevis'),
    ],
)
def test_a_mention_records_a_listed_species_by_value_and_any_other_as_printed(
    species: str | None, known: variants_pb2.Species, printed: str
) -> None:
    toolbox = _toolbox()
    entry = _entry() if species is None else _entry(species=species)
    toolbox.call('record_mentions', {'mentions': [entry]})
    (mention,) = toolbox.mention_set.mentions
    assert (mention.known_species, mention.printed_species) == (known, printed)


def test_each_alternative_of_a_slash_form_is_a_mention_of_its_own_that_later_printings_merge_into() -> None:
    toolbox = variant_tools.Toolbox(
        cast(variant_reference.References, object()),
        rendering='Results\nCarriers of R482Q/W in LMNA.\nDiscussion\nR482Q/W recurs.\n',
        reads_rendering=True,
        pdf_bytes=None,
        hits=None,
    )
    alleles = ['NP_733821.1:p.Arg482Gln', 'NP_733821.1:p.Arg482Trp']

    def entry(alternative: int, line: int, candidates: list[str]) -> dict[str, object]:
        return _entry(
            verbatim='R482Q/W',
            gene='LMNA',
            line=line,
            alternative=alternative,
            disposition='has_candidates',
            reason='',
            candidates=[{'hgvs': hgvs, 'flanking': None, 'rewrites': []} for hgvs in candidates],
        )

    toolbox.call('record_mentions', {'mentions': [entry(1, 2, alleles[:1]), entry(2, 2, alleles[1:])]})
    toolbox.call('record_mentions', {'mentions': [entry(2, 4, []), entry(1, 4, [])]})

    assert [(m.verbatim, [c.hgvs for c in m.candidates]) for m in toolbox.mention_set.mentions] == [
        ('R482Q/W', alleles[:1]),
        ('R482Q/W', alleles[1:]),
    ]
    assert [[o.line for o in m.occurrences] for m in toolbox.mention_set.mentions] == [[2, 4], [2, 4]]


_ROW_AND_PROSE = 'Results\n| c.30C>T | p.Thr10Ile |\nDiscussion\nc.30C>T recurs; NM_000103.1 and NM_000102.1 too.\n'


def _written(**fields: object) -> dict[str, object]:
    return _entry(
        verbatim='c.30C>T',
        gene='GENE1',
        disposition='has_candidates',
        reason='',
        candidates=[{'hgvs': 'NM_000101.1:c.30C>T', 'flanking': None, 'rewrites': []}],
        **fields,
    )


def _row_and_prose(references: variant_reference.References) -> variant_tools.Toolbox:
    return variant_tools.Toolbox(references, rendering=_ROW_AND_PROSE, reads_rendering=True, pdf_bytes=None, hits=None)


def test_each_printing_keeps_its_partner(references: variant_reference.References) -> None:
    toolbox = _row_and_prose(references)
    toolbox.call('record_mentions', {'mentions': [_written(line=2, partner='p.Thr10Ile'), _written(line=4)]})

    (mention,) = toolbox.mention_set.mentions
    assert [(o.line, o.partner if o.HasField('partner') else None) for o in mention.occurrences] == [
        (2, 'p.Thr10Ile'),
        (4, None),
    ]


def test_a_mention_gathers_each_dismissed_accession_once_whatever_version_it_was_given_at(
    references: variant_reference.References,
) -> None:
    construct = {'accession': 'NM_000103.1', 'reason': 'the expression construct'}
    unversioned = {'accession': ' NM_000103', 'reason': 'the expression construct'}
    other = {'accession': 'NM_000102.1', 'reason': 'the isoform the paper numbers other variants on'}
    toolbox = _row_and_prose(references)
    toolbox.call(
        'record_mentions',
        {
            'mentions': [
                _written(line=2, dismissed_accessions=[construct]),
                _written(line=4, dismissed_accessions=[unversioned, other]),
            ]
        },
    )

    (mention,) = toolbox.mention_set.mentions
    assert [d.accession for d in mention.dismissed_accessions] == ['NM_000103.1', 'NM_000102.1']


@pytest.mark.parametrize(
    ('accession', 'refusal'),
    [
        ('nm_000103.1', 'is not an accession'),
        ('NM_000104.1', 'not an accession the paper prints'),
    ],
)
def test_a_dismissal_of_an_accession_the_paper_does_not_state_is_refused_when_recorded(
    references: variant_reference.References, accession: str, refusal: str
) -> None:
    toolbox = _row_and_prose(references)
    dismissed = [{'accession': accession, 'reason': 'the expression construct'}]

    with pytest.raises(variant_tools.ToolInputError, match=refusal):
        toolbox.call('record_mentions', {'mentions': [_written(line=2, dismissed_accessions=dismissed)]})


def test_a_mention_naming_itself_as_its_partner_is_refused(references: variant_reference.References) -> None:
    toolbox = _row_and_prose(references)

    with pytest.raises(variant_tools.ToolInputError, match='names itself as its partner'):
        toolbox.call('record_mentions', {'mentions': [_written(line=2, partner='c.30 C>T')]})


def test_a_paper_without_a_rendering_records_mentions_without_dismissals() -> None:
    toolbox = variant_tools.Toolbox(
        cast(variant_reference.References, object()),
        rendering=None,
        reads_rendering=False,
        pdf_bytes=b'%PDF',
        hits=None,
    )
    entry = _entry(page=1, box=None)
    del entry['line'], entry['dismissed_accessions']

    toolbox.call('record_mentions', {'mentions': [entry]})

    assert [m.verbatim for m in toolbox.mention_set.mentions] == ['exon 3 deletion']


def test_a_printed_lrg_transcript_can_be_dismissed(references: variant_reference.References) -> None:
    rendering = 'Results\nc.30C>T on GENE1; the construct LRG_1t1.\n'
    toolbox = variant_tools.Toolbox(references, rendering=rendering, reads_rendering=True, pdf_bytes=None, hits=None)
    dismissed = [{'accession': 'LRG_1t1', 'reason': 'the expression construct'}]

    toolbox.call('record_mentions', {'mentions': [_written(line=2, dismissed_accessions=dismissed)]})

    (mention,) = toolbox.mention_set.mentions
    assert [d.accession for d in mention.dismissed_accessions] == ['LRG_1t1']


def test_a_page_region_the_agent_views_is_sent_in_its_declared_format_with_the_rendered_pixels_unchanged() -> None:
    noise = PIL.Image.frombytes('RGB', (300, 400), hashlib.shake_256(b'noise').digest(300 * 400 * 3))
    buffer = io.BytesIO()
    noise.save(buffer, format='PDF', resolution=72)
    document = buffer.getvalue()
    toolbox = variant_tools.Toolbox(
        cast(variant_reference.References, object()),
        rendering=None,
        reads_rendering=False,
        pdf_bytes=document,
        hits=None,
    )
    box = (0.0, 0.0, 0.5, 0.5)

    result = toolbox.call('view_page', {'page': 1, 'left': box[0], 'top': box[1], 'right': box[2], 'bottom': box[3]})

    assert isinstance(result, list)
    (image,) = [block for block in result if block['type'] == 'image']
    source = cast(dict[str, str], image.get('source'))
    with PIL.Image.open(io.BytesIO(base64.standard_b64decode(source['data']))) as sent:
        assert PIL.Image.MIME.get(sent.format or '') == source['media_type']
        rendered = pdf.render_region(document, page=1, box=box, max_edge=max(sent.size)).result()
        with PIL.Image.open(io.BytesIO(rendered.data)) as expected:
            assert sent.convert('RGB').tobytes() == expected.convert('RGB').tobytes()
