# RATEM: результати бенчмарку (2026-11-02)

Дані всіх завершених прогонів. Опис алгоритму, стенду і висновки: [ratem-design-and-testbed.md](ratem-design-and-testbed.md). Машиночитна версія (рядок на кожен прогін варіанту): [benchmark-results.csv](benchmark-results.csv). Сирі дані (кожна транзакція, кожен блок, логи нод) лишились локально в `benchmark/results/<run id>/` і в git не додані.

## 1. io_heavy_mixed — Docker-ізоляція (основний результат)

Run id: `io_heavy_mixed-20261102-224308`

### Benchmark `io_heavy_mixed`

Main RATEM scenario: well paying state-write heavy contract calls compete with cheap transfers and token transfers. Vanilla greedy-by-fee selection packs blocks with random I/O; RATEM bounds the per-block I/O budget.

- Nodes: 4, block period: 2s, request timeout: 4s, block gas limit: 0x1fffffffffffff
- Offered load: 300 tx/s for 120s (warm-up 15s excluded), 500 senders
- Workload: transfer 45% fee 1-2 gwei, erc20_transfer 25% fee 1-3 gwei, io_write(100) 20% fee 5-10 gwei, io_read(200) 7% fee 3-6 gwei, cpu(2000) 3% fee 3-6 gwei
- Repetitions: vanilla=3, ratem=3, ratem-io8000=3
- Runtime: docker, dedicated cores from 8-15, load generator on 0-3; each node: 2 physical cores, 6 GB RAM (heap 3 GB), disk write 300 MB/s

| Metric | vanilla | ratem | ratem-io8000 | Δ ratem vs vanilla | Δ ratem-io8000 vs vanilla |
|---|---|---|---|---|---|
| Confirmed throughput (tx/s) | 89.43 ± 35.51 | 87.20 ± 0.905 | 165 ± 0.452 | -2.5% ❌ | +84.6% ✅ |
| Gas throughput (Mgas/s) | 50.60 ± 20.22 | 49.01 ± 0.408 | 92.10 ± 0.246 | -3.1% ❌ | +82.0% ✅ |
| Inclusion rate (%) | 79.09 ± 16.52 | 57.61 ± 0.044 | 100 ± 0.000 | -27.2% ❌ | +26.4% ✅ |
| Backlog drain time after load (s) | 103 ± 6.64 | 122 ± 0.125 | 101 ± 0.485 | +17.8% ❌ | -2.6% ✅ |
| Latency p50 (s) | 87.98 ± 20.98 | 73.50 ± 0.286 | 51.20 ± 0.220 | -16.5% ✅ | -41.8% ✅ |
| Latency p95 (s) | 159 ± 20.69 | 174 ± 1.12 | 127 ± 1.27 | +9.9% ❌ | -19.6% ✅ |
| Latency p99 (s) | 172 ± 21.37 | 203 ± 1.17 | 151 ± 1.32 | +18.5% ❌ | -11.8% ✅ |
| Latency max (s) | 183 ± 15.63 | 224 ± 0.665 | 178 ± 0.491 | +22.6% ❌ | -2.9% ✅ |
| Block interval mean (s) | 27.30 ± 6.77 | 2.00 ± 0.001 | 1.99 ± 0.003 | -92.7% ✅ | -92.7% ✅ |
| Block interval std dev (s) | 23.85 ± 8.44 | 0.096 ± 0.008 | 0.096 ± 0.006 | -99.6% ✅ | -99.6% ✅ |
| Block interval p95 (s) | 63.90 ± 20.08 | 2.13 ± 0.011 | 2.11 ± 0.012 | -96.7% ✅ | -96.7% ✅ |
| Block interval max (s) | 74.74 ± 25.19 | 2.32 ± 0.022 | 2.20 ± 0.036 | -96.9% ✅ | -97.1% ✅ |
| Late blocks (> 1.5x period) (%) | 100 ± 0.000 | 0.000 ± 0.000 | 0.000 ± 0.000 | -100.0% ✅ | -100.0% ✅ |
| Blocks committed in round > 0 | 5.00 ± 0.816 | 0.000 ± 0.000 | 0.000 ± 0.000 | -100.0% ✅ | -100.0% ✅ |
| Round change log events | 48.67 ± 14.70 | 0.000 ± 0.000 | 0.000 ± 0.000 | -100.0% ✅ | -100.0% ✅ |
| Head propagation lag p95 (s) | 9.40 ± 1.67 | 0.094 ± 0.028 | 0.181 ± 0.021 | -99.0% ✅ | -98.1% ✅ |
| Head propagation lag max (s) | 11.31 ± 2.37 | 0.155 ± 0.027 | 0.296 ± 0.094 | -98.6% ✅ | -97.4% ✅ |
| Txs per block mean | 2,980 ± 150 | 171 ± 0.131 | 324 ± 0.000 | -94.2% ❌ | -89.1% ❌ |
| Txs per block max | 5,000 ± 0.000 | 242 ± 12.04 | 423 ± 2.94 | -95.2% | -91.5% |
| Failed (reverted) txs | 0.000 ± 0.000 | 0.000 ± 0.000 | 0.000 ± 0.000 | – | – |
| Max pool backlog (any node) (txs) | 23,878 ± 3,705 | 25,911 ± 37.28 | 17,116 ± 51.08 | +8.5% ❌ | -28.3% ✅ |
| Node CPU mean (%) | 196 ± 9.23 | 83.71 ± 1.43 | 136 ± 2.76 | -57.4% ✅ | -30.5% ✅ |
| Node RSS max (MB) | 3,612 ± 196 | 2,382 ± 7.27 | 3,027 ± 21.97 | -34.0% ✅ | -16.2% ✅ |
| Disk writes, all nodes (MB) | 1,791 ± 490 | 2,100 ± 1.61 | 3,488 ± 1.75 | +17.2% ❌ | +94.7% ❌ |
| Disk reads, all nodes (MB) | 0.003 ± 0.002 | 0.005 ± 0.005 | 0.005 ± 0.002 | +100.0% ❌ | +100.0% ❌ |
| RATEM deferred txs | 0.000 ± 0.000 | 847 ± 7.93 | 433 ± 12.28 | – | – |
| RATEM aging boosts | 0.000 ± 0.000 | 20,487 ± 16.86 | 34,612 ± 41.35 | – | – |

