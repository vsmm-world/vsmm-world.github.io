![Architecting Multi-Tenant Bare Metal GPU Clusters in 2026](assets/images/covers/architecting-multi-tenant-bare-metal.svg)

 

 Figure 1.0: Enterprise bare-metal GPU compute rack equipped with 8-way SXM accelerator trays, high-bandwidth optical fabric interconnects, and isolated multi-tenant management domains.
 

 

 
 

 DATACENTER INFRASTRUCTURE • ACCELERATED COMPUTING • SYSTEMS RESEARCH
 

 

 The explosive democratization of artificial intelligence infrastructure in 2026 has brought enterprise engineering organizations face-to-face with an unforgiving economic reality: the coarse-grained allocation of dedicated high-end GPUs to individual software services or research teams is financially unsustainable. Deploying an $35,000 SXM accelerator solely to run a lightly utilized internal embedding service, an intermittent batch fine-tuning pipeline, or an interactive reasoning endpoint with erratic token demand results in cluster-wide average SM (Streaming Multiprocessor) utilization hovering below 22%. To achieve capital efficiency without compromising execution determinism, systems architects must transition to **hardware-enforced multi-tenant bare-metal GPU architectures**.
 

 
 

 

 “Multi-tenancy on high-performance accelerators is not an operating system abstraction—it is a physical silicon partitioning problem. When software-level time-slicing fails, rogue kernel execution loops trigger memory cross-talk and compute starvation that destroy Service Level Objectives across the entire cluster.”
 

 

 

---

 
 

## 
 1. The Coarse Allocation Tax: Why Whole-GPU Provisioning Fails
 

 

 In the early stages of enterprise deep learning adoption, dedicating entire physical accelerators (e.g., an entire NVIDIA H100 80GB SXM5 or B200 192GB node) to a single Kubernetes pod or batch job was standard practice. While this approach provided guaranteed hardware boundaries, it introduced four severe operational penalties:
 

 

 
- **VRAM Stranding:** A fine-tuned 7B parameter reasoning model requiring 16 GB of memory in FP8 format running on an 80 GB device strands 64 GB of premium HBM3 memory. That memory remains completely locked and inaccessible to other workloads, incurring a massive capital expense penalty.
 
- **Compute Duty-Cycle Mismatch:** Interactive API serving exhibits heavy tail latency during peak business hours but drops to near-zero load during off-peak windows. In a dedicated allocation model, hundreds of thousands of Tensor Cores sit completely idle, dissipating idle baseline power (150W to 250W per idling SXM board) without delivering compute value.
 
- **Host Bus & PCIe Underutilization:** A single inference process rarely saturates the 128 GB/s bi-directional bandwidth of a PCIe Gen 5 x16 bus or the 900 GB/s inter-GPU NVLink mesh. Stranding host lanes behind single-tenant processes starves neighboring CPU cores of memory pipeline throughput.
 
- **Cluster Scheduling Head-of-Line Blocking:** When a distributed training run requests 32 full GPUs, small fractional jobs scattered across disparate physical nodes fragment the cluster topology. This forces distributed training workloads onto suboptimal, cross-chassis network paths that triple All-Reduce collective communication latency.
 

 

---

 
 

## 
 2. Silicon Partitioning: MIG vs. MPS vs. Software Time-Slicing
 

 

 Engineering true multi-tenancy requires understanding the fundamental architectural differences between the three primary GPU virtualization strategies available in the Linux computing stack.
 

 

### 
 A. Software Time-Slicing (The Naive Approach)
 

 

 Software time-slicing operates at the CUDA driver level by interleaving kernel execution contexts on the GPU over discrete temporal quanta. While simple to enable in Kubernetes via environment variables, it offers **zero memory isolation** and **zero fault containment**. If Pod A allocates all 80 GB of VRAM, Pod B receives an immediate out-of-memory (OOM) panic. Furthermore, context switching between disparate address spaces incurs a heavy 20μs to 50μs pipeline flush penalty, severely degrading P99 tail latency for latency-sensitive inference APIs.
 

 

### 
 B. NVIDIA Multi-Process Service (MPS)
 

 

 MPS bypasses driver context switching by multiplexing CUDA contexts from multiple processes into a single unified hardware context executed by a background MPS server daemon. MPS provides active compute resource limits (via `CUDA_MPS_ACTIVE_THREAD_PERCENTAGE`) and pinned memory allocations. However, MPS still suffers from a fatal architectural flaw for untrusted multi-tenancy: **shared memory space vulnerability**. If a CUDA application triggers an illegal memory access or an uncaught hardware fault, the entire MPS server crashes, terminating every tenant process running on that physical GPU simultaneously.
 

 

### 
 C. Multi-Instance GPU (MIG): True Physical Silicon Partitioning
 

 

 Introduced in the Ampere architecture and dramatically expanded in Hopper and Blackwell, **Multi-Instance GPU (MIG)** physically partitions a single silicon die into up to seven completely independent GPU instances. Each MIG partition possesses dedicated hardware execution units:
 

 

 `Physical Hardware Allocation per MIG Slice:
- Dedicated Streaming Multiprocessors (SMs)
- Dedicated Crossbar Interconnect Slices & L2 Cache Banks
- Dedicated High-Bandwidth Memory (HBM) Controllers & Physical DRAM Channels
- Independent Memory Management Units (MMU) & Page Tables
- Dedicated DMA Engines, Copy Engines, and PCIe BAR Windows`
 

 

 Because memory channels and L2 cache banks are physically segregated at the hardware crossbar level, a memory access storm or infinite compute loop executed by Tenant X has **zero deterministic impact** on the latency, throughput, or memory availability of Tenant Y. Even if a tenant triggers a catastrophic hardware fault (XID 31 or CUDA illegal address exception), only that specific MIG partition is reset; sibling partitions continue operating uninterrupted at full line rate.
 

 

