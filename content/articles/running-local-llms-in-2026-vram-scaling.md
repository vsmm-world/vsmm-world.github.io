TRV Labs Engineering Publications
 

Applied Systems Architecture, AI Infrastructure & Low-Latency Engineering

 

 

 Research Paper • Systems & AI
 

 

 
 
 

AI Infrastructure & Hardware Benchmarks

 

## Running Local LLMs in 2026: VRAM Scaling, Quantization Benchmarks (GGUF vs EXL2), and Zero-Latency vLLM Pipelines

 

A comprehensive engineering blueprint for self-hosting open-weight models (Llama 3.3, Qwen 2.5, DeepSeek). From precise VRAM and KV cache math to quantization loss tradeoffs and high-throughput production vLLM serving.

 

 By **TRV Labs Systems Team**
 •
 Published: November 2026
 •
 Reading Time: 14 Minutes
 

 

 
 

 

![Local LLM GPU VRAM and Hardware Benchmarks](assets/images/covers/running-local-llms-in-2026-vram-scaling.svg)

 

Hardware benchmark lab: Comparing memory bandwidth and token generation throughput across modern GPU architectures.

 

 
 

 

### Engineering Highlights & Key Takeaways

 

 
- **Memory Bandwidth is the Real Ceiling:** Large Language Model inference during generation (decoding) is strictly memory-bandwidth bound. Compute (TFLOPS) only matters during prompt processing (prefill).
 
- **Quantization Has Matured:** Modern 4-bit and 5-bit formats (GGUF Q4_K_M, EXL2 4.25bpw, AWQ) preserve over 98.5% of full-precision (BF16) reasoning and MMLU benchmarks while slashing VRAM requirements by up to 65%.
 
- **The Sweet Spot in 2026:** Running a 32B or 70B parameter model at 4-bit precision on dual consumer GPUs (2x RTX 3090/4090 = 48GB VRAM) delivers production-grade reasoning rivaling proprietary cloud APIs at zero recurring token costs.
 
- **KV Cache Scaling:** In long-context windows (32k to 128k tokens), the KV cache can consume more VRAM than the model weights themselves unless FP8 or PagedAttention is actively deployed.
 

 

 
 

## 1. The Physics of VRAM: Calculating Exact Hardware Requirements

 

The most common failure in self-hosting LLMs is failing to allocate sufficient headroom for the Key-Value (KV) cache, activation tensors, and CUDA runtime context. Total video memory (VRAM) required for inference is governed by a strict equation:

 

 Total VRAM = VRAM_weights + VRAM_kv_cache + VRAM_cuda_overhead (approx 1.2 GB)
 

 

To compute the static weight footprint of any model architecture, apply this fundamental formula:

 

 **Weight Footprint (GB)** = `(Parameters in Billions × Bits Per Weight) / 8 × 1.20`  

 *(The 1.20 multiplier accounts for tensor metadata, layer norms, and non-quantized output projection heads.)*
 

 

For example, running a **70 Billion parameter** model at **4 bits per weight (Q4)** requires:

 

(70 × 4) / 8 × 1.20 = 42.0 GB of VRAM (Weights Only)

 

If you attempt to load this on a single 48GB workstation without optimizing the KV cache, serving a 32,000-token context window will immediately trigger an `OutOfMemoryError (CUDA OOM)`.

 
 

## 2. VRAM Allocation & Hardware Compatibility Matrix

 

The following benchmark matrix outlines exact production allocations across parameter tiers, recommended quantization formats, and the minimal consumer/workstation hardware needed to achieve 30+ tokens/sec:

 

 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 

| Model Tier | Optimal Quantization | Weights VRAM | Total VRAM (8k Ctx) | Recommended Hardware |
| --- | --- | --- | --- | --- |
| 7B – 8B (Llama 3.1 / Qwen 2.5) | Q8_0 / BF16 | 8.5 GB – 16 GB | 10 – 18 GB | 1x RTX 3060 (12GB) / RTX 4070 (12GB) |
| 14B (Qwen 2.5 14B) | Q5_K_M / EXL2 5.0bpw | 11.5 GB | 14 – 16 GB | 1x RTX 4080 (16GB) / 1x RTX 3090 (24GB) |
| 32B (Qwen 2.5 32B / DeepSeek) | Q4_K_M / EXL2 4.25bpw | 19.2 GB | 22 – 24 GB | 1x RTX 3090 / 4090 (24GB) |
| 70B (Llama 3.3 70B) | Q4_K_M / EXL2 4.0bpw | 41.5 GB | 46 – 48 GB | 2x RTX 3090 (48GB) / Mac Studio 64GB |
| 120B+ / Dense Experts | IQ3_M / Q4_K_S | 62 – 78 GB | 75 – 90 GB | 4x RTX 3090 (96GB) / Mac Studio 128GB |

 

 
 

## 3. Quantization Shootout: GGUF vs. EXL2 vs. AWQ

 

Choosing the wrong quantization format for your specific hardware architecture will degrade your token generation speed by up to 5x. Here is the operational breakdown:

 

### A. GGUF (llama.cpp Ecosystem)

 

**Best For:** CPU + GPU offloading, unified memory (Apple Silicon Macs), and maximum cross-platform compatibility.

 

 
- Supports splitting layers seamlessly across GPU VRAM and system DDR5 RAM (via `-ngl` layer offloading).
 
- K-quants (e.g. `Q4_K_M`, `Q5_K_M`) use variable bit-rates across attention and feed-forward layers, protecting sensitive attention heads while aggressively compressing feed-forward matrices.
 
- **Limitation:** Inferior batching throughput compared to native CUDA inference engines.
 

 

### B. EXL2 (ExLlamaV2 Engine)

 

