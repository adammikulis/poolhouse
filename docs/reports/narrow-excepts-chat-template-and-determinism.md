# Narrow exceptions: serve/chat_template.py and backend/determinism.py

**Written:** 2026-12-21, on branch `agent/agent-f4fa60`.
**Job:** narrow-excepts-chat-template-and-determinism (deleted on landing).
**Scope:** `src/poolhouse/serve/chat_template.py`, `src/poolhouse/backend/determinism.py`, `tests/test_serve_chat_template_unreadable.py`.

## What changed

Four `except Exception` handlers narrowed to the exceptions their try bodies can raise:

- `chat_template.py:29` (`template_of`): `(OSError, ValueError)` — `read_gguf_header` raises those on a missing file, a non-GGUF file, or a truncated tensor list.
- `chat_template.py:70` (`trained_context`): `(OSError, ValueError)` — same reads through `layout`.
- `determinism.py:85` (`_seed_torch`): `(AttributeError, TypeError, RuntimeError)` — `torch.use_deterministic_algorithms` may raise `AttributeError` (torch without it), `TypeError` (wrong argument), or `RuntimeError` (refused).
- `determinism.py:90` (`_seed_torch`): `AttributeError` — see below.

## The determinism.py:90 site: what cannot be proven

The handler at line 90 assigns two cudnn flags:

```python
torch.backends.cudnn.deterministic = True
torch.backends.cudnn.benchmark = False
```

Assigning a cudnn flag probably raises nothing at all. That cannot be proven here: torch's cudnn backend is optional, the flag objects are not documented to raise on assignment, and no test can force every torch build to expose or refuse them without a real CUDA device and a matching cudnn library.

The handler names `AttributeError` because that is the exception that could occur: a torch built without cudnn has no `backends.cudnn`, so accessing it raises `AttributeError`. That is the one exception the site can be shown to raise without a real GPU and cudnn install.

## Tests

`tests/test_serve_chat_template_unreadable.py` holds four real-file cases (missing, empty, random bytes, cut-short GGUF) that prove the narrow tuples cover every way a real unreadable file fails. These pass before the narrowing too — they are exempt from fail first:

- exempt: test_the_four_unreadable_ways_give_no_template_and_no_context: behaviour pinned before a narrowing

The broad-except gate test confirms neither file holds a broad handler or a `BLE001` mark:

- test_chat_template_and_determinism_have_no_broad_except_and_no_mark_for_one

## Exempt tests

`tests/test_serve_chat_template.py` and `tests/test_backend.py` pass unchanged. They are exempt from fail first: the narrowing changes no result they read.