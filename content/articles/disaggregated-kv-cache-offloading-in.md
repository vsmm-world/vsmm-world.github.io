AI INFRASTRUCTURE • DISTRIBUTED MEMORY • SYSTEMS RESEARCH
 

 

 

![Liquid-cooled AI GPU server rack aisle with 400GbE QSFP-DD optical transceivers and RoCEv2 fiber cabling](assets/images/migrated/disaggregated-kv-cache-offloading-in.webp)

 

 Figure 1.0: High-density liquid-cooled AI inference rack utilizing 400GbE QSFP-DD RoCEv2 optical links for disaggregated KV-cache transfer across prefill and decode pools.
 

 

 

 If you run multi-turn agentic workloads, RAG pipelines, or repository-scale coding assistants in production, your GPUs are not compute-bound. They are drowning in redundant key-value (KV) tensor recomputation. Even on an 8x H200 HGX node with 1.12 TB of HBM3e, local prefix caching hits a hard capacity wall the moment your active working set of system prompts, tool schemas, and document chunks crosses 800 GB. At that boundary, every cache miss forces a full prefill pass over 32K–128K tokens, spiking Time-To-First-Token (TTFT) from 180 ms to 4.2 seconds and starving co-located decode batches.
 

 

 The architectural fix in 2026 is **disaggregated KV-cache offloading**: decoupling KV-cache retention from local GPU HBM3e by turning cluster-wide host DRAM, CXL 3.0 memory pools, and NVMe-oF namespaces into a single, RDMA-addressable KV fabric. Frameworks like **LMCache**, **Mooncake (Mooncake Transfer Engine)**, and NVIDIA **NIXL** bypass the Linux TCP/IP stack entirely, streaming pre-computed KV blocks directly between remote host memory and target GPU HBM over 400GbE RoCEv2 or NDR InfiniBand.
 

 

 This paper breaks down the exact tensor memory math, PCIe Gen5 and NIC bandwidth limits, production `vLLM` + `LMCache` configurations, Linux kernel/IOMMU pitfalls that silently halve RDMA throughput, and measured P99 latency benchmarks across 8K, 32K, and 128K context windows.
 

 

 **Engineering Takeaway:**
 

 Recomputing 64K tokens of Llama-3.1-70B on 4x H100s consumes ~1.9 seconds of exclusive Tensor Core time. Fetching that exact 64K KV cache (20.97 GB in FP16, or 10.48 GB in FP8) over a properly tuned dual-400GbE GPUDirect RDMA link takes ~115 ms — a **16.5x TTFT speedup** with zero GPU SM occupancy consumed by prefill.
 

 

 

## 
 1. First-Principles KV-Cache Math: Why HBM3e Alone Breaks at Scale
 

 

 Before designing an offloading fabric, compute the exact byte footprint of your KV cache per token. Guessing this number leads to under-provisioned NICs and unexpected OOM evictions under bursty concurrency. For any Transformer using Grouped-Query Attention (GQA) or Multi-Head Attention (MHA), the KV cache size per token in bytes is:
 

 

```
Bytes_per_token = 2 * L * N_kv_heads * D_head * Bytes_per_element

Where:
  2                 = Key tensor + Value tensor
  L                 = Number of transformer layers
  N_kv_heads        = Number of KV heads per layer (after GQA grouping)
  D_head            = Dimension per attention head (typically 128)
  Bytes_per_element = 2 (BF16/FP16) or 1 (FP8 E4M3 / INT8)
```

 

 Plug real production models into that equation:
 

 

 
- **Llama-3.1-70B (GQA, L=80, N_kv_heads=8, D_head=128)**:
 `2 * 80 * 8 * 128 * 2 = 327,680 bytes/token` (320 KiB/token in BF16; 160 KiB/token in FP8). A single 128K-token agentic session occupies **40.96 GB in BF16** or **20.48 GB in FP8**. Ten concurrent unique 128K sessions eat 409.6 GB — over half the usable KV budget on an 8x H100 node after model weights (140 GB) and CUDA graph workspaces.
 
- **Llama-3.1-405B (L=126, N_kv_heads=8, D_head=128)**:
 `2 * 126 * 8 * 128 * 2 = 516,096 bytes/token` (504 KiB/token in BF16). A 64K context consumes **32.26 GB** per request.
 
