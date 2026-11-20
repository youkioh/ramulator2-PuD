"""Workload shapes (W §9) and per-channel slice rules (H §1, §8)."""

# name: variant, H_q, H_kv, G, d_model, d_head, L, B. The 70B batch is [A].
SHAPES = {
    "gpt3-6.7b": dict(variant="MHA", H_q=32, H_kv=32, G=1, d_model=4096, d_head=128, L=2048, B=4),
    "llama3.1-8b": dict(variant="GQA", H_q=32, H_kv=8, G=4, d_model=4096, d_head=128, L=2048, B=16),
    "llama3.1-70b": dict(variant="GQA", H_q=64, H_kv=8, G=8, d_model=8192, d_head=128, L=2048, B=16),
}
C_SYS_DEFAULT = 8


def n_inst_for(shape, c_sys=C_SYS_DEFAULT):
    """Instances (request, KV head) on one simulated channel: B*H_kv/C_sys."""
    s = SHAPES[shape] if isinstance(shape, str) else shape
    total = s["B"] * s["H_kv"]
    if total % c_sys:
        raise ValueError("B*H_kv must be divisible by C_sys")
    return total // c_sys


def attention_core_flops(L, G, n_inst, d_head=128):
    """Score Q x K^T and Context S x V: 2 FLOPs per multiply-accumulate."""
    score = 2 * G * d_head * L
    context = 2 * G * L * d_head
    return {"score": score * n_inst, "context": context * n_inst, "total": (score + context) * n_inst}


def layer_flops(shape, c_sys=C_SYS_DEFAULT):
    """H §8 layer FLOPs per channel slice (QKV, core attention, projection)."""
    s = SHAPES[shape] if isinstance(shape, str) else shape
    qkv = 2 * s["B"] * s["d_model"] * (s["H_q"] + 2 * s["H_kv"]) * s["d_head"]
    proj = 2 * s["B"] * s["H_q"] * s["d_head"] * s["d_model"]
    core = attention_core_flops(s["L"], s["G"], n_inst_for(s, c_sys), s["d_head"])["total"]
    return {"qkv": qkv / c_sys, "core": core, "projection": proj / c_sys,
            "layer": qkv / c_sys + core + proj / c_sys}
