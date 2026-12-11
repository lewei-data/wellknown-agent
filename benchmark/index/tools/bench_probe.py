"""单站耗时剖析：对若干 host 逐探针计时。用法: python tools/bench_probe.py [n]"""
import sys
import time
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from wkindex import config, fetch  # noqa: E402

hosts = [l.split(",")[1] for l in open(config.BENCH_CSV, encoding="utf-8-sig").read().splitlines()[1:]]
n = int(sys.argv[1]) if len(sys.argv) > 1 else 5
step = max(1, len(hosts) // n)
picked = hosts[::step][:n]

for h in picked:
    t0 = time.time()
    print(f"\n== {h}")
    for path, kind, cap, _ in config.ARTIFACTS:
        t = time.time()
        r = fetch.get(f"https://{h}{path}", cap, timeout=6, retries=0)
        print(f"  {kind:10s} status={r.status:3d} err={str(r.err):8s} ttfb={r.ttfb_ms:5d}ms "
              f"total={int((time.time()-t)*1000):5d}ms bytes={len(r.body)}")
    print(f"  site total {int((time.time()-t0)*1000)}ms")
