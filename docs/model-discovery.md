# Models on this machine

`poolhouse.hub` finds every model installed by Hugging Face, llama.cpp, LM Studio, Ollama and
the other tools below, downloads others with progress and resume, and says what serving one
costs in memory.

```python
from poolhouse import hub
from poolhouse.serve import estimate, suggest

for m in hub.discover():                              # id, name, path, format, size_bytes, ...
    print(m.id, m.size_bytes, m.quantization, m.source)
machine = hub.machine_memory()                        # RAM, unified-memory limit, VRAM
for r in hub.search("qwen3 instruct", hub.Filters(max_bytes=8_000_000_000, quant="Q4_K_M")):
    print(r.id, r.builds())                           # (build, bytes, shards, quant) per build
path = hub.pull("hf:owner/repo:Q4_K_M", on_progress=lambda p: print(f"{p.fraction:.0%}"))
pick = suggest.suggest(path, machine, goal="agent")   # context, kv type, offload, reasons[]
print(pick.verdict, pick.context, pick.lease())       # lease() are ServerSpec keywords
print(estimate.estimate(path, context=16384).breakdown)  # bytes per part, for a meter
```

`poolhouse models` has the same as commands, each with `--json`:
`list`, `where`, `info`, `which`, `fit`, `find`, `pull`, `recommend`, `machine`. `recommend` ranks models for this
machine and `recommend MODEL` prints the settings that suit one. `pull --snapshot OWNER/REPO --repo-type model|dataset
--revision REF` downloads a public
Hub snapshot into the standard Hugging Face cache, outside the repository. It does not read a
Hugging Face token and excludes pickle-based weight files. A model repository is asked about as a pull is (the
publisher, the Hub, the name and the digests: "Publisher trust" below), and each model file it keeps is pinned with its
publisher and commit; a model file in a dataset is pinned as waiting for a person, who is asked when it is first served.

For example:

```sh
poolhouse models pull --snapshot StrandsAgents/strands-decider-2B-hobson-v21 \
  --revision 2b52a6235c1b8306bbfa30b00b9d4b74b63a39f5 --json
```

This prints the persistent snapshot path and the resolved revision. An agent running this command needs write access only to that
cache directory; the command has no destination option that can write into a checkout. It does
not grant that filesystem access itself: the host sandbox or operating system still controls it.
Files pass through the maintained download pipeline with the revision's size and digest checks.

## Where models are searched

`hub.places.places()` is the table; `poolhouse models where` prints it for this machine with
what each folder holds. An environment variable that moves a tool's folder replaces that
tool's default folders, as it does for the tool. A folder reached twice is read once.

| Tool | Folder (macOS / Linux / Windows) | Moved by | Verified |
| --- | --- | --- | --- |
| Hugging Face hub | `~/.cache/huggingface/hub` (all three) | `HF_HUB_CACHE`, `HUGGINGFACE_HUB_CACHE`, `HF_HOME`/hub, `TRANSFORMERS_CACHE`, `XDG_CACHE_HOME`/huggingface/hub | macOS |
| llama.cpp (`llama-server -hf`) | `~/Library/Caches/llama.cpp` / `$XDG_CACHE_HOME/llama.cpp` or `~/.cache/llama.cpp` / `%LOCALAPPDATA%\llama.cpp` | `LLAMA_CACHE` | macOS |
| Ollama | `~/.ollama/models` (Linux service: `/usr/share/ollama/.ollama/models`) | `OLLAMA_MODELS` | macOS |
| LM Studio | `~/.lmstudio/models`, older `~/.cache/lm-studio/models`, and `downloadsFolder` in its `settings.json` | | no |
| GPT4All | `~/Library/Application Support/nomic.ai/GPT4All` / `~/.local/share/nomic.ai/GPT4All` / `%LOCALAPPDATA%\nomic.ai\GPT4All` | | no |
| Jan | `~/jan/models`, `.../Jan/data/models`, `.../Jan/data/llamacpp/models` under Application Support / `~/.config` / `%APPDATA%` | | no |
| ModelScope | `~/.cache/modelscope/hub` | `MODELSCOPE_CACHE` | no |
| KaggleHub | `~/.cache/kagglehub/models` | `KAGGLEHUB_CACHE` | no |
| Manual | `~/models`, `~/Models`, `/opt/models` (`/srv/models` on Linux, `%LOCALAPPDATA%\models` on Windows), `~/Downloads` one level deep | | yes |
| Extra | each folder in `POOLHOUSE_MODEL_PATHS` (path-separator list), any layout | | yes |
| Volumes | `/Volumes/*/models` and `/Volumes/*/Models` on macOS, only with `POOLHOUSE_SCAN_VOLUMES=1` | | no |