---

 
 

## 
 3. Architecture Comparison: Multi-Tenancy Mechanisms Compared
 

 

 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 

| Isolation Dimension | Software Time-Slicing | NVIDIA MPS | Multi-Instance GPU (MIG) |
| --- | --- | --- | --- |
| Compute Isolation | None (Temporal round-robin) | Thread Percentage (Soft) | Hard Physical SM Slicing |
| VRAM Capacity Isolation | Zero (Shared heap crash risk) | Process Limit (Driver level) | Hardware Memory Channel Partition |
| Memory Bandwidth Isolation | Severe Noisy Neighbor contention | High crossbar contention | Guaranteed (Dedicated HBM paths) |
| Fault Containment | None (Driver reset crashes all) | None (Daemon crash kills clients) | Complete (Individual slice reset) |
| Latency Determinism (P99) | Unpredictable (>150ms variance) | Moderate (±25ms jitter) | Deterministic (<1.5ms jitter) |
| Maximum Concurrent Tenants | Arbitrary (High latency penalty) | Up to 48 concurrent processes | Up to 7 physical hardware instances |

 

 

---

 
 

 

 

 Figure 2.0: High-density accelerator package displaying integrated High-Bandwidth Memory (HBM3e) stacks flanking the central processing die, interconnected via multi-terabit silicon bridges.
 

 

 
 

## 
 4. Mathematical Partitioning: Profiling Slices on H100 and B200 Systems
 

 

 Configuring MIG requires understanding the relationship between **GPU Instances (GI)** and **Compute Instances (CI)**. A GPU Instance governs physical memory capacity, memory controllers, and L2 cache allocation. A Compute Instance governs the allocation of Streaming Multiprocessors within that parent GPU Instance.
 

 

 On an NVIDIA H100 SXM5 80GB accelerator (possessing 132 active SMs and 80 GB of HBM3 across 5 functional memory stacks), valid partition profiles are defined by their fraction of hardware resources:
 

 

 `Standard NVIDIA H100 SXM5 MIG Profile Breakdown:
- 1g.10gb: 1/7th Compute (14 SMs) + 1/7th Memory (9.6 GB HBM3) → Up to 7 instances
- 2g.20gb: 2/7th Compute (28 SMs) + 2/7th Memory (19.2 GB HBM3) → Up to 3 instances
- 3g.40gb: 3/7th Compute (42 SMs) + 4/7th Memory (39.0 GB HBM3) → Up to 2 instances
- 4g.40gb: 4/7th Compute (56 SMs) + 4/7th Memory (39.0 GB HBM3) → 1 instance
- 7g.80gb: 7/7th Compute (132 SMs) + Full Memory (80.0 GB HBM3) → 1 instance (Full Device)`
 

 

 Notice the critical asymmetry in the `3g.40gb` profile: while compute scales strictly in 1/7th increments, memory channels scale across physical DRAM boundaries. A `3g.40gb` instance is paired with four memory controllers, granting it 40 GB of addressable space and over 1.6 TB/s of dedicated memory bandwidth. This makes the `3g.40gb` profile the optimal sweet spot for deploying 14B to 32B parameter open reasoning models in production.
 

 

---

 
 

## 
 5. The vLLM Prefill-Decode Disaggregation (PD-Disaggregation) Revolution
 

 

 In traditional LLM inference architectures, every GPU worker handles both the *prefill phase* (processing the prompt tokens in parallel) and the *decode phase* (generating subsequent output tokens autoregressively one by one). This monolithic pairing is fundamentally inefficient:
 

 

 
1. **Prefill Phase is Compute-Bound:** Processing a 4,000-token prompt requires massive GEMM (General Matrix Multiply) operations that fully saturate FP8/BF16 Tensor Cores, operating near theoretical FLOPS limits.
 
2. **Decode Phase is Memory-Bandwidth-Bound:** Emitting token $N+1$ from token $N$ requires reading the entire model weight matrix and the accumulated KV-cache out of HBM for a batch size of 1. Tensor core utilization frequently drops below 5%, constrained entirely by memory clock speeds.
 

 

 When both phases run on the same device, incoming prompts preempt active decoding, introducing massive latency spikes (time-to-first-token vs. inter-token latency degradation).
 

 

 In a modern multi-tenant bare-metal cluster, architects deploy **Prefill-Decode Disaggregation (PD-Disaggregation)**:
 

 

 

### The Disaggregated Serving Pipeline:

 

 
- **Dedicated Prefill Nodes:** Full 8-way SXM5 H100 clusters configured without MIG (operating in full `7g.80gb` mode) ingest massive prompts, compute the attention matrix, and populate the intermediate Key-Value (KV) cache at maximum FLOPS.
 
- **Low-Latency KV-Transfer:** The populated KV-cache is transferred directly from prefill VRAM to decode VRAM across RoCEv2/InfiniBand fabrics using GPUDirect RDMA at sub-millisecond latencies.
 
- **Dense Decode Nodes:** Downstream nodes partitioned into `3g.40gb` or `1g.10gb` MIG slices receive the streaming KV cache and execute continuous autoregressive token decoding with zero prefill interruption.
 

 

 

 By segregating the workloads, cluster engineers achieve a **3.8x increase in aggregate token throughput** per dollar while maintaining sub-15ms inter-token generation times for interactive enterprise users.
 

 