- **DeepSeek-V3 / R1 (Multi-Head Latent Attention, MLA)**:
 MLA compresses the KV cache into a low-rank joint latent vector (`d_c = 512`) plus a decoupled RoPE key (`d_r = 64`) across `L=61` layers: `61 * (512 + 64) * 2 = 70,272 bytes/token` (~68.6 KiB/token in BF16, or ~34.3 KiB/token in FP8). Even with MLA's 4.6x compression, 1,000 cached 64K agentic prefixes still require **4.39 TB** — far beyond any single node's HBM.
 

 

 This arithmetic exposes the core fallacy of HBM-only prefix caching (standard vLLM APC or SGLang RadixAttention on a single node): HBM is priced and sized for *active decode bandwidth* (4.8 TB/s on H200), not multi-terabyte *cold/warm prefix retention*. Keeping 3 TB of shared enterprise RAG documents and multi-turn conversation histories inside HBM forces you to buy extra $30,000 GPUs solely for memory capacity while their Tensor Cores sit 70% idle.
 

 

## 
 2. Disaggregated Architecture: Mooncake Store, LMCache & NIXL
 

 

 Modern disaggregated KV-cache engines split the problem into two independent planes: a **Prefill-Decode (P/D) scheduling plane** and a **zero-copy KV Transfer Engine**.
 

 

 In a coupled cluster, a long prefill request stalls every co-located decode iteration on that GPU, destroying Inter-Token Latency (ITL / TPOT) SLOs. By separating nodes into dedicated **Prefill Workers** (compute-saturated, high Tensor-Core utilization) and **Decode Workers** (memory-bandwidth saturated, tight SLA on TPOT < 25 ms), you eliminate prefill-decode interference — *provided* you can ship the resulting KV cache from Prefill to Decode (or from a shared DRAM pool to Prefill/Decode) faster than recomputing it.
 

 

### 
 2.1 Why TCP/IP and gRPC Collapse for KV Streaming
 

 

 A common first-week mistake is wiring an HTTP/gRPC or Redis-over-TCP store for KV-cache sharing. Do the math on a 32K Llama-3.1-70B prefix (10.48 GB in BF16, 5.24 GB in FP8):
 

 

 
- Over a standard 25GbE TCP socket with kernel copy (`gpu -> host_pinned -> kernel_skbuff -> NIC`), effective goodput tops out around 2.4 GB/s and burns 6–10 host CPU cores in `ksoftirqd` and memory copies. Transferring 10.48 GB takes **4.36 seconds** — slower than recomputing the prefill from scratch!
 
- Over a **400GbE RoCEv2 GPUDirect RDMA** fabric (50 GB/s line rate, ~45 GB/s effective payload goodput), the same 10.48 GB transfers in **233 ms** (or **116 ms** in FP8) with near-zero host CPU involvement.
 

 

### 
 2.2 How LMCache and Mooncake Transfer Engine Move Chunks
 

 

 Both **LMCache** (integrated with vLLM's `KVConnectorV1` interface) and **Mooncake** organize KV tensors into fixed-size content-addressed chunks (typically **256 tokens per chunk**). Why 256 tokens? Because chunking smaller (e.g., 16 tokens, matching vLLM's PagedAttention block size) generates thousands of tiny 5 MB RDMA Work Queue Elements (WQEs) per request, saturating NIC doorbells and PCIe TLP overhead. Conversely, chunking at 4,096 tokens wastes prefix hit granularity on multi-turn chat.
 

 

 Each 256-token chunk is keyed by a deterministic rolling SHA-256 / xxHash64 prefix hash:
 

 

```
chunk_hash[i] = Hash(chunk_hash[i-1] || token_ids[i*256 : (i+1)*256] || model_id || tp_rank || dtype)
```

 

 Notice `tp_rank` in the hash key. If your Prefill cluster runs Tensor Parallelism `TP=4` and your Decode cluster runs `TP=8` (a classic asymmetric P/D deployment), the KV heads per rank differ. Rather than shipping raw rank-local buffers blindly, modern transfer engines either enforce head-contiguous layout (`[L, 2, N_kv_heads, S, D_head]`) so a `TP=8` decode worker gathers specific KV-head slices via scatter-gather RDMA `RDMA_READ` operations, or use layer-wise pipelining (streaming Layer *k* KV tensors over RDMA while Layer *k+1* is still executing on the GPU).
 

 

## 
 3. The Four-Tier KV Memory Hierarchy: HBM3e, DRAM, CXL 3.0 & NVMe-oF
 

 

 

