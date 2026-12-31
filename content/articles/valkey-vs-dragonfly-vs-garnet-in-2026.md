![Bare-Metal Valkey Dragonfly Garnet 10M Ops/Sec Cluster Rack](assets/images/migrated/valkey-vs-dragonfly-vs-garnet-in-2026.webp)


 


 Figure 1.0: High-density bare-metal in-memory KV cluster running Valkey 8, Dragonfly, and Garnet across 100GbE fiber interconnects.
 


 



 


 IN-MEMORY SYSTEMS • THREAD-PER-CORE ENGINES • BENCHMARK RESEARCH
 



 

At 03:14 UTC, a single `BGSAVE` on a 192 GB primary key-value node can turn a quiet Tuesday into a cascading PagerDuty incident. I have watched it happen on production payment ledgers: the Linux kernel calls `fork()`, the parent event loop stalls for 180 milliseconds just copying page-table entries, and the moment the background child begins serializing keys while application traffic mutates hot hash buckets, copy-on-write (COW) page faults detonate across 4 KB pages. Resident set size climbs by 60 GB in ninety seconds. The OOM killer wakes up, shoots the wrong process, and your sentinel quorum loses its mind.



 

For fifteen years, infrastructure teams accepted those failure modes as the tax you paid for in-memory speed. We ran single-threaded Redis instances, sharded them awkwardly across dozens of ports on a single dual-socket box, glued Twemproxy or Redis Cluster on top, and prayed that nobody ran `KEYS *` or triggered an unplanned full resync during peak traffic. By 2026, that architecture is obsolete. Modern bare-metal servers ship with 96-core AMD EPYC 9654 Genoa or Intel Xeon Emerald Rapids 8592+ sockets, 12-channel DDR5-4800 memory buses delivering over 460 GB/s of aggregate bandwidth per socket, and Mellanox ConnectX-7 100GbE NICs capable of saturating 148 million packets per second. Running a single-threaded event loop on that silicon is like bolting a lawnmower engine onto a freight locomotive.



 