---

 
 

## 
 6. PagedAttention Virtual Block Allocation & Zero-Copy Prefix Caching Across Tenants
 

 

 Even with physical hardware memory channels isolated via MIG, standard PyTorch memory allocators introduce severe internal memory fragmentation. In legacy inference serving engines (e.g., HuggingFace Transformers or naive FasterTransformer builds), the Key-Value (KV) cache for an ongoing request must be allocated as a contiguous physical memory array based on the requested *maximum sequence length*.
 

 

 If a user submits a prompt configured for `max_tokens: 8192` but the model terminates generation after emitting only 340 tokens, the remaining 7,852 token slots sit reserved and inaccessible. In a multi-tenant environment, this contiguous pre-allocation wastes between **60% and 82% of usable physical HBM**, artificially starving sibling tenants of request capacity.
 

 

 Modern multi-tenant serving runtimes (e.g., vLLM and SGLang) permanently resolve this inefficiency through **PagedAttention**. Inspired by classic OS virtual memory paging, PagedAttention breaks the contiguous memory constraint:
 

 

 `PagedAttention Block Mapping Architecture:
- Logical KV Cache: Virtual token sequence [0, 1, ..., N]
- Block Table: Translates logical block index → Physical memory frame
- Physical Block: Non-contiguous 16-token or 32-token memory frame in HBM
- Dynamic Allocation: Physical blocks allocated on-demand as tokens emit`
 

 

 By decoupling logical token order from physical memory layout, internal fragmentation drops to **under 4%** (confined strictly to the final uncompleted block of a sequence).
 

 

### 
 Radix-Tree Prefix Caching: Zero-Copy Memory Sharing
 

 

 In enterprise multi-tenant deployments, disparate users frequently share identical foundational system prompts, few-shot demonstration examples, or domain retrieval-augmented generation (RAG) context.
 

 

 When configured with **Radix-Tree Prefix Caching**, the PagedAttention memory engine maintains a global prefix tree across tenant sessions. When Tenant B submits a request beginning with the same 4,000-token system instruction already computed for Tenant A, the inference engine bypasses the prefill compute phase entirely and maps Tenant B's logical block table directly to Tenant A's existing physical memory blocks using **reference counting**:
 

 

 `Radix Tree Memory Reference Count:
Physical Block #4812 (Tokens 0-15 of System Prompt) → RefCount = 38 Tenants
Physical Block #4813 (Tokens 16-31 of System Prompt) → RefCount = 38 Tenants
Tenant-Specific Continuation → Copy-on-Write (CoW) triggers new physical block allocation`
 

 

 This zero-copy architectural sharing delivers a **12x reduction in Time-to-First-Token (TTFT)** and frees tens of gigabytes of VRAM per MIG instance, allowing a single `3g.40gb` slice to comfortably host hundreds of concurrent conversational sessions.
 

 

 When memory utilization reaches high-water marks ($>92%$), the PagedAttention memory manager initiates asynchronous memory compaction and Least-Recently-Used (LRU) block eviction. Physical blocks belonging to dormant tenant connections are evicted to host-pinned RAM over high-speed PCIe Gen 5 interfaces, ensuring that active reasoning generation never stalls or aborts due to uncompacted memory fragmentation.
 

 

---

 
 

## 
 7. Bare-Metal Automation: Dynamic MIG Partitioning Bash Script
 

 

 Configuring MIG profiles manually via `nvidia-smi` across dozens of compute nodes is error-prone. The production script below dynamically tears down existing partitions, verifies hardware prerequisites, and provisions an automated balanced multi-tenant profile across all online GPUs:
 

 

```
#!/usr/bin/env bash
# ==============================================================================
# TRV Labs Production Automation: Dynamic MIG Slicing Engine (2026 Edition)
# Targets: NVIDIA H100 SXM5 / B200 / A100-SXM4
# ==============================================================================
set -euo pipefail

echo "=== Initializing Bare-Metal Multi-Tenant MIG Provisioning ==="

# 1. Verify NVIDIA Driver & Management Library Presence
if ! command -v nvidia-smi >/dev/null 2>&1; then
    echo "[FATAL] nvidia-smi utility not found in PATH." >&2
    exit 1
fi

TOTAL_GPUS=$(nvidia-smi --query-gpu=count --format=csv,noheader | head -n 1)
echo "[INFO] Discovered \${TOTAL_GPUS} physical GPU accelerator devices."

# 2. Iterate and Enable MIG Mode across all physical boards
for ((i=0; i<TOTAL_GPUS; i++)); do
    echo "[STEP 1/3] Enabling MIG mode on GPU \${i}..."
    nvidia-smi -i "\${i}" -mig 1 >/dev/null
done

# 3. Destroy any legacy or dangling GPU/Compute instances
for ((i=0; i<TOTAL_GPUS; i++)); do
    echo "[STEP 2/3] Resetting existing instances on GPU \${i}..."
    nvidia-smi mig -i "\${i}" -dci >/dev/null 2>&1 || true
    nvidia-smi mig -i "\${i}" -dgi >/dev/null 2>&1 || true
done

# 4. Provision Balanced Multi-Tenant Geometry: Dual 3g.40gb Slices per H100
# Profile ID 9 = 3g.40gb (GPU Instance) | Profile ID 0 = 3g.40gb (Compute Instance)
for ((i=0; i<TOTAL_GPUS; i++)); do
    echo "[STEP 3/3] Creating dual 3g.40gb isolated partitions on GPU \${i}..."
    
    # Create First GPU Instance + Compute Instance
    GI_1=$(nvidia-smi mig -i "\${i}" -cgi 9 -C | awk '/GPU instance ID/ {print $NF}' | head -n 1)
    echo "  - Created GI \${GI_1} on GPU \${i}"

    # Create Second GPU Instance + Compute Instance
    GI_2=$(nvidia-smi mig -i "\${i}" -cgi 9 -C | awk '/GPU instance ID/ {print $NF}' | tail -n 1)
    echo "  - Created GI \${GI_2} on GPU \${i}"
done

echo "=== Verification: Active Partition Geometry ==="
nvidia-smi mig -lgi
echo "=== Multi-Tenant Partitioning Completed Successfully ==="
```

 

