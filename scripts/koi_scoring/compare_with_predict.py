"""新推理库与原 predict.py 的打分对比（模型包导出后跑一次）。

baseline（锦鲤目录的 .venv-ml）：直接调原 scripts/predict.py 的 crop_fish / final_score，写每张的 z。
  cd /Users/jamesheden/Desktop/锦鲤 && .venv-ml/bin/python <本脚本> baseline \
      --source . --out <仓库>/.local/koi-parity-baseline.json
compare（本机评分环境）：用 Scorer.score_file 打同一批照片，和 baseline 的 z 比。
  .local/koi-scoring-venv/bin/python <本脚本> compare --source <锦鲤目录> \
      --model-dir <模型包> --baseline .local/koi-parity-baseline.json
过关线：被拒 ≤ 3 张；其余 |新 − 旧| 平均 ≤ 0.1、Spearman ≥ 0.97。
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import sys
import time
from pathlib import Path

REPO_SRC = Path(__file__).resolve().parents[2] / "src"
sys.path.insert(0, str(REPO_SRC))

from huahai_koi_scoring.varieties import MODEL_VARIETY  # noqa: E402

N_PHOTOS = 30
SEED = 20261205


def baseline(a) -> int:
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    source = Path(a.source).resolve()
    sys.path.insert(0, str(source / "scripts"))
    import pandas as pd
    import predict  # 原脚本：只用抠图和打分函数
    from rank_common import IMG_DIR, load_entries
    from train_rank import context

    e = load_entries()  # seg_ok == 1
    code_of = {name: code for code, name in MODEL_VARIETY.items()}
    test = e[(e.split == "test") & e.variety_std.isin(list(code_of))]
    picked = test.sample(N_PHOTOS, random_state=SEED)
    items = [dict(name=r.filename, path=os.path.join(IMG_DIR, r.filename), variety=code_of[r.variety_std],
                  variety_std=r.variety_std, length_cm=float(r.size_bu)) for r in picked.itertuples()]
    pkg = Path(a.model_dir).resolve()
    for s in json.loads((pkg / "samples" / "samples.json").read_text(encoding="utf-8")):
        items.append(dict(name=s["file"], path=str(pkg / s["file"]), variety=s["variety"],
                          variety_std=MODEL_VARIETY[s["variety"]], length_cm=float(s["length_cm"])))

    rows = []
    for i, it in enumerate(items, 1):
        row = dict(variety_std=it["variety_std"], show_type="alljapan", size_bu=it["length_cm"],
                   male_division=0)
        ctx = context(pd.concat([e, pd.DataFrame([row])], ignore_index=True))[-1:]
        t0 = time.time()
        try:
            crop, notes = predict.crop_fish(it["path"])
            z, _parts = predict.final_score(crop, ctx)
            rows.append(dict(it, z=float(z), notes=notes))
        except SystemExit as exc:  # 原脚本找不到鱼时 SystemExit
            rows.append(dict(it, z=None, notes=[str(exc)]))
        print(f"[{i}/{len(items)}] {it['name']} z={rows[-1]['z']} {time.time() - t0:.1f}s", flush=True)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def _ranks(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2
        i = j + 1
    return r


def spearman(a, b):
    ra, rb = _ranks(a), _ranks(b)
    n = len(a)
    ma, mb = sum(ra) / n, sum(rb) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb, strict=False))
    va = sum((x - ma) ** 2 for x in ra) ** 0.5
    vb = sum((y - mb) ** 2 for y in rb) ** 0.5
    return cov / (va * vb)


def compare(a) -> int:
    from huahai_koi_scoring.model import Scorer

    rows = json.loads(Path(a.baseline).read_text(encoding="utf-8"))
    t0 = time.time()
    scorer = Scorer(Path(a.model_dir))
    load_s = time.time() - t0
    out, times = [], []
    for r in rows:
        t = time.time()
        res = scorer.score_file(Path(r["path"]), r["variety"], r["length_cm"])
        times.append(time.time() - t)
        out.append(dict(r, result=res))
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_mb = peak / 1e6 if sys.platform == "darwin" else peak / 1e3  # macOS 单位字节，Linux 千字节

    ok = [o for o in out if o["result"]["state"] == "SUCCEEDED" and o["z"] is not None]
    rejected = [o for o in out if o["result"]["state"] != "SUCCEEDED"]
    diffs = [abs(o["result"]["raw_score"] - o["z"]) for o in ok]
    mean_d = sum(diffs) / len(diffs)
    rho = spearman([o["z"] for o in ok], [o["result"]["raw_score"] for o in ok])

    print("| 照片 | 品种 | 体长 | 旧 z | 新 raw_score | 差 | 新结果 |")
    print("|---|---|---|---|---|---|---|")
    for o in out:
        res = o["result"]
        new = res.get("raw_score")
        d = f"{abs(new - o['z']):.4f}" if new is not None and o["z"] is not None else "—"
        if res["state"] == "SUCCEEDED":
            state = f"{res['score']} {res['band']}（参照 {res['reference_count']}）"
        else:
            state = f"{res['state']} {res.get('reasons') or res.get('failure_code')}"
        oldz = f"{o['z']:.4f}" if o["z"] is not None else "—"
        print(f"| {o['name']} | {o['variety']} | {o['length_cm']:g} | {oldz} | "
              f"{new if new is not None else '—'} | {d} | {state} |")
    print()
    print(f"共 {len(out)} 张；被拒/失败 {len(rejected)} 张；参与比较 {len(ok)} 张")
    print(f"平均 |新 − 旧| = {mean_d:.4f}；最大 {max(diffs):.4f}；Spearman = {rho:.4f}")
    print(f"加载模型包 {load_s:.1f}s；单张平均 {sum(times) / len(times):.2f}s（最慢 {max(times):.2f}s）；"
          f"进程内存峰值 {peak_mb:.0f} MB")
    passed = len(rejected) <= 3 and mean_d <= 0.1 and rho >= 0.97
    print("结论：" + ("过关" if passed else "不过关"))
    return 0 if passed else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("baseline")
    b.add_argument("--source", required=True)
    b.add_argument("--model-dir", default=None, help="模型包（取 samples/）")
    b.add_argument("--out", required=True)
    c = sub.add_parser("compare")
    c.add_argument("--source", required=True)
    c.add_argument("--model-dir", required=True)
    c.add_argument("--baseline", required=True)
    a = ap.parse_args()
    if a.cmd == "baseline":
        a.model_dir = a.model_dir or str(Path(a.source) / "model-packages" / "koi-rank-20261205")
        return baseline(a)
    return compare(a)


if __name__ == "__main__":
    sys.exit(main())
