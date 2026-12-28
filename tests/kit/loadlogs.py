"""llama.cpp load logs over invented models, for the tests that read them.

They reproduce the *shape* of llama.cpp's own lines (llama-kv-cache.cpp's constructor summary, llama-memory-recurrent.cpp's, the
compute-buffer line ``sched_reserve`` prints per backend). The numbers are round so the arithmetic can be checked by hand rather than
against the code that produced it.
"""

DENSE_LOG = """\
0.00.100.000 I llama_model_loader: loaded meta data with 30 key-value pairs and 291 tensors \
from /models/thornfield-8B-Q4_K_M.gguf (version GGUF V3 (latest))
0.00.101.000 I cmn  common_param: build 1 (a1b2c3d) with Apple clang for arm64-apple-darwin
0.00.200.000 I llama_kv_cache:      Metal KV buffer size =  1024.00 MiB
0.00.200.100 I llama_kv_cache: size =  1024.00 MiB ( 32768 cells,  32 layers,  2/1 seqs), \
K (f16):   512.00 MiB, V (f16):   512.00 MiB
0.00.300.000 I sched_reserve:      Metal compute buffer size =   304.00 MiB
0.00.300.001 I sched_reserve:        CPU compute buffer size =    72.00 MiB
0.00.300.002 I sched_reserve: graph nodes  = 1030
"""

# A hybrid: one layer in four holds a token cache, the other 36 keep a state per sequence.
HYBRID_LOG = """\
0.00.100.000 I llama_model_loader: loaded meta data with 44 key-value pairs and 700 tensors \
from /models/marrowgate-A3B-UD-Q4_K_XL.gguf (version GGUF V3 (latest))
0.00.200.000 I llama_kv_cache:      Metal KV buffer size =   384.00 MiB
0.00.200.100 I llama_kv_cache: size =   384.00 MiB ( 32768 cells,  12 layers,  2/1 seqs), \
K (f16):   192.00 MiB, V (f16):   192.00 MiB
0.00.210.000 I llama_memory_recurrent:      Metal RS buffer size =    24.00 MiB
0.00.210.100 I llama_memory_recurrent: size =    24.00 MiB (     2 cells,  36 layers,  \
2 seqs  2 rs_seq), R (f32):    12.00 MiB, S (f32):    10.00 MiB, P (f32):     2.00 MiB
0.00.300.000 I sched_reserve:      Metal compute buffer size =   512.00 MiB
"""

# Sliding-window layers: llama_kv_cache_iswa builds two caches and so prints the summary
# twice -- the base one at the context, the SWA one at a few hundred cells per sequence.
ISWA_LOG = """\
0.00.100.000 I llama_model_loader: loaded meta data with 38 key-value pairs and 444 tensors \
from /models/quillhaven-E2B-it-qat-UD-Q4_K_XL.gguf (version GGUF V3 (latest))
0.00.190.000 I llama_kv_cache_iswa: creating non-SWA KV cache, size = 32768 cells
0.00.200.100 I llama_kv_cache: size =   256.00 MiB ( 32768 cells,   8 layers,  2/1 seqs), \
K (f16):   128.00 MiB, V (f16):   128.00 MiB
0.00.205.000 I llama_kv_cache_iswa: creating     SWA KV cache, size =  1536 cells
0.00.206.100 I llama_kv_cache: size =    48.00 MiB (  1536 cells,  24 layers,  2/1 seqs), \
K (f16):    24.00 MiB, V (f16):    24.00 MiB
0.00.300.000 I sched_reserve:      Metal compute buffer size =   128.00 MiB
"""

# The target, then a draft head. The head's lines are the same lines again, and reading
# them as the target's would report a 3 MiB cache for an 8B model.
DRAFTED_LOG = DENSE_LOG + """\
0.00.400.000 I llama_model_loader: loaded meta data with 24 key-value pairs and 30 tensors \
from /models/mtp-thornfield-8B.gguf (version GGUF V3 (latest))
0.00.450.100 I llama_kv_cache: size =     3.00 MiB ( 32768 cells,   1 layers,  2/1 seqs), \
K (f16):     1.50 MiB, V (f16):     1.50 MiB
0.00.460.000 I sched_reserve:      Metal compute buffer size =    16.00 MiB
"""

# One model, and where its weights went. `load_tensors` prints one line per backend it put
# tensors in -- the whole answer to "why is a 5G file only 4G of memory" -- then the layer
# count it offloaded. Two layers stayed behind here, the output was not offloaded, and one
# tensor type the backend had no kernel for was left on the CPU: three of the four reasons
# a model is smaller in memory than on disk, each said out loud by llama.cpp.
WEIGHTS_LOG = """\
0.00.100.000 I llama_model_loader: loaded meta data with 30 key-value pairs and 291 tensors \
from /models/thornfield-8B-Q4_K_M.gguf (version GGUF V3 (latest))
0.00.101.000 I cmn  common_param: build 1 (a1b2c3d) with Apple clang for arm64-apple-darwin
0.00.110.000 I llama_model_loader: - type  f32:   65 tensors
0.00.110.001 I llama_model_loader: - type q4_K:  200 tensors
0.00.110.002 I llama_model_loader: - type q6_K:   26 tensors
0.00.150.000 I load_tensors: tensor 'output.weight' (q6_K) (and 3 others) cannot be used \
with preferred buffer type Metal, using CPU instead
0.00.160.000 I load_tensors: loading model tensors, this can take a while... (load_mode = mmap)
0.00.170.000 I load_tensors: offloading 30 repeating layers to GPU
0.00.170.001 I load_tensors: offloaded 30/32 layers to GPU
0.00.170.002 I load_tensors:   CPU_Mapped model buffer size =  1024.00 MiB
0.00.170.003 I load_tensors:  MTL0_Mapped model buffer size =  4096.00 MiB
0.00.200.100 I llama_kv_cache: size =  1024.00 MiB ( 32768 cells,  32 layers,  2/1 seqs), \
K (f16):   512.00 MiB, V (f16):   512.00 MiB
0.00.300.000 I sched_reserve:      Metal compute buffer size =   304.00 MiB
"""