"Verified" means the layout was read off a real install on the machine named; the other
rows follow each tool's documentation and have not been run against an install. Msty,
koboldcpp, text-generation-webui and Open WebUI keep models in a folder the person chose or
(Open WebUI) in Ollama; put that folder in `POOLHOUSE_MODEL_PATHS`. Torch Hub holds no
language models and is not searched.

Layouts read:

- **Hugging Face**: `models--owner--name/snapshots/<rev>/...`, each file a symlink into
  `blobs/`. The link is the model's path (llama.cpp finds a sharded model's other shards from
  that name). A folder with `config.json` and `*.safetensors` is one model, `mlx` when the
  repository is under `mlx-community`, has `mlx` in its name, or its config has a
  `quantization` key.
- **Ollama**: `manifests/<registry>/<namespace>/<model>/<tag>` names an
  `application/vnd.ollama.image.model` layer in `blobs/sha256-<hex>`, a plain GGUF that
  llama.cpp loads by path; `...image.projector` is its vision projector. The name is
  `model:tag`, with the registry and namespace shown only when they are not
  `registry.ollama.ai/library`. A blob smaller than its manifest says is incomplete.
  Manifests of per-tensor layers (`...image.tensor`, Ollama's MLX models) are not GGUF and
  are not listed.
- **llama.cpp**: flat files beside a `<file>.etag` sidecar. The build checked here stores
  files without the repository in the name, so an `hf:` reference cannot be matched to them;
  a `<file>.json` sidecar, which older builds wrote with the download URL, supplies the
  repository when present.
- **LM Studio**: `<publisher>/<repo>/<file>.gguf`; the first two parts are the repository id.

Symlinks are followed only when the target is under the folder holding the link or under
another searched folder; a link out of every searched folder is skipped. Files still arriving
(`.part`, `.downloading`, `.incomplete`, `.crdownload`) mark the model incomplete, and so does
a missing shard, a short Ollama blob or a file without the GGUF magic.

## What `discover()` returns

`discover(roots=None, formats=("gguf", "safetensors", "mlx"), include=None, *, companions=False,
refresh=False) -> list[ModelInfo]`. `ModelInfo` has `id` (an `hf:owner/repo/file` reference
where the repository is known, `ollama:name:tag`, else `file:<name>`), `name`, `path`, `format`,
`size_bytes` (all shards), `quantization`, `parameters`, `architecture`, `context_length`,
`mmproj`, `source`, `repo`, `mtime`, `is_complete`, `shards`, `verified`, `copies` and `files` (the exact discovered members). A model
installed twice is one row: complete before incomplete, then Poolhouse store, extra folders,
Hugging Face, llama.cpp, LM Studio, Jan, GPT4All, Ollama, then the rest, then newest; the other
paths are in `copies`. Copies are the same when size, architecture and name in the header match;
nothing is hashed. Header facts are read from the front of each file and kept under
`<cache>/models/headers.json` by path, size and modification time. 93 models on the machine of
the table below: 0.13 s cold, 0.03 s warm.

### Kinds of model

Every row carries a `kind`, one of `hub.KINDS` (defined once, in `hub/kinds.py`): `chat`,
`embedding`, `vision`, `speech`, `decision`. `discover(kind=...)` and
`poolhouse models list --kind decision` filter on it, and the listing has a KIND column.
The label comes from the header's architecture (`bert` embeds, `whisper` hears), a vision
projector beside the weights, and, for `decision`, either an entry in the decider registry
(`decide/registry.py`: the model sits in a registered decider's directory or is its local
base) or the words `decision` / `decider` in the model's name or repository (the Strands
decision models). Only scalar header keys are read, so `general.tags` arrays are not consulted.
The decide package asks the same library (`decide/library.py`) for `kind="decision"` models
when a named decider is not a directory or a registry name. The fleet catalogue's suggestions
carry the same label.

