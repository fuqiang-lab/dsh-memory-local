---
title: Cache Layer
type: decision
---

# Cache Layer

## Observations
- [decision] @effective[2026-06-10,2026-07-27) 缓存层使用 Redis #infra (切点前)
- [decision] @effective[2026-07-27,) 缓存层使用 Memcached #infra
- [constraint] 写入 QPS 峰值 12k (来自压测报告)

## Relations
- depends_on [[Cache Client]]