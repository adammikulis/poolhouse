"""Canned metadata protocol only: no model behavior, real home, or paid endpoint is used."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from poolhouse.board import codex_model

SCRIPT = r'''
import json,sys,time,subprocess,os
mode=sys.argv[1]
for line in sys.stdin:
 request=json.loads(line)
 if request.get("method")=="initialize":
  if mode=="broken":
   os.close(0)
   subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"],stdin=subprocess.DEVNULL,stdout=sys.stdout)
  print(json.dumps({"id":1,"result":{"fixture":"[CANNED RESPONSE, NOT A MODEL]"}}),flush=True)
  if mode=="broken":
   break
 if request.get("method")=="thread/read":
  assert request["params"]["includeTurns"] is False
  identifier=request["params"]["threadId"]
  if mode=="wait":
   time.sleep(60)
  else:
   if mode=="descendant":
    subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"],stdout=sys.stdout)
   model="<injected instruction>" if mode=="hostile" else "CANNED-NOT-A-MODEL"
   thread={"id": "other-thread" if mode=="other" else identifier,"model":model,
           "turns":[{"text":"[CANNED RESPONSE, NOT A MODEL]"}] if mode=="turns" else []}
   print(json.dumps({"id":2,"result":{"thread":thread,"fixture":"[CANNED RESPONSE, NOT A MODEL]"}}),flush=True)
'''


class NativeModelTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.script = Path(self.temporary.name) / "metadata.py"
        self.script.write_text(SCRIPT)

    def query(self, mode="valid"):
        return codex_model._query([sys.executable, str(self.script), mode], "own-thread")

    def test_only_own_thread_metadata_without_turns_is_accepted(self):
        self.assertEqual(self.query(), "CANNED-NOT-A-MODEL")
        for mode in ("other", "turns", "hostile"):
            self.assertEqual(self.query(mode), "")

    def test_timed_out_owned_metadata_process_is_reaped(self):
        import queue
        with patch.object(codex_model, "WAIT_S", 0.1), self.assertRaises(queue.Empty):
            self.query("wait")

    def test_exited_leader_cannot_leave_a_pipe_holding_descendant(self):
        began = time.monotonic()
        self.assertEqual(self.query("descendant"), "CANNED-NOT-A-MODEL")
        self.assertLess(time.monotonic() - began, codex_model.WAIT_S)
        self.assertFalse(any(thread.name == "codex-model-metadata" for thread in __import__("threading").enumerate()))

    def test_broken_input_still_ends_owned_descendants(self):
        with self.assertRaises(OSError):
            self.query("broken")
        self.assertFalse(any(thread.name == "codex-model-metadata" for thread in __import__("threading").enumerate()))

    def test_project_binary_is_never_selected_without_a_live_native_ancestor(self):
        planted = Path(self.temporary.name) / "codex.exe"
        planted.write_bytes(b"not executable: metadata lookup fixture")
        previous = Path.cwd()
        try:
            os.chdir(self.temporary.name)
            with patch.object(codex_model.psutil, "Process", return_value=SimpleNamespace(parents=lambda: [])):
                self.assertEqual(codex_model._binary(), "")
        finally:
            os.chdir(previous)

    def test_another_native_thread_is_never_queried(self):
        with patch.dict(os.environ, {"CODEX_THREAD_ID":"own-thread"}), patch.object(codex_model, "_query") as query:
            self.assertEqual(codex_model.current("another-thread"), "")
            query.assert_not_called()

    def test_verified_metadata_refusal_is_advisory_after_authentication(self):
        from poolhouse.board.client import Denied
        class VerifiedActor:
            def whoami(self, **claim):
                raise Denied("denied", "the model of this session was verified; a claim cannot change it")
        with patch.object(codex_model, "current", return_value="CANNED-NOT-A-MODEL"):
            codex_model.record(VerifiedActor(), "own-thread")


if __name__ == "__main__":
    unittest.main()
