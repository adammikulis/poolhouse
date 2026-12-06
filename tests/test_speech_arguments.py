"""Spoken text is data even when it resembles a speech program option."""

import json
import os
import sys

import pytest

from poolhouse.speech.tts import SystemTTS


@pytest.mark.skipif(os.name == "nt", reason="the test program is a POSIX executable")
@pytest.mark.parametrize("program_name", ["say", "espeak"])
def test_system_speech_sends_words_on_standard_input(tmp_path, monkeypatch, program_name):
    heard = tmp_path / "heard.json"
    program = tmp_path / program_name
    program.write_text(
        f"#!{sys.executable}\nimport json, sys, wave\n"
        f"open({str(heard)!r}, 'w').write(json.dumps([sys.argv[1:], sys.stdin.buffer.read().decode()]))\n"
        "flag = '-o' if '-o' in sys.argv else '-w'\n"
        "with wave.open(sys.argv[sys.argv.index(flag) + 1], 'wb') as out:\n"
        "    out.setnchannels(1); out.setsampwidth(2); out.setframerate(22050); out.writeframes(bytes(64))\n"
    )
    program.chmod(0o755)
    monkeypatch.setattr(SystemTTS, "_command", lambda self: [str(program)])
    words = "--output-file=unexpected -fmissing café"
    assert SystemTTS().synthesize(words).pcm
    argv, received = json.loads(heard.read_text())
    assert received == words
    assert words not in argv
    assert ("--stdin" in argv) == (program_name == "espeak")
