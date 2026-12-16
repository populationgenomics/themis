"""What a run was made of: the builds of the job's image that wrote its session, and what each conversation asked for.

The agent's definition is in the job's image: the system text, the tool declarations and the skills
(docs/design/agent-runtime.md §"A run reads the definition of the image it runs in"). The agent loop records the
build of its image when it opens a session, where that build differs from the last one recorded, and the web
app returns the builds with the session's state. A run that one deploy served has one build, and a run that a
deploy landed in has one for each image that worked on it.

The image does not fix the model and the effort level. The web tier chooses both for an Analysis, the agent loop
sets both on the coordinator's conversation when it creates it, and a sub-agent's conversation starts as a copy
of those settings (docs/design/agent-runtime.md §"The model and effort of an Analysis"). The settings state the
model a conversation asks for. A response can come from another model, which the response's entry states and the
settings do not.

The settings are read in the form version 1.8.0 of the agent loop's library writes them: the model as
`model.provider` and `model.modelId`, and the effort level as `thinkingLevel`.
"""

from __future__ import annotations

import dataclasses
import datetime
from collections.abc import Collection, Sequence

from themis.workbench.models import workbench_pb2
from themis.workbench.rpc import workbench_pb2 as workbench_rpc_pb2
from tools.run_review import rounds
from tools.run_review.run import conversations


class ProvenanceError(Exception):
    """A conversation's stored settings or the session's builds are missing, or are not in the form read here."""


@dataclasses.dataclass(frozen=True)
class Settings:
    """What one conversation asks for. `conversation` is `conversations.COORDINATOR` or a sub-agent's thread id."""

    conversation: str
    provider: str
    model_id: str
    effort: str


@dataclasses.dataclass(frozen=True)
class Skill:
    """One skill of an image: the name of its directory under `agents/skills/`, and the digest of that directory."""

    name: str
    digest: str

    def __post_init__(self) -> None:
        if not self.name or not self.digest:
            raise ProvenanceError(f'a skill of a build states no name or no digest: {self.name!r}, {self.digest!r}')


@dataclasses.dataclass(frozen=True)
class Image:
    """What a build is, apart from when it worked on a session: what is compared between a round's runs."""

    image_commit: str
    library_version: str
    skills: tuple[Skill, ...]


@dataclasses.dataclass(frozen=True)
class Build:
    """One build of the job's image whose agent loop opened the run's session.

    `since` is when a loop of this build first opened the session, as the first one or after a loop of another
    build: an entry was written under the last build whose `since` is not after the entry's time. `image_commit`
    is the commit the image was built from, `library_version` the version of the agent loop's library in it, and
    `skills` its skills in ascending order of name.
    """

    since: str
    image_commit: str
    library_version: str
    skills: tuple[Skill, ...]

    def __post_init__(self) -> None:
        if not self.since or not self.image_commit or not self.library_version:
            raise ProvenanceError(
                'a build states no time it applied from, no image commit or no library version: '
                f'since {self.since!r}, image_commit {self.image_commit!r}, library_version {self.library_version!r}'
            )

    @property
    def image(self) -> Image:
        return Image(self.image_commit, self.library_version, self.skills)


@dataclasses.dataclass(frozen=True)
class Provenance:
    """The settings of each conversation, the coordinator's first and then each sub-agent's, and the session's builds.

    `conversations` is in the order the sub-agents were started, and `builds` oldest first. `conversations` is
    empty for a run whose coordinator has no conversation, which is a run that failed before the agent loop
    created one; such a run has a build where an agent loop opened its session all the same. A run with a
    conversation has a build.
    """

    conversations: tuple[Settings, ...]
    builds: tuple[Build, ...]

    def __post_init__(self) -> None:
        if self.conversations and not self.builds:
            raise ProvenanceError('the run has a conversation, and no build is recorded for its session')

    @classmethod
    def from_json(cls, raw: object, where: str) -> Provenance:
        """Read back what a run's record holds of a `Provenance`.

        Raises:
            rounds.RoundError: If a field is missing, of another type, empty where a build needs it, or not one
                a provenance records. A record written before a run's builds were recorded has no `builds`.
        """
        fields = rounds.Fields(raw, where)
        try:
            read = cls(
                conversations=tuple(
                    _settings_from_json(asking, f'{where}: `conversations`')
                    for asking in fields.mappings('conversations')
                ),
                builds=tuple(_build_from_json(build, f'{where}: `builds`') for build in fields.mappings('builds')),
            )
        except ProvenanceError as e:
            raise rounds.RoundError(f'{where}: {e}') from e
        fields.finish()
        return read


def _settings_from_json(raw: rounds.Json, where: str) -> Settings:
    fields = rounds.Fields(raw, where)
    settings = Settings(
        conversation=fields.text('conversation'),
        provider=fields.text('provider'),
        model_id=fields.text('model_id'),
        effort=fields.text('effort'),
    )
    fields.finish()
    return settings


