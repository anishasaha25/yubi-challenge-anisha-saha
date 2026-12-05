from bondengine.bench import run_bench, summarize, write


def test_bench_smoke(tmp_path):
    res = run_bench(n=150, scale=2, workers=1)
    assert res["book"]["yield"]["converged_fraction"] == 1.0
    assert res["book_x2"]["bonds"] == 2 * res["dataset"]["bonds"]
    assert res["book"]["yield"]["max_abs_yield_error"] < 1e-10
    assert "bonds/s" in summarize(res)
    assert write(res, tmp_path).exists()
