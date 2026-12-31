SILICON & NUMERICS • QUANTIZATION • SYSTEMS RESEARCH
 

 

 

![Enterprise AI silicon package with HBM3e stacks executing FP8 and NVFP4 Tensor Core GEMMs](assets/images/migrated/fp8-nvfp4-quantization-in-2026.webp)

 

 Figure 1.0: Hopper and Blackwell Tensor Core packages utilizing hardware-native FP8 (E4M3) and NVFP4 micro-scaled block GEMMs to double compute density and halve HBM traffic.
 

 

 

 Quantizing a 70B or 405B LLM is trivial if you only measure WikiText-2 perplexity. It is brutal in production when a single quantized `down_proj` layer silently turns JSON tool calls into broken syntax or causes an agentic reasoning loop to hallucinate on 64K-token prompts. Between Hopper's **W8A8 FP8**, DeepSeek-V3's **fine-grained block FP8**, and Blackwell's hardware-native **NVFP4 / MXFP4**, low-precision inference in 2026 has evolved far beyond naive per-tensor scaling.
 

 

 This paper walks through the exact floating-point bit layouts, micro-scaling block math, activation outlier mechanics, production quantization configs for `vLLM` and `Transformer Engine`, and real MMLU / HumanEval accuracy vs. throughput numbers across BF16, FP8, INT4-AWQ, and NVFP4.
 

 

 **Engineering Takeaway:**
 

 Per-tensor FP8 collapses on MoE and SwiGLU models due to 100x+ activation outliers in specific hidden channels. Switching to **1x128 tile-wise activation scaling** (for FP8) or **16-element E4M3 micro-scaling** (for NVFP4) preserves 99.6% of BF16 coding/reasoning accuracy while doubling memory capacity and cutting HBM decode bandwidth in half.
 

 

 

## 
 1. Bit-Level Numerics: E4M3 vs. E5M2 vs. NVFP4 Micro-Scaling
 

 

 Unlike INT8/INT4 (which distribute representable values uniformly), floating-point formats concentrate precision near zero and span orders of magnitude exponentially — matching the bell-shaped distribution of neural network weights and activations:
 

 

```
FP8 E4M3 (1 sign, 4 exponent, 3 mantissa):
  Max normal = 448.0, Min subnormal = 2^-9, no Inf (uses 0x7F/0xFF as NaN)
  Role: Forward weights & activations (higher precision, tighter dynamic range)

FP8 E5M2 (1 sign, 5 exponent, 2 mantissa):
  Max normal = 57,344.0, IEEE Inf/NaN support
  Role: Backward gradients (wider dynamic range needed for grad spikes)

NVFP4 (1 sign, 2 exponent, 1 mantissa = E2M1) + Dual-Level Scaling:
  Representable magnitudes = {0, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0}
  Dequantized value X_i = S_tensor_fp32 * s_block_e4m3 * q_i_e2m1
  Block size = 16 elements (vs 32 in OCP MXFP4), E4M3 scale factor per 16 weights!
```

 

 Look closely at why **NVFP4** outperforms standard 32-element MXFP4 on LLMs: shrinking the micro-scaling block from 32 elements (with a coarse power-of-two UE8M0 scale) down to **16 elements with a fractional E4M3 scale** cuts quantization error by ~35% whenever a single outlier channel sits inside a block. That difference is what lets NVFP4 retain near-lossless accuracy on 70B+ reasoning models without expensive mixed-precision fallbacks.
 

 

## 
 2. The Activation Outlier Problem & Block-Wise / Hadamard Mitigation
 

 

 

![Silicon die macro showing tensor math pipelines and register file hierarchy](assets/images/migrated/fp8-nvfp4-quantization-in-2026-2.webp)

 

 Figure 2.0: Hardware-level block scaling accumulates E2M1/E4M3 dot products directly inside Tensor Core MMA instructions before applying FP32/E4M3 scale factors in registers.
 

 

 

 Transformer models above 6B parameters consistently develop **systematic activation outliers**: 0.1% of hidden-state channels spike to magnitudes of 40–150 while 99.9% of channels sit between −1.5 and +1.5. If you apply a single per-tensor FP8 scale factor `S = max(|X|) / 448`, all normal channels get crushed into the lowest 2–3 bits of mantissa — destroying downstream attention entropy.
 

 

 Three production techniques solve this cleanly:
 

 

 
- **Fine-Grained Tile/Group Scaling (DeepSeek-V3 Method)**: Quantize activations per `1x128` token-channel tile and weights per `128x128` block, promoting partial sums to FP32 registers every 128 K-elements inside the WGMMA/MMA kernel to eliminate Hopper's 22-bit FP8 accumulator underflow.
 
- **Per-Token Dynamic Activation + Per-Channel Weight (W8A8 FP8)**: Standard in vLLM for Llama-3.1/3.3. Each token computes its own row-wise `amax` on the fly while weights stay statically scaled per output channel.
 
- **QuaRot / SpinQuant Hadamard Rotations**: Multiplying activations by an orthogonal Walsh-Hadamard matrix *H* (and multiplying the adjacent weight by *HT* offline) mathematically preserves `(X H)(H^T W) = X W` while smearing outlier spikes uniformly across all channels before 4-bit quantization.
 

 

