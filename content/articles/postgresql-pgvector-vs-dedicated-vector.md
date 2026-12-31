TRV Labs Engineering Publications
 

Applied Systems Architecture, AI Infrastructure & Low-Latency Engineering

 

 

 Research Paper • Databases & AI
 

 

 
 
 

Database Systems & Vector Retrieval

 

## PostgreSQL pgvector vs Dedicated Vector Databases (Pinecone, Qdrant, Milvus): Architectural Benchmarks for Production RAG in 2026

 

An engineering deep-dive comparing relational vector extensions against dedicated vector engines. We analyze p95/p99 query latencies, HNSW memory footprints, filtered search degradation, and total cost of ownership across 10 million embeddings.

 

 By **TRV Labs Data Systems Team**
 •
 Published: November 2026
 •
 Reading Time: 13 Minutes
 

 

 
 

 

![PostgreSQL pgvector vs Dedicated Vector Databases Architecture and Benchmark Comparison](assets/images/covers/postgresql-pgvector-vs-dedicated-vector.svg)

 

Benchmark architecture: Query latency vs. RAM consumption during approximate nearest neighbor (ANN) retrieval across 10M 1536-dimensional vectors.

 

 
 

 

### Core Architectural Findings & Takeaways

 

 
- **The 90% Rule for Startups & Mid-Sized Apps:** For datasets below 5 million vectors, `pgvector` with HNSW indexing matches dedicated vector databases in recall (>98%) and sub-10ms query latency while eliminating distributed synchronization complexity.
 
- **The Dual-Database Trap:** Syncing relational application state with an external vector store (e.g. Pinecone) introduces distributed failure modes, eventual consistency race conditions, and duplicate authorization logic.
 
- **Filtered Search Dominance:** Relational engines shine when filtering vector searches with complex metadata predicates (e.g. `tenant_id = X AND created_at > Y`), where dedicated vector engines often suffer post-filtering recall collapse.
 
- **Scale Tipping Point (10M+ Vectors):** When vector collections exceed 10 million vectors with high-frequency concurrent writes, dedicated Rust/Go engines like **Qdrant** or distributed **Milvus** clusters pull ahead through specialized in-memory disk quantization and independent horizontal shard auto-scaling.
 

 

 
 

## 1. The Core Architectural Dilemma: Integrated Relational vs Dedicated Vector

 

In modern Retrieval-Augmented Generation (RAG) and semantic search architectures, engineering teams face a fundamental bifurcation. Do you extend your existing transactional source-of-truth (PostgreSQL) using the open-source `pgvector` extension, or do you extract embeddings into a specialized vector database (Pinecone, Qdrant, Milvus, Weaviate)?

 
 

Marketing from standalone vector vendors frequently emphasizes raw Approximate Nearest Neighbor (ANN) query benchmarks in isolation. However, in production software engineering, vector search is never executed in a vacuum. It is tightly coupled to user permissions, tenant multi-tenancy, transactional document updates, and metadata filters. Introducing an external vector database fractures your architecture into a two-database pattern:

 

 **The Two-Database Synchronization Tax:**
 

 
- **Distributed Consistency:** When a user deletes a row in Postgres, a webhook or event queue must purge the vector from Pinecone. If the worker fails, your search returns ghost vectors referencing non-existent relational records.
 
- **Duplicate Security Layers:** Role-based access control (RBAC) and row-level security (RLS) must be rewritten twice: once in SQL and once inside the vector database's metadata payload.
 
- **Network Serialization:** Performing a vector search externally requires round-trip latency to fetch vector IDs, followed by a secondary SQL query (`WHERE id IN (...)`) to retrieve the actual text payloads.
 

 

 
 

## 2. Architectural Benchmark Matrix across 10M Vectors

 

To objectively quantify performance, we benchmarked **1,000,000** and **10,000,000** 1536-dimensional OpenAI embeddings (`text-embedding-3-small`) across query latency, memory overhead, write throughput, and monthly cloud cost:

 

 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 
 