def _build_from_json(raw: rounds.Json, where: str) -> Build:
    fields = rounds.Fields(raw, where)
    skills = []
    for listed in fields.mappings('skills'):
        skill = rounds.Fields(listed, f'{where}: `skills`')
        skills.append(Skill(name=skill.text('name'), digest=skill.text('digest')))
        skill.finish()
    build = Build(
        since=fields.text('since'),
        image_commit=fields.text('image_commit'),
        library_version=fields.text('library_version'),
        skills=tuple(skills),
    )
    fields.finish()
    return build


def read(coordinator: conversations.Conversation, sub_agents: Sequence[conversations.Conversation]) -> Provenance:
    """The provenance of a run from its conversations, each read whole.

    The builds are those of the last conversation read, whose reply holds the newest state of the session.

    Raises:
        ProvenanceError: If a conversation that has entries, or a sub-agent's conversation, has no settings, or
            settings that state no model or no effort level. Also if a build lacks its time, its image commit,
            its library version or a skill's name or digest, or the run has a conversation and no build.
    """
    every = (coordinator, *sub_agents)
    builds = tuple(_build(build) for build in every[-1].session.builds)
    if coordinator.settings is None and not coordinator.entries and not sub_agents:
        return Provenance(conversations=(), builds=builds)
    return Provenance(conversations=tuple(_settings(conversation) for conversation in every), builds=builds)


def _build(build: workbench_rpc_pb2.StoredSessionState.Build) -> Build:
    since = build.since.ToDatetime(tzinfo=datetime.UTC).isoformat() if build.HasField('since') else ''
    return Build(
        since=since,
        image_commit=build.image_commit,
        library_version=build.library_version,
        skills=tuple(Skill(name=skill.name, digest=skill.digest) for skill in build.skills),
    )


def _settings(conversation: conversations.Conversation) -> Settings:
    stored = conversation.settings
    if stored is None:
        raise ProvenanceError(f'the conversation of {conversation.name} has no stored settings')
    model, effort = stored.get('model'), stored.get('thinkingLevel')
    provider, model_id = (model.get('provider'), model.get('modelId')) if isinstance(model, dict) else (None, None)
    if not isinstance(provider, str) or not isinstance(model_id, str) or not isinstance(effort, str):
        raise ProvenanceError(
            f'the stored settings of {conversation.name} state no model with its provider, or no effort level: '
            f'model {model!r}, thinkingLevel {effort!r}'
        )
    return Settings(conversation=conversation.name, provider=provider, model_id=model_id, effort=effort)


def disagreement(provenance: Provenance, reply: workbench_pb2.CreateAnalysisResponse | None) -> str | None:
    """How the model a conversation asks for differs from the model the create reply stated; None where it does not.

    None also for a reply that was never seen or states no model, and for a run without a conversation.
    """
    if reply is None or not reply.HasField('model_id'):
        return None
    differing = [settings for settings in provenance.conversations if settings.model_id != reply.model_id]
    if not differing:
        return None
    stated = ', '.join(f'{settings.conversation} asks for {settings.model_id!r}' for settings in differing)
    return f'the create reply states the model {reply.model_id!r}, and {stated}'


def asked_for(provenance: Provenance) -> tuple[str, str] | None:
    """The model and the effort level that the coordinator's conversation asks for; None for a run without one."""
    if not provenance.conversations:
        return None
    coordinator = provenance.conversations[0]
    return coordinator.model_id, coordinator.effort


def images(provenance: Provenance) -> tuple[Image, ...]:
    """The run's builds in order, each without the time it applied from. More than one is a run a deploy landed in."""
    return tuple(build.image for build in provenance.builds)


def image_labels(runs: Collection[tuple[Image, ...]]) -> dict[tuple[Image, ...], str]:
    """A text for the images of each of `runs` that states everything in which they differ from another run's.

    Each states the commit of each image. It states an image's library version where the images of `runs` are
    not all of one version, and a skill's digest where they do not all hold that skill with one digest.
    """
    every = {image for of_run in runs for image in of_run}
    versions = {image.library_version for image in every}
    digests = [{skill.name: skill.digest for skill in image.skills} for image in every]
    names = {name for of_image in digests for name in of_image}
    differing = sorted(name for name in names if len({of_image.get(name) for of_image in digests}) > 1)

    def label(image: Image) -> str:
        parts = [f'image {image.image_commit}']
        if len(versions) > 1:
            parts.append(f'library {image.library_version}')
        held = {skill.name: skill.digest for skill in image.skills}
        parts.extend(f'skill {name} {held.get(name, "absent")}' for name in differing)
        return ', '.join(parts)

    return {of_run: ' then '.join(label(image) for image in of_run) for of_run in runs}
