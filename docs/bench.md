# Measuring

The bench is an experimental layer: the wheel does not hold it, and it runs from a source checkout as
`python -m poolhouse.bench`. A build without it has no Benchmarks page and no bench tools.

```sh
python -m poolhouse.bench sweep --serve MODEL.gguf --smoke
python -m poolhouse.bench show --rates
```

## What has been measured

What the kept runs say is in [`report-2026-09-23.md`](report-2026-09-23.md) and
[`model-ranking.md`](model-ranking.md). Each names the date it was written, the command that
wrote it, the store it read and the models in it; `python -m poolhouse.bench report` and `python -m poolhouse.bench
show --rank` write them again from any store. Architectures that behave unlike a dense
transformer when served have their own notes under
[`docs/architectures/`](architectures/README.md).

Read against that report:

- **On a Mac, take a K-quant.** Qwen3.8-Flash-Next answering plain with thinking on:
  `UD-IQ4_XS` took 70.1 s a question at 54% F1 over ten questions, `UD-Q4_K_XL` 43.7 s at 64%
  over nine. `poolhouse models files` marks IQ builds on a Mac.
- **Accuracy is F1 over the entries an answer lights**, with recall and precision beside it.
  Under recall alone, an answer that lit every entry in the graph would score 100%.
- **A shortlist handed to a small model is echoed, not selected from.** Over ten questions,
  gemma-4 E4B scored 50-58% F1 asked plain and 31-41% handed a shortlist; E2B 30-41% against
  29-36%, recall rising as precision fell.
- **Tight asking is the default.** Qwen3.8-Flash-Next `UD-IQ4_XS`, thinking off, nine
  questions: 43-44% precision asked `plain`, 83% asked `plain+tight`, the searching the same.
  `--also loose` measures the untightened asking as the control.

A new model release invalidates all of it. Re-run it.

The runs themselves are in a graph store under `~/.poolhouse/bench`, which nothing backs up.
`python -m poolhouse.bench show --export PATH` writes them out, so a day of GPU time is not on one disk.
**That file does not belong in a repository, and `--export` refuses one**: the numbers
describe one machine and one llama.cpp build, they go stale with the next model release, and
`run --graph` takes any graph, including a real community's. Back it up somewhere outside a
working tree.

What is worth keeping here is the conclusion, not the evidence. `python -m poolhouse.bench show --rank
FILE.md` writes one line per model -- its best run, and what that run cost -- because that is
what the defaults in this library are set from, and a default with no recorded reason is a
default nobody can argue with. Both it and `--export` carry only runs whose recorded graph
fingerprint is the community that ships with this package, and refuse a run from before that
marker existed, because not knowing which graph a run read is not the same as knowing it was
invented. The ranking also ignores anything shorter than a short run, so a `--smoke` run
cannot rank a model on two questions.

## Accuracy per generated token

Generated tokens are what a model writes, thinking included, and what a smaller quant or a
fine-tune can halve. A run's figure is its rows' `completion_tokens` summed over the questions.
llama-server counts every token it decodes in `usage.completion_tokens`, the thinking channel
among them; a server that also reports `completion_tokens_details.reasoning_tokens` reports it
as a part of that total, so nothing is added. A run whose server reported no completion count
has no generated figures and shows `-`, never 0.