#### Latency p95 by transaction type (s)

| Type | vanilla | ratem | ratem-io8000 |
|---|---|---|---|
| cpu | 159 | 171 | 123 |
| erc20_transfer | 158 | 173 | 127 |
| io_read | 157 | 172 | 124 |
| io_write | 158 | 173 | 126 |
| transfer | 159 | 177 | 129 |

## 2. io_heavy_mixed — спільна машина, без ізоляції

Run id: `io_heavy_mixed-20261102-213056`

### Benchmark `io_heavy_mixed`

Main RATEM scenario: well paying state-write heavy contract calls compete with cheap transfers and token transfers. Vanilla greedy-by-fee selection packs blocks with random I/O; RATEM bounds the per-block I/O budget.

- Nodes: 4, block period: 2s, request timeout: 4s, block gas limit: 0x1fffffffffffff
- Offered load: 300 tx/s for 120s (warm-up 15s excluded), 500 senders
- Workload: transfer 45% fee 1-2 gwei, erc20_transfer 25% fee 1-3 gwei, io_write(100) 20% fee 5-10 gwei, io_read(200) 7% fee 3-6 gwei, cpu(2000) 3% fee 3-6 gwei
- Repetitions: vanilla=3, ratem=3, ratem-io8000=3
- Runtime: processes sharing the whole machine, no resource limits