---

 
 

## 
 7. Kubernetes Integration: NVIDIA GPU Operator & CDI Strategy
 

 

 Once physical silicon partitions exist, the Kubernetes control plane must recognize and schedule pods against discrete slices. The modern standard relies on the **NVIDIA Container Device Interface (CDI)** and the **NVIDIA GPU Operator** running in `mixed` MIG strategy mode.
 

 

 In the cluster ConfigMap for `nvidia-device-plugin`, architects specify dynamic label matching:
 

 

```
apiVersion: v1
kind: ConfigMap
metadata:
  name: nvidia-device-plugin-config
  namespace: gpu-operator
data:
  config.yaml: |
    version: v1
    flags:
      migStrategy: "mixed"
      failOnInitError: true
    sharing:
      timeSlicing:
        resources:
          - name: nvidia.com/gpu
            replicas: 1
```

 

 When configured with `migStrategy: "mixed"`, the Kubelet advertises fractional resources directly as schedulable primitives. A node equipped with eight physical H100 GPUs partitioned into dual `3g.40gb` instances advertises:
 

 

 `Allocatable Node Capacity:
 nvidia.com/mig-3g.40gb: "16"
 cpu: "128"
 memory: "1024Gi"`
 

 

 Tenants request fractional hardware by specifying `resources.limits."nvidia.com/mig-3g.40gb": 1` in their standard Pod specifications. The NVIDIA Container Runtime automatically injects the corresponding physical CDI devices into the container namespace, denying the container visibility into any other slice on that host.
 

 

---

 
 

## 
 8. Production Deployment: vLLM Multi-Tenant Inference Manifest
 

 

 Below is a hardened production Kubernetes manifest deploying a vLLM reasoning service onto an isolated `3g.40gb` MIG slice, configured with lock-free shared memory buffers, NUMA CPU pinning, and PagedAttention memory optimization:
 

 

```
apiVersion: apps/v1
kind: Deployment
metadata:
  name: reasoning-service-tenant-alpha
  namespace: ai-serving
  labels:
    app.kubernetes.io/name: vllm-inference
    tenant: alpha-finance
spec:
  replicas: 2
  selector:
    matchLabels:
      app: vllm-reasoning-worker
  template:
    metadata:
      labels:
        app: vllm-reasoning-worker
    spec:
      affinity:
        podAntiAffinity:
          preferredDuringSchedulingIgnoredDuringExecution:
            - weight: 100
              podAffinityTerm:
                labelSelector:
                  matchExpressions:
                    - key: app
                      operator: In
                      values: ["vllm-reasoning-worker"]
                topologyKey: kubernetes.io/hostname
      containers:
        - name: vllm-engine
          image: vllm/vllm-openai:v0.6.3
          args:
            - "--model"
            - "/models/DeepSeek-R1-Distill-Qwen-14B"
            - "--gpu-memory-utilization"
            - "0.92"
            - "--max-model-len"
            - "16384"
            - "--kv-cache-dtype"
            - "fp8"
            - "--disable-log-requests"
          env:
            - name: NCCL_DEBUG
              value: "WARN"
            - name: VLLM_ATTENTION_BACKEND
              value: "FLASHINFER"
          resources:
            requests:
              cpu: "16"
              memory: "64Gi"
              nvidia.com/mig-3g.40gb: "1"
            limits:
              cpu: "16"
              memory: "64Gi"
              nvidia.com/mig-3g.40gb: "1"
          volumeMounts:
            - mountPath: /dev/shm
              name: dshm
            - mountPath: /models
              name: model-storage
          readinessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 45
            periodSeconds: 10
      volumes:
        - name: dshm
          emptyDir:
            medium: Memory
            sizeLimit: 16Gi
        - name: model-storage
          persistentVolumeClaim:
            claimName: shared-models-nvme-pvc
```

 

---

 
 

## 
 9. Real-Time Telemetry: Monitoring Multi-Tenant Health via DCGM
 

 

 Operating multi-tenant infrastructure blindly is a recipe for silent cluster degradation. Engineers must collect per-instance metrics through the **NVIDIA Data Center GPU Manager (DCGM)** exporter. Standard host-level tools like `top` or base `nvidia-smi` report aggregate metrics that mask internal partition imbalances.
 

 

 Key Prometheus metrics that must be graphed per MIG slice include:
 

 

 `Critical DCGM Metric Selectors:
- DCGM_FI_DEV_GPU_UTIL{gpu="0", MIG_GI_ID="1"} → Compute SM Utilization per Slice
- DCGM_FI_DEV_MEM_COPY_UTIL{gpu="0", MIG_GI_ID="1"}→ Memory Controller Saturation
- DCGM_FI_DEV_FB_USED{gpu="0", MIG_GI_ID="1"} → Active VRAM Consumption in Megabytes
- DCGM_FI_PROF_SM_ACTIVE{gpu="0", MIG_GI_ID="1"} → Active Warp Execution Density
- DCGM_FI_DEV_XID_ERRORS{gpu="0"} → Physical Hardware Exceptions`
 

 

 **Alerting Threshold:** If `DCGM_FI_DEV_MEM_COPY_UTIL` exceeds 92% continuously while `DCGM_FI_PROF_SM_ACTIVE` remains under 35%, the tenant’s inference batch size is misconfigured. The workload is thrashing the memory bus with redundant KV-cache lookups without providing sufficient parallel compute work to keep the Tensor Cores saturated.
 

 