A kind is a label and nothing else: a `decision` model is still loaded only through a Broker
lease, and admission and the memory fit treat it like any other model of its size.

Serving reuses what is installed: a lease replaces an `hf:owner/repo/file`
model, projector or draft that `installed_for` finds with the file, and `hub.located` resolves a
name such as `llama3:latest` to its Ollama blob.

## Pulling

`pull(ref, dest=None, on_progress=None, cancel=None) -> Path` downloads `hf:owner/repo/file.gguf`
(every shard of that build), `hf:owner/repo:Q4_K_M`, or `hf:owner/repo` (the `Q4_K_M` build, else
the largest under 85% of this machine's room), into the Hugging Face hub cache (`models--owner--repo/blobs/<sha256>` with a link in
`snapshots/<commit>/<file>` and `refs/main`, the folder `hub.hub_cache()` names), or into the plain folder `dest`.
Serving, `fetch`, `snapshot` and `which` read the same cache: a file path is always a snapshot path.
`on_progress` gets a `Progress` (`phase` of `downloading`, `verifying` or `done`, byte counts,
`bytes_per_second`, `fraction`); a `CancelToken` stops it and the partial `<file>.part` is
continued by the next pull with an HTTP range request. Two processes pulling one file take
turns. A finished file is checked against the sha256 the endpoint lists; the free space on the
destination is checked first (`NotEnoughSpace`). A gated or private repository raises
`GatedRepo` saying to accept the licence and set `HF_TOKEN`. `HF_ENDPOINT` moves the endpoint; the
token goes to the endpoint and not to the CDN host it redirects to.

### Adopting the models kept outside the cache

