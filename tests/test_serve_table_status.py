"""``poolhouse-serve status`` says where a served model's lookup table is: its size off the GGUF header, how much of it the
server maps from the file and how much is in memory now, each measured or said to be unmeasured.

The server is a real health answering port; the process on its record is a real one that maps the model file or does not.
Nothing here is a model: the file is a header and a sparse tail.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from plan_fixtures import F32, sized, write_shard

from poolhouse import mcp
from poolhouse.ownership import lease_file
from poolhouse.serve import cli, prefault
from poolhouse.testing.canned import Canned, CannedServer
from poolhouse.testing.registry import record_server

pytest_plugins = ["serve_node"]
pytestmark = pytest.mark.usefixtures("serve_leases")

MIB = 1024 * 1024
TABLE = 4 * MIB
PAGES = 65536   # a multiple of every page size this runs on
MAPPINGS = "another process's mappings are read on macOS"

#: maps what it is told of the file named (all of it, its last 2 MiB, or none), reads every page when told to, and waits
HOLDER = """
import mmap, os, sys, time
with open(sys.argv[1], 'rb') as held:
    does, half = sys.argv[2], 2 * 1024 * 1024
    length, offset = (half, os.fstat(held.fileno()).st_size - half) if does == 'half' else (0, 0)
    view = mmap.mmap(held.fileno(), length, access=mmap.ACCESS_READ, offset=offset) if does != 'nothing' else b''
    if does == 'read':
        sum(view[at] for at in range(0, len(view), mmap.PAGESIZE))
    print('ready', flush=True)
    time.sleep(60)
"""


def a_file(tmp_path, *, table: bool = True):
    entries = [sized("token_embd.weight", F32, (16, 16))]
    if table:
        entries.append(sized("per_layer_token_embd.weight", F32, (1024, TABLE // 4096)))
    meta = {"general.architecture": "llama", "general.alignment": PAGES}   # the table starts on a page of its own
    return write_shard(tmp_path / "tabled.gguf", meta, entries, fill=True, align=PAGES)


@pytest.fixture
def served():
    """A server on record: a port that answers, and a process that does with the file what the test asks."""
    started: list = []

    def start(model, does: str = "map", *, pid: bool = True) -> int:
        server = CannedServer(Canned(served_path=model.name, context=4096, slots=1))
        holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(model), does], stdout=subprocess.PIPE, text=True)
        started.append((server, holder))
        assert holder.stdout.readline().strip() == "ready"
        record_server(lease_file(), server.port, model=str(model), pid=holder.pid if pid else None)
        return server.port

    yield start
    for server, holder in started:
        server.close()
        holder.kill()
        holder.wait(timeout=10)
        holder.stdout.close()


def table_of(capsys, port: int) -> dict:
    assert cli.main(["status", "--port", str(port), "--json"]) == 0
    return next(s for s in json.loads(capsys.readouterr().out)["servers"] if s["port"] == port)["table"]


@pytest.mark.skipif(sys.platform != "darwin", reason=MAPPINGS)
@pytest.mark.parametrize("case", [("map", TABLE, 0), ("read", TABLE, TABLE), ("half", TABLE // 2, 0), ("nothing", 0, 0)],
                         ids=lambda case: case[0])
def test_status_measures_what_the_server_maps_and_what_is_in_memory(tmp_path, served, capsys, case):
    does, mapped, resident = case
    port = served(a_file(tmp_path), does)

    assert table_of(capsys, port) == {"bytes": TABLE, "mapped": mapped, "resident": resident,
                                      "mapped_unmeasured": "", "resident_unmeasured": ""}


@pytest.mark.skipif(sys.platform != "darwin", reason=MAPPINGS)
def test_status_says_it_in_words_and_the_tool_answers_the_same(tmp_path, served, capsys):
    port = served(a_file(tmp_path), "read")

    assert cli.main(["status", "--port", str(port)]) == 0

    out = capsys.readouterr().out
    assert "table    4.0M lookup table in the model file" in out
    assert "mapped from disk by the server: 4.0M of it (100.0%)" in out
    assert "in memory now: 4.0M of it (100.0%)" in out
    assert next(s for s in mcp.serve_status(port=port) if s["port"] == port)["table"]["mapped"] == TABLE


@pytest.mark.skipif(sys.platform == "win32", reason="page residency needs mincore")
def test_status_says_the_mapping_is_unmeasured_without_a_process_to_read(tmp_path, served, capsys):
    port = served(a_file(tmp_path), "nothing", pid=False)

    found = table_of(capsys, port)
    assert found["mapped"] is None and found["mapped_unmeasured"] == "no server process is on record"
    assert found["resident"] == 0


def test_status_says_unmeasured_where_the_system_has_no_reading(tmp_path, served, capsys, monkeypatch):
    def none(*_args, **_kwargs):
        raise prefault.Unsupported("this system has no such reading")

    monkeypatch.setattr(prefault, "mapped_runs", none, raising=False)
    monkeypatch.setattr(prefault, "resident_runs", none)
    port = served(a_file(tmp_path), "nothing")

    assert cli.main(["status", "--port", str(port)]) == 0

    out = capsys.readouterr().out
    assert "mapped from disk by the server: unmeasured: this system has no such reading" in out
    assert "in memory now: unmeasured: this system has no such reading" in out
    assert "of it (" not in out


def test_status_says_nothing_of_a_table_a_model_does_not_have(tmp_path, served, capsys):
    port = served(a_file(tmp_path, table=False), "nothing")

    assert table_of(capsys, port) is None
    assert cli.main(["status", "--port", str(port)]) == 0
    assert "lookup table" not in capsys.readouterr().out