- `show --rates` adds `F1/1k gen` (F1 per thousand generated tokens) and `gen per right`
  (generated tokens per question's worth of F1). `--cost generated_tokens` draws the frontier
  and `--plot` against generated tokens per question.
- `show --rank FILE.md` adds four columns after `s/question`, from each model's most accurate
  run: `gen/q`, `acc vs best` and `tok vs best` (its accuracy and its generated tokens per
  question as shares of the most accurate model's, a tie going to the fewer tokens) and
  `verdict`.
- The verdict is `same accuracy, half the tokens` for a model other than that reference whose F1
  is within `--noise` points of it (default 5, inclusive) and whose generated tokens per question
  are 50 percent of the reference's or fewer (inclusive): three points down at half the tokens
  fires, eight points down or sixty percent of the tokens does not. `efficient` marks every
  model on the frontier of F1 against generated tokens, and `reference` the most accurate.

`python -m poolhouse.bench standard` (lm-eval) records the metric, the scored count and the seconds, not
generated tokens, so its sets have no figure here yet.

The default sets are GSM8K, MMLU-Pro and IFEval. HumanEval runs only when `--tasks` names it
(`--tasks humaneval`, or in a list): it executes the model's generated code unsandboxed on this
machine, through `evaluate`'s `code_eval` in a subprocess with `HF_ALLOW_CODE_EVAL=1`.

## System snapshot

Every run measured on this machine keeps a `system` record in its `server` record
(`poolhouse.bench.system`): the hardware, the operating system, the limits, and the state of
the machine at the start of the run and again at its end. A run gathered from a member keeps
the record that member took. A run kept before this was recorded shows `system: not recorded`.
In a sweep the end of one run is the start of the next.

Every probe is a fixed-argument command with a timeout, run once per snapshot and never
through a shell; a probe that fails or is missing leaves its field out. The hardware is read
once per process. A snapshot costs a few tens of milliseconds, and a test bounds it.

- `hardware`: `chip` (`machdep.cpu.brand_string`), `model` (`hw.model`), `memory_bytes`
  (`hw.memsize`), `performance_cores` and `efficiency_cores` (`hw.perflevel0` and
  `hw.perflevel1`), `gpu_cores` (`system_profiler SPDisplaysDataType`, the one slow probe).
  On Linux: `chip` and `performance_cores` from `lscpu`, `memory_bytes` from `/proc/meminfo`,
  `gpus` (name and memory) from `nvidia-smi --query-gpu` when it is installed.
- `os`: `name`, `version` and `build` (`sw_vers`; `/etc/os-release` on Linux) and `kernel`.
- `limits`: `wired_limit_mb` (`iogpu.wired_limit_mb`; 0 is the system default and
  `wired_limit_default` says so) and `memory_ceiling_bytes`, the memory the broker admits a
  model against (`hub.room`, the figure `poolhouse models` prints as "this machine can serve
  about N").
- `start` and `end`, each: `throttled` with `thermal_warning`, `performance_warning`,
  `cpu_speed_limit`, `cpu_scheduler_limit` and `cpus_available` (`pmset -g therm`) and
  `cpu_thermal_level` where `machdep.xcpm.cpu_thermal_level` exists; `power_source`,
  `battery_percent` and `charging` (`pmset -g batt`); `low_power_mode` (`pmset -g`);
  `load_average`; `free_bytes`, `wired_bytes`, `compressed_bytes` and `inactive_bytes`
  (`vm_stat`); `swap_used_bytes` and `swap_total_bytes` (`sysctl vm.swapusage`); and
  `top_processes`, the five largest by resident size as `name` and `rss_bytes`.

Deliberately not recorded: any user or account name, the home directory or any path, a
command line, a serial number, a hardware or platform UUID (`system_profiler
SPHardwareDataType` is never run), a battery id, a network address or interface, the displays
attached. A process is recorded by the last part of its command, cut to 40 characters, and its
size. The hostname is already on the run and stays the only identifier.

`show`, `show --rates` and `show --rank` print one `system:` line per distinct system (chip,
memory, operating system, wired limit) and, when the runs shown differ in chip, memory, the
operating system's major version, wired limit, power source, Low Power Mode or thermal
throttling, one line naming the difference and saying the numbers are not directly
comparable. `show --detail LABEL` prints the whole record and `show --export` carries it.

## Measuring a change to the asking

```
python -m poolhouse.bench prepare --embed-url http://127.0.0.1:8081 --embed-model embeddinggemma-2-Q8_0.gguf
python -m poolhouse.bench sweep --on gptoss=http://127.0.0.1:8080 --on e4b=http://127.0.0.1:8083 \
    --embed-url http://127.0.0.1:8081 --embed-model embeddinggemma-2-Q8_0.gguf
python -m poolhouse.bench show
```

`sweep` measures each model twice — as it is, and with a search run before it — and prints
them all in one table. `run` does one of those on its own, and `show --compare A B` puts two
side by side with the difference.

`sweep` and `run` **refuse a server that is already working**, because a timing taken while
another run has the same GPU is not a timing. A server that will not answer `/slots` is
reported as unknown rather than assumed idle. `--anyway` proceeds regardless.

Every measuring command **estimates itself before it starts** -- before
a download or the lock -- from what is kept: seconds per question from the newest run of
each model (at the same context when one is kept there), else a guess from its weights on
disk, times the questions, the askings one load is measured with and the models, plus a load each,
printed as `estimate:` lines that `history` reads back beside the actual. Over `--ceiling`
minutes (30, or `POOLHOUSE_BENCH_CEILING`) it refuses with exit 5 and says what to shorten;
`--ceiling MINUTES` raises it, and a `--smoke` is never refused. No more eight-hour tests.

Serve every model being compared with the **same context and the same number of slots**, or
the comparison is of two configurations rather than two models: a model at 8k per slot is
faster and holds a smaller cache than the same model at 32k. The table prints `ctx` on every
line so a mismatch is visible rather than silent.

`look_up` is measured **as the application ships it**. With a store -- `prepare` builds one,
and `run` and `sweep` take it as their default once it exists -- every `look_up` the model
makes is `poolhouse.graph.search.hybrid`: the characters, the store's word index and, given
`--embed-url`, its vectors, fused by rank. Without one it is character matching alone. The
table prints `find` on every line --
`chars`, `words` or `meaning` -- beside `draft`, and for the same reason as `ctx`: a run
with one finder against a run with another is two measurements, not a comparison.

The questions are asked of an invented community that ships with this package, so a number
means the same thing on any machine and no real person's details are involved. Each question
may carry the ids a good answer names, which is what makes accuracy measurable rather than
impressionistic. Runs are kept in a graph store under `~/.poolhouse/bench`, so one can be
compared with another a week later.

There are two question sets, and a ranking should be read on both. The curated set,
`poolhouse.graph.community.QUESTIONS` -- a hundred scored, ten whose right answer is nobody
-- is written for nuance: two people who share a surname, a false premise about a real
person, a role nobody has but one person nearly does, a count scored as the people counted,
an answer two hops away from the person the question describes, and things only somebody's
own words say. Rather than write all hundred by hand, half of the second fifty were drawn by
handing this graph to [the generator](world.md) and reading what it produced; `python -m poolhouse.bench
prepare --mix` prints how many questions ask for each kind of answer, which is what says
whether it still measures the whole page or has drifted into being about people. The generated set, `python -m poolhouse.world questions --world DIR --n 200`,
is derived from an invented world's truth for breadth -- hundreds of questions over
thousands of people, tagged by `kind`, with `--kinds aggregate,twohop,trap,quote` to draw
only those -- and reaches sizes the hand-written set never will. Both are fed to
`--questions`; a model that is good on one and not the other is telling you which of the two
it was tuned on.

`show` reports wall clock, model calls, prompt tokens **and how many of them were cached** —
a conversation re-sends itself every turn, so the tokens shown and the tokens actually read
are different numbers and only the second is a cost.

`pfx` is that cache per turn. A question is several calls, and the second should pay for
the tool result and the model's reply and nothing before them; when its cached tokens fall
short of the previous call's whole prompt, the system prompt and every tool schema were
read again. The table prints the share of turns that kept the prefix, `--detail` says
`cache 3/4 turns` per question, and a change to the asking that breaks the prefix -- the
cheapest speed lever there is -- shows here where the totals hide it. Blank on a run from
before it was counted, because not counted is not none.

It also reports what the server costs to keep up beyond its weights (`kv+run`: the KV cache
and the runtime around it, measured as resident memory minus the weights on disk) and that
figure per 1k of held context (`per 1k`). The second is the one to compare: it says what one
more conversation costs, whatever context each server happened to be given, and it is what
decides how many conversations a machine can hold at once.

`show --rates` puts accuracy over each of the three scarcities — time, tokens, and the
memory a conversation holds — because a score alone cannot choose between a model that is
better and one that is cheaper. It marks the **Pareto frontier**: the runs nothing else
beats on both accuracy and cost, which are the only ones there is ever a reason to choose.
`--cost seconds|paid_tokens|kv_bytes` redraws it against whichever is scarce, and
`--plot out.html` writes it as a scatter with the frontier joined — hand-built SVG, no
library and no network, so it opens on any machine.

`show --rank FILE.md` composes each model's line rather than reading it off one run, because
a draft head cannot change an answer -- the target verifies every token -- only the wall
clock and the memory. Accuracy comes from the model's largest run (the full sweep, undrafted,
on mainline; the newest on a tie), and cost, printed per question so a twenty-question
`drafts` run compares with a hundred, from its fastest run of at least `SHORT` questions
whose F1 held within five points of that -- a head, a draft length and a fork included -- with
the last column naming which run and which build it was (`--noise` widens or tightens the
five). A run that fell outside the noise is listed under the table as `rejected`, so a head
that hurt accuracy is seen rather than skipped, and a smoke run supplies neither accuracy nor
cost. `--rates` and `--plot` carry the same composed point per model, marked `=` and drawn as
a ring, beside the runs themselves.

`--n-predict` is a **ceiling, not a budget**: nothing is spent that is not generated, so a
high one costs nothing and a low one truncates. It defaults high. A thinking model spends
most of a turn reasoning before it writes anything, so what a low ceiling cuts is the
answer, never the thinking.

`--card` asks with what the model itself recommends, which is the only place a
recommendation is ever applied. It is read from the served model's **GGUF metadata** where
that exists — `general.sampling.temp`, `.top_k`, `.top_p` are written into the file, so they
cannot drift from the weights and need no prose parsed out of a README — and from the card
otherwise. The two agree where both exist: gemma-4 says temperature 1.0 / top_p 0.95 /
top_k 64 in each. They are per model, not per family: Qwen3.8-Flash-Next asks for top_k 20.
A publisher's advice is written for their tasks, not this one, where a sampled token can
become a wrong id. Read the card with `poolhouse models card <repo>`, measure it with
`--card`, and ship what the measurement favoured.

A score is only worth acting on when you can see which questions made it, so
`show --detail` prints the questions themselves — what each one wanted, what the answer
showed, what it missed, and what it cost — with `--detail LABEL` for one run and `--all` for
every question rather than only the ones that fell short. It is what turns a number into a
diagnosis: a model whose wrong answers took *more* calls than its right ones searched hard
and missed, while one whose wrong answers took *fewer* never reached for the tools at all,
and those two failures are fixed by opposite things.

F1 scores what was lit, and nothing else scored the prose. An answer can light the right
entries and still name one the model never found, read or showed -- a plausible name it
made up, or half-remembered from the question before -- and F1 is none the wiser. So every
row also counts the entry labels that appear in the answer's text (whole words, case aside,
as the page matches them) that no tool call produced, and `show` prints the total per run
as `made`, beside the scores; `--detail` names them, and `--rank` carries the column. Blank
on a run from before it was counted, because not counted is not none.

`sweep --serve` asks the same served model in several ways for one load: `--also terse`
describes the tools briefly, `--also card` asks with the model's own sampling, `--also
greedy` at temperature 0, `--also rich` has `look_up` say what matched and why, with a
topic hit bringing the people joined to it, `--also loose` asks the old way — `show`
told to name what the answer is about, uncapped — as a control against the tight asking
every run now uses, `--also reach` gives one tool result a page of neighbourhood rather than
a flat character cut, `--also batch` asks for every read in one call, `--also single` asks
for the opposite (one entry a read, more turns), `--also few` offers three tools and no
other way of looking, `--also kinds` keeps only the kind the question asked for, and `--also
summary` offers the whole graph at a glance. (`--also tight` is what the first way already
does, and says so.) `--reach N` and `--rounds N` are not askings of their own: they ride on
every way, as `--batch`, `--kinds` and `--summary` do. There is no asking every model wants,
which is the point of measuring ten of them on one load — `report --profile` then writes the
winner into that model's record.

```
python -m poolhouse.bench sweep --serve gemma-4-E2B-it --also terse --also card --detach
python -m poolhouse.bench status
python -m poolhouse.bench tail -f
python -m poolhouse.bench stop
python -m poolhouse.bench sweep --serve gemma-4-E2B-it --also terse --also card --resume
```

A measurement is hours, and a child of a shell -- `nohup`, `&`, a redirect into a scratch
directory -- dies with the shell, or with the agent that opened it; a ranking sweep was
killed that way half an hour in. So `--detach` on `run`, `sweep`, `drafts` and `concurrent`
has the command re-run itself in a session of its own, with its output in a log under
`~/.poolhouse/bench/logs/`, and gives the shell back at once. `status` says what is measuring,
since when, and the last line of its log; `tail -f` follows the log; `stop` sends the pid
SIGTERM -- never a name -- which the child takes as an exit, so a model it put up comes
down with it. `sweep --resume` then skips every model and way already kept today with the
same questions, context and slots, so the killed sweep costs the model it died on and not
the ones before it.

### An evening as a file: `python -m poolhouse.bench queue`

A night of measurements is not one command, it is nine — a fairness sample, a knob matrix
smoked one knob at a time, the hundred-question runs, the extraction runs, then the ranking
and the report. That was a zsh script in a scratch directory, rewritten nine times in one
evening (2026-09-02), with `&&` between each smoke and the run it guarded and a `--ceiling`
typed onto every long line; nothing could say what was running or what was left.
`python -m poolhouse.bench queue FILE` is that evening as a file:

```
# the restart: every improvement smoked, compared on ten, then the hundred
set FX=hf:unsloth/Some-Model-GGUF/UD-Q4_K_XL/Some-Model-UD-Q4_K_XL.gguf
set BEST=--serve ${FX} --serve-draft auto --serve-kv q8_0 --context 65536

smoke: sweep ${BEST} --label-suffix=-v2 --smoke
then:  sweep ${BEST} --label-suffix=-v2 --sample 10
sweep ${BEST} --label-suffix=-v2
show --rank docs/model-ranking.md
```

```
python -m poolhouse.bench queue docs/examples/flash-next-restart.queue --dry-run
python -m poolhouse.bench queue docs/examples/flash-next-restart.queue --detach --ceiling 600
python -m poolhouse.bench status          # step 3/9, what is left, and what it has kept so far
python -m poolhouse.bench stop            # the queue, and the step inside it
```

One `python -m poolhouse.bench` invocation per line, `#` comments, `${VAR}` from a `set` line or from
the environment, and a `smoke:` whose failure skips the `then:` under it and says so — the
`&&` kept, so a serving that will not load is never measured on a hundred questions while the
rest of the evening still happens. Every line is checked against this parser as the file is
read, so `--sampel` on the last line is refused before the first model loads rather than
after the eighth measurement, and an unset `${FX}` is refused rather than expanded to
nothing and measured as the default model.

It is not a second scheduler. Each step is its own `python -m poolhouse.bench` process, so it brings
the measuring lock, the estimate and the smoke it already has, and a step
of a queue and a run started by hand still wait for each other; the queue holds no lock and
is only the thing that waits. `--ceiling` is given once at the top and passed
to every step that takes it (never to `show`), `--resume` skips every step whose label the
runs store already holds since the queue started, `--detach` puts the whole evening in the
background the way one run does — one log, named after the queue file — and `status` grows a
`queue` block naming the step in flight, the tally so far and what is left. A step that
fails on its own does not end the queue, and the exit code is 1 if any step failed. Every
summary line is one form, so the log can be read by eye or by `grep`:

```
=== 21:41:07 step 3/9: sweep --serve hf:unsloth/Some-Model-GGUF -- ok (612s)
=== 21:41:07 step 4/9: sweep --serve hf:unsloth/Some-Model-GGUF -- skipped (0s): its smoke (step 3) failed
```

The same file runs later, once the device is free, as a [job with a schedule](schedules.md):
`poolhouse schedule add FILE --at "2026-11-28 23:07" --window 2h`.

`docs/examples/flash-next-restart.queue` is the seventh of those nine scripts, as a file.

`history` answers "how much GPU time did that day cost, and how much of it kept nothing"
from the logs directory alone, one line per detached measurement, oldest first:
`started  sub  model/label  est  actual  exit  kept`. The start comes from the log's header
or its filename stamp, the end from the log's last write, the exit from what the log says --
`done`, `killed`, `crashed: <the exception line>`, `running` while `measuring.json` names a
pid that is alive -- the estimate from an `estimate:` line beside what it actually took,
and `kept` is every run in the store whose `at` falls inside that window. The last line is
the total: runs, GPU hours, and the hours that produced no kept run, which is the number to
be embarrassed by. `--since today|24h|7d|<date>` narrows it, `--json` dumps the entries,
`--home` and `--kept` point it elsewhere.

The same sweep kept twelve runs as nothing: the store took them and gave back an empty
string for each, and the smoke run had passed because the summary was printed from memory.
`save` now reads every run back the way `show` reads it before it returns, and refuses to
if what comes back is not what went in; a `--smoke` run's summary is read from the store
for the same reason. `show` counts any run that still reads back empty, and `forget --empty`
removes them.

**The runner smokes on the real model before it measures.** Every measuring command -- `run`,
`sweep`, `drafts`, `concurrent`, `extract` -- unless it *is* a `--smoke` run or is told
`--no-smoke`, first asks two questions (three messages, for `extract`) through the real
server and the real store, read back, before its own questions -- on the same load where a
model is served, so a sweep smokes each model as it comes up and pays for it once. A smoke
where every question fails ends the run with exit 1 and the reason before anything else
starts. There is no dry run with a scripted model, a server that never starts or a preflight
that reads nothing: no model is ever faked, so what checks a command line is the real
preflight (shards present, architecture read by this build, every flag one the build
accepts) and this smoke, both on the model that will be measured. A machine with no model or
no server build fails there, loudly, with the cause; no default, canned or cached answer is
given in its place.

**A load is fetched, checked and timed before it is measured.** Every `hf:` reference a
measuring command names -- the models `--serve` puts up, the heads `--serve-draft` and
`--draft` name -- is downloaded through `hub.fetch` *before the measuring lock is taken*,
one line each with its size, because a download inside the timed window is a timing of the
network and holding the lock through it makes the next run wait for the Hub;
`--no-prefetch` skips it. Then each served model is preflighted -- shards present,
architecture read by this build, weights plus an estimated KV cache under what this machine
may wire, every flag one the build accepts -- and the report is printed under the `up in`
line, so the estimate sits beside what `kv+run` then measures; it is kept on the run as
`server.preflight`. A refused preflight prints the reason and moves to the next model
instead of ending the sweep: a sweep of five must not die on the one that does not fit. The
lease's own `load_s` and `warmup_s` are kept on the run too -- not a stopwatch around the
serve, which also holds an adopted server's nothing -- and `show` prints `load` next to
`wall`, blank for a run from before it was recorded; `--detail`'s header names it and
`--rank` carries it.

```
python -m poolhouse.bench sweep --serve gemma-4-E2B-it --serve gemma-4-E4B-it --serve gpt-oss-120b \
    --shortlist-for e2b,e4b --serve-kv q8_0
python -m poolhouse.bench drafts gemma-4-E4B-it --draft '' --draft auto --n-max 4 --n-max 8 --n-max 16
```

`sweep --shortlist-for e2b,e4b` gives the shortlist half only to the models whose name holds
one of those; the rest are measured plain. Either way both halves of a model are asked of
**one load** -- the shortlist is a question about the asking, like `--also terse`, and
loading the model twice to answer it measured nothing about the asking. `--plain-only`
still means no shortlist half for anyone.

Every served model's KV cache is stored as q8_0 unless `--serve-kv` says otherwise; a run
served with another type has a label ending `-kv-TYPE`, and the `ctx` column reads
`32k x1/q8` or `32k x1/f16`, because a run with one cache type against one with another
is a comparison of configurations, and the column is what stops it being read as a
comparison of models. `drafts --n-max N`, repeated, serves each head once per value --
`--spec-draft-n-max` is bound when the server starts, like the head itself -- labelled
`draft:<head>@n8`, so the table shows acceptance and wall clock per (head, n-max). Without
it, once at the build's own default. The baseline with no head is measured once. What a
head was worth is then a number rather than a division done by hand: `show` prints
`speed` beside `draft` -- the newest undrafted run of the same model, build and size,
per question, over this one, as `1.42x` -- `--rank` carries it into `cost from`, and
`drafts` ends with its own table, one row per (head, n-max) with acceptance, speedup
and how far F1 moved, and names the fastest configuration whose F1 held within the noise.

```
python -m poolhouse.bench concurrent e2b-4x3 --conversations 4 --turns 3 --base-url http://127.0.0.1:8080
```

Everything above asks one question at a time, which is right for timing a model and wrong
for the question a server is actually asked: how many people can talk to it at once, and
what that costs each of them. `concurrent` runs N conversations of T turns each on threads
against one server, each a chain of questions with the earlier turns carried, and records
per turn the wall clock, the time until the server began generating, and what the turn
spent waiting -- its wall clock less what the server itself reports reading and generating,
which is the queueing once N exceeds the slots `/slots` reports. For the run it keeps the
wall clock over all of them (not the sum of the turns), the most the server held while they
were in flight, sampled rather than read afterwards, and F1 as usual, so a setting that
answers faster by answering worse is visible. `show` marks such a run `4x3` in the `conc`
column; the flags a build has for holding conversations -- `--kv-unified`, `--cache-ram`,
`--cache-idle-slots`, `--slot-prompt-similarity`, `--slot-save-path` -- are typed on
`ServerSpec`, so they can be varied and the build asked whether it has them before a load.
It takes the same lock as `run` and `sweep`, and `--smoke` runs two conversations of one
turn to prove the path.

### Measuring the reading, not the asking

```
python -m poolhouse.world make --kind community --size small --seed 3 --out ./world
python -m poolhouse.bench extract qwen4 --world ./world --serve Qwen4-35B-A3B --smoke
python -m poolhouse.bench extract qwen4 --world ./world --serve Qwen4-35B-A3B --twice
python -m poolhouse.bench show --extract
```

Everything above measures a graph that already exists. Before it exists it has to be read
out of what people said, one message at a time, and which model reads best was never
measured, because nobody knows the truth behind a real message. An invented world does:
the simulation writes each message *from* the graph, and since 2026-09-02 it writes down
what each message asserts as it goes -- ``attrs["asserts"]``, the ids of the people,
organisations, topics, places and other entries the writer put into that sentence and the
relations it stated -- so the gold is a record, not an inference. The template writer's
record is exact; the model writer's is the opening it was grounded in plus what its answer
drew on, a lower bound, and is scored separately with its coverage read as "against a
lower bound". The asserts ride through ``messages.jsonl`` and the scraper-shaped rows
``emit`` writes as an extra key the readers ignore.

`extract` samples N messages (forty by default, three under `--smoke`), stratified so an
arc's thread and every kind of routine chatter both appear -- an arc is a handful of
threads in a fortnight and a plain draw would miss it -- has the model read each into
`contracts/extraction.schema.json` (people with an optional role, organisation and place;
organisations; topics; places; relations as ``from / rel / to``) under a grammar with the
sender named as context and thinking off, folds the extractions into one graph by name
(case aside, near-spellings joined by `entities.spelling.close`, a first name joined to
its full name), and scores that against the union of what those messages assert. A world
without messages is simulated for a few days with the template writer first, and the
command says so. The estimate is printed before the clock starts: forty messages at the
guessed fifteen seconds each is ten minutes, or whatever an earlier run of the same model
measured.

The table keeps coverage and precision as separate columns per kind, because an F1 alone
cannot say whether a model missed things or made them up and those are fixed by opposite
changes to the asking; `invented` is the count and rate of extracted people and
organisations that match nothing in the gold, the reading-side twin of `made`; relations
match loosely on the name (case, underscores and spaces aside, then near-spellings) and
strictly on the ends. Under each row: the folded graph's connected components and the
share of nodes in the largest against the gold's own, so a model that scores well on
triples and builds a fragmented graph is seen; conformance, how many relations used the
world's own vocabulary; fact survival, the share of each message's assertions still
present after the fold, which catches a fold that merged two people into one; and
resolution, extracted nodes per gold node (`splits`) and gold nodes per extracted node
(`merges`), 1.00 each when perfect. `--twice` reads the sample again with the model's own
card and reports the Jaccard similarity of the two graphs: a model that gives a different graph each
run is a finding. An entry naming something the messages asserted under `others` -- a
project, a department, which the generic schema has no word for -- is neither found nor
invented. The runs sit in the same store as the answering runs, marked `kind: "extract"`;
`show` prints them in their own table under the answering one, `show --extract` alone.
`extract` takes the measuring lock like `run`, and `--detach`, `status`, `tail` and `stop`
work as they do there.

Every run records which machine measured it (`server["host"]`) and which code
(`server["commit"]`, the short sha, `(dirty)` when the tree had changes). `show` adds a
`host` column only when a store holds more than one; the ranking never composes one host's
accuracy with another's cost -- a cost run from another machine is listed as
`rejected: other host` -- and `--rates` and `--plot` name points by host. `sweep --fleet
[--members NAME,...]` spreads the `--serve` models over the fleet: one job per model with
the same line otherwise, planned, dispatched, waited for and gathered into `--kept`, then
shown; a device on another commit is refused before anything is dispatched.


## Speed on real text, and across engines

`speed` builds its prompts from numbered lines of plain words, which a draft guesses well. `--prompt-file FILE` builds them
from the start of that text (real code, a transcript) instead. A file shorter than the largest prompt is refused, not
repeated. Each cell also keeps `prefill_tps_client` and `decode_tps_client`, timed on the benchmark's own clock from the first
streamed piece, so engines that report no timings, or time different spans, compare.

## Context and thinking levels

Both vary with the memory a model leaves and with how long it is let to think, so each is its
own configuration and its own label.

`--context fit[:MAX]` (`sweep`, `drafts`, `speed`) is the largest context one user can hold on
this machine for that model file, its KV cache type and `--parallel`. It reads the model's fit
record (`poolhouse serve fit`, the "one user, longest context" line) for the same file and
cache type; with none, it counts the GGUF header the way `poolhouse.serve.estimate` does
against the room `hub.room()` gives. A tenth is left over, and the result stops at the model's
own `context_length` and at MAX (`fit:128k`, `fit:131072`). Nothing is served to find out.
One line says what it used (`context fit: 262144 (fit record)` or `(estimated from the
header)`), the number is what the run records and the `ctx` column shows, and a `sweep` label
carries `-ctxNk`, so a run at one context is never read as another. A model that leaves no room is
named and skipped, and the sweep goes on. A queue line `--context fit` passes `queue --dry-run`.

`--thinking-levels off,low,medium,high,unlimited` (`sweep`) measures each `--serve`'d model at
each level, one after another, and `--thinking LEVEL` at one. The budgets are llama-server's
`--reasoning-budget`: off 0, low 1024, medium 4096, high 16384, unlimited -1, so each level's
label ends `-rbN` and starts with the level's name (`Qwen3.8-27B-low-plain-rb1024`). The
llama.cpp build in use (`poolhouse serve llama-cpp status`) lists `--reasoning-budget`,
`--reasoning-effort` and `--chat-template-kwargs`. Qwen3.8's chat template has its own switch
(`enable_thinking`) and its own effort (`reasoning_effort`: `xhigh`, the default, `medium` and
`low`; `high` names `xhigh`), so for a model whose template has them a level also passes them
as `--chat-template-kwargs`: off sets `enable_thinking` false, low and medium set that effort,
high and unlimited set `high` and `xhigh`, and the budget caps the tokens. A template with
only the switch gets the budgets and the switch for off; a template with neither is said to
have `no thinking` and is measured once. Both flags are served settings, so each level is a
load of the model; the `ctx` column shows `/rb` and `show` carries the budget.

## Which llama.cpp build a run used

`show` prints `llama.cpp build N` under the table (from the run's `server.served_by.version`), and
when the runs it shows used different builds it lists each build with its runs and says they are
not directly comparable. `compare` does the same for its two runs. At the start of `queue` and
`sweep`, `python -m poolhouse.bench` prints `llama.cpp: build N, M behind master (age)` and a warning when
the build is over 24 hours old and behind; it never updates the build
(docs/llama-cpp-tracking.md, "Keeping up to date").

## Every model side by side

`python -m poolhouse.bench scores` (`--json` for every figure) compares what was given tasks with a verdict: kept
bench runs whose rows say passed or not (`quants tasks`), and agent job runs graded by another session. It reads
both through one shape, `bench.record.Task` for a task and `bench.record.Facts` for a run.

| per task | wall and model-busy seconds, output, reasoning, prompt and cached tokens, turns, tool calls and failed ones, time to first token, prefill and decode speed, drafted and accepted, error kind |
| per run | model, repo, quant, file and size, engine and build, serving flags, context per slot, parallel, drafting, sampling, thinking, harness and version, hardware, load time, predicted and resident memory, wall time, what else held the card |

A figure that was not measured is empty. Totals are given only when every attempt reported. Passed per hour is
passed over the wall time the runs covered. A line is marked best on time, tokens or memory when no other line of
the same tasks scores at least as well at no more of it.

Not recorded: energy (macOS's `powermetrics` needs administrator rights); for agent jobs, time to first token,
prefill and decode speed, draft counts, load time, memory, engine build and hardware (OpenCode reports none of the
first, and the runner ships without the bench). A job's wall time includes its wait for the model's slot.

## Real tasks, done by an agent

```
PYTHONPATH=src python -m poolhouse.bench agentic check
PYTHONPATH=src python -m poolhouse.bench agentic run --model MODEL --parallel 4
```

`docs/experiments/agentic-tasks.json` names changes merged in this repository: a base commit, what the agent is
told, and the tests that fail there and pass with the merged fix. `check` proves that of every task with no model.
`run` gives each to `poolhouse job start --edit` in a repository holding the base commit and no later history,
`--parallel` at a time (more than the server's slots wait), and grades what the agent committed with every test
file as the fix has it, run by `poolhouse test`. It keeps one run with each task's figures from the job record and
says passed per hour over the whole wall time; `scores` compares models on it. A task needs a base new enough for
`poolhouse test` to run it (2026-12-21 or later). Five tasks tell only large differences apart. The repository is
public and its history may be in a model's training data, and an agent that can read another checkout of it on this
machine can read the fix.

## Quantisations of one model, compared here

`quants` asks whether a build, IQ ones in particular, does worse on this machine than charts made elsewhere
suggest. It runs from a checkout, as every bench command does; the wheel leaves the bench out.

```
PYTHONPATH=src python -m poolhouse.bench quants plan --set qwen3.8-27b
PYTHONPATH=src python -m poolhouse.bench quants build-tool
PYTHONPATH=src python -m poolhouse.bench quants fidelity --set qwen3.8-27b
PYTHONPATH=src python -m poolhouse.bench quants tasks --set qwen3.8-27b --floor --items HumanEval.jsonl.gz --items mbpp.jsonl
PYTHONPATH=src python -m poolhouse.bench quants speed --set qwen3.8-27b
PYTHONPATH=src python -m poolhouse.bench quants report --set qwen3.8-27b
```

The comparisons are in `docs/experiments/quants-qwen3.8.json`: `qwen3.8-27b` against BF16,
`qwen3.8-flash-next` and `qwen3.8-flash-next-round2` against UD-Q4_K_XL. `--only NAME,NAME` narrows one, and
`--model NAME=PATH` (repeated), `--reference NAME` and `--versus IQ,K` compare any local files. `plan` and `report`
load nothing; nothing here downloads a model. `plan` names each file that is missing, or here as an older
revision than the published one, with the command that fetches it, and the disk and time each part needs.

- **fidelity.** llama-server returns probabilities only for tokens it generates and refuses `echo`, so the fixed
  text is scored by llama.cpp's `llama-perplexity`, which `build-tool` compiles from the active build's commit
  with the server's sandboxed build. For each domain (code, prose; copied once from this checkout into the bench's
  home, hash kept) the reference and each build write their log probabilities with the served cache, each build on
  Metal and again with no layer and no operation on the GPU (`-ngl 0 --device none --no-op-offload`). Reported
  per block of 64 tokens: the KL divergence from the reference, how often the top token agrees, Metal against the
  CPU on the same file, and the divergence Metal adds over the CPU. The default is 8 chunks of 1024 tokens per
  domain, whose second halves are scored (8176 tokens). The run holds the broker's `gpu-training` claim. The
  files of log probabilities (about 2 GB each) are removed once compared.
- **noise floor.** Each file, the reference too, is also scored on the CPU and one token at a time (`-ub 1`)
  and compared with its own batched Metal scoring. A difference between two builds no larger than the most a figure
  moves in those self-comparisons is reported as not distinguishable, whatever its interval; what Metal adds over
  the CPU is judged against the one-token-at-a-time shift. Every comparison also counts the tokens whose top choice
  differs and gives the logit gap between the first two tokens there and over all tokens: a small gap there is a
  near tie. `--no-cpu` and `--no-single` leave a run out. `tasks --floor` asks the reference's items again with
  prompts decoded one token at a time, and the share of items that change verdict is the floor for task
  differences.
- **tasks.** HumanEval (164 items, `HumanEval.jsonl.gz` from `openai/human-eval`) and MBPP (974 items,
  `mbpp.jsonl` from `google-research/google-research`) as files you name; each is graded by its own tests in the
  deny-default sandbox with no network. Greedy, one slot, thinking off, no draft head, no profile, q8_0 cache.
  `--think` lets the model think as its template does (raise `--max-tokens`); runs with and without it are never
  mixed. Results are kept every 25 items and a rerun asks only what is missing. With 10% of items differing between two
  builds, 80% power to separate 3 points needs 873 items asked of both and 5 points 314; the 164 HumanEval items alone
  give an interval of about 5 points either way.
- **speed.** Prefill and decode of one stream at 512 and 16384 tokens, five repeats, each a fresh lease, the order
  turned each time. Each cell records the share of the file in the page cache before the load. It does not start
  on a busy machine (`--anyway` overrides), and a repeat that found the machine busy is kept, marked contended and
  left out of the interval.

**Cache types.** Every part runs with the served q8_0 K and V cache (`--kv`). `--cache-of NAME --caches
TYPE,TYPE` makes one build's file under each type the thing compared, the first being the reference, with
`--ctx` for a long scored window (about 1 MB of memory a scored token), `tasks --long-context TOKENS` and
`--draft PATH` (a draft head, its cache taking the same type). It is not one of the prepared runs.

Every figure comes with its count and a 95% interval: bootstrap over blocks, or over the items two builds both
answered (`bench.intervals.difference`), Wilson for one pass rate, Student's t over speed repeats. Two builds
whose difference has an interval holding zero are reported as ones that cannot be told apart, which is not the
same as equal. Flash-Next has no
full-precision reference that fits: divergence from UD-Q4_K_XL says how close a build is to that larger quant, not
what it lost, and favours a build that errs the way the reference does.