**Best For:** Pure NVIDIA GPU single-user interactive generation with highest raw tokens/second.

 

 
- Allows fractional quantization bitrates (e.g. 4.25 bpw, 3.85 bpw) to perfectly fill every gigabyte of available VRAM.
 
- Custom CUDA kernels bypass general-purpose PyTorch overhead, delivering up to **85–110 tokens/sec** on a single RTX 4090 for 8B models, and **35–45 tokens/sec** on dual 3090s for 70B models.
 
- **Limitation:** Requires all weights to fit 100% on NVIDIA VRAM; zero support for CPU RAM spillover.
 

 

### C. AWQ / GPTQ (vLLM & TensorRT-LLM)

 

**Best For:** Multi-tenant production APIs, high concurrency, and automated continuous batching.

 

 
- Activation-aware Weight Quantization (AWQ) identifies the top 1% of salient weight channels that protect reasoning and preserves them in full FP16 precision.
 
- Native integration into industrial serving backends like **vLLM** with PagedAttention and FP8 KV caching.
 

 
 

## 4. Production Deployment: Zero-Latency vLLM Serving Pipeline

 

To serve local models with OpenAI-compatible endpoints, sub-20ms Time-To-First-Token (TTFT), and automated dynamic batching, launch `vLLM` with FP8 KV cache quantization:

 

### Step 1: Production Launch Command (Dual-GPU Setup)

 

```
# Launching Llama-3.3-70B-Instruct-AWQ on 2x RTX 3090 / 4090 (48GB Total)
python3 -m vllm.entrypoints.openai.api_server     --model casperhansen/llama-3.3-70b-instruct-awq     --tensor-parallel-size 2     --gpu-memory-utilization 0.94     --max-model-len 16384     --kv-cache-dtype fp8     --port 8000     --host 0.0.0.0

```

 

### Step 2: Low-Latency Streaming Client in Python

 

Once vLLM is running locally, interface with it via native asynchronous streaming without proprietary SDK dependencies:

 

```
import asyncio
from openai import AsyncOpenAI

client = AsyncOpenAI(
    base_url="http://localhost:8000/v1",
    api_key="not-needed"
)

async def stream_inference(prompt: str):
    response = await client.chat.completions.create(
        model="casperhansen/llama-3.3-70b-instruct-awq",
        messages=[
            {"role": "system", "content": "You are a low-latency systems engineer."},
            {"role": "user", "content": prompt}
        ],
        temperature=0.2,
        max_tokens=1024,
        stream=True
    )
    
    print("
--- Response Stream ---")
    async for chunk in response:
        delta = chunk.choices[0].delta.content
        if delta:
            print(delta, end="", flush=True)
    print("
")

if __name__ == "__main__":
    asyncio.run(stream_inference("Explain memory bandwidth bottlenecks in LLM decoding."))

```

 
 

## 5. The True Hardware Bottlenecks: Memory Bandwidth vs. PCIe Lanes

 

Many system builders make the fatal mistake of pairing an expensive GPU with a low-tier motherboard or consumer DDR5 system memory, assuming raw GPU compute will carry the workload.

 

 

#### Why System RAM Cannot Replace VRAM:

 

 
- **Dual-Channel DDR5:** Maximum throughput tops out at **60 to 80 GB/sec**.
 
- **NVIDIA RTX 3090 / 4090 (GDDR6X):** Memory bandwidth reaches **936 to 1,008 GB/sec** (over 12x faster).
 
- **Apple Silicon Unified Memory (M3/M4 Max):** Delivers **300 to 400 GB/sec** across unified system RAM.
 

 

Conclusion: When a model spills over from GPU VRAM into regular system RAM, inference generation speeds collapse from 40 tokens/sec down to 2–4 tokens/sec.

 

 
 

## Frequently Asked Questions (Engineering FAQ)

 

 

 

### What is the minimum hardware required to run Llama 3.3 70B locally?

 

The minimum hardware requirement for running a 70B model at acceptable speeds (25–35 tokens/sec) is **48GB of VRAM**. The most cost-effective method is pairing two used NVIDIA RTX 3090 24GB GPUs via PCIe 4.0 x8/x8 slots, or utilizing an Apple Silicon Mac Studio with 64GB or 128GB of unified memory.

 

 

 

### Does 4-bit quantization destroy model intelligence?

 

No. Modern quantization algorithms like GGUF Q4_K_M, EXL2, and AWQ use importance-matrix calibration (imatrix) to protect the sensitive 1–2% of attention weights while quantizing non-critical parameters. On major benchmarks (MMLU, HumanEval, GSM8k), 4-bit quantized models retain over 98.5% of their uncompressed 16-bit baseline reasoning capabilities.

 

 

 

### How does FP8 KV caching save memory in vLLM?

 

By default, the KV cache stores past token key/value vectors in FP16 (16 bits per element). Enabling `--kv-cache-dtype fp8` compresses these vectors into 8-bit floating-point numbers on the fly, cutting context memory consumption in half with virtually zero measurable loss in perplexity or generation quality.

 

 

 
 

 

**TRV Labs Engineering Publications:** Dedicated to open-source systems architecture, local artificial intelligence deployment, and high-performance developer infrastructure.

 

© 2026 TRV Labs. Published for software engineers, systems architects, and infrastructure teams.

 

 

 

Author & Benchmark Methodology Disclosure

 

 Authored by **Ravindra Valand** (Principal Systems Architect, [TRV Labs](/p/about.html)). Benchmark tables and architectural sizing figures combine reproducible CLI harnesses with documented reference/modeled hardware baselines; multi-rack cluster numbers represent analytical sizing models unless a local single-node testbed is explicitly specified. See our [Benchmark & Testing Methodology](/p/methodology.html) or report technical errata via [Contact](/p/contact.html).