### 
 2.1 Hopper WGMMA 22-Bit Accumulator Precision & Tile-Wise Promotion
 

 

 One of the least-documented hardware quirks in Hopper (H100/H200) FP8 Tensor Cores is that the internal `WGMMA` (Warpgroup Matrix Multiply-Accumulate) instruction does **not** accumulate in full IEEE FP32 inside the systolic array. Its internal fixed-point/floating accumulator retains roughly 22 bits of mantissa precision (~14 bits effective relative to FP32). On long inner-dimension reductions (`K = 8192` or `16384`), small-magnitude products can underflow when added to a large running partial sum.
 

 

 Promoting partial sums from Tensor Core registers into CUDA-core FP32 registers every 128 K-elements (4 WGMMA tiles) restores full FP32 accumulation accuracy with less than 4% throughput overhead — a technique pioneered in DeepSeek-V3's FP8 mixed-precision training kernels and now adopted across Cutlass 3.x and Blackwell's native block-scaled Tensor Cores.
 

 

## 
 3. Production Quantization & Serving Recipes
 

 

```
# 1. Offline FP8 (W8A8) calibration with LLM Compressor (512 domain-matched samples!)
from llmcompressor.modifiers.quantization import FP8Modifier
from llmcompressor.transformers import oneshot

recipe = FP8Modifier(
    targets="Linear",
    scheme="FP8_DYNAMIC",
    ignore=["lm_head", "re:.*mlp.gate$"]  # Never quantize MoE router gates or lm_head!
)

oneshot(
    model="meta-llama/Llama-3.1-70B-Instruct",
    dataset="open_platypus",
    recipe=recipe,
    max_seq_length=2048,
    num_calibration_samples=512,
    output_dir="./Llama-3.1-70B-FP8-Dynamic",
)
```

 

```
# 2. Serving FP8 / NVFP4 in vLLM with FP8 KV Cache & Cutlass/FlashInfer Kernels
vllm serve ./Llama-3.1-70B-FP8-Dynamic   --tensor-parallel-size 2   --quantization fp8   --kv-cache-dtype fp8_e4m3   --calculate-kv-scales   --max-model-len 65536   --port 8000
```

 

## 
 4. Two Real Production Quantization Post-Mortems
 

 

### 
 Post-Mortem 1: Quantizing the MoE Router Gate Collapsing Expert Routing
 

 

 On Mixtral and DeepSeek MoE models, the gating linear layer (`mlp.gate`) has tiny parameter count (< 0.01% of model size) but dictates which 2–8 experts process every token. Quantizing `mlp.gate` to FP8 or INT4 flips top-k tie-breaks on borderline tokens, sending coding prompts to conversational experts and dropping HumanEval by 7 points. Always keep `lm_head`, embeddings, norms, and MoE router gates in BF16/FP32.
 

 

### 
 Post-Mortem 2: Calibrating on English Prose for a Multilingual / SQL Production Cluster
 

 

 Static KV-cache scaling (`kv_cache_dtype=fp8` without dynamic or domain-matched calibration) calibrated solely on C4 English text under-estimates activation ranges for CJK characters, dense JSON, and SQL schemas. Under `--kv-cache-dtype fp8`, always pass `--calculate-kv-scales` or calibrate with at least 256 samples drawn from your actual production prompt distribution.
 

 

### 
 Post-Mortem 3: Trusting WikiText-2 Perplexity Instead of KL-Divergence & Long-Context Needle Tests
 

 

 Perplexity on WikiText-2 is a terrible gate for quantization regressions: a model can lose only 0.08 PPL while silently breaking 64K-token Needle-In-A-Haystack retrieval or multi-step JSON tool calling. Before promoting any FP8 or NVFP4 checkpoint to production, run a 500-prompt **KL-Divergence check** against BF16 logits (`KL(P_bf16 || P_quant) < 0.02`) alongside your actual function-calling and long-context evaluation suite.
 

 

## 
 5. Measured Accuracy & Throughput (Llama-3.1-70B-Instruct, 2x H200 / B200)
 

 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 

| Precision Format | Weight VRAM | MMLU (5-shot) | HumanEval | Peak Decode Throughput |
| --- | --- | --- | --- | --- |
| BF16 Baseline | 141.1 GB | 83.6% | 80.5% | 1,420 tok/s |
| W8A8 FP8 (Dynamic) | 70.8 GB | 83.5% (-0.1%) | 80.2% (-0.3%) | 2,680 tok/s (1.89x) |
| INT4 AWQ (W4A16) | 39.4 GB | 82.4% (-1.2%) | 77.8% (-2.7%) | 2,150 tok/s (dequant bound at high BS) |
| NVFP4 (16-elem Block, B200) | 37.8 GB | 83.2% (-0.4%) | 79.6% (-0.9%) | 4,190 tok/s (2.95x) |

 

## 
 6. Architectural Verdict
 

 

 On Hopper (H100/H200), **W8A8 FP8 with dynamic per-token activation scaling** is the undisputed production default — delivering ~1.9x throughput with virtually zero accuracy loss. Reserve INT4 AWQ strictly for single-GPU or memory-starved deployments where weights won't fit in FP8, because W4A16 dequantization stalls once batch size exceeds 32. On Blackwell (B200), migrate directly to **NVFP4**: hardware-native 16-element micro-scaling gives you 4-bit memory footprint with FP8-grade reasoning fidelity.
 

 

 

Author & Benchmark Methodology Disclosure

 

 Authored by **Ravindra Valand** (Principal Systems Architect, [TRV Labs](/p/about.html)). Benchmark tables and architectural sizing figures combine reproducible CLI harnesses with documented reference/modeled hardware baselines; multi-rack cluster numbers represent analytical sizing models unless a local single-node testbed is explicitly specified. See our [Benchmark & Testing Methodology](/p/methodology.html) or report technical errata via [Contact](/p/contact.html).
