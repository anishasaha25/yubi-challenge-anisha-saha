#!/bin/sh
# End-to-end evaluation run: invariant/oracle test suite -> sample book -> benchmarks.
# Used by both `make run` (inside Docker) and `make local`.
set -eu
start=$(date +%s)
echo "==> [1/3] Test suite (unit, invariants, QuantLib oracle, API)"
python -m pytest -q
echo "==> [2/3] Sample evaluation book (data/sample)"
bondengine demo --data data/sample --out out
echo "==> [3/3] Benchmarks"
bondengine bench --n "${BENCH_N:-20000}" --scale "${BENCH_SCALE:-50}" --out out
echo "==> Done in $(( $(date +%s) - start ))s. Reports: out/report.json, out/bench.json"