| Metric | vanilla | ratem | ratem-io8000 | Δ ratem vs vanilla | Δ ratem-io8000 vs vanilla |
|---|---|---|---|---|---|
| Confirmed throughput (tx/s) | 192 ± 96.44 | 82.50 ± 6.29 | 164 ± 0.425 | -57.0% ❌ | -14.6% ❌ |
| Gas throughput (Mgas/s) | 106 ± 53.37 | 46.28 ± 3.50 | 91.55 ± 0.334 | -56.4% ❌ | -13.8% ❌ |
| Inclusion rate (%) | 87.37 ± 17.86 | 55.83 ± 2.44 | 100 ± 0.000 | -36.1% ❌ | +14.5% ✅ |
| Backlog drain time after load (s) | 34.83 ± 39.33 | 122 ± 0.039 | 99.39 ± 0.870 | +250.3% ❌ | +185.3% ❌ |
| Latency p50 (s) | 17.87 ± 17.35 | 73.68 ± 0.887 | 50.72 ± 0.103 | +312.3% ❌ | +183.8% ❌ |
| Latency p95 (s) | 78.84 ± 42.99 | 174 ± 1.02 | 125 ± 0.545 | +120.7% ❌ | +58.7% ❌ |
| Latency p99 (s) | 87.03 ± 46.06 | 203 ± 1.43 | 149 ± 0.611 | +133.5% ❌ | +71.0% ❌ |
| Latency max (s) | 93.50 ± 49.72 | 225 ± 1.16 | 176 ± 0.937 | +141.1% ❌ | +88.5% ❌ |
| Block interval mean (s) | 9.20 ± 5.54 | 2.05 ± 0.067 | 1.99 ± 0.002 | -77.8% ✅ | -78.4% ✅ |
| Block interval std dev (s) | 14.03 ± 8.33 | 0.322 ± 0.313 | 0.076 ± 0.005 | -97.7% ✅ | -99.5% ✅ |
| Block interval p95 (s) | 30.95 ± 25.79 | 2.19 ± 0.096 | 2.09 ± 0.014 | -92.9% ✅ | -93.3% ✅ |
| Block interval max (s) | 59.23 ± 28.70 | 3.72 ± 1.78 | 2.18 ± 0.009 | -93.7% ✅ | -96.3% ✅ |
| Late blocks (> 1.5x period) (%) | 54.37 ± 23.54 | 1.19 ± 1.68 | 0.000 ± 0.000 | -97.8% ✅ | -100.0% ✅ |
| Blocks committed in round > 0 | 3.67 ± 2.49 | 1.33 ± 1.89 | 0.000 ± 0.000 | -63.6% ✅ | -100.0% ✅ |
| Round change log events | 23.00 ± 19.20 | 0.000 ± 0.000 | 0.000 ± 0.000 | -100.0% ✅ | -100.0% ✅ |
| Head propagation lag p95 (s) | 68.56 ± 94.53 | 5.59 ± 7.72 | 0.182 ± 0.042 | -91.9% ✅ | -99.7% ✅ |
| Head propagation lag max (s) | 75.77 ± 96.87 | 11.49 ± 16.02 | 0.205 ± 0.044 | -84.8% ✅ | -99.7% ✅ |
| Txs per block mean | 1,257 ± 332 | 170 ± 2.26 | 325 ± 1.39 | -86.5% ❌ | -74.1% ❌ |
| Txs per block max | 4,393 ± 858 | 238 ± 8.34 | 421 ± 0.816 | -94.6% | -90.4% |
| Failed (reverted) txs | 0.000 ± 0.000 | 0.000 ± 0.000 | 0.000 ± 0.000 | – | – |
| Max pool backlog (any node) (txs) | 8,403 ± 2,252 | 25,567 ± 402 | 17,033 ± 28.52 | +204.2% ❌ | +102.7% ❌ |
| Node CPU mean (%) | 509 ± 105 | 103 ± 4.93 | 171 ± 2.68 | -79.8% ✅ | -66.4% ✅ |
| Node RSS max (MB) | 4,983 ± 50.30 | 3,069 ± 609 | 3,393 ± 96.74 | -38.4% ✅ | -31.9% ✅ |
| Disk writes, all nodes (MB) | 2,141 ± 816 | 1,996 ± 76.39 | 3,422 ± 2.22 | -6.8% ✅ | +59.8% ❌ |
| Disk reads, all nodes (MB) | 0.008 ± 0.006 | 0.009 ± 0.007 | 0.010 ± 0.009 | +16.7% ❌ | +33.3% ❌ |
| RATEM deferred txs | 0.000 ± 0.000 | 780 ± 82.24 | 461 ± 18.91 | – | – |
| RATEM aging boosts | 0.000 ± 0.000 | 19,828 ± 734 | 34,577 ± 130 | – | – |

#### Latency p95 by transaction type (s)

| Type | vanilla | ratem | ratem-io8000 |
|---|---|---|---|
| cpu | 79.29 | 175 | 120 |
| erc20_transfer | 79.09 | 173 | 125 |
| io_read | 77.88 | 171 | 121 |
| io_write | 78.04 | 173 | 124 |
| transfer | 79.07 | 176 | 127 |

## 3. smoke — Docker-ізоляція

Run id: `smoke-20261102-224121`

### Benchmark `smoke`

Short end-to-end check of the benchmark harness.

- Nodes: 4, block period: 2s, request timeout: 4s, block gas limit: 0x1fffffffffffff
- Offered load: 100 tx/s for 20s (warm-up 4s excluded), 100 senders
- Workload: transfer 50% fee 1-2 gwei, erc20_transfer 20% fee 1-3 gwei, io_write(50) 15% fee 4-8 gwei, io_read(50) 10% fee 2-4 gwei, cpu(500) 5% fee 2-4 gwei
- Repetitions: vanilla=1, ratem=1
- Runtime: docker, dedicated cores from 8-15, load generator on 0-3; each node: 2 physical cores, 6 GB RAM (heap 3 GB), disk write 300 MB/s