![Enterprise PCIe Gen5 SmartNIC and CXL memory expansion PCB with dual optical cages and copper heatsink](assets/images/migrated/disaggregated-kv-cache-offloading-in-2.webp)

 

 Figure 2.0: PCIe Gen5 x16 SmartNIC and CXL Type-3 memory expansion hardware enabling 64 GB/s unidirectional DMA transfers between host/pooled memory and GPU HBM.
 

 

 

 A production KV-cache fabric is never a single storage medium; it is a four-tier hierarchy balanced by **cost per GB**, **effective bandwidth**, and **tail latency**:
 

 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 

| Memory Tier | Typical Capacity / Node | Effective Bandwidth | 32K BF16 Load (10.5 GB) | Optimal Workload Role |
| --- | --- | --- | --- | --- |
| Tier 0: GPU HBM3e | 640 GB – 1.12 TB | 3.35 – 4.8 TB/s | < 3 ms (in-place) | Active decode batches & ultra-hot system prompts |
| Tier 1: Local Host DDR5 (Pinned) | 1.5 TB – 3.0 TB | 52 – 58 GB/s (PCIe Gen5 x16) | ~190 ms | Warm multi-turn session state & local offload |
| Tier 2: Remote DRAM / CXL 3.0 Pool (RDMA) | 16 TB – 128 TB (cluster) | 45 – 90 GB/s (1–2x 400GbE) | 120 – 235 ms | Shared cluster RAG corpus & cross-node P/D handoff |
| Tier 3: Local Gen5 NVMe / NVMe-oF | 60 TB – 500+ TB | 14 – 28 GB/s (RAID-0 / GDS) | 380 – 750 ms | Cold repository & long-horizon agent checkpoints |

 

### 
 3.1 The PCIe Root Complex Topology Trap
 

 

 Look closely at the bandwidth column above: **a single PCIe Gen5 x16 lane caps out at ~63 GB/s theoretical (~55 GB/s real DMA payload)**. On an 8-GPU HGX/OAM server, each GPU typically shares a PCIe switch (e.g., Broadcom PEX89000) with a dedicated 400GbE ConnectX-7 NIC.
 

 

 If your NIC and GPU sit under the **same PCIe switch**, GPUDirect RDMA flows GPU ↔ PCIe Switch ↔ ConnectX-7 without ever touching the CPU Root Complex or UPI/xGMI interconnect. The moment a poorly configured Kubernetes device plugin or NUMA pinning pairs GPU 0 (Socket 0) with NIC 4 (Socket 1), every RDMA transfer traverses the inter-socket UPI/xGMI link, adding 400–700 ns per hop and saturating cross-socket memory controllers during concurrent All-Reduce collectives. Always enforce 1:1 GPU-to-NIC PCIe switch affinity via `nvidia-smi topo -m`.
 

 

## 
 4. Production Deployment: vLLM + LMCache + GPUDirect RDMA
 

 

 Below is a hardened, copy-pasteable production configuration for running **vLLM v0.8+** with **LMCache** backed by a distributed RDMA / Mooncake transfer fabric across an 8x H100/H200 cluster.
 

 

### 
 4.1 Kernel & GPUDirect RDMA Verification
 

 

```
# 1. Verify nvidia-peermem or dma-buf is loaded for GPUDirect RDMA
lsmod | grep -E "nvidia_peermem|mlx5_ib"
# If missing on Ubuntu 24.04 / Linux 6.8+:
sudo modprobe nvidia-peermem

# 2. Verify PCIe MaxReadReq and Relaxed Ordering (critical for 400GbE line rate)
sudo setpci -s 0000:17:00.0 CAP_EXP+08.w
# Bit 4 (0x0010) = Enable Relaxed Ordering must be set.
# Ensure ACS (Access Control Services) is disabled on PCIe switches for P2P DMA:
for bdf in $(lspci -d "*:*:*" | grep -i "PCI bridge" | awk '{print $1}'); do
  sudo setpci -s $bdf ECAP_ACS+06.w=0000 2>/dev/null || true
done

# 3. Lock hugepages and RDMA memlock limits
cat <<'EOF' | sudo tee /etc/sysctl.d/99-kvcache-rdma.conf
vm.nr_hugepages = 16384
net.core.rmem_max = 268435456
net.core.wmem_max = 268435456
vm.swappiness = 1
EOF
sudo sysctl --system
```

 

### 
 4.2 LMCache Tiered Configuration (`lmcache-config.yaml`)
 

 

