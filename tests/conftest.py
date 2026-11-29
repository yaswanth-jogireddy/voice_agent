import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


import pytest


@pytest.fixture(autouse=True)
def _isolated_tool_config(tmp_path, monkeypatch):
    """Tests never read or write the real core/prompts/tools/<tool>.j2 (Tools tab edits)."""
    import core.tool_config as tool_config

    monkeypatch.setattr(tool_config, "EDIT_DIR", tmp_path / "tools")
    import core.first_message as first_message

    monkeypatch.setattr(first_message, "EDIT_PATH", tmp_path / "first_message.j2")
    import core.outcome_config as outcome_config

    monkeypatch.setattr(outcome_config, "EDIT_DIR", tmp_path / "outcome")
    import core.silence_lines as silence_lines

    monkeypatch.setattr(silence_lines, "EDIT_DIR", tmp_path / "silence")