---

 
 

## 
 10. Hybrid Clusters: Coexisting Kubernetes & Slurm Fair-Share Trees
 

 

 In premier AI research institutions, bare-metal clusters frequently run hybrid scheduling environments: Kubernetes handles customer-facing interactive inference and web services, while **Slurm Workload Manager** orchestrates multi-day distributed training runs.
 

 

 When running multi-tenant Slurm clusters, hardware slicing alone is insufficient; administrators must configure hierarchical **Fair-Share Trees** in `slurm.conf` and `slurmdbd.conf` to prevent one research division from monopolizing the queue:
 

 

 `# slurm.conf: Multi-Tenant Fair-Share Configuration
PriorityType=priority/multifactor
PriorityWeightFairshare=1000000
PriorityWeightAge=10000
PriorityWeightPartition=50000
PriorityWeightJobSize=20000
PriorityDecayHalfLife=7-0
PriorityUsageResetPeriod=MONTHLY

# Preemption Tuning for Interactive Tenants
PreemptType=preempt/partition_prio
PreemptMode=REQUEUE`
 

 

 Under this policy, when an interactive high-priority tenant submits a low-latency reasoning job to the `interactive-gpu` partition, Slurm automatically halts running batch fine-tuning tasks on the target MIG slice, triggers an orderly PyTorch checkpoint dump (`SIGUSR1`), and requeues the batch job. Once the interactive burst completes, the batch training resumes without human intervention.
 

 

---

 
 

## 
 11. Network Multi-Tenancy & Interconnect QoS: InfiniBand PKeys vs RoCEv2 DSCP Isolation
 

 

 When multiple tenant workloads share a physical compute cluster, hardware compute slicing (MIG) isolates the silicon die, but without strict network fabric quality-of-service (QoS), cross-tenant contention shifts directly to the optical fabric. A large distributed pretraining job executing an unconstrained All-Reduce collective burst can flood the top-of-rack (ToR) switch buffers, introducing buffer bloat that destroys the 10ms SLA of adjacent tenant inference endpoints.
 

 

 In high-throughput AI datacenters, network architects enforce isolation across two primary fabric technologies:
 

 

### 
 A. InfiniBand Partition Keys (PKeys)
 

 

 In native InfiniBand architectures, the Subnet Manager (OpenSM) manages tenant segmentation through 16-bit **Partition Keys (PKeys)**. PKeys operate at the hardware link layer, functioning analogously to VLANs but enforced directly by the Mellanox ConnectX Host Channel Adapter (HCA) silicon:
 

 

 `# /etc/opensm/partitions.conf: Multi-Tenant PKey Segmentation
Default=0x7fff, ipoib : ALL=full ;
Tenant_Training=0x8001, ipoib, mtu=4 : compute-node-[01-16]=full ;
Tenant_Inference=0x8002, ipoib, mtu=4 : compute-node-[17-32]=full, gateway-01=full ;
Tenant_Batch=0x8003, ipoib, mtu=4 : compute-node-[01-32]=limited ;`
 

 

 Because membership is enforced in HCA hardware, packet headers carrying a mismatched PKey are discarded before reaching the host memory subsystem. Furthermore, assigning `limited` membership to lower-priority batch tenants prevents them from broadcasting or communicating directly with full-membership production nodes.
 

 

### 
 B. RoCEv2 DSCP & VLAN Priority Mapping
 

 

 In convergent Ethernet RoCEv2 environments, traffic isolation is achieved by binding Kubernetes tenant namespaces to discrete Differentiated Services Code Point (DSCP) values and 802.1p Priority Code Points (PCP):
 

 

 
- **Interactive Inference Tenants:** Mapped to DSCP 46 (Expedited Forwarding → Priority 5). Configured as lossy or low-latency burstable traffic with strict priority egress scheduling on leaf switches.
 
- **Distributed Training Tenants:** Mapped to DSCP 26 (Priority 3). Configured as strictly lossless traffic backed by Priority Flow Control (PFC) and Explicit Congestion Notification (ECN).
 
- **Storage Replication & Model Checkpointing:** Mapped to DSCP 10 (Priority 1) with weighted round-robin bandwidth caps to prevent checkpoint syncs from starving model weight updates.
 

 

---

 
 

