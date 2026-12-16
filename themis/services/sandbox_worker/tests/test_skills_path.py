"""Where a launch that serves the agent shows the image's skills, and where the file tools are told to read them."""

from __future__ import annotations

import pathlib

from themis.services.sandbox_worker import worker


def test_a_launch_that_serves_the_agent_has_the_images_skills_as_a_required_read_only_bind_at_skills(
    tmp_path: pathlib.Path,
) -> None:
    profile = worker._build_profile(None, tmp_path / 'requests', skills=tmp_path / 'image-skills')

    assert (str(tmp_path / 'image-skills'), '/skills') in profile.required_ro_binds


def test_a_profile_built_without_skills_binds_nothing_at_skills(tmp_path: pathlib.Path) -> None:
    profile = worker._build_profile(None, tmp_path / 'requests')

    bound = [guest for _host, guest in profile.required_ro_binds + profile.ro_binds]
    assert '/skills' not in bound


def test_the_file_tools_read_only_root_is_the_path_the_skills_are_bound_at() -> None:
    # The same literal as the bind's above, so a move of one without the other fails one of the two tests.
    assert worker._GUEST_FILE_TOOL[-2:] == ('--read-only-root', '/skills')