| Metric | vanilla | ratem | Δ ratem vs vanilla |
|---|---|---|---|
| Confirmed throughput (tx/s) | 99.97 | 112 | +12.5% ✅ |
| Gas throughput (Mgas/s) | 23.53 | 26.17 | +11.2% ✅ |
| Inclusion rate (%) | 100 | 100 | +0.0% |
| Backlog drain time after load (s) | 0.744 | 1.55 | +108.6% ❌ |
| Latency p50 (s) | 1.35 | 1.35 | +0.3% |
| Latency p95 (s) | 2.26 | 2.22 | -1.8% ✅ |
| Latency p99 (s) | 2.53 | 2.35 | -7.0% ✅ |
| Latency max (s) | 2.78 | 2.57 | -7.6% ✅ |
| Block interval mean (s) | 1.97 | 1.94 | -1.3% ✅ |
| Block interval std dev (s) | 0.170 | 0.073 | -57.0% ✅ |
| Block interval p95 (s) | 2.24 | 2.02 | -9.5% ✅ |
| Block interval max (s) | 2.38 | 2.03 | -14.6% ✅ |
| Late blocks (> 1.5x period) (%) | 0.000 | 0.000 | – |
| Blocks committed in round > 0 | 0.000 | 0.000 | – |
| Round change log events | 0.000 | 0.000 | – |
| Head propagation lag p95 (s) | 0.107 | 0.125 | +16.7% ❌ |
| Head propagation lag max (s) | 0.119 | 0.141 | +18.4% ❌ |
| Txs per block mean | 167 | 167 | +0.0% |
| Txs per block max | 215 | 202 | -6.0% |
| Failed (reverted) txs | 0.000 | 0.000 | – |
| Max pool backlog (any node) (txs) | 246 | 259 | +5.3% ❌ |
| Node CPU mean (%) | 88.16 | 90.50 | +2.7% ❌ |
| Node RSS max (MB) | 839 | 755 | -10.0% ✅ |
| Disk writes, all nodes (MB) | 40.87 | 41.66 | +1.9% ❌ |
| Disk reads, all nodes (MB) | 0.000 | 0.000 | – |
| RATEM deferred txs | 0.000 | 0.000 | – |
| RATEM aging boosts | 0.000 | 0.000 | – |

#### Latency p95 by transaction type (s)

| Type | vanilla | ratem |
|---|---|---|
| cpu | 2.09 | 2.20 |
| erc20_transfer | 2.34 | 2.18 |
| io_read | 2.23 | 2.24 |
| io_write | 2.32 | 2.25 |
| transfer | 2.24 | 2.23 |

## 4. smoke — спільна машина

Run id: `smoke-20261102-212407`

### Benchmark `smoke`

Short end-to-end check of the benchmark harness.

- Nodes: 4, block period: 2s, request timeout: 4s, block gas limit: 0x1fffffffffffff
- Offered load: 100 tx/s for 20s (warm-up 4s excluded), 100 senders
- Workload: transfer 50% fee 1-2 gwei, erc20_transfer 20% fee 1-3 gwei, io_write(50) 15% fee 4-8 gwei, io_read(50) 10% fee 2-4 gwei, cpu(500) 5% fee 2-4 gwei
- Repetitions: vanilla=1, ratem=1
- Runtime: processes sharing the whole machine, no resource limits

| Metric | vanilla | ratem | Δ ratem vs vanilla |
|---|---|---|---|
| Confirmed throughput (tx/s) | 99.91 | 100 | +0.1% |
| Gas throughput (Mgas/s) | 23.27 | 23.38 | +0.5% |
| Inclusion rate (%) | 100 | 100 | +0.0% |
| Backlog drain time after load (s) | 0.961 | 1.68 | +75.1% ❌ |
| Latency p50 (s) | 1.20 | 1.21 | +0.5% |
| Latency p95 (s) | 2.10 | 2.09 | -0.5% |
| Latency p99 (s) | 2.20 | 2.19 | -0.6% |
| Latency max (s) | 2.48 | 2.30 | -7.4% ✅ |
| Block interval mean (s) | 1.95 | 1.94 | -0.4% |
| Block interval std dev (s) | 0.067 | 0.108 | +62.1% ❌ |
| Block interval p95 (s) | 2.01 | 2.02 | +0.7% |
| Block interval max (s) | 2.01 | 2.03 | +1.2% ❌ |
| Late blocks (> 1.5x period) (%) | 0.000 | 0.000 | – |
| Blocks committed in round > 0 | 0.000 | 0.000 | – |
| Round change log events | 0.000 | 0.000 | – |
| Head propagation lag p95 (s) | 0.080 | 0.087 | +8.0% ❌ |
| Head propagation lag max (s) | 0.081 | 0.125 | +53.2% ❌ |
| Txs per block mean | 167 | 167 | +0.0% |
| Txs per block max | 203 | 203 | +0.0% |
| Failed (reverted) txs | 0.000 | 0.000 | – |
| Max pool backlog (any node) (txs) | 221 | 201 | -9.0% ✅ |
| Node CPU mean (%) | 87.00 | 81.10 | -6.8% ✅ |
| Node RSS max (MB) | 921 | 948 | +2.9% ❌ |
| Disk writes, all nodes (MB) | 34.78 | 34.56 | -0.6% |
| Disk reads, all nodes (MB) | 0.000 | 0.000 | – |
| RATEM deferred txs | 0.000 | 0.000 | – |
| RATEM aging boosts | 0.000 | 0.000 | – |