## 
 12. Host NUMA Architecture, CPU Core Affinity & Interrupt Steering
 

 

 A critical failure mode in multi-tenant bare-metal clusters is **NUMA node crossing**. Modern dual-socket servers (e.g., dual AMD EPYC 9654 96-core or dual Intel Xeon Platinum 8592+ processors) feature multiple discrete Non-Uniform Memory Access (NUMA) domains.
 

 

 Each physical PCIe Gen 5 root complex is electrically hardwired to a specific CPU socket:
 

 

 `Typical 8-Way SXM Server NUMA Topology:
- NUMA Node 0 (Socket 0): CPUs 0-47, 96-143 ←→ PCIe Bus 00-3f ←→ GPUs 0, 1, 2, 3 & NICs mlx5_0, mlx5_1
- NUMA Node 1 (Socket 1): CPUs 48-95, 144-191 ←→ PCIe Bus 80-bf ←→ GPUs 4, 5, 6, 7 & NICs mlx5_2, mlx5_3
Inter-Socket Interconnect (UPI / Infinity Fabric): Latency Penalty = 280ns to 350ns per Remote Read`
 

 

 If a Kubernetes tenant pod running an inference engine on GPU 1 (wired to NUMA Node 0) is scheduled by the Linux kernel on CPU cores belonging to NUMA Node 1, every single host-to-device memory copy, model token embedding, and network interrupt must traverse the inter-socket bus. Under heavy tenant load, this inter-socket link saturates, introducing a catastrophic **300% to 500% increase in token generation tail latency**.
 

 

 To inoculate the cluster against NUMA crossing, systems engineers configure the Kubernetes Kubelet with the `static` CPU Manager and Topology Manager policy:
 

 

```
# /var/lib/kubelet/config.yaml: Hard NUMA Alignment Policy
cpuManagerPolicy: "static"
cpuManagerPolicyOptions:
  full-pcpus-only: "true"
topologyManagerPolicy: "single-numa-node"
topologyManagerScope: "container"
```

 

 When a container requests a fractional MIG slice wired to PCIe Bus `0000:2b:00.0`, the Topology Manager rejects any CPU allocation that does not reside entirely on the matching local NUMA node. Furthermore, IRQ balance daemons are disabled in favor of manual interrupt steering:
 

 

 `# Directing Mellanox NIC Interrupts to Local NUMA Cores
systemctl stop irqbalance
set_irq_affinity_cpulist.sh 0-15 mlx5_0
set_irq_affinity_cpulist.sh 48-63 mlx5_2`
 

 

---

 
 

## 
 13. Memory Sizing & KV Cache Mathematics for Multi-Tenant Serving
 

 

 Sizing fractional MIG slices requires exact mathematical modeling of memory residency. In an autoregressive reasoning or conversational model, total physical VRAM consumption per tenant ($M_{ ext{total}}$) is defined by three distinct components:
 

 

 `Total Memory Consumption Formula:
M_total = M_weights + M_kv_cache + M_activation_workspace`
 

 

 Where:
 

 

 
- **Model Weights ($M_{ ext{weights}}$):** For a model with $P$ parameters stored in $B_{ ext{weight}}$ bytes per parameter (e.g., FP8 = 1 byte, BF16 = 2 bytes):
 $$M_{ ext{weights}} = P imes B_{ ext{weight}} imes 1.15 quad ( ext{including 15% CUDA overhead})$$
 
 
- **Key-Value Cache ($M_{ ext{kv_cache}}$):** For a transformer with $L$ layers, $H_{ ext{kv}}$ key-value attention heads, dimension per head $D_{ ext{head}}$, maximum sequence context $S$, concurrent batch size $B$, and element precision $B_{ ext{kv}}$ (FP8 = 1 byte):
 $$M_{ ext{kv_cache}} = 2 imes L imes H_{ ext{kv}} imes D_{ ext{head}} imes S imes B imes B_{ ext{kv}}$$
 
 
- **Activation Workspace ($M_{ ext{activation_workspace}}$):** Intermediate buffers allocated for FlashAttention / FlashInfer kernels, typically requiring 1 GB to 2.5 GB depending on context length.
 

 

### 
 Worked Sizing Example: DeepSeek-R1-14B on a 3g.40gb MIG Slice
 

 

 Let us evaluate whether a DeepSeek-R1-14B model in FP8 format can safely serve a concurrent batch size of 16 users at a sequence context of 8,192 tokens on a single `3g.40gb` (39.0 GB usable VRAM) partition:
 

 

 
1. **Model Weights:** $14 imes 10^9 imes 1 ext{ Byte} imes 1.15 = 16.10 ext{ GB}$.
 
2. **KV-Cache Specification:** $L = 48$ layers, $H_{ ext{kv}} = 8$ (Grouped-Query Attention), $D_{ ext{head}} = 128$, $S = 8,192$ tokens, $B = 16$ concurrent streams, $B_{ ext{kv}} = 1$ Byte (FP8 KV Cache):
 $$M_{ ext{kv_cache}} = 2 imes 48 imes 8 imes 128 imes 8,192 imes 16 imes 1 = 12,884,901,888 ext{ Bytes} approx 12.00 ext{ GB}$$
 
 
3. **FlashInfer Workspace:** Allocated at $1.50 ext{ GB}$.
 
4. **Total Memory Footprint:**
 $$M_{ ext{total}} = 16.10 ext{ GB} + 12.00 ext{ GB} + 1.50 ext{ GB} = 29.60 ext{ GB}$$
 
 

 

 **Sizing Verdict:** $29.60 ext{ GB} le 39.00 ext{ GB}$ usable slice capacity ($75.8%$ memory utilization). The remaining $9.40 ext{ GB}$ of VRAM acts as safety headroom, preventing out-of-memory kernel panics during sudden tenant token bursts.
 

 

---

 
 

## 
 14. Storage Fabric Multi-Tenancy: SPDK Userspace Caching vs Shared Distributed Flash
 

 

 In a shared Kubernetes cluster running dozens of multi-tenant model services, container startup times are dominated by storage ingest. When an autoscaling event launches ten pods simultaneously, each requesting a 50 GB model checkpoint, the underlying network storage volume experiences an immediate **500 GB concurrent read storm**.
 

 

 To prevent storage bus collapse, production multi-tenant clusters implement a **two-tier hybrid storage topology**:
 

 

 