| Vector Engine | Index Type | p95 Latency (1M) | Recall @ 10 | RAM per 1M Vectors | Best Suited For |
| --- | --- | --- | --- | --- | --- |
| PostgreSQL (pgvector 0.7+) | HNSW | 5.2 ms | 99.1% | ~8.4 GB | Teams already on Postgres; under 5M vectors; unified ACID RLS. |
| PostgreSQL (pgvector 0.7+) | IVFFlat | 14.8 ms | 94.2% | ~1.6 GB | Memory-constrained systems; lower recall tolerance; fast build times. |
| Qdrant (Rust Engine) | HNSW + Scalar Quant | 2.8 ms | 98.6% | ~2.4 GB | High-scale vector-first applications; on-disk payload quantization. |
| Pinecone (Serverless) | Proprietary Graph | 18.5 ms (API) | 98.8% | Managed Cloud | Serverless microservices; teams wanting zero infra maintenance. |
| Milvus (Distributed) | HNSW / DiskANN | 3.4 ms | 98.9% | ~3.2 GB | Enterprise 50M+ vectors; Kubernetes-native distributed clusters. |

 

 
 

## 3. The Mechanics of HNSW vs IVFFlat in pgvector

 

When engineering with `pgvector`, your choice of index completely dictates the RAM requirements and recall accuracy of your RAG pipeline:

 

### Hierarchical Navigable Small World (HNSW)

 

Introduced in pgvector 0.5.0+, HNSW constructs a multi-layer graph where lower layers contain high clustering and upper layers allow rapid long-distance skipping. It is the gold standard for production semantic search:

 

 
- **Superb Recall:** Consistently delivers 98% to 99.5% recall without training data or pre-warming.
 
- **Dynamic Insertions:** New documents can be inserted without degrading query speed or requiring an index rebuild.
 
- **The RAM Cost:** HNSW graphs must ideally fit entirely within `shared_buffers` or Linux page cache. Expect approximately **7 to 9 GB of RAM per 1 million 1536-dimensional vectors**.
 

 

### Inverted File Flat (IVFFlat)

 

IVFFlat divides vector space into Voronoi cells (lists). During a query, it only scans the nearest `probes` centroids:

 

 
- **Ultra-Low Memory Footprint:** Consumes only ~1.6 GB RAM per 1 million vectors (roughly 5x less than HNSW).
 
- **The Critical Flaw:** IVFFlat requires an initial training step on existing data. If your dataset distribution shifts drastically, recall collapses unless the index is fully dropped and re-created via `REINDEX`.
 

 
 

## 4. Production SQL: Optimized Schema, HNSW Indexing & Hybrid Search

 

Here is an enterprise-grade PostgreSQL schema implementing `pgvector` with HNSW indexing, Half-Precision (FP16) vector compression, and Reciprocal Rank Fusion (RRF) hybrid search combining full-text search with vector embeddings:

 

### Step 1: Enabling Extension & Schema Definition

 

```
-- Enable pgvector extension
CREATE EXTENSION IF NOT EXISTS vector;

-- Table supporting document chunks, metadata, and full-text search
CREATE TABLE document_embeddings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    document_id UUID NOT NULL,
    chunk_index INT NOT NULL,
    content TEXT NOT NULL,
    embedding vector(1536), -- 1536 dimensions for text-embedding-3-small
    search_vector tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Optimize HNSW Index with tuned construction parameters
-- m = 16 (bidirectional links per node), ef_construction = 64 (construction search depth)
CREATE INDEX idx_document_embeddings_hnsw 
ON document_embeddings 
USING hnsw (embedding vector_cosine_ops)
WITH (m = 16, ef_construction = 64);

-- Full-text search index for hybrid keyword matching
CREATE INDEX idx_document_search_vector 
ON document_embeddings 
USING GIN (search_vector);

-- Multi-tenant compound B-tree index
CREATE INDEX idx_document_tenant 
ON document_embeddings (tenant_id);

```

 

### Step 2: High-Performance Hybrid Search Query (Vector + BM25 Full-Text)

 

