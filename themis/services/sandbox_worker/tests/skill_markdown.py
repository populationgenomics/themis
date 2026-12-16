"""The skills under `agents/skills/` and the agent's system text, read as the tests that hold them to the code do.

A skill is a directory with a `SKILL.md`, and its text is every markdown file in it: a reference file beside
`SKILL.md` is read by the same model. The system text, the markdown files under `agents/system/`, stands in `SKILLS`
as one more skill: the harness builds every conversation's system prompt from those files. A fenced block belongs to
the heading above it, and a code span is the text between two backticks on one line outside a fence. A sentence is
read from a paragraph or a list item with its wrapped lines joined, so it can hold a code span from each of them.
"""

from __future__ import annotations

import dataclasses
import pathlib
import re
from collections.abc import Iterator

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
SKILLS_DIR = REPO_ROOT / 'agents' / 'skills'
SYSTEM_DIR = REPO_ROOT / 'agents' / 'system'
SKILLS = [*sorted(skill.parent for skill in SKILLS_DIR.glob('*/SKILL.md')), SYSTEM_DIR]

_FENCE = re.compile(r'^\s*```(\w*)\s*$')
_SPAN = re.compile(r'`([^`\n]+)`')
_LIST_ITEM = re.compile(r'^\s*(?:[-*+]|\d+\.)\s')
# White space after a full stop and before an even number of backticks, so a full stop inside a code span ends nothing.
_SENTENCE_END = re.compile(r'(?<=[.?!])\s+(?=(?:[^`]*`[^`]*`)*[^`]*$)')


@dataclasses.dataclass(frozen=True)
class Block:
    """One fenced block, with the language its fence names and the heading it stands under."""

    source: pathlib.Path
    heading: str
    language: str
    text: str


def files(skill: pathlib.Path) -> list[pathlib.Path]:
    return sorted(skill.rglob('*.md'))


def text(skill: pathlib.Path) -> str:
    return '\n'.join(path.read_text('utf-8') for path in files(skill))


def blocks(source: pathlib.Path) -> Iterator[Block]:
    heading, language, lines = '', None, []
    for line in source.read_text('utf-8').splitlines():
        fence = _FENCE.match(line)
        if language is None:
            if fence:
                language, lines = fence.group(1), []
            elif line.startswith('#'):
                heading = line.lstrip('#').strip()
        elif fence:
            yield Block(source=source, heading=heading, language=language, text='\n'.join(lines))
            language = None
        else:
            lines.append(line)


def spans(text: str) -> list[str]:
    return _SPAN.findall(text)


def code_spans(source: pathlib.Path) -> Iterator[str]:
    fenced = False
    for line in source.read_text('utf-8').splitlines():
        if _FENCE.match(line):
            fenced = not fenced
        elif not fenced:
            yield from spans(line)


def sentences(source: pathlib.Path) -> Iterator[str]:
    """Each sentence of the prose outside a fence, on one line."""
    paragraph: list[str] = []
    fenced = False
    for line in [*source.read_text('utf-8').splitlines(), '']:
        fence = _FENCE.match(line) is not None
        prose = not fenced and not fence and bool(line.strip()) and not line.startswith('#')
        if paragraph and (not prose or _LIST_ITEM.match(line)):
            yield from _SENTENCE_END.split(' '.join(paragraph))
            paragraph = []
        if fence:
            fenced = not fenced
        elif prose:
            paragraph.append(line.strip())