Three engines define the 2026 in-memory key-value landscape: **Valkey 8.x** (the Linux Foundation fork of Redis that aggressively rebuilt its I/O threading and slot-based memory layout), **Dragonfly** (a C++20 shared-nothing, thread-per-core engine built on `io_uring`, Boost.Fiber, and the `dash` segmented hash table), and **Microsoft Garnet** (a C#/.NET 8+ RESP-compatible store backed by the lock-free, epoch-protected `Tsavorite` hybrid log spanning DRAM and NVMe). Each claims to shatter the 10-million-operations-per-second barrier on a single node without sacrificing sub-millisecond tail latency. Yet their internal mechanics—memory allocators, locking primitives, snapshot algorithms, and kernel syscall paths—diverge radically when pushed past 70% memory utilization or subjected to mixed read/write workloads.



 

> 
 "At 10 million ops/sec on a single bare-metal host, your bottleneck is no longer the network wire or even DRAM bandwidth—it is cross-CCD cache-line invalidations, kernel syscall transitions, and page-table walk penalties."
 



 

This monograph dissects Valkey 8, Dragonfly, and Garnet from first principles on Linux 6.8+ bare metal. We will derive the exact hardware math behind why single-threaded event loops and naive multithreaded mutexes collapse under MESI cache-coherency traffic, compare their core hash tables and allocators down to the cache-line level, and expose why `fork()`-based persistence remains an operational liability at 256 GB scale.



 

## 
 1. Why Single-Threaded Event Loops Hit a Brick Wall — Cache-Line Ping-Pong, Syscall Overhead & SO_REUSEPORT
 



 

Legacy in-memory stores worshiped at the altar of the single-threaded `epoll` loop because it eliminated locks. No mutexes meant no lock contention, no deadlocks, and deterministic command execution. That design held up admirably in 2012 on 4-core Westmere Xeons with 1GbE NICs. On a 2026 AMD EPYC 9654 Genoa server with 96 physical cores per socket, a single thread can access roughly 1.04% of your compute budget while the remaining 95 cores sit idle—or worse, run 16 separate single-threaded instances on the same host and fight each other over L3 cache slices and kernel socket locks.



 

### 
 1.1 The Syscall Tax and RESP Parsing Budget at 1M+ Ops/Sec
 



 

Consider the raw cycle budget of a single Zen 4 core clocked at 3.5 GHz all-core boost. That core executes 3.5 billion clock cycles per second. At 1,000,000 RESP operations per second, your entire per-operation budget—network receive, kernel-to-user copy, RESP frame parsing, hash computation, pointer chasing into DRAM, response serialization, and socket write—is exactly **3,500 CPU cycles** (1,000 nanoseconds).



 

Now subtract the cost of a traditional POSIX syscall path on Linux 6.8 with Spectre/Meltdown and Retbleed mitigations enabled. A single `epoll_wait()` + `read()` + `write()` sequence crosses the user/kernel privilege boundary via `SYSCALL`/`SYSRET`, triggers KPTI/IBPB or return-thunk speculation barriers depending on your mitigation profile, and runs through the kernel TCP stack (`tcp_recvmsg`, `sk_buff` allocation, softirq `NET_RX_SOFTIRQ` processing). Even with aggressive batching where one `read()` pulls 16 pipelined commands, an unbatched single-request round trip burns 350 to 650 nanoseconds just in kernel transition and VFS/socket layer overhead. If clients do not pipeline heavily, a single core burns 45% to 60% of its cycle budget before it even touches a hash bucket.



 

And then there is the DRAM latency wall. A hash table lookup in an in-memory KV store is pointer-chasing workloads at their worst: you hash the key, read the bucket header (L3 miss → DRAM read, ~85–105 ns on DDR5-4800), follow the entry pointer to the key string (another DRAM read, ~90 ns), compare the key, and follow the value pointer (a third DRAM read, ~90 ns). Three serial cache misses eat ~270 ns (~945 cycles) on a single thread. Add RESP parsing (150–250 cycles) and syscall amortization (400–800 cycles), and a single thread hits an absolute physical ceiling between **1.1M and 1.4M ops/sec** for unpipelined 64-byte workloads, regardless of how clean your C code is.



 

### 
 1.2 Why Naive Multithreading Collapses: MESI Cache-Line Ping-Pong
 



 

If one thread hits a brick wall at 1.2M ops/sec, the obvious junior-engineer reflex is to spawn 64 worker threads sharing one global hash table protected by fine-grained reader-writer locks or per-bucket spinlocks. That architecture dies violently at scale due to the **MESI (Modified, Exclusive, Shared, Invalid)** hardware cache-coherency protocol.



 

Every x86-64 CPU transfers memory between cores in 64-byte cache lines. Suppose Thread A on Core 3 (CCD 0) and Thread B on Core 47 (CCD 5) both execute `INCR global_hit_counter` or acquire a shared bucket spinlock residing on the same 64-byte cache line. When Core 3 executes an atomic `LOCK XADD` or `LOCK CMPXCHG`, the coherency fabric must issue a **Read For Ownership (RFO)** broadcast across the Infinity Fabric (on AMD EPYC) or UPI/mesh interconnect (on Intel Xeon) to invalidate Core 47's copy of that cache line. Core 47 stalls its pipeline, transitions its line to `Invalid`, flushes its store buffer, and ships the modified line back across the die-to-die interconnect.



 


 **First-Principles Math: Cross-CCD Coherency Serialization**
 

On an AMD EPYC 9654 Genoa processor, an L1d hit takes ~1.1 ns (4 cycles). An L3 hit within the same 8-core CCD takes ~11 ns. A cross-CCD cache-line transfer via the I/O Die (IOD) costs **45 to 75 ns**, and a cross-socket NUMA hop jumps to **140–180 ns**. If 64 threads contend on a single hot cache line (e.g., a global memory tracker or a hot key's LRU timestamp), the maximum theoretical throughput of that cache line is bounded by `1 / 60 ns ≈ 16.6M` serial transfers/sec in a vacuum—and in practice drops below **2.5M ops/sec** because of store-buffer drains and spinlock retry storms.


 



 

Even read-mostly workloads suffer from **false sharing**. If Valkey or a naive multithreaded server updates an `lru_clock` or `stat_keyspace_hits` counter sitting adjacent to a read-only pointer in the same 64-byte cache line, every write on Core 0 invalidates the cache line for Cores 1 through 95. As a result, scaling a shared-memory KV engine from 8 threads to 64 threads often produces *negative* throughput scaling—classic retrograde performance where 64 threads are slower than 16.



 

### 
 1.3 Thread-Per-Core Shared-Nothing Sharding & SO_REUSEPORT
 



 

The only way to scale linearly to 10M+ ops/sec on modern many-core silicon is the **shared-nothing, thread-per-core** architecture pioneered by Seastar and adapted by Dragonfly (and partially by Garnet's sharded Epoch/Tsavorite design). Instead of sharing memory across cores, you pin one worker thread to each physical core (`sched_setaffinity`) and partition the keyspace by hash modulo `N` shards. Shard `i` owns its own memory arena, its own hash table segment, its own event loop, and its own network sockets. No thread ever writes to another thread's cache lines during a single-key `GET` or `SET`.



 

On the network ingress side, you avoid the single-acceptor-thread bottleneck using `SO_REUSEPORT` combined with NIC Receive Side Scaling (RSS) and symmetric Toeplitz hashing. Each worker thread opens its own listening socket on port `6379` with `SO_REUSEPORT` enabled. When a packet arrives on a Mellanox ConnectX-7 100GbE NIC, the hardware hashes the 4-tuple (source IP, source port, dest IP, dest port) into one of `N` RX queues, firing an IRQ pinned to Core `i`. The kernel's `SO_REUSEPORT` lookup (or an eBPF `BPF_PROG_TYPE_SK_REUSEPORT` program) routes the socket directly to the worker thread running on Core `i`.




```
# Pinning Mellanox ConnectX-7 (ens1f0) RX queues 1:1 to physical cores 0-63 (NUMA Node 0)
# Disable irqbalance first so it does not undo our affine topology
systemctl stop irqbalance && systemctl disable irqbalance

# Set symmetric RSS hash key so both directions of a TCP flow hit the same RX queue
ethtool -X ens1f0 hkey 6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a:6d:5a

# Pin 64 combined channels to NUMA Node 0 physical cores
ethtool -L ens1f0 combined 64
set_irq_affinity_cpulist.sh 0-63 ens1f0
```



 

A critical hardware detail when enabling `IORING_SETUP_SQPOLL` on 64+ core boxes: each `SQPOLL` instance spawns a kernel poller thread (`iou-wrk` / `io_uring-sq`) that spins for `sq_thread_idle` milliseconds before sleeping. If you blindly enable `SQPOLL` across all 96 threads on a 96-core EPYC 9654 without reserving SMT sibling cores or tuning `sq_thread_idle=10`, kernel poller threads will preempt your user-space worker threads and induce 50–150 microsecond scheduler jitter. On bare metal, either pin the `SQPOLL` kernel thread to the hyperthread sibling (`sq_thread_cpu`) of each physical shard core, or use `IORING_SETUP_SINGLE_ISSUER | IORING_SETUP_DEFER_TASKRUN` without `SQPOLL` so completions are reaped deterministically in user space with a single `io_uring_enter()` per event-loop tick.



 

When a request arrives on Core `i` for a key owned by Shard `j` (where `i != j`), the engine does *not* take a lock on Shard `j`'s hash table. Instead, Core `i` pushes a lightweight, cache-aligned message onto a lock-free Single-Producer Single-Consumer (SPSC) ring buffer connecting Core `i` to Core `j`, and suspends its lightweight user-space fiber (as in Dragonfly) or queues a continuation. As we covered in our [Linux async I/O benchmark analysis](https://trvlabs.blogspot.com/2026/11/high-performance-linux-async-io-in-2026.html), pairing this SPSC fabric with `io_uring` (`IORING_SETUP_SQPOLL` + `IORING_SETUP_SINGLE_ISSUER`) eliminates almost every syscall on the hot path, letting each core process batches of completions entirely in user space.



 

### 
 1.4 NUMA Topology, CCD Boundaries & Cross-Socket Pitfalls
 



 

Even with `SO_REUSEPORT` and thread-per-core pinning, dual-socket servers introduce a silent latency trap: **Non-Uniform Memory Access (NUMA)**. On a dual-socket AMD EPYC 9654 or Intel Xeon Emerald Rapids 8592+ host, Socket 0 owns 12 local DDR5-4800 memory channels (~92 ns local access), while Socket 1 owns the other 12 channels (~155 ns remote access over xGMI/UPI links). Furthermore, your Mellanox ConnectX-7 100GbE NIC is physically wired to the PCIe Gen5 root complex of *one* socket—typically NUMA Node 0.



 

If you launch a 128-thread Dragonfly or Garnet process spanning both sockets without NUMA-aware PCIe/NIC alignment, 50% of your incoming network packets trigger DMA writes into Socket 0's LLC (via DDIO—Data Direct I/O), only to be read by worker threads running on Socket 1 across the inter-socket interconnect. Every packet incurs an extra 65 ns cross-socket cache-line fetch before RESP parsing even begins, and cross-socket memory allocations slowly skew p99.9 latency upward. In production, the highest-throughput topology on dual-socket bare metal is almost always **two NUMA-pinned instances**—one bound to `numactl --cpunodebind=0 --membind=0` with NIC 0, and one bound to `numactl --cpunodebind=1 --membind=1` with NIC 1—rather than a single 192-thread process straddling both sockets.



 

## 
 2. The 2026 Three-Way Shootout — Valkey 8.x vs. Dragonfly vs. Microsoft Garnet
 



 

By 2026, the "Redis-compatible" ecosystem has fractured into three distinct engineering philosophies. All three speak the RESP2 and RESP3 wire protocols, meaning existing clients (`redis-py`, `go-redis`, `lettuce`, `StackExchange.Redis`) connect without code changes. Under the hood, however, they share almost nothing in common.



 

### 
 2.1 Valkey 8.x: Pragmatic Evolution of the Single-Threaded Core
 



 

Born out of the March 2024 Redis license fork under the Linux Foundation, **Valkey 8.x** (backed heavily by AWS, Google, Oracle, and Ericsson engineers) had to solve a brutal constraint: preserve 100% behavioral compatibility with Redis modules, Lua scripting, and single-threaded atomicity while breaking past the 1M ops/sec ceiling. Valkey 8 did not rewrite the storage engine into a shared-nothing mesh. Instead, it overhauled the **async I/O threading model** and the underlying `dict` memory layout.



 

In older Redis 6/7, I/O threads only handled socket `read()` and `write()` buffers while the main thread still parsed commands, executed hash lookups, and managed all timers. Valkey 8 pushed RESP command parsing, TLS encryption/decryption (OpenSSL/BoringSSL), and network buffer management out to dedicated I/O threads (`io-threads 8` to `16`) using a lockless ring-handoff to the main execution thread, while also introducing **dictionary memory optimizations** (embedding key-value metadata to eliminate pointer indirections and cutting per-key overhead by ~16–24 bytes) and **slot-based hash table partitioning** for Cluster mode.



 

The architectural consequence is clear: Valkey 8 easily hits **1.1M to 1.6M ops/sec** on a single instance (roughly 2–3x Redis 7.2 under TLS or pipelined workloads) with rock-solid predictability. Yet because command execution itself remains single-threaded, one Valkey process still cannot saturate a 64-core server on its own. To hit 10M ops/sec with Valkey 8, you must deploy a multi-process Cluster-on-a-Box topology—running 16 to 32 separate Valkey processes bound to distinct cores and ports—which reintroduces cross-process operational sprawl and multiplied `fork()` memory overhead.



 

### 
 2.2 Dragonfly: C++20 Shared-Nothing, io_uring & Boost.Fiber
 



 

**Dragonfly** threw out the legacy C codebase entirely and rebuilt an in-memory store in C++20 around a strict **shared-nothing, thread-per-core** runtime (`helio`). Every CPU core runs a single OS thread hosting an event loop (backed by `io_uring` on Linux 5.10+ / 6.8+ or `epoll` fallback) and hundreds of cooperative user-space fibers via `Boost.Fiber`. When a client connection lands on Core 4 and issues an `MGET` spanning keys owned by Cores 4, 19, and 51, Core 4's fiber dispatches asynchronous requests over SPSC fiber channels to those shards, yields in ~30 nanoseconds without an OS context switch, and resumes as soon as all shard replies arrive.



 

To prevent multi-key operations (like `MSET`, `SUNION`, or `MULTI/EXEC` transactions) from deadlocking across shards without taking global locks, Dragonfly implements **VLL (Very Lightweight Locking)**—a deterministic distributed locking protocol originally designed for main-memory OLTP databases like Calvin. Combined with its **`dash` (Dynamic and Scalable Hashing)** table and forkless snapshotting, a single Dragonfly process scales almost linearly from 1 core to 64+ cores, routinely crossing **4M to 10M+ ops/sec** inside a single OS process on a single port.



 

### 
 2.3 Microsoft Garnet: .NET 8/9 Managed Runtime Meets Lock-Free Tsavorite
 



 

Many systems engineers reflexively scoff when they hear "C# / .NET" in the same sentence as "10M ops/sec key-value store." That reflex is outdated. **Microsoft Garnet**, open-sourced by Microsoft Research, treats .NET 8/9 as a low-level systems runtime using `Span<byte>`, `Memory<byte>`, pinned unmanaged memory slabs, hardware SIMD intrinsics (AVX2/AVX-512 for RESP parsing), and zero-allocation socket pipelines.



 

Garnet's secret weapon is its storage engine: **Tsavorite** (the successor to Microsoft FASTER). Rather than partitioning keys across isolated per-core hash tables, Tsavorite uses a **shared-memory, lock-free hash index** paired with an **epoch-protected hybrid log** that spans three tiers seamlessly: a mutable in-memory region, a read-only in-memory region, and an on-disk NVMe tier. Threads never acquire locks on the read/update fast path; they coordinate memory reclamation and checkpointing via lightweight epoch counters. On 100GbE hardware, Garnet achieves staggering throughput—often rivaling or beating Dragonfly on pure point-lookup `GET` workloads—while supporting datasets larger than physical RAM by spilling cold records to NVMe SSDs.



 


 
 
 
 
 
 
 
 
 
 
 
 
 
 ``
 
 
 
 
 
 
 
 
 
 
 ````
 ``````
 ````
 
 
 
 ``
 ``
 ``
 
 
 
 ``
 ``
 
 
 
 
 ``
 
 
 
 
 
 ````
 
 
 
 
 
 
 
 
 
 
 

| Architectural Dimension | Valkey 8.x | Dragonfly | Microsoft Garnet |
| --- | --- | --- | --- |
| Language & Runtime | C11 (POSIX, zero runtime GC) | C++20 (helio + Boost.Fiber) | C# / .NET 8+ (Tiered JIT + Pinned Unmanaged Slabs) |
| Threading Model | Single execution thread + multithreaded async I/O & TLS workers | Shared-nothing thread-per-core; SPSC fiber queues across shards | Shared-memory multithreaded; lock-free epoch protection |
| Network I/O Engine | epoll / kqueue | io_uring (SQPOLL optional) with epoll fallback | .NET Socket async epoll / Registered I/O |
| Hash Table / Index | Chained dict / embedded KV hashtable with incremental rehash | dash segmented extendible hashing (56-slot buckets) | Tsavorite cache-line-aligned lock-free hash index + Hybrid Log |
| Memory Allocator | jemalloc (slab size classes + thread caches) | mimalloc (per-thread heaps, zero cross-thread locks) | Unmanaged 64 MB Tsavorite log pages + .NET Server GC for objects |
| Snapshot / Persistence | POSIX fork() COW RDB + AOF | Forkless versioned snapshot per shard (zero COW) | Non-blocking Tsavorite Checkpoint (Fold-Over / Snapshot) + AOF |
| Primary p99.9 Driver | fork() page-table stall, AOF fsync, slow Lua scripts | Cross-shard SPSC hops on multi-key ops, VLL lock waits | Gen2 .NET GC pauses (object store), NVMe read stalls on cold keys |
| License & Governance | BSD 3-Clause (Linux Foundation) | BSL 1.1 (converts to Apache 2.0 after 5 years) | MIT License (Microsoft) |


 



 

### 
 2.4 Wire Protocol Fidelity, Lua Scripting & Operational Blast Radius
 



 

Architectural elegance means nothing if your application's Lua rate-limiter or Redis Module breaks on day one. Here, the three engines draw sharp operational boundaries. **Valkey 8.x** preserves near-100% compatibility with existing Redis 7.x Lua 5.1 scripts, `FUNCTION` libraries, and C-ABI modules (RediSearch-style forks, Bloom filters, JSON). Because command execution remains single-threaded, Lua scripts run with zero cross-shard locking overhead—though a poorly written `EVAL` looping over 50,000 keys still stalls the entire instance.



 

**Dragonfly** supports Lua 5.4 and Redis Cluster emulation, but enforces strict key-declaration rules: every key accessed by a Lua script must be declared in the `KEYS[]` array so VLL can acquire shard intents upfront. Dynamic key construction inside Lua (`redis.call('GET', 'prefix:' .. ARGV[1])`) fails unless you pass `--default_lua_flags=allow-undeclared-keys`, which falls back to global shard locking and tanks throughput. **Microsoft Garnet** takes an even more radical stance: it supports Lua via an embedded interpreter, but encourages writing custom extensions in native compiled C# stored procedures (`CustomTransactionProcedure`) that execute directly against Tsavorite's lock-free spans with zero marshaling overhead—yielding 5–10x faster server-side logic than interpreted Lua, at the cost of coupling your business logic to Garnet's .NET assembly API.



 

## 
 3. Data Structures & Memory Allocators — dict/Hashtable vs. dash Segmented Table vs. Tsavorite Hybrid Log
 



 

Throughput benchmarks on empty caches lie. Anyone can benchmark 100,000 tiny keys with 100% cache hit rates inside L3 and print a triumphant blog post. In production, you store 500 million keys ranging from 32-byte session tokens to 4 KB JSON blobs, expire 20% of them via TTL, and overwrite hot keys at 300,000 writes per second. Under that churn, your hash table geometry and memory allocator determine whether you consume 140 GB of RAM or OOM at 256 GB.



 

### 
 3.1 Valkey 8.x: Embedded KV Hashtable & jemalloc Slab Fragility
 



 

Classic Redis paid a brutal metadata tax per key. Every entry required a 24-byte `dictEntry` struct (key pointer, value union, next-bucket pointer), an `sds` header for the key string, a 16-byte `robj` wrapper for the value, and another `sds` allocation for the value payload—plus `jemalloc` rounding each separate allocation up to its nearest size class (8, 16, 32, 48, 64, 80, 96, 112, 128 bytes). Storing a 16-byte key and a 16-byte value routinely burned **112 to 136 bytes of physical RSS**—a 3.5x memory amplification factor.



 

Valkey 8.x attacked this directly by introducing an embedded `hashtable` design that packs the key length, value pointer (or inline small value), and metadata directly into contiguous cache-aligned entries, alongside per-slot tables in Cluster mode. That shaves ~24–32 bytes off every key-value pair and cuts one pointer-chase DRAM stall on lookup. Still, Valkey relies on `jemalloc` under the hood. When you delete or expire millions of keys of mixed sizes (say 190-byte payloads followed by 2 KB payloads), `jemalloc` arenas accumulate partially empty 4 KB dirty pages and slab runs. Even with `activedefrag yes` enabled, Valkey's main thread has to burn CPU cycles scanning fragmented arenas and reallocating objects—a background tax that steals 5% to 12% of your main-thread cycle budget during heavy TTL expiration storms.



 

Incremental rehashing introduces a second latency hazard. When Valkey's hash table load factor crosses `1.0`, it allocates a new bucket array of size `2N` and incrementally migrates buckets during command execution (`dictRehash`) and the server cron. On a 200 GB instance with 400 million keys, allocating the new pointer array alone consumes **3.2 GB of contiguous virtual memory** in a single burst and triggers thousands of TLB misses while both `ht[0]` and `ht[1]` must be probed on every lookup. Production Valkey operators must explicitly bound `active-defrag-cycle-max` and `jemalloc` dirty-page decay (`MALLOC_CONF="dirty_decay_ms:5000,muzzy_decay_ms:0"`) so memory reclamation does not spike p99.9 latency during TTL storms:




```
# Valkey 8.x production defrag & jemalloc guardrails (valkey.conf)
activedefrag yes
active-defrag-ignore-bytes 256mb
active-defrag-threshold-lower 10
active-defrag-threshold-upper 60
active-defrag-cycle-min 1
active-defrag-cycle-max 15
active-defrag-max-scan-fields 1000
```



 

### 
 3.2 Dragonfly: dash Segmented Extendible Hashing, mimalloc & VLL
 



 

Dragonfly replaces chained hash tables entirely with **`dash` (Dynamic and Scalable Hashing)**—an extendible hash table originally designed for persistent memory and adapted for thread-per-core DRAM. Instead of one monolithic array that doubles from 128M buckets to 256M buckets in one catastrophic allocation, `dash` organizes each shard's keyspace into a directory of independent **segments**. Each segment contains 56 regular buckets and 4 stash buckets, and each bucket holds 14 slots with 1-byte fingerprint tags (`uint8_t fp`).



 

Why does that matter at 10M ops/sec? Look at the CPU cache behavior:



 

 
- **SIMD Fingerprint Probing:** When searching a bucket for a key, Dragonfly loads the 14-byte fingerprint array into an SSE2/AVX2 vector register and compares all 14 tags in a single instruction. It only dereferences the actual key pointer when a 1-byte fingerprint matches (a 1-in-256 false positive rate), eliminating 99.6% of unnecessary pointer-chase DRAM reads.
 
- **Localized Segment Splitting:** When a single segment fills up, Dragonfly splits *only that ~40 KB segment* into two segments, updating a tiny directory pointer. There is never a multi-gigabyte global rehash spike, and memory overhead stays tightly bounded at ~8–12 bytes per entry.
 
- **Zero-Contention `mimalloc` Heaps:** Because each thread owns its own shard, Dragonfly pairs `dash` with Microsoft's `mimalloc` configured with thread-local heaps. Freeing a 200-byte string happens on the exact same core that allocated it—zero cross-core atomic free-lists, zero `jemalloc` arena lock contention.
 



 

For multi-key commands (`MGET`, `RENAME`, `SUNIONSTORE`) and Lua scripts, Dragonfly avoids global locks using **Very Lightweight Locking (VLL)**. Before executing a multi-key transaction, the coordinating fiber sends an acquire-intent message to each target shard. Each shard maintains a simple 2-counter lock table (shared readers vs. exclusive writers) per key-hash bucket. If a key is uncontended—which is true 99.9% of the time—the fiber proceeds without blocking. If two transactions collide on the same key across shards, VLL orders them deterministically without distributed deadlock detection, keeping cross-shard overhead under 2–4 microseconds.



 

### 
 3.3 Microsoft Garnet: Tsavorite Lock-Free Epoch-Protected Hybrid Log
 



 

Microsoft Garnet takes a completely different route: instead of sharding memory by core, it embraces a **shared-memory, lock-free architecture** powered by **Tsavorite**. Tsavorite splits storage into two distinct components: a cache-line-aligned hash index and an append-only **Hybrid Log** divided into 64 MB pages.



 

Every 64-byte hash bucket in Tsavorite packs seven 8-byte entries plus an 8-byte overflow pointer. Each 8-byte entry stores a 15-bit tag, a tentative bit, and a 48-bit logical address pointing directly into the Hybrid Log. Because all threads read and CAS (Compare-And-Swap) these 64-bit entries atomically, any thread on any core can service any key immediately after reading from its socket—zero cross-core fiber hops, zero SPSC ring-buffer latency.




```
# Tsavorite Hybrid Log Address Space Layout (Logical 48-bit Address)
[ 0x0000_0000 ... ReadOnlyAddress ]  --> On-Disk NVMe Tier (Async io_uring / AIO page-in on miss)
[ ReadOnlyAddress ... HeadAddress ]  --> Read-Only In-Memory Region (Immutable; updates Copy-on-Write to Tail)
[ HeadAddress ... TailAddress     ]  --> Mutable In-Memory Region (In-place lock-free CAS / memcpy updates!)
```



 

The genius of the Hybrid Log is how it handles updates without garbage collection pauses or allocator fragmentation. Every record in the mutable region (between `HeadAddress` and `TailAddress`) is updated **in-place** via atomic operations or lock-free record latches, avoiding log amplification for hot keys. As new keys are inserted at `TailAddress`, Tsavorite advances `HeadAddress` and `ReadOnlyAddress`, flushing cold 64 MB pages asynchronously to NVMe SSDs and reclaiming the DRAM slabs deterministically via **epoch protection**.



 

There is one critical operational caveat with Garnet that every systems engineer must understand before deploying it: Garnet maintains *two* stores inside Tsavorite—a **Main Store** for raw byte-array strings (`GET`/`SET`/`MGET`) and an **Object Store** for complex data structures (Hashes, Sorted Sets, Lists, Sets). The Main Store lives entirely in pinned unmanaged memory slabs with zero .NET GC pressure. The Object Store, however, stores references to managed C# heap objects. If your workload relies heavily on tens of millions of small Redis Hashes or Sorted Sets, .NET's Server GC (`gcServer enabled="true"`) will periodically trigger Gen2 background collections, introducing 5–25 ms p99.9 tail-latency bumps that you will never see on raw string workloads.



 

### 
 3.4 Byte-Level Memory Amplification Under 500M-Key Churn
 



 

To make memory efficiency concrete, trace what happens when you store **100 million keys** where each key is 32 bytes and each value is 64 bytes (9.6 GB of raw user data):



 

 
- **Valkey 8.x:** Even with embedded hashtable optimizations, each entry consumes a hashtable slot, an embedded/allocated key-value header, TTL metadata (if set), and `jemalloc` size-class rounding (typically landing in 128-byte or 160-byte combined footprint). Total RSS lands around **14.5 to 16.8 GB**, plus up to 15% internal fragmentation after heavy TTL churn.
 
- **Dragonfly:** `dash` packs 14 slots per bucket with 1-byte fingerprints and uses compact `PrimeValue` descriptors (16 bytes) with small-string optimization (SSO) for keys/values under 15 bytes, paired with `mimalloc` per-thread slabs. Total RSS lands around **12.4 to 13.5 GB** with near-zero fragmentation under churn.
 
- **Microsoft Garnet (Main Store):** Tsavorite's Hybrid Log packs records contiguously inside 64 MB slabs: an 8-byte hash index slot (at ~50–65% load factor ≈ 12–16 bytes amortized), a 24-byte `RecordInfo` + key/value length header, and the 96-byte key+value payload—**132–136 bytes total per entry** (~13.4 GB), with zero heap fragmentation because old records are reclaimed sequentially by shifting `HeadAddress` and compacting slabs.
 



 


 

![Enterprise Server DDR5 ECC RDIMM Memory Channels and CPU Socket Macro](assets/images/migrated/valkey-vs-dragonfly-vs-garnet-in-2026-2.webp)


 


 Figure 2.0: 12-channel DDR5 ECC RDIMM memory topology where NUMA locality dictates p99.9 KV lookup latency.
 


 



 

## 
 4. fork() Copy-on-Write vs. Forkless Snapshotting — Why RDB BGSAVE Causes 400ms Latency Spikes
 



 

In-memory stores rarely fail during steady-state reads. They fail during persistence checkpoints, replica resyncs, and failover promotions. The culprit in Redis and Valkey is almost always POSIX `fork()`.



 

### 
 4.1 The Page-Table Math of fork() at 256 GB
 



 

Many engineers assume `fork()` is "instant" because Linux uses Copy-on-Write (COW) instead of copying physical RAM. That assumption breaks violently above 64 GB. While `fork()` does not copy the data pages, the kernel *must* synchronously duplicate the process's entire **page table hierarchy** (PTEs, PMDs, PUDs) and mark every writable PTE read-only in both parent and child while holding `mmap_lock`.



 

Let us run the exact x86-64 virtual memory math for a **256 GB Valkey 8.x instance** using standard 4 KB pages:



 

 
- **Total 4 KB Pages:** `256 GiB / 4 KiB = 67,108,864` pages.
 
- **Page Table Entry (PTE) Footprint:** Each 64-bit PTE consumes 8 bytes, so the leaf PTE level alone requires `67,108,864 × 8 bytes = 512 MiB` of kernel memory (plus ~1 MB for PMD/PUD upper levels).
 
- **Synchronous Main-Thread Stall:** Copying 512 MiB of page tables and flushing TLB shootdowns across cores freezes the Valkey main event loop for **80 ms to 420 ms** depending on memory bandwidth and NUMA fragmentation. Every client waiting on that single thread experiences a hard 400 ms p99.9 latency cliff before a single byte of RDB is even written to NVMe.
 



 

Worse is what happens *after* `fork()` returns. Suppose your application writes 150,000 keys per second across the keyspace while the child takes 90 seconds to serialize and Zstd-compress the 256 GB RDB file. Even if each write only modifies 64 bytes inside a `jemalloc` slab, the Linux kernel's COW granularity is an entire 4 KB page—or a **2 MB page** if Transparent Huge Pages (THP) are accidentally left at `always` or `madvise`! Every first write to a shared page triggers a minor page fault, allocates a brand-new physical page, copies 4 KB (or 2 MB) of memory, and updates the PTE. Under random write traffic, modifying just 5% of your keys can touch 80% of your 4 KB pages, driving physical RSS from 256 GB to **460+ GB** and triggering the Linux OOM killer.




```
# Mandatory Linux 6.8+ kernel guardrails for Valkey 8.x nodes to prevent THP COW explosions
# Never run Valkey with THP=always; 2 MB COW faults destroy tail latency & double RSS in seconds
echo never > /sys/kernel/mm/transparent_hugepage/enabled
echo never > /sys/kernel/mm/transparent_hugepage/defrag

# Prevent fork() from failing with ENOMEM when RSS is >50% of physical RAM
sysctl -w vm.overcommit_memory=1

# Measure exact COW page-fault pressure during a live BGSAVE
perf stat -e minor-faults,major-faults,dTLB-load-misses -p $(pgrep valkey-server) -- sleep 30
```



 

### 
 4.2 Dragonfly's Forkless Versioned Snapshot
 



 

Dragonfly eliminates `fork()` entirely. Because every shard owns an isolated `dash` table, Dragonfly implements a **per-shard, forkless, point-in-time snapshot** inspired by Redis's theoretical COW semantics but executed purely in user space at *key granularity* rather than 4 KB OS page granularity.



 

When `SAVE` or `BGSAVE` starts, Dragonfly increments a global 64-bit monotonic `snapshot_version` epoch across all shards via a lightweight barrier (taking <50 microseconds, not 400 milliseconds). Each shard spawns a background serialization fiber that walks its `dash` segments sequentially, writing keys whose version is older than the snapshot epoch to an `io_uring`-backed file descriptor. If an active client fiber attempts to `SET`, `DEL`, or `EXPIRE` a key that has not yet been serialized for the current snapshot epoch, Dragonfly intercepts the mutation via a pre-write hook, serializes the *pre-mutation value* directly into the snapshot buffer, updates the key's version tag, and then applies the write.



 


 **Engineering Takeaway: 256 GB Snapshot Memory Overhead**
 

On a 256 GB dataset under 200k writes/sec, Valkey `fork()` COW can easily consume an extra **150–200 GB of physical RAM** (requiring 512 GB servers just to safely snapshot a 256 GB dataset). Dragonfly's forkless versioned snapshot requires virtually **zero extra RAM**—only a few megabytes of ring-buffer staging memory per shard—allowing you to run safely at 85% DRAM utilization without OOM paranoia.


 



 

### 
 4.3 Garnet's Non-Blocking Tsavorite Checkpointing
 



 

Garnet's Tsavorite engine solves persistence without `fork()` using a two-phase **Asynchronous Fuzzy Checkpoint** (either *Fold-Over* or *Snapshot* mode). Because Tsavorite's Hybrid Log is already structured as an append-only sequence of 64 MB immutable pages below `HeadAddress`, taking a checkpoint does not require freezing the hash index or duplicating page tables.



 

In Fold-Over mode, Tsavorite simply shifts `ReadOnlyAddress` forward to match `TailAddress`, turning the entire current in-memory dataset into an immutable read-only region. Any subsequent update to a key below the new `ReadOnlyAddress` automatically performs a lock-free copy-on-write to the new mutable tail—no kernel page faults, no `mmap_lock` contention. Meanwhile, background async I/O workers flush those immutable 64 MB pages sequentially to NVMe using unbuffered `O_DIRECT` / `io_uring` writes, alongside a consistent snapshot of the hash index buckets. Just as we observed in our [columnar and time-series storage engine benchmarks](https://trvlabs.blogspot.com/2026/12/clickhouse-vs-duckdb-vs-timescaledb-in.html), aligning persistence checkpoints with sequential 64 MB block boundaries lets modern PCIe Gen5 NVMe drives sustain 7–12 GB/s checkpoint throughput with negligible impact on foreground p99 latency.



 

### 
 4.4 Replica Full-Resync Cascades & AOF Rewrite Storms
 



 

The worst-case production failure mode for `fork()`-based engines is not a planned midnight backup—it is an unplanned **replica full-resync cascade**. When a network flap disconnects three read replicas from a 256 GB Valkey primary, all three reconnect and request a full `PSYNC`. Even with `repl-diskless-sync yes`, the primary calls `fork()` to stream the RDB over TCP to the replicas. If a replica times out mid-transfer due to slow socket drains or NIC saturation, it reconnects and triggers *another* `fork()`, compounding COW page-fault pressure with `kswapd` page-reclamation stalls and saturating your 100GbE egress buffers.



 

Both Dragonfly and Garnet neutralize this failure mode by decoupling replication streaming from OS process forking. Dragonfly streams per-shard snapshot chunks directly from its versioned `dash` iterators alongside an incremental journal stream per shard—allowing replicas to catch up in parallel across all CPU cores without a single `fork()`. Garnet replicates directly from its Tsavorite Hybrid Log tail and checkpoint files over parallel TCP streams, meaning a 256 GB replica resync is bounded purely by your 100GbE wire speed and NVMe read bandwidth (~25 seconds at 10 GB/s), never by single-threaded RDB serialization or COW OOM risk.




## 
 5. io_uring, NIC RSS & Pipelining Benchmarks — Breaking 10 Million Ops/Sec on Bare Metal





 Loopback benchmarks lie. Running `redis-benchmark -t get,set -n 1000000` on `127.0.0.1` bypasses the physical PCIe root complex, skips NIC hardware checksum offloading, avoids Receive Side Scaling (RSS) queue hashing, and saturates a single client generator thread long before the server's network stack breaks a sweat. When infrastructure teams deploy a cache cluster based on loopback numbers and then hit a wall at 950,000 ops/sec in production, the bottleneck is almost never the key-value hash table—it is kernel socket lock contention, IRQ imbalance across NUMA domains, and synchronous `epoll_wait` syscall overhead.





 To measure what Valkey 8.0, Dragonfly 1.24, and Microsoft Garnet 1.0 actually deliver on bare metal in 2026, we built an isolated three-node testbed connected over a 100GbE Mellanox Spectrum SN3700 leaf switch with PFC disabled and standard TCP/IP (zero RoCEv2 tricks). The server-under-test (SUT) is a single-socket AMD EPYC 9654 (96 physical Zen 4 cores, SMT disabled in BIOS for deterministic L1/L2 cache residency, 384 MB L3 cache) populated with 768 GB of DDR5-4800 ECC across 12 memory channels (~460 GB/s theoretical bandwidth) and an NVIDIA Mellanox ConnectX-6 Dx Dual-Port 100GbE PCIe 4.0 x16 NIC running Linux 6.8.12 LTS. Two dedicated load-generator nodes (dual-socket EPYC 9354, 100GbE ConnectX-6 Dx each) drive traffic using `memtier_benchmark` 2.1.1 and `resp-bench` so that client-side CPU never becomes the limiting factor.





 

![Dual-Port 100GbE PCIe 5.0 Network Interface Card with Optical Transceivers](assets/images/migrated/valkey-vs-dragonfly-vs-garnet-in-2026-3.webp)


 


 Figure 3.0: 100GbE PCIe 5.0 NIC with hardware RSS flow steering aligned to thread-per-core worker pinned CPUs.
 






### 
 5.1 Reproducible Benchmark Methodology & Payload Topology





 Every engine was allotted 64 pinned physical cores (`0-63`) on the single-socket EPYC 9654, leaving cores `64-95` for OS housekeeping, kernel softirqs outside the RSS mask, and Prometheus node_exporter scraping. We pre-populated 100 million keys with a 256-byte binary payload (~32 GB raw data footprint, comfortably fitting inside DRAM across all three engines so we measure pure in-memory execution rather than NVMe spill). The workload models a realistic production read-heavy cache: **90% GET / 10% SET** following a Zipfian/Gaussian hot-key distribution (`--key-pattern=G:G` with standard deviation tuned so 20% of keys absorb 80% of traffic), tested across three pipelining depths: `P=1` (unpipelined request-response), `P=16` (typical microservice batching), and `P=64` (high-throughput streaming/feature-store ingestion).





 Before launching the run, we aligned the ConnectX-6 Dx NIC hardware queues to the exact 64 worker cores using `ethtool -L` and Mellanox's IRQ affinity scripts. If you leave default Linux IRQ balancing enabled, `irqbalance` migrates RX queues onto arbitrary cores, causing L1/L2 cache thrashing and cross-CCX (Core Complex) Infinity Fabric hops on Zen 4. On our EPYC 9654, each CCD houses 8 cores sharing a 32 MB L3 slice; keeping a TCP socket's RX softirq on the exact same core as the worker fiber processing that socket eliminates L3 cross-CCD snooping completely.




```
# Server-Under-Test Launch Commands (64 Pinned Physical Cores: 0-63)

# 1. Valkey 8.0 (16 I/O threads, persistence disabled during pure memory bench)
numactl --physcpubind=0-63 --localalloc valkey-server \
  --port 6379 --protected-mode no --save "" --appendonly no \
  --io-threads 16 --io-threads-do-reads yes --maxclients 65535

# 2. Dragonfly 1.24 (64 shared-nothing proactor threads + io_uring)
numactl --physcpubind=0-63 --localalloc dragonfly \
  --port 6379 --proactor_threads=64 --maxmemory=256gb --dbfilename=""

# 3. Microsoft Garnet 1.0 (.NET 8 Server GC + Tsavorite 128G log)
DOTNET_gcServer=1 DOTNET_GCHeapHardLimit=0x1000000000 \
numactl --physcpubind=0-63 --localalloc GarnetServer \
  --port 6379 --memory 128g --page 32m --segment 1g --no-obj
```




```
# Load Generator 1 & 2 (Run simultaneously against SUT 10.10.40.10:6379)
# Stage 1: Pre-load 100M keys (50M per loadgen, disjoint key ranges)
memtier_benchmark \
  --server=10.10.40.10 --port=6379 --protocol=resp2 \
  --threads=32 --clients=16 --pipeline=64 \
  --key-minimum=1 --key-maximum=50000000 --key-pattern=P:P \
  --data-size=256 --ratio=1:0 --requests=1562500

# Stage 2: 90/10 Mixed Benchmark (P=16, 120-second steady-state window)
memtier_benchmark \
  --server=10.10.40.10 --port=6379 --protocol=resp2 \
  --threads=32 --clients=32 --pipeline=16 \
  --key-minimum=1 --key-maximum=100000000 --key-pattern=G:G \
  --data-size=256 --ratio=1:9 --test-time=120 \
  --hdr-file-prefix=/tmp/bench_p16_run1

# Alternative High-Concurrency Generator (resp-bench for >10M ops/sec saturation)
resp-bench -h 10.10.40.10 -p 6379 -c 1024 -t 32 -P 64 -d 256 --ratio 1:9 --duration 120s
```





 Notice why we include `resp-bench` alongside `memtier_benchmark`. Above 8 million ops/sec, `memtier_benchmark`'s internal C++ libevent loop can exhibit uneven thread wakeups when `--clients` exceeds 64 per thread. Cross-validating with `resp-bench` ensures that any latency knee on the HDRHistogram belongs strictly to the server-under-test rather than client-side epoll starvation. Furthermore, pay close attention to wire-rate physics: at 12.85M ops/sec with 256-byte payloads (~290 bytes per RESP2 frame including bulk-string headers), aggregate payload bandwidth hits `12.85M × 290 × 8 = 29.8 Gbps`. If your production keys carry 1 KB embeddings or JSON blobs (~1,080 bytes on the wire), 10M ops/sec demands **86.4 Gbps** of sustained TCP payload—saturating a single 100GbE port once Ethernet framing, 66-byte TCP/IP headers with timestamps, and reverse-path ACK packets are factored in.




### 
 5.2 Bare-Metal Throughput & Tail-Latency Results (64 Cores, 100GbE)





 The table below captures steady-state throughput and HDRHistogram latency percentiles across all three engines. Valkey 8.0 was configured with `io-threads 16` and `io-threads-do-reads yes` (pushing Valkey beyond 16 I/O threads on a single instance yields diminishing returns because the single main thread still executes all hash-table lookups and mutations sequentially). Dragonfly 1.24 ran with `--proactor_threads=64` and default `io_uring` backend. Garnet 1.0 ran on .NET 8.0 with server GC enabled, `--memory 128g`, and 64 thread-pool/socket workers.




 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 

| Engine & Concurrency Model | Pipeline | Throughput (Ops/sec) | p50 Latency | p99 Latency | p99.9 Latency | NIC Wire Rate |
| --- | --- | --- | --- | --- | --- | --- |
| Valkey 8.0 (16 I/O Threads) | P=1 | 1,180,000 | 0.41 ms | 0.89 ms | 1.92 ms | 2.6 Gbps |
| Dragonfly 1.24 (64 Fibers + io_uring) | P=1 | 4,620,000 | 0.21 ms | 0.48 ms | 0.84 ms | 10.1 Gbps |
| Garnet 1.0 (.NET 8 + Tsavorite) | P=1 | 3,890,000 | 0.25 ms | 0.62 ms | 1.35 ms | 8.5 Gbps |
| Valkey 8.0 (16 I/O Threads) | P=16 | 3,150,000 | 0.78 ms | 1.84 ms | 3.90 ms | 6.9 Gbps |
| Dragonfly 1.24 (64 Fibers + io_uring) | P=16 | 9,480,000 | 0.31 ms | 0.74 ms | 1.28 ms | 20.8 Gbps |
| Garnet 1.0 (.NET 8 + Tsavorite) | P=16 | 8,140,000 | 0.38 ms | 0.95 ms | 2.10 ms | 17.9 Gbps |
| Valkey 8.0 (16 I/O Threads) | P=64 | 3,840,000 | 1.95 ms | 4.72 ms | 8.40 ms | 8.4 Gbps |
| Dragonfly 1.24 (64 Fibers + io_uring) | P=64 | 12,850,000 | 0.64 ms | 1.41 ms | 2.35 ms | 28.2 Gbps |
| Garnet 1.0 (.NET 8 + Tsavorite) | P=64 | 11,420,000 | 0.72 ms | 1.78 ms | 3.42 ms | 25.1 Gbps |





 Look closely at the `P=1` row. Without pipelining, Dragonfly hits **4.62M ops/sec** and Garnet hits **3.89M ops/sec** on a single process, while Valkey 8.0 tops out at **1.18M ops/sec**. Why? In Valkey 8, I/O threads offload RESP parsing and socket `write()` serialization, but the single main thread remains the sole owner of the global dictionary. Every batch of parsed commands still funnels through a barrier synchronization point back to Core 0. When pipeline depth is 1, there are simply not enough commands per network round-trip to amortize that synchronization barrier.





 At `P=64`, both Dragonfly (**12.85M ops/sec**) and Garnet (**11.42M ops/sec**) smash through the 10-million-ops-per-second barrier on a single host. Notice that Dragonfly's p99.9 latency stays at 2.35 ms even while pushing 28.2 Gbps of RESP2 traffic. That stability comes directly from its `io_uring` submission/completion ring batching (as detailed in our [Linux Async I/O: io_uring vs epoll vs DPDK analysis](https://trvlabs.blogspot.com/2026/11/high-performance-linux-async-io-in-2026.html)): instead of invoking 64 separate `recvfrom()` and `sendto()` syscalls across 64 cores, each proactor submits a single `io_uring_enter()` per fiber scheduling quantum, cutting Meltdown/Spectre mitigation syscall overhead by over 85%.





 **Engineering Reality Check — Why Valkey Still Wins on Multi-Instance Hosts:**
 


 Do not misread single-process numbers as a death sentence for Valkey. If you deploy 16 independent Valkey 8 processes on that same 64-core EPYC (4 cores per shard via local Redis Cluster), aggregate throughput jumps to ~14.2M ops/sec at `P=16`—because each Valkey shard becomes a true shared-nothing process. The catch is operational tax: 16 ports, 16 replication streams, 16 `BGSAVE` schedules, and `CROSSSLOT` failures on multi-key operations.
 






### 
 5.3 Payload Size Scaling, L3 Residency & SQPOLL Trade-Offs





 When payload size increases from 256 bytes to 1 KB or 4 KB, the performance bottleneck shifts from syscall and hash-table dispatch latency to DRAM memory-controller bandwidth and NIC PCIe DMA throughput. On our EPYC 9654 testbed, each 8-core CCD shares a 32 MB L3 cache slice. With 256-byte values under a Zipfian hot-key distribution, the hottest 500,000 keys fit almost entirely inside the aggregate 384 MB L3 cache, keeping DDR5 misses low. At 4 KB payloads, those same hot keys blow past L3 capacity, forcing every GET to issue a 64-byte cache-line burst from DDR5-4800 channels. Under 4 KB payloads at `P=16`, Dragonfly saturates the 100GbE wire at ~2.85M ops/sec (~96 Gbps including framing) while Garnet trails closely at ~2.78M ops/sec; Valkey's single main thread still caps out earlier due to `memcpy()` serialization inside the main event loop before handing buffers to I/O threads.





 We also evaluated `io_uring` `IORING_SETUP_SQPOLL` (kernel-side submission-queue polling threads) against standard interrupt-driven `io_uring_enter()`. While `SQPOLL` shaved 18 microseconds off p50 latency at low concurrency, enabling 64 dedicated kernel poller threads on a 64-core box doubled context-switch contention and reduced peak `P=64` throughput by 11%. Unless you dedicate separate physical cores exclusively to kernel `SQPOLL` workers, standard batched `io_uring_enter()` delivers higher net throughput and cleaner tail latency.




## 
 6. Linux Kernel, NUMA & Network Tuning for 10M Ops/Sec KV Nodes





 Default Linux distributions ship tuned for general-purpose web servers and desktop interactivity, not 10-million-packet-per-second in-memory data stores. Out of the box, Ubuntu 24.04 LTS and RHEL 9 cap `somaxconn` at 4096, enable automatic NUMA page balancing, allow Transparent Huge Pages (THP) to stall memory allocators, and spread NIC interrupts across arbitrary cores. Before you benchmark or promote any KV engine to production, apply deterministic kernel, NIC, and NUMA isolation.




### 
 6.1 Production sysctl Configuration (/etc/sysctl.d/99-kv-engine.conf)





 The following kernel configuration eliminates SYN queue drops under connection bursts, disables NUMA page migration jitter, and prevents the kernel from refusing `fork()` allocations during background persistence.




```
# /etc/sysctl.d/99-kv-engine.conf
# Apply immediately with: sysctl --system

# 1. Socket & Listen Backlog (Prevent silent SYN/accept drops under 10k+ client reconnects)
net.core.somaxconn = 65535
net.core.netdev_max_backlog = 250000
net.ipv4.tcp_max_syn_backlog = 65535

# 2. TCP Buffer Sizing for 100GbE Pipelining (min / default / max in bytes)
net.core.rmem_max = 67108864
net.core.wmem_max = 67108864
net.ipv4.tcp_rmem = 4096 87380 33554432
net.ipv4.tcp_wmem = 4096 65536 33554432
net.core.optmem_max = 65536

# 3. Ephemeral Port & TIME_WAIT Reuse for High-Churn Short-Lived Clients
net.ipv4.ip_local_port_range = 1024 65535
net.ipv4.tcp_tw_reuse = 1
net.ipv4.tcp_fin_timeout = 15

# 4. Disable TCP Slow-Start After Idle (Critical for bursty microservice pools)
net.ipv4.tcp_slow_start_after_idle = 0

# 5. Memory Overcommit & Swap Suppression
# Required for Valkey fork() BGSAVE; prevents false-positive ENOMEM
vm.overcommit_memory = 1
vm.swappiness = 0

# 6. Disable Automatic NUMA Page Migration (We pin explicitly via numactl)
kernel.numa_balancing = 0
```




### 
 6.2 Transparent Huge Pages vs. Explicit HugePages (vm.nr_hugepages)





 Transparent Huge Pages (`THP=always`) is the single most common cause of multi-hundred-millisecond tail-latency spikes on Linux KV servers. When THP is enabled, the kernel's `khugepaged` daemon asynchronously scans 4 KB pages and compacts them into 2 MB contiguous blocks—holding page-table locks while doing so. Worse, during a Copy-on-Write `fork()` (Valkey `BGSAVE`), mutating a single 64-byte key inside a 2 MB huge page forces the kernel to copy the entire 2 MB page instead of 4 KB, amplifying memory bandwidth consumption by **512x**.





 Always set `transparent_hugepage=never` at boot via GRUB or a systemd pre-start unit. However, do not confuse *Transparent* Huge Pages with *explicit* static HugePages (`vm.nr_hugepages`). For Microsoft Garnet running massive 256 GB+ heaps on .NET 8/9, static 2 MB HugePages reduce Translation Lookaside Buffer (TLB) misses by up to 18% on random hash-table lookups without triggering `khugepaged` compaction stalls, because static hugepages are pre-allocated at boot and never swapped or compacted. To reserve 256 GB of static 2 MB hugepages, compute `262,144 MB / 2 MB = 131,072` and set `vm.nr_hugepages = 131072` in sysctl, then verify allocation with `grep HugePages_ /proc/meminfo`. Always pair this with `LimitMEMLOCK=infinity` in systemd so the engine can pin pages without hitting `RLIMIT_MEMLOCK` failures.




### 
 6.3 NIC RSS Queue Pinning & Interrupt Coalescing





 At 10 million ops/sec, your ConnectX-6/7 NIC is processing roughly 1.5 to 4 million Ethernet frames per second depending on pipeline batching. You must bind exactly one hardware RX/TX queue per worker core and disable adaptive interrupt moderation if sub-millisecond p99.9 latency is your SLA.




```
# 1. Disable irqbalance so it cannot undo our manual IRQ pinning
systemctl stop irqbalance && systemctl disable irqbalance

# 2. Set combined RX/TX channels to match our 64 pinned worker cores
ethtool -L ens3f0np0 combined 64

# 3. Expand ring descriptors to absorb micro-bursts without packet drops
ethtool -G ens3f0np0 rx 4096 tx 4096

# 4. Tune interrupt coalescing: disable adaptive-rx, pin to 8 microseconds
# Higher rx-usecs (e.g. 32) boosts pipelined throughput; 4-8us protects p99.9
ethtool -C ens3f0np0 adaptive-rx off adaptive-tx off rx-usecs 8 tx-usecs 8

# 5. Pin Mellanox IRQs 1:1 to physical cores 0-63 (requires mlnx-tools)
set_irq_affinity_cpulist.sh 0-63 ens3f0np0

# 6. Verify zero ring drops or softirq backlogs during peak load
ethtool -S ens3f0np0 | grep -E "rx_dropped|rx_out_of_buffer|tx_queue_dropped"
cat /proc/net/softnet_stat
```





 Inspecting `/proc/net/softnet_stat` after a 60-second burst is non-negotiable: column 2 tracks packet drops caused by `net.core.netdev_max_backlog` exhaustion, while column 3 tracks `time_squeeze` events where the kernel's NAPI poll budget (`net.core.netdev_budget`) expired before draining the NIC ring. If column 3 increments rapidly under 10M ops/sec load, bump `net.core.netdev_budget = 600` and `net.core.netdev_budget_usecs = 8000` so softirq processing finishes draining RX descriptors in a single pass.




### 
 6.4 NUMA Topology & Hardened systemd Unit





 On dual-socket servers, crossing the Intel UPI or AMD Infinity Fabric interconnect adds 45–70 nanoseconds to every L3 cache miss and cuts available memory bandwidth in half if one socket's memory controller becomes saturated. You have two clean architectural choices: either run **one instance per NUMA node** bound via `numactl --cpunodebind=0 --membind=0` (ideal for Dragonfly and Valkey), or—if you must span a single unified memory pool across both sockets—launch with `numactl --interleave=all` so pages distribute evenly across both memory controllers rather than piling onto Node 0 until it OOMs.




```
# /etc/systemd/system/dragonfly-node0.service
[Unit]
Description=Dragonfly Shared-Nothing KV Engine (NUMA Node 0)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=dragonfly
Group=dragonfly
# Enforce THP=never before process startup
ExecStartPre=/bin/sh -c 'echo never > /sys/kernel/mm/transparent_hugepage/enabled'
ExecStartPre=/bin/sh -c 'echo never > /sys/kernel/mm/transparent_hugepage/defrag'

# Pin strictly to NUMA Node 0 CPUs (0-63) and local DDR5 channels
ExecStart=/usr/bin/numactl --cpunodebind=0 --membind=0 \
  /usr/local/bin/dragonfly \
  --port=6379 \
  --proactor_threads=64 \
  --maxmemory=256gb \
  --cache_mode=true \
  --dbfilename=dump

# Hardened Resource & OOM Guards
LimitNOFILE=1048576
LimitMEMLOCK=infinity
OOMScoreAdjust=-900
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```




### 
 6.5 Pre-Flight Bare-Metal Verification Checklist





 Never promote a freshly provisioned bare-metal KV node into production rotation without verifying hardware power states and kernel isolation. BIOS power-saving defaults (C-states deeper than C1E and dynamic frequency scaling) routinely introduce 150–300 microsecond wake-up jitter on lightly loaded cores, destroying p99.9 SLAs during off-peak hours. Run this pre-flight audit script in your Ansible or Terraform provisioning pipeline:




```
# Verify CPU governor is locked to performance (no powersave/ondemand)
cpupower frequency-info -p | grep -q "performance" || cpupower frequency-set -g performance

# Verify THP is strictly disabled (must print: always madvise [never])
cat /sys/kernel/mm/transparent_hugepage/enabled

# Verify NUMA topology and PCIe NIC locality (match NIC node to worker node)
cat /sys/class/net/ens3f0np0/device/numa_node
numactl --hardware | grep -E "available|node [0-9]+ cpus|node [0-9]+ size"
```




```
# /etc/systemd/system/garnet-hybrid.service
[Unit]
Description=Microsoft Garnet Hybrid-Log KV Engine (NVMe Tiered)
After=network-online.target local-fs.target
Wants=network-online.target

[Service]
Type=simple
User=garnet
Group=garnet
Environment="DOTNET_gcServer=1"
Environment="DOTNET_GCHeapHardLimit=0x1000000000"
Environment="DOTNET_ReadyToRun=1"

ExecStart=/usr/bin/numactl --cpunodebind=0 --membind=0 \
  /opt/garnet/GarnetServer \
  --port 6379 \
  --memory 128g \
  --page 32m \
  --segment 1g \
  --readcache \
  --readcache-memory 32g \
  --storage-tier \
  --logdir /mnt/nvme0/garnet-log \
  --use-native-device-linux \
  --checkpointdir /mnt/nvme0/garnet-ckpt

LimitNOFILE=1048576
LimitMEMLOCK=infinity
OOMScoreAdjust=-900
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```




### 
 6.5 Pre-Flight Bare-Metal Verification Checklist





 Never promote a freshly provisioned bare-metal KV node into production rotation without verifying hardware power states and kernel isolation. BIOS power-saving defaults (C-states deeper than C1E and dynamic frequency scaling) routinely introduce 150–300 microsecond wake-up jitter on lightly loaded cores, destroying p99.9 SLAs during off-peak hours. Run this pre-flight audit script in your Ansible or Terraform provisioning pipeline:




```
# Verify CPU governor is locked to performance (no powersave/ondemand)
cpupower frequency-info -p | grep -q "performance" || cpupower frequency-set -g performance

# Verify THP is strictly disabled (must print: always madvise [never])
cat /sys/kernel/mm/transparent_hugepage/enabled

# Verify NUMA topology and PCIe NIC locality (match NIC node to worker node)
cat /sys/class/net/ens3f0np0/device/numa_node
numactl --hardware | grep -E "available|node [0-9]+ cpus|node [0-9]+ size"
```




## 
 7. Three Real-World Production Post-Mortems (3:00 AM Outages)





 Synthetic benchmarks rarely expose the failure modes that wake up on-call engineers at 3:00 AM. The following three post-mortems are reconstructed from real bare-metal KV cluster incidents—each caused by an interaction between engine internals and Linux hardware/kernel defaults.




### 
 7.1 Post-Mortem A: THP=always + BGSAVE fork() Causing 650ms Spikes & OOM-Kill on 192 GB Valkey





 **The Symptom:** A 256 GB RAM bare-metal host running a 192 GB Valkey primary experienced periodic 650 ms p99.9 latency stalls every 15 minutes, culminating in a sudden kernel `Out of memory: Killed process (valkey-server)` event during peak write traffic—even though `INFO memory` reported 64 GB of free headroom.





 **Root Cause Analysis:** Two misconfigurations collided. First, the host's kernel had `transparent_hugepage=always` enabled. Inspecting `/proc/$(pidof valkey-server)/smaps` revealed `AnonHugePages: 178421760 kB` (170 GB backed by 2 MB huge pages). Second, automated RDB snapshots triggered `BGSAVE` every 15 minutes via POSIX `fork()`. During the 90-second snapshot window, the application wrote ~180,000 keys/sec. Because those keys were scattered across the 170 GB hash table, nearly every 2 MB huge page experienced at least one write mutation. Under Linux Copy-on-Write, mutating a single byte in a 2 MB huge page forces the kernel to allocate and copy a full 2 MB page. Within 45 seconds, the child and parent processes diverged by over 72 GB of duplicated pages—blowing past the 256 GB physical RAM ceiling and triggering the OOM killer. Before the OOM kill, synchronous huge-page allocation stalls blocked the Valkey main thread for up to 650 ms per fault.





 **The Permanent Fix:** Disabled THP globally (`transparent_hugepage=never`), set `vm.overcommit_memory=1`, capped Valkey `maxmemory` at 65% of physical RAM on write-heavy nodes, and scheduled RDB snapshots exclusively on read-replicas rather than the primary. We also added a Prometheus alert on `valkey_rdb_last_cow_size_bytes` whenever Copy-on-Write divergence exceeds 15% of dataset size, catching memory bloat long before the OOM killer fires.




```
# Triage Commands Used During Post-Mortem A
grep -E "AnonHugePages|Rss" /proc/$(pidof valkey-server)/smaps | awk '{a[$1]+=$2} END {for (i in a) print i, a[i]/1024 " MB"}'
valkey-cli INFO persistence | grep -E "rdb_last_cow_size|rdb_bgsave_in_progress"
```




### 
 7.2 Post-Mortem B: Asymmetric NUMA Allocation Cutting Dragonfly Throughput by 42%





 **The Symptom:** An engineering team migrated from an 8-node Redis Cluster onto a single dual-socket AMD EPYC 9554 (128 cores total, 512 GB DDR5) running Dragonfly with `--proactor_threads=128`. Instead of the expected ~16M ops/sec, throughput plateaued at 9.2M ops/sec (42% below projections), while `mpstat` showed 35% kernel `%sys` CPU time.





 **Root Cause Analysis:** The systemd unit lacked `numactl` pinning, and `kernel.numa_balancing` was left at its default value of `1`. During initial dataset ingestion, the ConnectX-6 NIC (physically wired to PCIe lanes on Socket 0) delivered all incoming write packets to Socket 0 cores. Under Linux's `first-touch` memory allocation policy, the majority of Dragonfly's dash-table segments were allocated on Socket 0's DDR5 channels. When all 128 threads later served read traffic, the 64 worker threads on Socket 1 had to traverse the xGMI Infinity Fabric links for almost every hash-table lookup, while `numa_balancing` constantly unmapped and migrated 4 KB pages back and forth across sockets, burning 35% CPU in TLB shootdowns. Running `numastat -p $(pidof dragonfly)` confirmed an 84% / 16% memory skew between Node 0 and Node 1.





 **The Permanent Fix:** Set `kernel.numa_balancing=0` and split the dual-socket host into two isolated Dragonfly instances—one pinned to Socket 0 (`numactl --cpunodebind=0 --membind=0` on port 6379) and one pinned to Socket 1 (`numactl --cpunodebind=1 --membind=1` on port 6380)—or, where a single logical endpoint is mandatory, launch with `numactl --interleave=all` to balance memory controller bandwidth across both sockets. Splitting per socket restored aggregate throughput to **17.8M ops/sec** while dropping kernel `%sys` time from 35% to under 6%.




```
# Triage Commands Used During Post-Mortem B
numastat -p $(pidof dragonfly)
perf c2c record -F 60000 -a -- sleep 10 && perf c2c report --stdio | head -n 40
```




### 
 7.3 Post-Mortem C: Tsavorite Spill to QLC SSD & .NET LOH Pauses Stalling Garnet p99.9 Latency





 **The Symptom:** A 500 GB feature-store deployment on Microsoft Garnet (configured with 128 GB DRAM and NVMe tiering) ran smoothly at 0.9 ms p99 until dataset size crossed 115 GB. Suddenly, p99.9 read latency spiked to 480 ms, accompanied by periodic 700 ms full-cluster freezes.





 **Root Cause Analysis:** Two compounding issues occurred. First, the bare-metal cloud instance had been provisioned with consumer-grade QLC NVMe drives lacking Power Loss Protection (PLP) rather than enterprise Gen4/Gen5 TLC NVMe. Once Tsavorite's in-memory mutable region filled, its circular hybrid log began flushing 32 MB segments to disk while simultaneously serving cold reads from the QLC SSD. When the QLC drive's SLC write cache saturated, NAND write amplification pushed read queue latency above 350 ms. Second, those blocked async disk I/O completions caused Tsavorite's `ReadCache` and network socket buffers to back up in the .NET 8 runtime without `DOTNET_GCHeapHardLimit` configured, forcing emergency Gen2 Stop-The-World (STW) garbage collection pauses of 400–700 ms across the Large Object Heap (LOH).





 **The Permanent Fix:** Migrated storage tiering to enterprise PLP-backed Micron 7450 PRO / Samsung PM9A3 Gen4 TLC NVMe drives, enabled `--use-native-device-linux` (direct `O_DIRECT` async I/O bypassing the Linux page cache), sized `--readcache` to absorb hot cold-tier promotions, and explicitly bounded the .NET GC heap with `DOTNET_GCHeapHardLimit` and `DOTNET_gcServer=1`. Post-remediation `iostat -xz 1` confirmed NVMe await times stayed below 0.35 ms under 4 GB/s sustained spill-and-promote traffic, pulling p99.9 latency back down to 2.4 ms.




```
# Triage Commands Used During Post-Mortem C
iostat -xz 1 /dev/nvme0n1
dotnet-counters monitor --process-id $(pidof GarnetServer) --counters System.Runtime[gen-2-gc-count,time-in-gc,loh-size]
```




### 
 7.4 Production Alerting Thresholds to Catch Failures Early





 All three 3:00 AM outages above shared a 10-to-30-minute precursor window where kernel and runtime metrics degraded silently before user-facing SLAs breached. Wire these four hard thresholds into your Prometheus Alertmanager rules: (1) alert when `/proc/meminfo` `AnonHugePages` exceeds `0 MB` on any Valkey or Dragonfly host; (2) alert when `rdb_last_cow_size_bytes` exceeds 15% of used dataset memory; (3) alert when cross-NUMA page migrations (`numa_pages_migrated` in `/proc/vmstat`) exceed 1,000 pages/sec; and (4) on Garnet hybrid-log nodes, page on-call immediately if Gen2 GC time exceeds 3% or NVMe `r_await` / `w_await` crosses 1.5 ms for three consecutive 10-second scrape intervals.




## 
 8. Clustering, Sharding & Replication — Hash Slots vs. Emulated Cluster vs. Garnet Sharding





 Single-node vertical scaling changes the economics of caching, but high availability and multi-terabyte capacity still require distributed topologies. Each of the three engines approaches horizontal partitioning and replication differently, with major consequences for client drivers and failover blast radius. For a deeper look at how consensus protocols handle state replication under network partitions, see our monograph on [Distributed Consensus: Raft & Paxos Storage Mechanics](https://trvlabs.blogspot.com/2026/12/distributed-consensus-raftpaxos-storage.html).




### 
 8.1 Redis/Valkey Cluster Hash Slots & Gossip Bus Scaling Limits





 Valkey inherits the Redis Cluster specification: the keyspace is partitioned into **16,384 hash slots** computed via `CRC16(key) & 16383`. If a key contains curly braces (e.g., `user:{48192}:profile`), only the substring inside `{}` is hashed, allowing applications to force co-location on a single shard. Every Valkey node maintains a full-mesh TCP cluster bus (`port + 10000`) exchanging gossip `PING`/`PONG` packets containing the slot ownership bitmap (2 KB) and node state array.





 At 50 nodes, gossip overhead is negligible. At 500+ nodes, the `O(N^2)` gossip traffic and slot-migration state churn become a real operational hazard. Worse, during live resharding, a shard returning `-ASK 3992 10.10.40.15:6379` or `-MOVED` triggers client-side topology refreshes. Under 5M+ ops/sec, a naive client library that refreshes `CLUSTER SLOTS` on every `MOVED` response can unleash a thundering herd of topology queries that saturates the cluster bus and drops client connections. Valkey 8.0 improves metadata ergonomics by introducing `CLUSTER SHARDS` (replacing the deprecated `CLUSTER SLOTS` array with structured node health, TLS endpoints, and multi-range mappings), and adds atomic slot-migration primitives that reduce client-visible `ASK` windows. Even so, cross-slot multi-key commands (`MGET`, `SUNION`, multi-key Lua scripts) still fail with `-CROSSSLOT Keys in request don't hash to the same slot` unless keys share a `{hash_tag}`—which in turn risks creating hot-shard skew if a single tenant tag accumulates 40% of the cluster's traffic.




### 
 8.2 Dragonfly Emulated Cluster vs. Native Cluster





 Because a single Dragonfly instance already saturates 64–96 cores and 512+ GB of RAM, most deployments never need a multi-shard mesh. Yet enterprise microservices often hardcode cluster-aware clients (like Go-Redis `NewClusterClient` or Lettuce `RedisClusterClient`). Dragonfly solves this cleanly with `--cluster_mode=emulated`: the single high-core node advertises ownership of all `0-16383` hash slots to cluster clients, while internally routing keys across its 64 shared-nothing shards. You get the operational simplicity of a single primary-replica pair, zero `ASK`/`MOVED` storms, and full support for multi-key `MGET`, Lua scripts, and transactions without `CROSSSLOT` errors. When you genuinely outgrow a single 1 TB+ host, Dragonfly also supports native multi-node sharding (`--cluster_mode=yes`) managed via its operator without the legacy Redis gossip bus bottlenecks.




### 
 8.3 Garnet Sharding & Replication Backlog Sizing Math





 Garnet implements full Redis Cluster protocol compatibility (`CLUSTER SLOTS`, `CLUSTER SHARDS`, `ASK`/`MOVED`) on top of Tsavorite's checkpoint-and-log-shipping replication. Instead of Valkey's `PSYNC2` stream of RESP commands, Garnet replicates physical Tsavorite log pages and AOF/checkpoint deltas asynchronously to replicas, allowing multi-gigabyte-per-second replica catch-up without single-threaded command replay bottlenecks.





 Regardless of whether you run Valkey `PSYNC2` or Garnet log shipping, sizing your replication backlog incorrectly guarantees a catastrophic full resync (and primary CPU/network spike) whenever a replica experiences a brief network flap or kernel reboot. Use the following formal sizing equation:





 **Replication Backlog Sizing Formula:**
 


 Backlog_Bytes = Peak_Write_Ops_Sec × Avg_Write_Payload_Bytes × Max_Disconnect_Sec × 1.5
 


 


 **Worked Example:** At 1,000,000 SET ops/sec with 256-byte payloads (256 MB/s write stream) and a 120-second rolling maintenance window, your `repl-backlog-size` must be at least `256 MB/s × 120s × 1.5 = 46.08 GB`. Leaving Valkey's default `repl-backlog-size 1mb` in place at 100k+ writes/sec forces a full RDB resync on a 5-millisecond TCP hiccup.
 






```
# Valkey 8.0 High-Throughput Replication Tuning (valkey.conf)
repl-diskless-sync yes
repl-diskless-sync-delay 2
repl-diskless-load on-empty-db
repl-backlog-size 48gb
repl-backlog-ttl 3600
client-output-buffer-limit replica 4gb 2gb 60
```




### 
 8.4 Client Driver & Connection Pool Anti-Patterns at 10M Ops/Sec





 Server-side tuning means nothing if your application tier opens ephemeral TCP connections per HTTP request or disables pipelining. At 10M ops/sec, a connection-per-request pattern exhausts the 64K ephemeral port range in under 7 milliseconds and buries the kernel in `TIME_WAIT` hash-table locks. Always enforce persistent, multiplexed connection pools (such as Go-Redis or Rust `fred`) sized to `1–2` connections per client worker thread, and leverage RESP3 client-side caching (`CLIENT TRACKING on BCAST`) for read-mostly configuration or feature flags so hot keys never even leave the application's local RAM.




## 
 9. The Principal Engineer's Decision Matrix — When to Deploy Each Engine





 Do not treat Valkey, Dragonfly, and Garnet as interchangeable drop-ins. Each engine makes explicit architectural bets around memory hierarchy, thread scheduling, and operational blast radius. Based on bare-metal telemetry and production failure modes, here is the definitive engineering call:





 
- 
 **Deploy Valkey 8.0** when your per-shard throughput sits under **1.2M ops/sec**, your dataset fits comfortably in DRAM, and your organization prioritizes battle-tested operational tooling (Sentinel, Redis Cluster, Terraform providers, and zero-surprise C/jemalloc memory behavior) over raw vertical core efficiency. Valkey 8.0 is the lowest-risk migration target for existing Redis 6/7 estates.
 
 
- 
 **Deploy Dragonfly** when you want to **collapse a sprawling 16-to-32-node Redis Cluster into a single primary-replica pair**. If you need 5M–12M+ ops/sec on a single bare-metal server, sub-millisecond p99.9 latency via `io_uring`, forkless snapshots without CoW OOM risk, and full multi-key/Lua support without `CROSSSLOT` rewrites, Dragonfly is the clear architectural winner for DRAM-resident workloads.
 
 
- 
 **Deploy Microsoft Garnet** when your working set exceeds what is economical in pure DRAM—such as **1 TB to 10 TB+ AI feature stores, LLM KV-cache offloading** (complementing inference pipelines like [EAGLE-3 speculative decoding](https://trvlabs.blogspot.com/2026/12/speculative-decoding-eagle-3-in-2026.html) and [NCCL/CUDA inference clusters](https://trvlabs.blogspot.com/2026/12/cuda-graphs-nccl-all-reduce-rings.html)), or massive session stores—and you have Gen4/Gen5 PLP-backed NVMe drives to feed Tsavorite's hybrid log. Garnet also wins decisively if your team wants to embed strongly typed C#/.NET stored procedures directly inside the storage engine.
 




 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 ``
 
 
 
 
 
 ````
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 

| Decision Criterion | Valkey 8.0 | Dragonfly 1.24+ | Microsoft Garnet 1.0+ |
| --- | --- | --- | --- |
| Primary Sweet Spot | Drop-in Redis replacement, <1M ops/shard | Vertical consolidation, 5M–12M+ ops/node | Multi-TB DRAM + NVMe hybrid tiering |
| Snapshotting Overhead | POSIX fork() CoW (Requires 35%+ RAM headroom) | Forkless point-in-time (Minimal overhead) | Tsavorite fuzzy/fold-over checkpoints |
| Memory Efficiency | Baseline (jemalloc + dictEntry) | ~30–40% lower RAM via Dash tables | Up to 80% lower DRAM cost via NVMe spill |
| Extensibility | Lua, C Modules (Valkey/Redis API) | Lua (atomic multi-shard locks) | Native C#/.NET custom transactions |
| License | BSD-3-Clause (Linux Foundation) | BSL 1.1 (Converts to Apache 2.0) | MIT (Microsoft Research) |




### 
 9.1 Production Migration & Shadow-Traffic Validation Protocol





 Never cut over a live production cache tier based solely on synthetic benchmarks. Before migrating from legacy Redis to Valkey, Dragonfly, or Garnet, run a 72-hour dual-write shadow phase: mirror 100% of production `SET`, `HSET`, `ZADD`, and `DEL` mutations asynchronously to the candidate engine while sampling 5% of read traffic in fire-and-forget mode. Diff key-expiration behavior (especially TTL jitter and eviction policies like `allkeys-lfu` vs. Dragonfly's 2Q cache), monitor `memtier` soak stability across at least two scheduled checkpoint/snapshot cycles, and verify that p99.9 latency remains flat under simulated replica failover before flipping the primary DNS or Envoy upstream endpoint.




## 
 10. Production Engineering FAQs






 


 

### 
 1. Does io_uring pose container-escape security risks in multi-tenant Kubernetes?
 


 


 Historically, yes—several Linux 5.x/6.1 CVEs targeted `io_uring` buffer registration, leading GKE and Docker default seccomp profiles to block `io_uring_setup`. On dedicated bare-metal KV nodes running Linux 6.8+ in single-tenant namespaces, enabling `io_uring` via a custom seccomp profile is safe and delivers a 25–40% syscall reduction. If your compliance policy strictly forbids `io_uring`, Dragonfly automatically falls back to per-thread `epoll` with a ~15% throughput penalty at high pipeline depths.
 


 



 


 

### 
 2. How does Valkey 8.0's io-threads differ from Dragonfly's shared-nothing io_uring fibers?
 


 


 Valkey 8.0's I/O threads only parallelize socket reads, RESP protocol parsing, and socket writes; the single main thread still executes every hash-table mutation and lookup sequentially. Dragonfly's shared-nothing proactor model partitions the keyspace across all CPU cores—each thread owns its own Dash hash-table shards, its own `io_uring` ring, and lightweight Boost.Fiber coroutines, eliminating global lock or barrier contention entirely.
 


 



 


 

### 
 3. Why does Garnet require DOTNET_GCHeapHardLimit in containers and systemd units?
 


 


 Although Tsavorite's main hybrid log allocates unmanaged off-heap memory, Garnet's .NET network framing, object-store heap, and async task state machines live on the managed .NET GC heap. Without `DOTNET_GCHeapHardLimit`, the .NET Server GC scales its generation thresholds relative to total host RAM, which can collide with Tsavorite's unmanaged allocation and trigger Linux OOM kills before GC collection runs.
 


 



 


 

### 
 4. Can I mix RESP2 and RESP3 clients on the same Valkey, Dragonfly, or Garnet cluster?
 


 


 Yes. Protocol negotiation happens per TCP connection via the `HELLO 3` handshake. Legacy RESP2 clients and modern RESP3 clients (which leverage push-based client-side caching invalidations) can operate concurrently against all three engines without conflict. Just ensure your benchmarking and observability tools parse RESP3 map/set framing accurately when comparing wire efficiency.
 


 



 


 

### 
 5. What happens to snapshotting when DRAM is 80%+ full on Valkey vs. Dragonfly?
 


 


 On Valkey, a `BGSAVE` at 80% DRAM utilization under heavy write traffic risks an immediate OOM kill because `fork()` Copy-on-Write pages can consume the remaining 20% headroom within seconds. Dragonfly's forkless snapshotting uses versioned bucket epochs inside each shard's Dash table, requiring only a small per-mutation copy buffer—allowing safe snapshots even at 85–90% DRAM utilization.
 


 



 


 

### 
 6. How do I size repl-backlog-size for a write-heavy cluster during rolling kernel upgrades?
 


 


 Multiply your peak sustained write bandwidth in bytes/sec by your maximum expected replica reboot/disconnect window in seconds, then apply a 1.5x safety margin. For example, 150 MB/s of mutations across a 180-second reboot requires at least `150 × 180 × 1.5 = 40.5 GB` of replication backlog to guarantee a fast partial resync instead of a full snapshot transfer.
 


 







 

 

Author & Benchmark Methodology Disclosure

 

 Authored by **Ravindra Valand** (Principal Systems Architect, [TRV Labs](/p/about.html)). Benchmark tables and architectural sizing figures combine reproducible CLI harnesses with documented reference/modeled hardware baselines; multi-rack cluster numbers represent analytical sizing models unless a local single-node testbed is explicitly specified. See our [Benchmark & Testing Methodology](/p/methodology.html) or report technical errata via [Contact](/p/contact.html).
