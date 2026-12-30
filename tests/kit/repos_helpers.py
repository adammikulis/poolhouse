from net_site import gguf_bytes


def repos(name: str = "unsloth/thing-GGUF", seed: int = 1, file: str = "thing-Q4_K_M.gguf"):
    """A fake Hub repo holding one GGUF file with a deterministic size."""
    return {name: {file: gguf_bytes(extra=4096 + seed)}}
