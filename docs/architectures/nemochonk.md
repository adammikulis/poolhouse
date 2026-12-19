# nemochonk (Mistral 5 Nano, NemoChonk-Nano-95B-A7B)

`unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF`, 95.2B total and 6.7B active parameters, 1,048,576-token context.
llama.cpp reads it from the commit that carries `src/models/nemochonk.cpp`; checked here on `517de4be6`.

## Layers

40 trunk layers and one prediction layer (`mtp-…-Q8_0.gguf`, a separate file in this repository). 8 trunk layers hold a
K/V cache of one head (256 K, 256 V) and a sparse-attention indexer cache; the other 32 keep a fixed recurrent state.
The header says which by a 0 in the per-layer `attention.head_count_kv` array.

## Memory, q8_0 K/V, one slot, measured on an M4 Max

| Context | Attention K/V | Indexer | Prediction head | Compute (GPU + CPU) |
|---|---|---|---|---|
| 32,768 | 136 MiB | 34 MiB | 21 MiB | 314 MiB |
| 524,288 | 2,176 MiB | 544 MiB | 340 MiB | 2,159 MiB |
| 1,048,576 | 4,352 MiB | 1,088 MiB | 680 MiB | 4,207 MiB |

The cache is 6,120 bytes a token with the head, linear in the context. The recurrent state is 54.19 MiB without drafting
and 71.51 MiB with it (llama.cpp keeps replay buffers to roll back 3 drafted tokens).