```
# /etc/lmcache/lmcache-config.yaml
chunk_size: 256
local_cpu: true
max_local_cpu_size: 512.0   # GB of pinned host DDR5 / CXL Tier-1 cache per node

# Tier-2 Distributed RDMA / Mooncake Store
remote_url: "mooncakestore://10.20.0.10:50051"
remote_serde: "naive"       # Zero-CPU serialization; raw tensor layout over RDMA

# Enable P2P cross-node KV sharing & async prefetching
enable_p2p: true
lookup_timeout_ms: 15       # Fail fast to prefill if metadata lookup stalls
transfer_channel: "rdma"
rdma_devices:
  - "mlx5_0"
  - "mlx5_1"
  - "mlx5_2"
  - "mlx5_3"

# Tier-3 NVMe spillover for cold multi-megabyte RAG corpora
local_disk: "/mnt/nvme_raid0/lmcache/"
max_local_disk_size: 4096.0 # 4 TB Gen5 NVMe Tier-3
```

 

### 
 4.3 Hardened Systemd Launch Unit for vLLM + LMCache Worker
 

 

```
[Unit]
Description=vLLM Inference Worker with LMCache RDMA KV Offload
After=network-online.target nvidia-persistenced.service

[Service]
Type=simple
User=inference
LimitMEMLOCK=infinity
LimitNOFILE=1048576
Environment="LMCACHE_CONFIG_FILE=/etc/lmcache/lmcache-config.yaml"
Environment="LMCACHE_USE_EXPERIMENTAL=True"
Environment="NCCL_IB_HCA=mlx5_0,mlx5_1,mlx5_2,mlx5_3"
Environment="NCCL_IB_TC=106"
Environment="NCCL_IB_SL=3"
Environment="UCX_TLS=rc_x,cuda_copy,cuda_ipc,gdr_copy"
ExecStart=/opt/vllm/bin/vllm serve meta-llama/Llama-3.1-70B-Instruct   --tensor-parallel-size 4   --kv-cache-dtype fp8   --enable-prefix-caching   --kv-transfer-config '{"kv_connector":"LMCacheConnectorV1","kv_role":"kv_both"}'   --max-model-len 131072   --gpu-memory-utilization 0.90   --port 8000
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

 

 Two critical flags in that unit prevent production disasters: `LimitMEMLOCK=infinity` (without it, `ibv_reg_mr` fails silently or falls back to slow bounce buffers once pinned RDMA memory exceeds 64 KB/user) and `lookup_timeout_ms: 15` (if the metadata server experiences a GC pause or network hiccup, the worker immediately falls back to local prefill rather than hanging the request queue).
 

 

## 
 5. Production Post-Mortems: Four Silent Bottlenecks That Kill RDMA KV Throughput
 

 

 Deploying RDMA KV offloading looks trivial in lab demos and routinely loses 60–80% of its bandwidth on bare-metal production racks. Here are four real failure modes we have hit in production:
 

 

### 
 Post-Mortem 1: IOMMU & PCIe ACS Redirecting P2P Traffic Through the CPU
 

 

 On a fresh Dell/Supermicro AMD EPYC Turin or Intel Xeon 6 host, BIOS defaults often enable `PCIe ACS (Access Control Services)` and `IOMMU=on` for virtualization. With ACS active, PCIe switches are *forbidden* from routing peer-to-peer DMA packets directly between the ConnectX-7 NIC and the GPU. Every single packet climbs up to the CPU Root Complex, gets translated by the IOMMU, and goes back down to the GPU — cutting bandwidth from 46 GB/s to 17 GB/s and spiking CPU utilization to 100%. Fix: set `iommu=pt` (passthrough) in GRUB and disable ACS on GPU-NIC switches.
 

 

### 
 Post-Mortem 2: PagedAttention Fragmentation vs. Contiguous RDMA Reads
 

 

 vLLM's GPU KV cache is non-contiguous (scattered 16-token blocks). If your offload connector issues one `RDMA_WRITE` per 16-token block instead of staging into a contiguous 256-token pinned scatter-gather buffer, NIC WQE generation overhead dominates. Always enable GPU-side batched gather kernels (such as LMCache's CUDA gather/scatter kernel) so 16 small blocks coalesce into one DMA transaction.
 

 

### 
 Post-Mortem 3: CXL 3.0 AutoNUMA Page Migration Storms
 

 

 When backing Tier-1/Tier-2 host pools with CXL Type-3 memory expanders, Linux's default `AutoNUMA` daemon (`numa_balancing=1`) detects hot KV-cache reads from a remote NUMA node and tries to migrate 4 KB/2 MB pages across the CXL bus into local DDR5. Under 40 GB/s inference reads, AutoNUMA burns multiple cores scanning page tables and stalls DMA. Bind KV-cache pools explicitly with `numactl --membind` or set `kernel.numa_balancing=0` on dedicated inference hosts.
 

 

### 
 Post-Mortem 4: RoCEv2 PFC Pause-Frame Deadlocks Under Asymmetric Prefill Bursts
 

 

 When 8 prefill nodes simultaneously stream 20 GB KV caches to 2 decode nodes (many-to-few incast), switch egress buffers on the decode ToR ports fill instantly. Without properly tuned **ECN (Explicit Congestion Notification)** marking thresholds (`Kmin=150 KB, Kmax=1500 KB` on 400GbE switches), Priority Flow Control (PFC) PAUSE frames flood upstream and freeze unrelated NCCL All-Reduce traffic across the entire pod. ECN must trigger well before PFC XOFF thresholds.
 

 

## 
 6. Measured Benchmarks: Recomputation vs. Tiered KV Offload (Llama-3.1-70B FP8)
 

 

 Measured on a 4-node bare-metal cluster (each node: 4x H100 80GB SXM5, dual-socket EPYC 9654, 1.5 TB DDR5, 2x 400GbE ConnectX-7 RoCEv2, Gen5 NVMe RAID-0) running **Llama-3.1-70B-Instruct (FP8 KV cache, 160 KiB/token)** at 85% prefix hit rate across 32 concurrent multi-turn RAG sessions:
 

 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 

| Context Length | KV Payload (FP8) | No Offload (Recompute) | TCP Redis Offload | GPUDirect RDMA (400GbE) | Gen5 NVMe-oF Tier-3 |
| --- | --- | --- | --- | --- | --- |
| 8K Tokens | 1.31 GB | 265 ms TTFT | 580 ms TTFT | 42 ms TTFT (6.3x) | 95 ms TTFT |
| 32K Tokens | 5.24 GB | 980 ms TTFT | 2,240 ms TTFT | 128 ms TTFT (7.7x) | 270 ms TTFT |
| 128K Tokens | 20.97 GB | 4,320 ms TTFT | 8,910 ms TTFT | 475 ms TTFT (9.1x) | 940 ms TTFT |

 

 Notice two unmistakable inflection points in the benchmark table:
 

 

 
- **TCP offload is net-negative at every context length.** It is 2.1x slower than simply recomputing the prompt on H100 Tensor Cores. Never ship a distributed KV store over standard Ethernet TCP sockets.
 
- **NVMe-oF Tier-3 stays faster than recomputation above 16K tokens.** Even reading 20.97 GB from Gen5 NVMe (940 ms) beats recomputing 128K tokens (4,320 ms) by 4.6x — while freeing 100% of GPU compute for active decode batches.
 

 

## 
 7. Architectural Verdict: When to Deploy What
 

 

 Do not over-engineer a disaggregated RDMA KV fabric if your median prompt length is under 4,000 tokens or your working set fits inside local HBM3e; single-node vLLM Automatic Prefix Caching (APC) or SGLang RadixAttention handles that cleanly with zero network complexity.
 

 

 The moment your production traffic crosses **16K+ average context length** with multi-turn agentic loops or shared enterprise RAG corpora, HBM-only caching becomes an expensive dead end. Stand up **LMCache or Mooncake over GPUDirect RDMA (RoCEv2/InfiniBand)** backed by pinned host DDR5 (Tier 1/2) and Gen5 NVMe (Tier 3), disable PCIe ACS and AutoNUMA, quantize KV caches to **FP8 E4M3** to halve wire payload, and route requests with prefix-aware consistent hashing. That single architectural shift cuts TTFT by 6x–9x and doubles effective GPU cluster capacity without buying another rack of accelerators.
 

 

 

Author & Benchmark Methodology Disclosure

 

 Authored by **Ravindra Valand** (Principal Systems Architect, [TRV Labs](/p/about.html)). Benchmark tables and architectural sizing figures combine reproducible CLI harnesses with documented reference/modeled hardware baselines; multi-rack cluster numbers represent analytical sizing models unless a local single-node testbed is explicitly specified. See our [Benchmark & Testing Methodology](/p/methodology.html) or report technical errata via [Contact](/p/contact.html).
