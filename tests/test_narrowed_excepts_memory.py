import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from gates import broad_excepts  # noqa: E402


def broad_in(name):
    return [f.line for f in broad_excepts.find(ROOT) if str(f.path).replace("\\", "/").endswith(name)]


def test_hub_memory_has_no_broad_except_and_no_mark_for_one():
    assert broad_in("poolhouse/hub/memory.py") == []
    assert "BLE001" not in (ROOT / "src" / "poolhouse" / "hub" / "memory.py").read_text(encoding="utf-8")


def test_mcp_keeps_only_the_tool_call_handler_broad_and_its_one_mark():
    assert len(broad_in("poolhouse/mcp.py")) == 1
    assert (ROOT / "src" / "poolhouse" / "mcp.py").read_text(encoding="utf-8").count("BLE001") == 1