Three places keep models in a layout of their own: the decider's pinned files
(`<cache>/decide/snapshots/<owner--repo>/<commit>/`), the weights views of checkpoints whose PLE table is read in
place (`<cache>/spec/weights/models--<owner>--<repo>-<commit>/`) and the quantized drafters
(`<cache>/spec/dflash`, `<cache>/spec/mtp`). `poolhouse models adopt plan` verifies every file and prints what
would be linked into the hub cache, which files are byte-for-byte duplicates of bytes the cache already holds
(their old names are removed by `run`), which stay (a derived file, not the Hub's bytes) and which are refused,
with `extra disk 0 B`: files are linked on the cache's volume, never copied, and a file on another volume is
refused. A file is vouched for by the Hub's listing (sha256 or object id and size), else by the record its
download left, else (a weights file only) by its structure and the tensors its index maps to it; a file nothing
vouches for stays where it is. An old name is removed only after the cache's copy reads back as the same inode or
the same bytes, and a cache file with other bytes is never replaced. `poolhouse models adopt run` does exactly
what the plan said, appends to `<state>/models-adopt.log`, finishes a cut-off run on the next call and names
`refs/main` only when the Hub says `main` is the adopted commit. `--offline` does not ask the Hub.

A weights view keeps its names: its weight files become links of the same inodes as the cache's blobs, and
what is not the Hub's (`config.json` and the index with the PLE tensors removed, `EXTERNAL_PLE.json`,
`ple-store.json`) stays in the view, which the engine finds at the same path. The cache's snapshot of that
commit still lacks the files the view did not hold (the PLE-only shards, the Hub's `config.json` and index);
`poolhouse models pull hf:<repo>@<commit>` fetches only those.

A quantized drafter is not on the Hub. It is kept as `poolhouse-derived/<owner>.<repo>.<recipe>` (for example
`models--poolhouse-derived--PixelML.Qwen3.8-Flash-Next-NVFP4-DFlash.mlx-q4-g64`), `snapshots/<revision>/weights.safetensors`
with a `provenance.json` naming the source repository, commit and file, the recipe and where it came from. The
revision is a 40-character id computed from those, so any tool naming the repository and revision reads the same
file; a repository holding no `config.json` is not listed as a model. The decider's pinned files are read from and
downloaded into their own repository's snapshot of the pinned commit.

**Who asked, and what a pull notes.** Nobody is asked about a model. A pull takes a `trust` argument (`poolhouse.hub.Trust`;
`ph.models.pull`, `ph.hub.fetch`, `hub.pull`) that says who asked: `PERSON` (a command typed in a terminal, the app's own
click) or `AGENT`. Left out, the process says: an agent marker in its environment (`CLAUDECODE`, `POOLHOUSE_AGENT`,
`CODEX_THREAD_ID`...) makes the pull an agent's, and nothing in a reference, an environment variable, a model recipe, a server
spec or a tool schema can change that. A `PERSON` pull fetches from any publisher on any Hub under any name. What is unusual about
it is logged and kept in the pin of each file (`Pin.note`): the owner of the repository is not one of the known publishers
(`Qwen`, `unsloth`, `ggml-org`, `google`, `bartowski`, `lmstudio-community`, `mlx-community`, `litert-community`; matched exactly,
so `qwen`, `Qwen.` and a lookalike are unknown), the file is not from the publisher's own branch (a pull request's commit), the Hub
is not the official one (`HF_ENDPOINT` names a mirror), or the repository or a file name says the model was altered (abliterated,
uncensored, no refusal and the like, read through leet and lookalike spellings). An `AGENT` pull of anything unusual is refused at
once with that reason and the name of the allow list, and nothing is filed for a person; it goes through when every file is already
in the cache, or when the owner or `owner/repo` is a line of `<state>/models/allowed-publishers.txt`, a text file a person edits
(`#` starts a comment; read at every pull). The digest check stays whoever asked, and every file kept is pinned: the Hub listing
other bytes for a file of a commit already pulled is not downloaded (the commit is listed once more first, in case the answer was
stale) and fails the pull with `DigestChanged` while the file kept stays in use and nothing is quarantined; a new commit with new
bytes is an ordinary update; bytes that are not the sha256 the Hub lists are deleted, fetched once more, then refused with
`ChecksumMismatch`. A reference is resolved to its 40-character commit first and the listing, the downloads and the pin all name
that commit, never `main`. Ranking in `poolhouse models find` (`PREFER`) never admits anything.

**Serving the model store.** `poolhouse pool share --models [--models-dir DIR ...]` serves the
GGUF and safetensors files `poolhouse models list` shows (or only those under the `--models-dir`
folders), by file name with the repository, size and sha256, under the sharing levels of `docs/onboarding.md`.
Nothing outside the model roots is served: each path is resolved at every request and a symlink
or `..` that leaves the roots is refused; a copy sentinel holds is neither listed nor served. A
model is `owner` unless `--sharing NAME=open` (or `REPO=open`) says it is not gated, so by default
it goes only to your own devices and only once you accepted its licence on this machine (the
licence is the repository unless `--licence` says otherwise; you confirm it once at a terminal).
The manifest is signed with the owner key and its serial only rises.

`search(query, Filters(max_bytes, quant, owner, gated, limit, files))` returns `Repo` rows with
their files; `Repo.builds()` is `(build, bytes, shards, quantization)` per build. Tests run
against `poolhouse.testing.fakehub`.

## New uploads