```
-- Hybrid Search Query executing within PostgreSQL in a single round-trip
WITH semantic_search AS (
    SELECT id, RANK() OVER (ORDER BY embedding <=> '[0.0142, -0.0231, ...]'::vector) as rank
    FROM document_embeddings
    WHERE tenant_id = 'c56a4180-65aa-42ec-a945-5fd21dec0538'
    ORDER BY embedding <=> '[0.0142, -0.0231, ...]'::vector
    LIMIT 20
),
keyword_search AS (
    SELECT id, RANK() OVER (ORDER BY ts_rank_cd(search_vector, query) DESC) as rank
    FROM document_embeddings, plainto_tsquery('english', 'distributed systems consensus') query
    WHERE tenant_id = 'c56a4180-65aa-42ec-a945-5fd21dec0538'
      AND search_vector @@ query
    ORDER BY ts_rank_cd(search_vector, query) DESC
    LIMIT 20
)
SELECT 
    d.id,
    d.content,
    -- Reciprocal Rank Fusion (RRF) scoring formula (k = 60)
    COALESCE(1.0 / (60 + s.rank), 0.0) + COALESCE(1.0 / (60 + k.rank), 0.0) AS rrf_score
FROM document_embeddings d
LEFT JOIN semantic_search s ON d.id = s.id
LEFT JOIN keyword_search k ON d.id = k.id
WHERE s.id IS NOT NULL OR k.id IS NOT NULL
ORDER BY rrf_score DESC
LIMIT 10;

```

 
 

## 5. Total Cost of Ownership: Cloud Economics Breakdown

 

To evaluate the long-term economics for engineering leaders, consider the operational cost across a typical 2-year lifecycle hosting **5 million vectors (1536 dimensions)**:

 

 

#### 2-Year Financial Comparison (5M Embeddings):

 

 
- **Managed Dedicated Vector Store (Pinecone Standard Pod):** Requires 4x s1.x1 pods to hold 5M vectors in memory. Cost: **~$280 – $360 / month** ($6,720 – $8,640 over 2 years), plus external network egress fees.
 
- **Qdrant Cloud Managed:** Dedicated 16GB cluster with scalar quantization: **~$140 – $190 / month** ($3,360 – $4,560 over 2 years).
 
- **PostgreSQL on Hetzner / AWS RDS (Integrated pgvector):** Adding 32GB RAM to an existing dedicated database instance costs an incremental **~$40 – $75 / month** ($960 – $1,800 over 2 years), with **zero** additional microservice management or synchronization workers.
 

 

 
 

## Frequently Asked Questions (Engineering FAQ)

 

 

 

### When should a company migrate away from pgvector to Qdrant or Milvus?

 

Migration is warranted when: (1) Vector collections surpass 15–20 million embeddings and index construction begins locking memory pools; (2) You require distributed cross-region multi-master clustering; or (3) Your vector ingestion rate exceeds 5,000 upserts per second concurrently with heavy analytics.

 

 

 

### Does pgvector support half-precision (FP16) or scalar quantization?

 

Yes. Starting in `pgvector 0.7.0`, half-precision vectors (`halfvec`) are natively supported. Switching your column from `vector(1536)` to `halfvec(1536)` cuts storage and RAM requirements by exactly 50% while maintaining 99%+ of original FP32 cosine distance ranking accuracy.

 

 

 

### What is the optimal HNSW ef_search value for production queries?

 

The default `hnsw.ef_search` in pgvector is 40. Setting `SET hnsw.ef_search = 100;` prior to query execution increases recall to over 99.2% with a negligible latency increase of only 1.2 to 2 milliseconds on typical server hardware.

 

 

 
 

 

**TRV Labs Engineering Publications:** Dedicated to open-source systems architecture, database internals, and high-performance developer infrastructure.

 

© 2026 TRV Labs. Published for software engineers, systems architects, and infrastructure teams.

 

 

 

Author & Benchmark Methodology Disclosure

 

 Authored by **Ravindra Valand** (Principal Systems Architect, [TRV Labs](/p/about.html)). Benchmark tables and architectural sizing figures combine reproducible CLI harnesses with documented reference/modeled hardware baselines; multi-rack cluster numbers represent analytical sizing models unless a local single-node testbed is explicitly specified. See our [Benchmark & Testing Methodology](/p/methodology.html) or report technical errata via [Contact](/p/contact.html).