#### Latency p95 by transaction type (s)

| Type | vanilla | ratem |
|---|---|---|
| cpu | 2.08 | 2.12 |
| erc20_transfer | 2.08 | 2.06 |
| io_read | 2.14 | 2.07 |
| io_write | 2.06 | 2.08 |
| transfer | 2.12 | 2.10 |

## 5. smoke — спільна машина, ДО виправлення (бюджет рахувався за статичними оцінками)

Run id: `smoke-20261102-210829`

### Benchmark `smoke`

Short end-to-end check of the benchmark harness.

- Nodes: 4, block period: 2s, request timeout: 4s, block gas limit: 0x1fffffffffffff
- Offered load: 100 tx/s for 20s (warm-up 4s excluded), 100 senders
- Workload: transfer 50% fee 1-2 gwei, erc20_transfer 20% fee 1-3 gwei, io_write(50) 15% fee 4-8 gwei, io_read(50) 10% fee 2-4 gwei, cpu(500) 5% fee 2-4 gwei
- Repetitions: vanilla=1, ratem=1
- Runtime: processes sharing the whole machine, no resource limits

| Metric | vanilla | ratem | Δ ratem vs vanilla |
|---|---|---|---|
| Confirmed throughput (tx/s) | 99.92 | 36.45 | -63.5% ❌ |
| Gas throughput (Mgas/s) | 23.28 | 8.59 | -63.1% ❌ |
| Inclusion rate (%) | 100 | 95.15 | -4.8% ❌ |
| Backlog drain time after load (s) | 0.980 | 31.72 | +3138.4% ❌ |
| Latency p50 (s) | 1.22 | 22.14 | +1713.8% ❌ |
| Latency p95 (s) | 2.12 | 35.53 | +1576.3% ❌ |
| Latency p99 (s) | 2.24 | 37.55 | +1574.3% ❌ |
| Latency max (s) | 2.56 | 39.10 | +1424.8% ❌ |
| Block interval mean (s) | 1.96 | 1.99 | +1.3% ❌ |
| Block interval std dev (s) | 0.057 | 0.043 | -23.3% ✅ |
| Block interval p95 (s) | 2.04 | 2.04 | -0.1% |
| Block interval max (s) | 2.07 | 2.05 | -0.8% |
| Late blocks (> 1.5x period) (%) | 0.000 | 0.000 | – |
| Blocks committed in round > 0 | 0.000 | 0.000 | – |
| Round change log events | 0.000 | 0.000 | – |
| Head propagation lag p95 (s) | 0.092 | 0.052 | -43.9% ✅ |
| Head propagation lag max (s) | 0.125 | 0.060 | -52.2% ✅ |
| Txs per block mean | 167 | 73.19 | -56.1% ❌ |
| Txs per block max | 201 | 110 | -45.3% |
| Failed (reverted) txs | 0.000 | 0.000 | – |
| Max pool backlog (any node) (txs) | 222 | 1,341 | +504.1% ❌ |
| Node CPU mean (%) | 90.88 | 56.88 | -37.4% ✅ |
| Node RSS max (MB) | 941 | 827 | -12.1% ✅ |
| Disk writes, all nodes (MB) | 34.76 | 41.17 | +18.5% ❌ |
| Disk reads, all nodes (MB) | 0.000 | 0.000 | – |
| RATEM deferred txs | 0.000 | 176 | – |
| RATEM aging boosts | 0.000 | 1,621 | – |

#### Latency p95 by transaction type (s)

| Type | vanilla | ratem |
|---|---|---|
| cpu | 2.02 | 35.71 |
| erc20_transfer | 2.10 | 34.84 |
| io_read | 2.15 | 34.32 |
| io_write | 2.12 | 33.52 |
| transfer | 2.13 | 35.77 |