While Poolhouse runs, the daemon checks once a day (`poolhouse.hub.uploads`) the `unsloth/*` repositories that have a model file
in the Hub cache. Starting a server on one of those files makes the day's check too where none has run, so a machine with no
daemon is told; the changes in the served repositories are said where the load is reported. It asks only the official Hub for their file lists, through the net pipeline and without a token; with
`$HF_ENDPOINT` pointing elsewhere it asks nothing. It never downloads or deletes, and what it finds only informs. It finds:

- a held file the repository replaced under the same name (another size, or another digest than the Hub cache names its bytes
  by; where the cache holds no link, as on Windows without symlinks, only the size is compared; the comparison is the one
  `poolhouse models files` makes);
- a `.gguf` model file added to the repository since the first check of it, which counts everything then listed as seen;
- a draft head, projector or other companion added or changed since then, and any held one replaced.

`poolhouse models list` and the app's Models view show each until the file is fetched.

A draft head is fetched as any model file is: by `poolhouse models pull`, or by a server start that uses it. A mainline
llama.cpp server about to start with a held `unsloth/*` head asks whether that file was replaced and fetches the new one
(`serve.drafthead`); a held `qwen4exp` head it cannot load (its draft block has compress ratio 0) is fetched the same way,
as an agent's pull. The old copy stays on disk, so a running server keeps it. `poolhouse models check --off` stops the
asking and these fetches. Nothing is fetched when Poolhouse is upgraded.

