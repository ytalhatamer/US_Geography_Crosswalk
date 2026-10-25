"""The model-server launcher turns off mlx-lm's tool-call capture, and nothing else."""
import sys

import pytest


@pytest.fixture
def restore():
    from mlx_lm.tokenizer_utils import TokenizerWrapper
    original = TokenizerWrapper.__dict__["has_tool_calling"]
    yield
    TokenizerWrapper.has_tool_calling = original


def test_tool_calls_stream_as_text(restore):
    from mlx_lm.tokenizer_utils import TokenizerWrapper
    from agent_service.model_server import stream_tool_calls_as_text

    wrapper = object.__new__(TokenizerWrapper)
    wrapper._tool_call_start = "<tool_call>"          # Qwen's marker is known...
    assert wrapper.has_tool_calling is True           # ...so stock mlx-lm captures calls
    stream_tool_calls_as_text()
    assert wrapper.has_tool_calling is False          # the server no longer captures them; the text streams


def test_start_script_uses_the_launcher():
    from pathlib import Path
    script = (Path(__file__).resolve().parents[2] / "scripts" / "start_all.sh").read_text()
    assert "-m agent_service.model_server" in script and "bin/mlx_lm.server" not in script
