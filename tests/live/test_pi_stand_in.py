"""Opt-in: the real Pi answers from the stand-in model, in a throwaway agent folder.

No login is read and nothing leaves the host: the model is on 127.0.0.1 and Pi runs offline.
"""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest
from pi_stand_in import ANSWER, pi_agent_folder, stand_in_model

pytestmark = pytest.mark.live_acceptance


def _print(root, address: str) -> subprocess.CompletedProcess[str]:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    pi = shutil.which("pi")
    if pi is None:
        pytest.skip("BLOCKED: pi is not installed")
    home = root / "home"
    home.mkdir()
    return subprocess.run(
        [pi, "-p", "hello"],
        cwd=home,
        env={
            "HOME": str(home),
            "PATH": os.environ["PATH"],
            **pi_agent_folder(root / "pi", address),
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_the_real_pi_prints_the_stand_ins_answer(tmp_path) -> None:
    with stand_in_model() as model:
        ran = _print(tmp_path, model.address)
    assert (ran.returncode, ran.stdout.strip()) == (0, ANSWER), ran.stderr
    assert model.prompts == ["hello"]
    assert not (tmp_path / "home" / ".pi").exists()


def test_without_the_stand_ins_address_there_is_no_answer(tmp_path) -> None:
    """The answer above came from the address in `models.json`, and from nowhere else."""
    with stand_in_model() as model:
        ran = _print(tmp_path, "http://127.0.0.1:9/v1")
    assert ran.returncode != 0 and ANSWER not in ran.stdout
    assert "Connection error" in ran.stderr, "it failed before it asked for a model"
    assert model.prompts == []
