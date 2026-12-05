"""从锦鲤训练目录导出评分模型包（模型文件不进 git）。

用锦鲤目录自己的环境跑（要 pandas、timm、训练脚本）：
  cd /Users/jamesheden/Desktop/锦鲤 && .venv-ml/bin/python <本脚本> \
      --source . --out model-packages/koi-rank-20261205
只读锦鲤目录，只往 --out 写；--out 已存在时拒绝运行。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

REPO_SRC = Path(__file__).resolve().parents[2] / "src"
sys.path.insert(0, str(REPO_SRC))

from huahai_koi_scoring import MODEL_VERSION  # noqa: E402
from huahai_koi_scoring.reference import Reference  # noqa: E402
from huahai_koi_scoring.varieties import MODEL_VARIETY  # noqa: E402

ISNET = Path.home() / ".rembg/models/isnet-general-use/isnet-general-use.onnx"
H, W = 448, 224
MIN_COUNT, WINDOW_CM = 30, 10
SAMPLE_CODES = ("KOHAKU", "SANKE", "SHOWA")
SEED = 20261205


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, help="锦鲤目录")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    source = Path(a.source).resolve()
    out = Path(a.out).resolve()
    if out.exists():
        raise SystemExit(f"{out} 已存在，先删掉再导出")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    sys.path.insert(0, str(source / "scripts"))

    import pandas as pd
    import timm
    import torch
    from rank_common import TRAIN_DIR, load_entries

    res = Path(TRAIN_DIR) / "results"
    tmp = out.with_name(out.name + ".partial")
    if tmp.exists():
        shutil.rmtree(tmp)
    (tmp / "heads").mkdir(parents=True)
    (tmp / "samples").mkdir()

    e = load_entries()  # seg_ok == 1
    context = {
        "varieties": [str(c) for c in pd.get_dummies(e.variety_std).columns],
        "show_types": [str(c) for c in pd.get_dummies(e.show_type).columns],
        "show_type": "alljapan",
        "size_mean": float(e.size_bu.mean()),
        "size_std": float(e.size_bu.std()),  # pandas 默认 ddof=1，样本标准差
    }
    (tmp / "context.json").write_text(json.dumps(context, ensure_ascii=False, indent=1), encoding="utf-8")

    comps_src = res / "final" / "components.json"
    shutil.copyfile(comps_src, tmp / "components.json")
    comps = json.loads(comps_src.read_text(encoding="utf-8"))

    for st in comps["frozen"]:
        ck = torch.load(res / st["file"], map_location="cpu", weights_only=False)
        torch.save({"state": {k: v.contiguous() for k, v in ck["state"].items()},
                    "hidden": int(ck["cfg"]["hidden"]), "dropout": float(ck["cfg"]["dropout"])},
                   tmp / "heads" / st["file"])
        torch.load(tmp / "heads" / st["file"], weights_only=True)  # 确认只含张量和数字

    assert len(comps["ft"]) == 1, "只支持一个微调模型"
    ft = torch.load(res / f"{comps['ft'][0]['tag']}.pt", map_location="cpu", weights_only=True)
    torch.save({k: v.contiguous() for k, v in ft.items()}, tmp / "finetuned.pt")

    bb = timm.create_model("vit_base_patch14_dinov2.lvd142m", pretrained=True, num_classes=0, img_size=(H, W))
    torch.save({k: v.contiguous() for k, v in bb.state_dict().items()}, tmp / "backbone.pt")

    shutil.copyfile(ISNET, tmp / "isnet-general-use.onnx")

    fs = pd.read_csv(res / "final" / "final_scores.csv")
    pool = e.merge(fs[["filename", "score"]], on="filename")
    pool = pool[pool.split.isin(["val", "test"]) & (pool.show_lists_unplaced == 1) & (pool.seg_ok == 1)]
    varieties: dict[str, list[list[float]]] = {}
    for name, g in pool.groupby("variety_std"):
        varieties[str(name)] = [[float(s), float(z)] for s, z in zip(g.size_bu, g.score, strict=False)]
    ref_data = {"model_version": MODEL_VERSION, "min_count": MIN_COUNT, "window_cm": WINDOW_CM,
                "varieties": varieties}
    (tmp / "reference.json").write_text(json.dumps(ref_data, ensure_ascii=False), encoding="utf-8")
    ref = Reference(ref_data)

    # 实测样本：测试集、seg_ok==1、体长有足够参照，每个品种按固定种子取一张原图
    samples = []
    test = e[(e.split == "test")]
    for code in SAMPLE_CODES:
        cand = test[test.variety_std == MODEL_VARIETY[code]]
        cand = cand[[ref.rank(code, float(s), 0.0) is not None for s in cand.size_bu]]
        row = cand.sample(1, random_state=SEED).iloc[0]
        dst = f"samples/{code.lower()}{Path(row.filename).suffix.lower()}"
        images = source / "koi_champion_dataset" / "show_entries" / "images"
        shutil.copyfile(images / row.filename, tmp / dst)
        samples.append({"file": dst, "source": row.filename, "variety": code,
                        "length_cm": float(row.size_bu)})
    (tmp / "samples" / "samples.json").write_text(json.dumps(samples, ensure_ascii=False, indent=1),
                                                  encoding="utf-8")

    files = {p.relative_to(tmp).as_posix(): sha256(p) for p in sorted(tmp.rglob("*")) if p.is_file()}
    (tmp / "manifest.json").write_text(json.dumps({"model_version": MODEL_VERSION, "files": files}, indent=1),
                                       encoding="utf-8")
    tmp.rename(out)

    total = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    print(f"模型包 {out}：{len(files) + 1} 个文件，共 {total / 1e9:.3f} GB；参照 {len(pool)} 条")
    for code, ranges in ref.supported().items():
        print(f"  {code:<14} {MODEL_VARIETY[code]:<6} {ranges}")
    for s in samples:
        print(f"  样本 {s['file']} ← {s['source']} {s['variety']} {s['length_cm']:g}cm")
    return 0


if __name__ == "__main__":
    sys.exit(main())