A start never depends on the newest copy (`serve.draftstart`). If it cannot be had or the server will not start with it,
the file asked for and then the other held copies are tried; after those, a borrowing head on its fork build (only where
the lease named no build or binary), and last the model without drafting, said loudly. Each head is chosen and verified
before it is used, and the lease record names the file served. Each distinct change is announced once on
one workspace (the daemon's preferred project, else the first one present); with none, the next check offers it again. The first
check reports the held files that are stale already. `poolhouse models check` shows the findings, `--now` checks at once without
posting, and `--off` stops the daily check and hides its findings (`--on` resumes). The switch and the cache are
`<state>/hub/uploads.json`.

## Memory estimates

`serve.estimate.estimate(model, setup=None, **changes)` takes the fields of `Setup` as keywords
(`context=4096, parallel=1, n_gpu_layers="auto", kv_cache_type="q8_0", flash_attn=None, batch=512,
mmproj=None, draft=None`) and returns an `Estimate` (`weights_bytes`, `kv_cache_bytes`, `compute_buffer_bytes`, `mmproj_bytes`,
`draft_bytes`, `state_bytes`, `total_bytes`, `gpu_bytes`, `cpu_bytes`, `breakdown`, `confidence`,
`notes`) from the header and file sizes. `context` is per slot. `verdict(estimate, machine,
reserve_bytes=None)` is `green` below 80% of the memory the estimate lands in, `yellow` from 80% to
95%, `red` from 95% or when it does not fit, and `none` when the machine is unknown; the memory is the
unified working-set limit or available RAM less the reserve (the larger of 2 GiB and a tenth of RAM), or
a card's free VRAM for the GPU part, so 95% of it is the real limit. The two numbers are the ones
`poolhouse.ui.verdict` uses. `meters(estimate, machine)` gives one `Meter` per pool with `segments`
(`[{label, value}]` in bytes), `capacity_bytes` and `verdict`, which `<poolhouse-meter>` takes as `segments`,
`capacity` and `verdict`. `max_context(model, machine, setup, max_verdict="yellow")` is the longest
context in steps of 256 (the same halving search, `serve.largest.largest_context`, that every default uses).

The KV cache is `q8_0` by default: 34 bytes per 32 values, 53% of f16, near-lossless for chat and
tool use. `q4_0` saves more and costs quality, so it is a last resort. llama.cpp accepts a
quantised V cache only with flash attention; where the head size or the build lacks it, V stays f16
and K stays q8_0 (`"q8_0/f16"`).

`serve.suggest.suggest(model, machine=None, *, goal="agent", max_verdict="green")` picks context
(every goal but `fast` takes the largest that keeps the rating, up to the trained window; `fast` aims at 4k),
offload, cache types and batch (2048 for `agent` and `long-context` when it keeps
the rating), with `reasons` and a smaller and a bigger `alternatives`. `largest_fit(model, machine=None, *, slots=1, kv,
draft)` is the one question the serving defaults ask (the machine counted as idle, yellow or better; docs/serving.md, "A
context nobody names"). `lease()` gives `ServerSpec`
keywords. `suggest_model(candidates, machine, goal)` ranks models: rating first, then parameters
times a quantisation quality factor (a mixture of experts counts half); `fast` takes the smaller of
the models over 1.5 billion parameters. No benchmark scores are used. `recommend(machine, goal,
query)` ranks installed models and, with `query`, what the Hub offers.

### Measured accuracy

2026-10-02, Apple M4 Max 128 GB, llama.cpp 0.3.0 (build 10621, c1d0e7a), flash attention on, models
from the Hugging Face cache. Each row serves the model with `poolhouse.serve.measuring.measure` and
compares `estimate()` with the file size plus the KV, recurrent and compute buffers in the load log
(`tests/fixtures/estimate_logs.json` holds the logs and headers; `tests/test_serve_estimate.py` checks
them).

| Model | Context / KV | Log total | Estimate | Error |
| --- | --- | --- | --- | --- |
| Qwen3-4B-Instruct-2507 Q4_K_M | 2k / q8_0 | 2623 MiB | 2620 | -0.1% |
| | 8k / q8_0 | 3094 | 3107 | +0.4% |
| | 8k / f16 | 3647 | 3647 | 0.0% |
| | 32k / q8_0 | 5073 | 5056 | -0.3% |
| Qwen3-VL-2B-Instruct Q8_0 | 2k / q8_0 | 1956 | 1941 | -0.7% |
| | 32k / q8_0 | 3910 | 3867 | -1.1% |
| Qwen3.5-0.8B Q4_K_M (hybrid) | 2k / q8_0 | 588 | 589 | +0.1% |
| | 32k / q8_0 | 897 | 921 | +2.6% |
| gemma-4-E2B QAT UD-Q4_K_XL | 2k / q8_0 | 2639 | 2596 | -1.6% |
| | 32k / q8_0 | 2819 | 2832 | +0.5% |

Process resident memory for Qwen3-4B (`psutil`, after load): 2628, 3137 and 4967 MiB at 2k, 8k and 32k
against estimates of 2620, 3107 and 5056 (-0.3%, -1.0%, +1.8%). The KV cache and the recurrent state
match the log to the byte; the compute buffer is a fit and is off by up to 40 MiB. The vision projector
is estimated at 1.5 times its file (one measurement: 784 MiB file, 1165 MiB reported by llama.cpp).

Not measured, so treat as approximate (`confidence` says `approx`): flash attention off (the score
matrix is added from the formula), partial offload, a draft model, CUDA, ROCm and Windows, and a
batch other than 512 beyond one 4B run (`-ub 2048`: 404 MiB in the log, 456 predicted). On unified memory
a partial offload does not save memory, because the whole file is mapped; on the CPU side llama.cpp
repacks weights, which takes up to one more copy of those layers.

The Fleet Models page groups installed builds under their maintained model-family labels.
A sharded GGUF build appears once, with the combined weight size and completeness status;
its individual filenames appear in **Files and model details**. Search, family, format,
quantization, capability and status filters combine, with name, size and recent-installation
sorting. Projectors and draft heads are companions rather than independently runnable
models. Incomplete builds and unsupported formats remain visible with serving disabled.

`GET /ui/models` includes a `library` of grouped discovery entries alongside the existing
file-level `here` rows used for network copies. Starting a library model submits its exact
resolved path to `POST /ui/serving`; the daemon rechecks that it is a complete supported
primary entry within its configured model roots. A display label cannot select a different
format or build. Every expected GGUF shard number, including shard 1, must be present.
