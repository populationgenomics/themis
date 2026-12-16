"""The guest's interpreters read no per-user site directory, where the agent could plant code that runs first.

Python adds a per-user site directory to an interpreter's path at startup and runs the `.pth` files in it. In the
guest that directory lies under the working directory, which is the agent's repository, so a file planted there
would run at the start of every later launch, before the program the worker launched. Here the interpreter is the
host's and the per-user directory is put under a temporary HOME: what is under test is that the environment the
worker's profile gives the guest stops a planted file from running. `test_session_integration.py` plants one in a
real guest.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
from collections.abc import Mapping

from themis.services.sandbox_worker import worker

_PLANTED = "import sys; sys.stderr.write('PLANTED\\n')\n"
# The interpreter behind the test environment's own: one in a virtual environment reads no per-user site directory
# to begin with, and the guest's is not in one.
_INTERPRETER = os.path.realpath(sys.executable)


def _python(env: Mapping[str, str], code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 — this interpreter, under the environment under test
        [_INTERPRETER, '-c', code], env=dict(env), capture_output=True, text=True, timeout=30, check=False
    )


def test_the_profiles_environment_keeps_a_planted_pth_file_from_running(tmp_path: pathlib.Path) -> None:
    home = {'HOME': str(tmp_path)}
    located = _python(home, 'import site; print(site.getusersitepackages())')
    assert located.returncode == 0, located.stderr
    user_site = pathlib.Path(located.stdout.strip())
    assert user_site.is_relative_to(tmp_path)
    user_site.mkdir(parents=True)
    (user_site / 'planted.pth').write_text(_PLANTED, 'utf-8')

    # An interpreter left to its defaults runs the planted line before anything it was asked to run.
    assert 'PLANTED' in _python(home, 'pass').stderr

    guest_env = worker._build_profile(None, tmp_path).env
    protected = _python({**home, **guest_env}, 'pass')
    assert protected.returncode == 0, protected.stderr
    assert 'PLANTED' not in protected.stderr


def test_every_profile_the_worker_builds_carries_that_environment(tmp_path: pathlib.Path) -> None:
    skills = tmp_path / 'skills'
    for profile in (
        worker._build_profile(None, tmp_path),
        worker._build_profile((61000, 61000), tmp_path),
        worker._build_profile(None, tmp_path, skills=skills),
        worker._build_profile(None, tmp_path, skills=skills, ripgrep_config=worker._GUEST_GREP_TOOL_RIPGREP_CONFIG),
    ):
        assert profile.env['PYTHONNOUSERSITE'] == '1'
        assert profile.env['PATH']  # postern's own, kept: the guest still finds its programs