### Two-Tier Storage Caching Hierarchy:

 

 
- **Tier 1: Local High-Speed NVMe Scratch Array (SPDK Paged Cache):** Each bare-metal compute host is equipped with four local PCIe Gen 5 enterprise NVMe drives configured in RAID 0 via the Storage Performance Development Kit (SPDK). Frequently accessed foundational weights (Llama-3, DeepSeek, Qwen) are cached locally at 56 GB/s read throughput, loading models into VRAM in under 3.5 seconds.
 
- **Tier 2: Global Distributed Block/Object Store (Ceph / Lustre over NVMe-oF):** Primary model registries and tenant dataset repositories reside on an external, high-availability Ceph cluster accessed via NVMe-oF over 200GbE RoCEv2. Read traffic is throttled using per-tenant IOPS limits enforced by Kubernetes CSI storage classes.
 

 

 

---

 
 

## 
 15. Security & Cryptographic Tenant Isolation: Confidential Computing (CC-MIG)
 

 

 In regulated enterprise environments (healthcare, defense, fintech), multi-tenancy introduces severe data exfiltration risks. If Tenant A runs a proprietary financial modeling engine while Tenant B runs an untrusted user-facing code interpreter, software-level boundaries are insufficient to prevent side-channel snooping.
 

 

 NVIDIA Hopper and Blackwell architectures introduce **Hardware Confidential Computing (CC) with CC-MIG**:
 

 

 
- **Hardware Root of Trust:** The accelerator verifies its firmware cryptographically against NVIDIA's hardware signing key during boot.
 
- **Inline Hardware Encryption:** Dedicated AES-XTS-256 cryptographic engines situated on the silicon die encrypt all data residing in external HBM3 stacks and all tensors traversing the PCIe Gen 5 bus. Memory decryption keys are generated inside a hardware enclave and are completely invisible to the host Linux kernel, hypervisors, and PCIe bus analyzers.
 
- **Confidential MIG Slicing:** When a tenant launches a container inside an AMD SEV-SNP or Intel TDX confidential virtual machine, the host passes through an isolated CC-MIG slice. Even an attacker with complete root access to the physical host operating system cannot inspect the tenant's model weights, attention matrices, or plaintext prompt tokens.
 

 

---

 
 

## 
 16. Multi-Tenant LoRA Multiplexing: Serving Hundreds of Adapters on Shared Slices
 

 

 In software-as-a-service (SaaS) and enterprise agent architectures, different business units or customers frequently require customized fine-tuned behaviors applied to a singular foundational base model. Dedicating separate GPU instances (or even separate MIG partitions) to each fine-tuned derivative yields severe resource fragmentation.
 

 

 Production clusters overcome this through **Multi-Tenant LoRA Multiplexing** (implemented via systems like S-LoRA and vLLM Multi-LoRA engines). Rather than instantiating multiple model processes, a singular base model (e.g., DeepSeek-R1-14B or Qwen-2.5-32B) is loaded once into the VRAM of a `3g.40gb` slice:
 

 

 `Dynamic Multi-LoRA Batch Execution Architecture:
1. Base Model Forward Pass: Output = X * W_base (Shared across all tenants)
2. Segmented LoRA Gather: Y_i = X_i * A_i * B_i * (alpha / r_i) (Per-tenant adapter)
3. Fused Output Kernel: Final_Token_i = Output_i + Y_i`
 

 

 Low-Rank Adaptation weights ($A in mathbb{R}^{d imes r}$ and $B in mathbb{R}^{r imes k}$) are extremely compact—typically ranging from 20 MB to 150 MB for rank $r=16$ or $r=32$. The inference server maintains a local adapter pool in host system RAM, dynamically paging requested adapter tensors into high-speed GPU HBM buffers via non-blocking CUDA streams.
 

 

 By multiplexing over 200 distinct tenant adapters onto a single base model process, infrastructure engineers reduce VRAM requirements by over **91%** while maintaining strict logical separation across customer prompts.
 

 

---

 
 

## 
 17. Thermal Dissipation, Power Capping & Dynamic TDP Management
 

 

 Operating high-density multi-tenant compute racks introduces extreme thermodynamic constraints. An 8-way NVIDIA H100 SXM5 chassis dissipates up to 5,600 Watts of thermal power under continuous matrix compute load, while next-generation B200 platforms draw over 8,000 Watts per node.
 

 

 When multiple tenants simultaneously trigger heavy GEMM prefill bursts, aggregate power draw spikes aggressively, risking datacenter power distribution unit (PDU) trips or triggering automatic thermal clock throttling that introduces unpredictable tail latency spikes.
 

 

 To guarantee thermal and operational stability, infrastructure engineers configure **dynamic TDP power limits** across physical accelerator boards:
 

 

 `# Capping Physical SXM5 TDP from 700W to 550W (Sweet-Spot Efficiency Curve)
nvidia-smi -pm 1
nvidia-smi -pl 550

# Verifying Active Power Draw and Thermal Headroom
nvidia-smi --query-gpu=index,power.draw,power.limit,temperature.gpu,temperature.memory --format=csv`
 

 

 Empirical datacenter benchmarking demonstrates that reducing the thermal design power (TDP) limit from 700W to 550W yields a **21.4% reduction in electrical power consumption** while incurring less than a 3.2% degradation in token generation throughput. This efficiency gain lowers rack operating temperatures by $8^circ ext{C}$ to $12^circ ext{C}$, completely eliminating spontaneous thermal clock throttling events across all active MIG partitions.
 

 

