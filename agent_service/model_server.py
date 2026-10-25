"""mlx_lm.server, but tool calls stream as text (the same command-line flags as mlx_lm.server).

    .venv-llm/bin/python -m agent_service.model_server --model mlx-community/Qwen3.6-27B-4bit ...

Stock mlx_lm.server captures a tool call while the model writes it and sends it only when it is
complete, so the chat couldn't show anything for ~2 s on every data question. Here the tokenizer
reports no tool-call parser: the chat template still receives the tool definitions (so the model
knows its tools exactly as before), but the call's text (<tool_call><function=get_overlaps>...)
streams like any other text. The chat client holds that markup back from the user, shows a
"preparing" step as soon as the tool name appears, and parses Qwen's text format
(agent_service/toolcalls.py). mlx-lm itself is not modified.
"""
from __future__ import annotations


def stream_tool_calls_as_text() -> None:
    from mlx_lm.tokenizer_utils import TokenizerWrapper
    TokenizerWrapper.has_tool_calling = property(lambda self: False)


def main() -> None:
    stream_tool_calls_as_text()
    from mlx_lm.server import main as serve
    serve()


if __name__ == "__main__":
    main()