# The whole load a real server does: the target, a draft head, and a projector. Three models
# arrive in memory and each prints its own lines; a sum over the lot with no boundaries would
# charge the target for the projector's weights and read the head's cache as the target's.
# mtmd's reader announces itself as `clip_model_loader` and prints one total rather than a
# line per backend, which is why it is recognised separately.
THREE_LOG = """\
0.00.100.000 I llama_model_loader: loaded meta data with 30 key-value pairs and 291 tensors \
from /models/quillhaven-E2B-it-qat-UD-Q4_K_XL.gguf (version GGUF V3 (latest))
0.00.101.000 I cmn  common_param: build 1 (a1b2c3d) with Apple clang for arm64-apple-darwin
0.00.170.000 I load_tensors: offloading output layer to GPU
0.00.170.001 I load_tensors: offloaded 32/32 layers to GPU
0.00.170.002 I load_tensors:   CPU_Mapped model buffer size =   512.00 MiB
0.00.170.003 I load_tensors:  MTL0_Mapped model buffer size =  2048.00 MiB
0.00.200.100 I llama_kv_cache: size =   256.00 MiB ( 32768 cells,   8 layers,  2/1 seqs), \
K (f16):   128.00 MiB, V (f16):   128.00 MiB
0.00.300.000 I sched_reserve:      Metal compute buffer size =   128.00 MiB
0.00.400.000 I llama_model_loader: loaded meta data with 24 key-value pairs and 30 tensors \
from /models/mtp-quillhaven-E2B.gguf (version GGUF V3 (latest))
0.00.410.000 I load_tensors: offloading output layer to GPU
0.00.410.001 I load_tensors: offloaded 4/4 layers to GPU
0.00.410.002 I load_tensors:   CPU_Mapped model buffer size =    16.00 MiB
0.00.410.003 I load_tensors:  MTL0_Mapped model buffer size =    48.00 MiB
0.00.450.100 I llama_kv_cache: size =     3.00 MiB ( 32768 cells,   1 layers,  2/1 seqs), \
K (f16):     1.50 MiB, V (f16):     1.50 MiB
0.00.500.000 I clip_model_loader: model name:   quillhaven vision
0.00.500.001 I clip_model_loader: has vision encoder
0.00.500.002 I clip_model_loader: model size:         256.00 MiB
0.00.510.000 I clip_ctx: CLIP using Metal backend
0.00.520.000 I clip_model_loader: loaded 199 tensors from /models/mmproj-quillhaven-BF16.gguf
"""

# A sparse-attention model: the base cache, then a second cache over the *same* context for
# the indexer, then a recurrent state. The second one is not a sliding window and does not
# cost a fixed amount per sequence -- it grows with the context like the first.
SPARSE_LOG = """\
0.00.100.000 I llama_model_loader: loaded meta data with 67 key-value pairs and 1224 tensors \
from /models/marrowgate-Flash-UD-Q4_K_XL-00001-of-00004.gguf (version GGUF V3 (latest))
0.00.200.100 I llama_kv_cache: size =   816.00 MiB ( 32768 cells,  12 layers,  2/2 seqs), \
K (q8_0):   408.00 MiB, V (q8_0):   408.00 MiB
0.00.242.057 I llama_memory_recurrent: size =  900.00 MiB (     2 cells,  48 layers,  \
2 seqs  3 rs_seq), R (f32):    36.00 MiB, S (f32):   862.00 MiB, P (f32):     2.00 MiB
0.00.257.897 I llama_kv_cache: size =   306.00 MiB ( 32768 cells,  12 layers,  2/2 seqs), \
K (q8_0):   102.00 MiB, V (q8_0):   204.00 MiB
0.00.300.000 I sched_reserve:      Metal compute buffer size =   380.00 MiB
"""

# The same load with a next-token head beside it. The head keeps one layer of cache over the
# whole context, at f16, whatever the target's cache type is.
SPARSE_DRAFTED_LOG = SPARSE_LOG + """\
0.00.328.372 I llama_model_loader: loaded meta data with 52 key-value pairs and 32 tensors \
from /models/mtp-marrowgate-Flash-shared-Q8_0.gguf (version GGUF V3 (latest))
0.00.553.679 I llama_kv_cache: size =   128.00 MiB ( 32768 cells,   1 layers,  2/2 seqs), \
K (f16):    64.00 MiB, V (f16):    64.00 MiB
0.00.560.938 I sched_reserve:      Metal compute buffer size =   309.00 MiB
"""
