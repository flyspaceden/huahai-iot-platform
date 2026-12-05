"""加载模型包并给一张照片打分。算法与锦鲤/scripts/predict.py 的 final_score 一致（不含校准器部分）。

模型包目录（scripts/koi_scoring/build_model_package.py 导出）：
  manifest.json      {"model_version", "files": {相对路径: sha256}}，加载时逐个核对
  context.json       上下文向量的列（品种、赛事类型）和体长标准化常数
  components.json    各分量的 mu / sd 与微调模型权重 w_ft
  heads/*.pt         冻结骨干上的 5 个打分头
  backbone.pt        DINOv2 ViT-B/14（位置编码已按 448×224 重采样）
  finetuned.pt       微调模型（键 bb.* / head.*）
  isnet-general-use.onnx  抠图
  reference.json     参照鱼的分数
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import torch
from PIL import Image
from torch import nn

from .prepare import Segmenter, crop_fish, normalize_input
from .reference import Reference
from .varieties import MODEL_VARIETY

H, W = 448, 224
PATCH = 14
ARCH = "vit_base_patch14_dinov2.lvd142m"
UNFREEZE = 4
MEAN = torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1)
STD = torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def pool_tokens(t, npre, hp, wp):
    """同 rank_common.pool_tokens：CLS、patch 平均、4×2 网格平均。

    网格用 reshape + mean，不用 adaptive_avg_pool2d。
    """
    cls, pt = t[:, 0], t[:, npre:]
    n, _, c = pt.shape
    grid = pt.reshape(n, 4, hp // 4, 2, wp // 2, c).mean((2, 4)).reshape(n, 8, c)
    return torch.cat([cls[:, None], pt.mean(1, keepdim=True), grid], 1)


class Head(nn.Module):
    """同 train_rank.Scorer（参数名一致，才能直接读权重）。"""

    def __init__(self, d_img, d_ctx, hidden, dropout):
        super().__init__()
        self.norm = nn.LayerNorm(d_img)
        self.drop_in = nn.Dropout(dropout)
        if hidden:
            self.net = nn.Sequential(nn.Linear(d_img + d_ctx, hidden), nn.GELU(), nn.Dropout(dropout),
                                     nn.Linear(hidden, 1))
        else:
            self.net = nn.Linear(d_img + d_ctx, 1)

    def forward(self, x, c):
        return self.net(torch.cat([self.drop_in(self.norm(x)), c], 1)).squeeze(1)


class FineTuned(nn.Module):
    """同 finetune.Net 的推理部分（tokens 逐步照搬）。"""

    def __init__(self, backbone, head, unfreeze):
        super().__init__()
        self.bb, self.head = backbone, head
        self.k = len(backbone.blocks) - unfreeze

    def tokens(self, x):
        bb = self.bb
        t = bb.patch_embed(x)
        t = bb._pos_embed(t)
        t = bb.norm_pre(t)
        for blk in bb.blocks[:self.k]:
            t = blk(t)
        for blk in bb.blocks[self.k:]:
            t = blk(t)
        return bb.norm(t)

    def forward(self, x, c):
        t = self.tokens(x)
        f = pool_tokens(t, self.bb.num_prefix_tokens, H // PATCH, W // PATCH).reshape(len(t), -1)
        return self.head(f, c)


def _vit():
    import timm

    return timm.create_model(ARCH, pretrained=False, num_classes=0, img_size=(H, W))


def _rejected(*reasons):
    return {"state": "REJECTED", "reasons": list(reasons)}


class Scorer:
    def __init__(self, model_dir: Path):
        model_dir = Path(model_dir)
        manifest = json.loads((model_dir / "manifest.json").read_text(encoding="utf-8"))
        for rel, digest in manifest["files"].items():
            path = model_dir / rel
            if not path.is_file() or _sha256(path) != digest:
                raise ValueError("MANIFEST_MISMATCH")
        self.model_version: str = manifest["model_version"]

        torch.set_num_threads(1)
        with contextlib.suppress(RuntimeError):  # 已经设过或已开始并行时不能再设
            torch.set_num_interop_threads(1)

        ctx = json.loads((model_dir / "context.json").read_text(encoding="utf-8"))
        self._varieties: list[str] = ctx["varieties"]
        self._show_vec = [1.0 if s == ctx["show_type"] else 0.0 for s in ctx["show_types"]]
        self._size_mean, self._size_std = float(ctx["size_mean"]), float(ctx["size_std"])
        d_ctx = len(self._varieties) + len(self._show_vec) + 2

        self._comps = json.loads((model_dir / "components.json").read_text(encoding="utf-8"))
        if len(self._comps["ft"]) != 1:
            raise ValueError("MODEL_PACKAGE_INVALID")
        self.reference = Reference(json.loads((model_dir / "reference.json").read_text(encoding="utf-8")))
        self._supported = {code: ranges for code, ranges in self.reference.supported().items()
                           if MODEL_VARIETY[code] in self._varieties}

        self._segmenter = Segmenter(model_dir / "isnet-general-use.onnx")

        self._bb = _vit()
        self._bb.load_state_dict(torch.load(model_dir / "backbone.pt", map_location="cpu", weights_only=True))
        self._bb.eval()
        d_img = 10 * self._bb.num_features
        self._heads = []
        for st in self._comps["frozen"]:
            ck = torch.load(model_dir / "heads" / st["file"], map_location="cpu", weights_only=True)
            head = Head(d_img, d_ctx, int(ck["hidden"]), float(ck["dropout"]))
            head.load_state_dict(ck["state"])
            self._heads.append((head.eval(), float(st["mu"]), float(st["sd"])))
        self._ft = FineTuned(_vit(), Head(d_img, d_ctx, 512, 0.3), UNFREEZE)
        ft_state = torch.load(model_dir / "finetuned.pt", map_location="cpu", weights_only=True)
        self._ft.load_state_dict(ft_state)
        self._ft.eval()

    def supported(self) -> dict:
        return self._supported

    def _context(self, code: str, length_cm: float) -> torch.Tensor:
        name = MODEL_VARIETY[code]
        row = [1.0 if v == name else 0.0 for v in self._varieties] + self._show_vec
        row += [(length_cm - self._size_mean) / self._size_std, 0.0]
        return torch.tensor([row], dtype=torch.float32)

    @torch.inference_mode()
    def _z(self, crop: np.ndarray, ctx: torch.Tensor) -> float:
        x = torch.from_numpy(np.asarray(Image.fromarray(crop).resize((W, H), Image.BICUBIC)).copy())
        x = (x[None].permute(0, 3, 1, 2).float() / 255 - MEAN) / STD
        x2 = torch.cat([x, x.flip(3)])
        f = pool_tokens(self._bb.forward_features(x2), self._bb.num_prefix_tokens,
                        H // PATCH, W // PATCH).reshape(2, -1).float()
        zs = [((head(f[:1], ctx) + head(f[1:], ctx)).item() / 2 - mu) / sd for head, mu, sd in self._heads]
        c = self._comps
        z_frozen = (float(np.mean(zs)) - c["frozen_mu"]) / c["frozen_sd"]
        st = c["ft"][0]
        s = ((self._ft(x2[:1], ctx) + self._ft(x2[1:], ctx)) / 2).item()
        z_ft = (s - st["mu"]) / st["sd"]
        w = c["w_ft"]
        return (1 - w) * z_frozen + w * z_ft

    def score_file(self, path: Path, variety: str, length_cm: float) -> dict:
        if variety not in self._supported:
            return _rejected("VARIETY_UNSUPPORTED")
        if self.reference.rank(variety, length_cm, 0.0) is None:
            return _rejected("REFERENCE_TOO_FEW")
        try:
            with Image.open(path) as im:
                image = normalize_input(im)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            return _rejected("UNREADABLE")
        crop, reasons = crop_fish(image, self._segmenter.mask(image))
        if reasons:
            return _rejected(*reasons)
        z = self._z(crop, self._context(variety, length_cm))
        if not math.isfinite(z):
            return {"state": "FAILED", "failure_code": "SCORER_ERROR"}
        score, band, count = self.reference.rank(variety, length_cm, z)
        return {"state": "SUCCEEDED", "score": score, "band": band, "reference_count": count,
                "raw_score": round(z, 4)}
