"""Command-line interface.

    bondengine demo      [--data data/sample] [--out out]
    bondengine bench     [--n 20000] [--scale 50] [--workers N]
    bondengine schedule  --termsheet FILE
    bondengine price     --termsheet FILE --settlement YYYY-MM-DD --yield 0.0712
    bondengine yield     --termsheet FILE --settlement YYYY-MM-DD --clean-price 101.25
    bondengine serve     [--host 0.0.0.0] [--port 8000]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from .bond import BondError
from .termsheet import load_termsheets


def _one_termsheet(path: str):
    sheets = load_termsheets(path)
    if len(sheets) != 1:
        raise SystemExit(f"{path}: expected exactly one term sheet, found {len(sheets)}")
    return sheets[0]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bondengine", description="Deterministic bond pricing engine")
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("demo", help="price the sample book end to end")
    d.add_argument("--data", default="data/sample")
    d.add_argument("--out", default="out")

    b = sub.add_parser("bench", help="latency / throughput benchmarks")
    b.add_argument("--n", type=int, default=20000)
    b.add_argument("--scale", type=int, default=50)
    b.add_argument("--workers", type=int, default=None)
    b.add_argument("--out", default="out")

    s = sub.add_parser("schedule", help="print the cash-flow schedule")
    s.add_argument("--termsheet", required=True)

    for name in ("price", "yield"):
        p = sub.add_parser(name, help=f"{name} analytics for one bond")
        p.add_argument("--termsheet", required=True)
        p.add_argument("--settlement", type=date.fromisoformat, required=True)
        if name == "price":
            p.add_argument("--yield", dest="yield_", required=True)
        else:
            p.add_argument("--clean-price", required=True)

    sv = sub.add_parser("serve", help="run the REST API")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)

    args = ap.parse_args(argv)
    try:
        if args.cmd == "demo":
            from .demo import run_demo

            run_demo(Path(args.data), Path(args.out))
        elif args.cmd == "bench":
            from .bench import run_bench, summarize, write

            res = run_bench(args.n, args.scale, workers=args.workers)
            write(res, Path(args.out))
            print(summarize(res))
        elif args.cmd == "schedule":
            from .engine import schedule_table

            print(json.dumps(schedule_table(_one_termsheet(args.termsheet)), indent=2))
        elif args.cmd in ("price", "yield"):
            from .engine import analyze

            ts = _one_termsheet(args.termsheet)
            kw = {"yield_": args.yield_} if args.cmd == "price" else {"clean_price": args.clean_price}
            print(json.dumps(analyze(ts, args.settlement, **kw), indent=2))
        elif args.cmd == "serve":
            import uvicorn

            uvicorn.run("bondengine.api:app", host=args.host, port=args.port)
    except (BondError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