---

 
 

## 
 18. Production Prometheus Alerting Rules for Multi-Tenant Slices
 

 

 To ensure site reliability engineers (SREs) can detect anomalous tenant behavior before cluster-wide SLOs collapse, production Kubernetes deployments must deploy hardened Prometheus alerting rules:
 

 

```
apiVersion: monitoring.coreos.com/v1
kind: PrometheusRule
metadata:
  name: gpu-multitenant-alerts
  namespace: monitoring
spec:
  groups:
    - name: gpu.cluster.rules
      rules:
        - alert: MIGSliceVRAMSaturation
          expr: (DCGM_FI_DEV_FB_USED / DCGM_FI_DEV_FB_FREE) > 0.95
          for: 2m
          labels:
            severity: warning
            team: ai-infrastructure
          annotations:
            summary: "MIG Slice VRAM saturation exceeds 95% on {{ $labels.instance }}"
            description: "Tenant pod {{ $labels.pod }} is risking an out-of-memory kernel panic."

        - alert: GPUMemoryBusThrashing
          expr: DCGM_FI_DEV_MEM_COPY_UTIL > 90 and DCGM_FI_PROF_SM_ACTIVE < 30
          for: 3m
          labels:
            severity: critical
            team: ai-infrastructure
          annotations:
            summary: "Severe memory bus thrashing detected on GPU {{ $labels.gpu }}"
            description: "Workload is memory-bandwidth saturated with underutilized compute units."

        - alert: GPUHardwareXIDException
          expr: increase(DCGM_FI_DEV_XID_ERRORS[1m]) > 0
          labels:
            severity: page
            team: platform-sre
          annotations:
            summary: "Hardware XID exception detected on host {{ $labels.instance }}"
            description: "Physical accelerator threw hardware error XID {{ $value }}."
```

 

---

 
 

## 
 19. Real-World Production Failure Post-Mortems
 

 

### 
 Post-Mortem 1: The PCIe AER Storm and System Lockdown
 

 

 **Symptom:** A tier-1 cluster containing 16 nodes (128 H100 SXM GPUs) suffered spontaneous kernel panics and total PCIe bus freezes during high-concurrency multi-tenant inference runs.
 

 

 **Root Cause:** High-frequency dynamic MIG instance creation and destruction across multiple nodes triggered an overwhelming flood of PCIe **Advanced Error Reporting (AER)** corrective error interrupts across the host system bus. The Linux kernel interrupt handler spent 100% of its CPU time servicing AER interrupts, triggering a soft-lockup watchdog timeout on CPU Core 0.
 

 

 **Remediation:** Added `pci=noaer` to the GRUB command line in `/etc/default/grub`, and adjusted PCIe ASPM (Active State Power Management) policy to `pcie_aspm=off`. Static, pre-provisioned MIG profiles were enforced rather than dynamically creating/destroying slices per container launch.
 

 

### 
 Post-Mortem 2: The FlashInfer CUDA Context Thrash on Fractional Slices
 

 

 **Symptom:** Deploying DeepSeek-R1-14B on `1g.10gb` MIG slices resulted in 850ms per-token generation latency—nearly 10x slower than expected.
 

 

 **Root Cause:** The FlashInfer attention engine attempted to allocate a pre-compiled workspace cache larger than the physical L2 cache slice available to a 1/7th GPU instance. The kernel defaulted to spilling intermediate attention matrices over PCIe host memory via CUDA Unified Memory paging, completely saturating the host bus.
 

 

 **Remediation:** Explicitly restricted attention workspace buffers via environment variables: `export FLASHINFER_WORKSPACE_SIZE=67108864` (64 MB). Throughput immediately returned to 48 tokens/second per slice.
 

 

---

 
 

## 
 20. The 2026 Production Multi-Tenant Architecture Checklist
 

 

 

### Engineering Directives for Operational Success:

 

 
- **Enforce Hard MIG Slicing:** Never permit unconstrained software time-slicing in multi-tenant environments. Rely exclusively on physical MIG partitions for hardware fault containment.
 
- **Deploy Prefill-Decode Disaggregation:** Separate compute-bound prompt ingestion from memory-bound autoregressive token generation across specialized hardware tiers.
 
- **Pin Containers to NUMA Domains:** Ensure Kubernetes pods bound to GPU Instance X are pinned to the specific CPU NUMA node directly wired to that accelerator's PCIe root complex.
 
- **Monitor via DCGM, Not nvidia-smi:** Ingest real-time per-slice SM active density and memory copy utilization to catch KV-cache thrashing before it impacts user SLOs.
 
- **Provision Fixed Profiles:** Avoid dynamic runtime slice creation; maintain standardized, static node templates (e.g., dual `3g.40gb` or septuple `1g.10gb`) to eliminate kernel bus interrupt storms.
 

 

 

 Published by TRV Labs Engineering Architecture Desk • High-Performance Computing & Systems Research Series
 

 

 

Author & Benchmark Methodology Disclosure

 

 Authored by **Ravindra Valand** (Principal Systems Architect, [TRV Labs](/p/about.html)). Benchmark tables and architectural sizing figures combine reproducible CLI harnesses with documented reference/modeled hardware baselines; multi-rack cluster numbers represent analytical sizing models unless a local single-node testbed is explicitly specified. See our [Benchmark & Testing Methodology](/p/methodology.html) or report technical errata via [Contact](/p/contact.html).
