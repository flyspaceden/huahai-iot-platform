# 锦鲤品相评分 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 鱼档案里的一张照片点“品相评分”，现有服务器上的独立评分进程在一分钟左右给出 0–99 分和“前百分之几”，鱼详情显示分数变化。

**Architecture:** 平台 API 只建任务、读结果（新表 `farm.koi_photo_scores`，迁移 048）。新单元 `huahai-farm-koi-scoring` 里有两个进程：平台环境的“领任务进程”经 SECURITY DEFINER 函数跨公司领任务、写结果、报心跳；它用独立 Python 环境拉起“模型子进程”（`huahai_koi_scoring.serve`，标准输入输出逐行 JSON），子进程不连数据库。模型文件不进 git，打成模型包放 `/data/huahai-koi-scoring/models/koi-rank-20261205/`。

**Tech Stack:** FastAPI + psycopg3 + PostgreSQL（RLS）；PyTorch（CPU）+ timm + onnxruntime + OpenCV；微信小程序原生；systemd。

**Spec:** `docs/plans/KOI_SCORING_DESIGN_20261205.md`（补充 `docs/plans/KOI_CHANNEL_DESIGN_20261125.md` 第 10 节）。

**工作目录**
- 平台：`/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-koi-scoring-20261205`，分支 `claude/koi-scoring`（基于 origin/main ee7c622）。
- 小程序：新建 worktree `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-koi-scoring-20261205`，分支 `claude/mini-koi-scoring`（基于小程序仓库 origin/main 6776e43）。
- 模型来源（只读，不改动）：`/Users/jamesheden/Desktop/锦鲤`（脚本 `scripts/`，产物 `koi_champion_dataset/training/`，环境 `.venv-ml`）。
- 模型包输出（本机，不进 git）：`/Users/jamesheden/Desktop/锦鲤/model-packages/koi-rank-20261205/`。

## Global Constraints

- 界面、接口返回、日志里**不出现**“夺冠概率”“获奖概率”或任何得奖概率；只有品相分（0–99）和档位。不移植 `predict.py` 的校准器部分。
- 模型版本号固定 `koi-rank-20261205`。模型文件（`.pt`、`.onnx`、`.safetensors`、`reference.json`）**不进 git**；两个仓库都是公开的，提交里不带密钥、真实手机号、服务器口令。
- 不改平台主项目依赖（`pyproject.toml`、`uv.lock`）。评分环境的依赖只写在 `deploy/koi-scoring/requirements.lock`。
- 水产公司不受影响：新接口第一步都是 `require_koi`；不改任何已有表、已有函数、已有授权。不涉及历史投影函数指纹契约（`sql/postgresql/farm/150*、159*、160*`）。
- 权限沿用现有：发起评分要 `koi.fish.manage`；看结果要 `photos.read` 且鱼在本人范围（`visible_fish`）。不加新权限码。
- 只评照片（`media_kind='PHOTO'`）、未作废、所在的鱼未删除。视频 422。
- 档位：分数 ≥90 `TOP10`“前 10%”，≥75 `TOP25`“前 25%”，≥50 `TOP50`“前 50%”，其余 `REST`“后 50%”。
- 参照鱼：只用验证集 + 测试集、`show_lists_unplaced==1`、`seg_ok==1` 的参赛鱼；同品种、`|size_bu − 体长| ≤ 10`；不足 30 条不评分。
- 评分进程资源：`MemoryMax=3G`、`CPUQuota=100%`、`Nice=10`、`IOSchedulingClass=idle`；torch 和 onnxruntime 各只开 1 个线程。
- 每个公司同时排队（QUEUED + RUNNING）最多 5 个；RUNNING 租约 10 分钟。
- 测试力度：只测主流程和权限（`CLAUDE.md`“不要过度测试”）。需要数据库的测试用 `scripts/dev/live_test_db.sh up` 的本地库，只跑相关文件。
- 改动属 L2（`docs/operations/release-tiers.md`）：迁移、systemd、nginx、`scripts/release/`。本计划只做到本地完成；推送、开 PR、合并、上线、执行迁移都要用户另行同意。
- 迁移编号 048：动手前执行 `git fetch origin && git ls-tree --name-only origin/main sql/baseline/next/ | tail -5`，并看其他在途分支（`claude/kb-ai-recognition` 计划用 090 起）；被占就顺延并全文替换。
- 提交信息 `type(scope): 描述`，结尾 `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`。

## Review Focus

1. **手机原图又大又带方向信息**：训练照片长边全是 750 像素、没有 EXIF。4000 像素、带 EXIF 旋转的照片要先摆正、缩到长边 750 再抠图，否则抠图和原图对不上、分数失真。（Task 1 测试）
2. **评分后改体长 / 排队时改体长**：分数按建任务时的体长算；之后体长变了，旧分数要标“体长已改”，能按新体长重评，不能悄悄沿用。（Task 4 测试）
3. **模型子进程被杀或卡死**（内存超限、单张超时）：这一张记失败，子进程重新拉起，后面的任务照常处理；用户能重试。（Task 5 测试）
4. **别的公司、别的鱼池的人**：发起评分和读结果都是 404；只有“看记录”的人能看不能发起（403）。（Task 4 测试）
5. **评分进程没在跑**：详情里 `scoring.available=false`，发起评分 503，已有结果仍能看；小程序不显示“品相评分”入口。（Task 4、Task 8 测试）

---

## 约定：接口和数据（各任务共用）

### A. 原因码和文字（后端唯一来源，`koi_scores.REASON_TEXT`）

| 码 | 文字 |
|---|---|
| `NO_FISH` | 照片里没有找到鱼 |
| `TOUCHES_BORDER` | 鱼没有拍完整，碰到了照片边缘 |
| `AREA_SMALL` | 鱼在画面里太小，请靠近一些 |
| `AREA_LARGE` | 鱼在画面里太大，请离远一些 |
| `FRAGMENTS` | 背景太乱，没法把鱼分出来 |
| `NOT_ELONGATED` | 看起来不是正上方俯拍 |
| `HEAD_UNCERTAIN` | 看不出鱼头方向 |
| `UNREADABLE` | 这张照片打不开，请重新拍一张 |
| `REFERENCE_TOO_FEW` | 这个尺寸的参照鱼太少，暂不支持评分 |
| `VARIETY_UNSUPPORTED` | 这个品种暂不支持评分 |

失败码（`failure_code`）：`TIMEOUT`、`INTERRUPTED`、`SCORER_ERROR`、`MODEL_CHANGED`、`PHOTO_GONE`。对用户统一显示“评分没有完成，请稍后重试”。

### B. 品种对照（`huahai_koi_scoring.varieties.MODEL_VARIETY`）

`KOHAKU→紅白`、`SANKE→大正三色`、`SHOWA→昭和三色`、`SHIRO_UTSURI→白写り`、`SHUSUI→秋翠`、`ASAGI→浅黄`、`BEKKO→別甲`、`KOROMO→衣`、`GOSHIKI→五色`、`HIKARI_MUJI→光り無地`、`HIKARI_UTSURI→光り写り`、`HIKARI_MOYO→光り模様`、`TANCHO→丹頂`、`DOITSU→ドイツ鯉`。`KINGINRIN`、`KAWARIGOI`、`OTHER` 不在表里（不支持）。

### C. 模型子进程协议（`python -m huahai_koi_scoring.serve --model-dir DIR`）

- 标准输出只写协议行（每行一个 JSON，写完 flush）；日志一律写标准错误。
- 启动成功第一行：`{"ready": true, "model_version": "koi-rank-20261205", "supported": {"KOHAKU": [[8, 95]], ...}}`（键是平台品种码，值是能评的体长闭区间列表，整数厘米）。启动失败：`{"ready": false, "error": "<码>"}` 后以 2 退出。
- 请求行：`{"id": "<字符串>", "path": "<照片绝对路径>", "variety": "KOHAKU", "length_cm": 45.0}`
- 回应行（`id` 原样带回，都带 `elapsed_ms`）：
  - `{"state": "SUCCEEDED", "score": 82, "band": "TOP25", "reference_count": 153, "raw_score": 0.9134}`
  - `{"state": "REJECTED", "reasons": ["TOUCHES_BORDER", "AREA_SMALL"]}`
  - `{"state": "FAILED", "failure_code": "SCORER_ERROR"}`
- 标准输入关闭时正常退出（0）。

### D. 数据库（迁移 048）

表 `farm.koi_photo_scores`：`score_id uuid PK`、`organization_id`、`photo_id`（外键到 `farm.koi_fish_photos`，写法同 044 里表间引用）、`fish_id`、`model_version text`、`variety text`、`length_cm numeric(4,1) NOT NULL`、`state`（`QUEUED|RUNNING|SUCCEEDED|REJECTED|FAILED`）、`score smallint`（0–99）、`band`（`TOP10|TOP25|TOP50|REST`）、`reference_count int`、`raw_score double precision`、`reject_reasons text[]`、`failure_code text`、`requested_by`（外键 `farm.business_users`）、`requested_at`、`lease_token uuid`、`lease_until`、`started_at`、`finished_at`、`elapsed_ms int`。
- 状态一致性 CHECK：SUCCEEDED 必有 score/band/reference_count/raw_score；REJECTED 必有非空 reject_reasons；FAILED 必有 failure_code。
- 部分唯一索引 `koi_photo_scores_once`：`(organization_id, photo_id, model_version, length_cm) WHERE state <> 'FAILED'`。
- 队列索引：`(requested_at) WHERE state IN ('QUEUED','RUNNING')`；查询索引：`(organization_id, fish_id)`、`(organization_id, photo_id, requested_at DESC)`。
- RLS：`ENABLE` + `FORCE`，策略 `company_boundary`（同 061）。运行角色 `huahai_farm_runtime` 只有 `SELECT, INSERT`，**没有 UPDATE / DELETE**。（终审修正：INSERT 收窄为列级，只给 `organization_id, photo_id, fish_id, model_version, variety, length_cm, requested_by`，状态取默认 QUEUED。）

表 `farm.koi_score_worker`（单行）：`singleton boolean PK DEFAULT true CHECK (singleton)`、`model_version text`、`supported jsonb`、`beat_at timestamptz`。运行角色无任何表权限。

函数（`SECURITY DEFINER`，`search_path` 固定，`REVOKE ALL FROM PUBLIC`，`GRANT EXECUTE TO huahai_farm_runtime`）：
- `farm.koi_score_claim(p_model_version text, p_fresh boolean DEFAULT false) RETURNS jsonb`：先 `PERFORM farm.runtime_task_session()`。
  - `p_fresh` 为真：所有 RUNNING → FAILED `INTERRUPTED`（只有一个评分进程，刚启动时在跑的都是上次遗留的）。
  - RUNNING 且租约过期 → FAILED `TIMEOUT`。
  - QUEUED 且 `model_version <> p_model_version` → FAILED `MODEL_CHANGED`。
  - QUEUED 且照片已作废或鱼已删除 → FAILED `PHOTO_GONE`。
  - 取最早一条 QUEUED（`FOR UPDATE SKIP LOCKED`）→ RUNNING，`lease_token=gen_random_uuid()`，`lease_until=now+10 分钟`，`started_at=now`。返回 `{score_id, organization_id, lease_token, asset_id, variety, length_cm}`；没有任务返回 NULL。
- `farm.koi_score_finish(p_score uuid, p_token uuid, p_result jsonb) RETURNS boolean`：先 `runtime_task_session()`。行须 RUNNING 且令牌相符，否则返回 false 不报错。按 `p_result->>'state'` 写 SUCCEEDED / REJECTED / FAILED 及对应字段、`finished_at`、`elapsed_ms`；值不合规（分数越界、档位不认识、原因码为空）→ 写 FAILED `SCORER_ERROR`。
- `farm.koi_score_beat(p_model_version text, p_supported jsonb) RETURNS void`：先 `runtime_task_session()`；upsert 单行，`beat_at=clock_timestamp()`。
- `farm.koi_score_service() RETURNS jsonb`（STABLE，不要求任务身份）：没有行返回 NULL；否则 `{model_version, supported, ready}`，`ready = beat_at > clock_timestamp() - interval '120 seconds'`。

跨公司读写的做法照 `sql/postgresql/farm/063_pond_maps.sql` 的 `farm.pond_map_claim`（现成的跨公司队列）：实施者先读它的属主和它在 FORCE RLS 下怎么读到各公司的行，照做。

### E. HTTP 接口

- `POST {ORG}/koi/fish-photos/{photo_id}/scores`，body `KoiPhotoScoreIn(KoiCommand)`（只有命令编号）→ 201，返回 **ScoreView**。
- `GET {ORG}/koi/fish-photos/{photo_id}/score` → 200：
  ```json
  {"photo_id": "...", "fish_id": "...", "asset_id": "...", "thumb_asset_id": "...", "taken_at": "...",
   "variety_label": "紅白", "length_cm": 45.0, "available": true, "can_manage": true, "score": ScoreView | null}
  ```
- **ScoreView**：
  ```json
  {"score_id": "...", "photo_id": "...", "state": "SUCCEEDED", "score": 82, "band": "TOP25", "band_label": "前 25%",
   "reference_count": 153, "length_cm": 45.0, "length_stale": false, "model_version": "koi-rank-20261205",
   "current_model": true, "reject_reasons": [{"code": "...", "text": "..."}], "failure_text": null,
   "requested_at": "...", "finished_at": "..."}
  ```
  `length_stale`：照片现在的体长和评分时的不同（含被清空）。`current_model`：等于评分服务现在的模型版本（服务没报过到时为 true）。
- POST 的错误（按这个顺序检查）：

  | 情况 | 状态 | reason_code | 文字 |
  |---|---|---|---|
  | 非锦鲤公司 | 409 | `KOI_ONLY` | 现有 |
  | 没有 `koi.fish.manage` | 403 | 现有 | 现有 |
  | 照片不存在 / 已作废 / 鱼不可见 | 404 | `NOT_FOUND` | 没有找到这张照片 |
  | 是视频 | 422 | `VALIDATION_FAILED` | 视频不能评分 |
  | 评分服务没报到或 `ready=false` | 503 | `KOI_SCORING_UNAVAILABLE` | 评分服务暂不可用，请稍后再试 |
  | 品种不在 `supported` | 409 | `KOI_SCORE_VARIETY_UNSUPPORTED` | 这个品种暂不支持评分 |
  | 照片没有体长 | 409 | `KOI_SCORE_LENGTH_REQUIRED` | 请先给这张照片补填体长 |
  | 体长不在任何支持区间 | 409 | `KOI_SCORE_SIZE_UNSUPPORTED` | 这个尺寸的参照鱼太少，暂不支持评分 |
  | 已有同照片、同模型、同体长的非 FAILED 记录 | 201 | — | 直接返回那条，不新建 |
  | 本公司 QUEUED + RUNNING 已有 5 个 | 409 | `KOI_SCORE_QUEUE_FULL` | 评分排队中的照片太多，请稍后再试 |
- `GET {ORG}/koi/fish/{fish_id}`（现有详情）新增：
  - 顶层 `"scoring": {"available": bool, "model_version": str | null}`
  - `photos[i].score`：该照片最新一条记录的 `{score_id, state, score, band, band_label, current_model, length_stale}`，没有为 null；视频恒为 null。
  - 顶层 `"score_trend"`：升序列表 `{"date": "YYYY-MM-DD", "score": 82, "band": "TOP25", "band_label": "前 25%", "photo_count": 3, "model_version": "...", "current_model": true}`。取每张未作废照片**最新一条 SUCCEEDED** 记录；日期 = 照片拍摄时间在该照片所在鱼池的基地业务时区的日期（`tx.station_day`，同 `koi_fish_photos._taken_while_keeping` 的取法）；按（模型版本，日期）分组，分数取平均后四舍五入，档位按平均分重算。

---

### Task 1: 推理库的纯计算部分（照片预处理、抠图后处理、参照百分位）

**Files:**
- Create: `src/huahai_koi_scoring/__init__.py`（`MODEL_VERSION = "koi-rank-20261205"`）
- Create: `src/huahai_koi_scoring/varieties.py`、`src/huahai_koi_scoring/reference.py`、`src/huahai_koi_scoring/prepare.py`
- Create: `deploy/koi-scoring/requirements.lock`
- Test: `tests/koi_scoring/test_reference.py`、`tests/koi_scoring/test_prepare.py`

**Interfaces:**
- Produces:
  - `varieties.MODEL_VARIETY: dict[str, str]`（约定 B）。
  - `reference.Reference(data: dict)`，`data` 是 `reference.json` 的内容：`{"model_version", "min_count": 30, "window_cm": 10, "varieties": {"紅白": [[size_bu, z], ...]}}`。
    - `.rank(code: str, length_cm: float, z: float) -> tuple[int, str, int] | None`：返回（分数，档位，参照条数）；品种不支持或参照不足 30 条返回 None。分数 = `min(99, floor(100 × 参照里严格小于 z 的比例))`。
    - `.supported() -> dict[str, list[list[int]]]`：每个平台品种码在 1–150 厘米整数格上参照数 ≥30 的连续区间。
  - `reference.band(score: int) -> str`。
  - `prepare.normalize_input(image: PIL.Image) -> PIL.Image`：EXIF 摆正 → RGB → 长边大于 750 时用 LANCZOS 缩到 750；返回的图不带 EXIF。
  - `prepare.Segmenter(onnx_path)`，`.mask(image: PIL.Image) -> np.ndarray`（uint8 0/1，和输入同尺寸）。直接用 onnxruntime 跑 `isnet-general-use.onnx`，**不依赖 rembg**；步骤与 rembg 2.0.88 的 `DisSession.predict` 一致：LANCZOS 缩到 1024×1024、除以像素最大值、减 0.5、NCHW float32；输出取 `[:,0]` 做 min-max 归一、×255 转 uint8、LANCZOS 放回原尺寸、`>127` 二值化。会话 1 个线程、CPU。
  - `prepare.crop_fish(image: PIL.Image, mask: np.ndarray) -> tuple[np.ndarray | None, list[str]]`：返回（256×512 RGB 抠图，原因码列表）。逻辑逐行照搬 `/Users/jamesheden/Desktop/锦鲤/scripts/segment.py` 的 `clean` / `align` / `crop` 和 `process` 里的阈值（面积 <0.02 → 只返回 `NO_FISH`；面积不在 0.08–0.6 → `AREA_SMALL` / `AREA_LARGE`；碰边 → `TOUCHES_BORDER`；碎块 >0.15 → `FRAGMENTS`；细长比 <1.8 → `NOT_ELONGATED`；头尾比 <1.08 → `HEAD_UNCERTAIN`）。有任一原因码时抠图返回 None。抠图最后按 JPEG 质量 95 存取一遍（同 `predict.py` 的 `crop_fish`）。
- `deploy/koi-scoring/requirements.lock`：`torch==2.7.1`、`timm==1.0.31`、`onnxruntime==1.32.0`、`numpy==2.4.6`、`opencv-python-headless==4.11.0.86`、`pillow==13.0.0`、`safetensors==0.8.0`（与 `/Users/jamesheden/Desktop/锦鲤/.venv-ml` 相同版本；文件头注明服务器上 torch 用 CPU 版安装包）。

- [ ] **Step 1: 建本机评分开发环境**（不进 git）

```bash
cd /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-koi-scoring-20261205
uv venv .local/koi-scoring-venv --python 3.12
uv pip install --python .local/koi-scoring-venv/bin/python -r deploy/koi-scoring/requirements.lock pytest
```
Expected: 安装成功。某个版本在 Python 3.12 上装不了时，改用能装的最近版本并在锁文件里注明，报告里写出来。

- [ ] **Step 2: 写失败的测试**

```python
# tests/koi_scoring/test_reference.py（不需要 torch / cv2，CI 会跑）
DATA = {"model_version": "t", "min_count": 30, "window_cm": 10,
        "varieties": {"紅白": [[40, i / 100] for i in range(100)]}}   # 100 条，z = 0.00…0.99

def test_rank_and_band():
    ref = Reference(DATA)
    assert ref.rank("KOHAKU", 45.0, 0.825) == (83, "TOP25", 100)
    assert ref.rank("KOHAKU", 45.0, 5.0)[0] == 99          # 封顶 99
    assert ref.rank("KOHAKU", 60.0, 0.5) is None            # 差 20cm，窗口外
    assert ref.rank("KINGINRIN", 45.0, 0.5) is None         # 不支持的品种
    assert [band(s) for s in (95, 90, 80, 60, 10)] == ["TOP10", "TOP10", "TOP25", "TOP50", "REST"]

def test_supported_ranges():
    assert Reference(DATA).supported() == {"KOHAKU": [[30, 50]]}
```

```python
# tests/koi_scoring/test_prepare.py（开头 pytest.importorskip("cv2")）
def test_normalize_applies_exif_and_shrinks():      # Review Focus 1
    # 4000×3000 的图，EXIF Orientation=6（需顺时针转 90°），左上角涂红
    out = normalize_input(big_rotated())
    assert out.size == (562, 750) or out.size == (563, 750)
    assert not out.getexif()                                 # 不再带 EXIF
    assert red_corner(out) == "top-right"                    # 方向已摆正

def test_crop_fish_accepts_clean_overhead_shot():
    image, mask = synthetic_fish(canvas=(750, 500), fish=(120, 520), offset=(0, 0))   # 竖直细长椭圆，头端更宽
    crop, reasons = crop_fish(image, mask)
    assert reasons == [] and crop.shape == (512, 256, 3)

def test_crop_fish_rejections():
    assert crop_fish(*synthetic_fish(fish=None))[1] == ["NO_FISH"]
    assert "TOUCHES_BORDER" in crop_fish(*synthetic_fish(offset=(-300, 0)))[1]
    assert "AREA_SMALL" in crop_fish(*synthetic_fish(fish=(40, 170)))[1]
    assert "NOT_ELONGATED" in crop_fish(*synthetic_fish(fish=(300, 320)))[1]
```

- [ ] **Step 3: 运行，确认失败**

Run: `.local/koi-scoring-venv/bin/python -m pytest tests/koi_scoring -q`
Expected: FAIL（模块不存在）

- [ ] **Step 4: 实现** `varieties.py`、`reference.py`、`prepare.py`（签名和口径见上面 Interfaces；`reference.py` 和 `varieties.py` 只用标准库，模块顶层不导入 numpy / torch / cv2）。

- [ ] **Step 5: 运行，确认通过**

Run: `.local/koi-scoring-venv/bin/python -m pytest tests/koi_scoring -q`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add src/huahai_koi_scoring deploy/koi-scoring/requirements.lock tests/koi_scoring
git commit -m "feat(koi-scoring): 推理库的照片预处理、抠图后处理与参照百分位"
```

---

### Task 2: 模型加载与打分、子进程服务、模型包导出与对比

**Files:**
- Create: `src/huahai_koi_scoring/model.py`、`src/huahai_koi_scoring/serve.py`
- Create: `scripts/koi_scoring/build_model_package.py`、`scripts/koi_scoring/compare_with_predict.py`
- Modify: `.gitignore`（全仓库忽略 `*.pt`、`*.onnx`、`*.safetensors`）
- Test: `tests/koi_scoring/test_serve.py`
- Output（不进 git）：`/Users/jamesheden/Desktop/锦鲤/model-packages/koi-rank-20261205/`、`docs/plans/KOI_SCORING_MODEL_PARITY_20261205.md`（对比结果，进 git）

**Interfaces:**
- Consumes: Task 1 的 `Reference`、`normalize_input`、`Segmenter`、`crop_fish`、`MODEL_VARIETY`、`MODEL_VERSION`。
- Produces:
  - 模型包目录内容：
    - `manifest.json`：`{"model_version", "files": {"<相对路径>": "<sha256>"}}`（除自身外的全部文件）。
    - `context.json`：`{"varieties": [...25 个，列顺序同 pd.get_dummies(entries.variety_std)], "show_types": [...7 个], "show_type": "alljapan", "size_mean": 40.445…, "size_std": 21.288…}`，由 `rank_common.load_entries()`（`seg_ok==1`）算出，标准差是样本标准差。
    - `components.json`：原样复制 `training/results/final/components.json`。
    - `heads/v3_vitb_seed{0..4}.pt`：`{"state": ..., "hidden": 512, "dropout": 0.3}`，只含张量和数字（能用 `torch.load(weights_only=True)` 读）。
    - `backbone.pt`：`timm.create_model("vit_base_patch14_dinov2.lvd142m", pretrained=True, num_classes=0, img_size=(448, 224)).state_dict()`（位置编码已按 448×224 重采样，服务器上不用联网）。
    - `finetuned.pt`：`training/results/ft_b4_lr5e6.pt` 的 state dict（键 `bb.*`、`head.*`）。
    - `isnet-general-use.onnx`：从 `~/.rembg/models/isnet-general-use/` 复制。
    - `reference.json`：`entries.csv` 与 `final/final_scores.csv` 按 `filename` 合并，筛 `split in (val, test)`、`show_lists_unplaced==1`、`seg_ok==1`，按 `variety_std` 存 `[size_bu, score]`。
    - `samples/`：3 张数据集里的测试集照片（紅白、大正三色、昭和三色各一张，`seg_ok==1`）和 `samples.json`（每张的平台品种码、体长），供服务器实测用；计入 manifest。
  - `model.Scorer(model_dir: Path)`：加载时核对 `manifest.json` 里每个文件的 sha256（不符抛 `ValueError("MANIFEST_MISMATCH")`）；`torch.set_num_threads(1)`；全部用 CPU、`eval()`。
    - `.model_version: str`、`.supported() -> dict`
    - `.score_file(path: Path, variety: str, length_cm: float) -> dict`：返回约定 C 的回应（不含 `id` / `elapsed_ms`）。流程：品种不支持 → REJECTED `VARIETY_UNSUPPORTED`；参照不足 → REJECTED `REFERENCE_TOO_FEW`（这两项在跑模型前判断）；打不开 → REJECTED `UNREADABLE`；`normalize_input` → `Segmenter.mask` → `crop_fish`，有原因码 → REJECTED；否则算 z → `Reference.rank` → SUCCEEDED。
    - z 的算法与 `predict.py` 的 `final_score` 一致：抠图 BICUBIC 缩到 224×448、ImageNet 均值方差归一、原图和水平翻转两个视角取平均；`z = 0.5 × z_frozen + 0.5 × z_ft`；`pool_tokens` 照搬 `rank_common.pool_tokens`（reshape + mean，不用 `adaptive_avg_pool2d`）；微调网络的前向照搬 `finetune.Net.tokens`。上下文向量 = 品种独热 ⧺ 赛事独热（固定 `alljapan`）⧺ `[(length_cm − size_mean) / size_std]` ⧺ `[0.0]`。
  - `serve.main(argv) -> int`：约定 C 的协议循环；单个请求里的任何异常都回 FAILED `SCORER_ERROR`，不退出。

- [ ] **Step 1: 写失败的测试**

```python
# tests/koi_scoring/test_serve.py（不需要 torch：用假的 Scorer 注入）
def test_protocol_roundtrip(tmp_path):
    fake = FakeScorer(result={"state": "SUCCEEDED", "score": 82, "band": "TOP25",
                              "reference_count": 153, "raw_score": 0.91})
    out = run_serve(fake, ['{"id":"a","path":"/x.jpg","variety":"KOHAKU","length_cm":45.0}'])
    assert out[0] == {"ready": True, "model_version": "koi-rank-20261205", "supported": {"KOHAKU": [[8, 95]]}}
    assert out[1]["id"] == "a" and out[1]["state"] == "SUCCEEDED" and out[1]["elapsed_ms"] >= 0

def test_scorer_exception_becomes_failed_and_loop_continues():      # Review Focus 3 的子进程一侧
    out = run_serve(FakeScorer(raises=RuntimeError("boom")), [REQ("a"), REQ("b")])
    assert [r["state"] for r in out[1:]] == ["FAILED", "FAILED"] and out[1]["failure_code"] == "SCORER_ERROR"

def test_bad_request_line_is_failed_not_crash():
    out = run_serve(FakeScorer(result=OK), ["not json", REQ("c")])
    assert out[-1]["id"] == "c" and out[-1]["state"] == "SUCCEEDED"
```
`run_serve` 给 `serve.main` 传入假的 Scorer 工厂和内存里的输入输出流（`serve.main(argv, scorer_factory=..., stdin=..., stdout=...)`）。

- [ ] **Step 2: 运行，确认失败** — Run: `.local/koi-scoring-venv/bin/python -m pytest tests/koi_scoring/test_serve.py -q`；Expected: FAIL

- [ ] **Step 3: 实现** `model.py`、`serve.py`。

- [ ] **Step 4: 运行，确认通过** — 同上命令；Expected: PASS

- [ ] **Step 5: 写导出脚本并导出模型包**

`scripts/koi_scoring/build_model_package.py --source /Users/jamesheden/Desktop/锦鲤 --out /Users/jamesheden/Desktop/锦鲤/model-packages/koi-rank-20261205`，用锦鲤目录自己的环境跑（它有 pandas 和训练脚本）：

```bash
cd /Users/jamesheden/Desktop/锦鲤 && .venv-ml/bin/python \
  /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-koi-scoring-20261205/scripts/koi_scoring/build_model_package.py \
  --source . --out model-packages/koi-rank-20261205
```
Expected: 目录里有上面列的全部文件，总大小约 0.9–1.1GB；`reference.json` 共 8,997 条左右；脚本结尾打印各品种的支持区间（紅白应为 8–95）。锦鲤目录里除 `model-packages/` 外不新增、不修改任何文件。

- [ ] **Step 6: 与 predict.py 对比**（`scripts/koi_scoring/compare_with_predict.py`）

从 `entries.csv` 里按固定随机种子取 30 张（`split=='test'`、`seg_ok==1`、品种在约定 B 里），外加模型包 `samples/` 的 3 张。脚本两个子命令：
- `baseline`：用锦鲤目录的 `.venv-ml` 跑，直接调用原 `scripts/predict.py` 的抠图和打分函数（赛事类型 `alljapan`、非雄鱼组、`size = size_bu`），把每张的 z 写到一个 JSON（放 `.local/`，不进 git）。这是对照标准。
- `compare`：用本机评分环境跑 `Scorer.score_file`（`length_cm = size_bu`），取 `raw_score` 和上面的 z 比；被拒的记原因。

```bash
cd /Users/jamesheden/Desktop/锦鲤 && .venv-ml/bin/python \
  /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-koi-scoring-20261205/scripts/koi_scoring/compare_with_predict.py \
  baseline --source . --out /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-koi-scoring-20261205/.local/koi-parity-baseline.json
cd /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-koi-scoring-20261205 && .local/koi-scoring-venv/bin/python \
  scripts/koi_scoring/compare_with_predict.py compare --source /Users/jamesheden/Desktop/锦鲤 \
  --model-dir /Users/jamesheden/Desktop/锦鲤/model-packages/koi-rank-20261205 --baseline .local/koi-parity-baseline.json
```
Expected（过关线）：被拒不超过 3 张；其余的 `|新 − 旧|` 平均 ≤ 0.1、Spearman 相关 ≥ 0.97；单张平均耗时和进程内存峰值打印出来。把结果表（含 `samples/` 3 张各自的 `raw_score`，服务器实测时对照）写进 `docs/plans/KOI_SCORING_MODEL_PARITY_20261205.md`。
**不过关就停下回报**（写清差在哪一步：抠图、裁切还是打分），不要自己调阈值。

- [ ] **Step 7: 提交**

```bash
git add src/huahai_koi_scoring scripts/koi_scoring tests/koi_scoring .gitignore docs/plans/KOI_SCORING_MODEL_PARITY_20261205.md
git status --short | grep -E "\.(pt|onnx|safetensors)$" && echo "有模型文件，停下" || git commit -m "feat(koi-scoring): 模型打分、子进程服务与模型包导出"
```

---

### Task 3: 迁移 048（评分表、评分进程状态表、四个函数）

可与 Task 1、2 同时做（文件不重叠）。

**Files:**
- Create: `sql/baseline/next/048_koi_photo_scores.sql`、`sql/baseline/next/rollback/048_koi_photo_scores_down.sql`
- Test: `tests/farm/test_koi_photo_scores_048_postgres.py`

**Interfaces:**
- Produces: 约定 D 的两张表和四个函数，名字、参数、返回值一字不差。
- 文件头注释照 046 / 061 的写法：做了什么、前提（044、046 已执行）、不涉及历史投影契约、可重复执行、回退脚本路径。`BEGIN; SET LOCAL lock_timeout='5s'; SET LOCAL statement_timeout='30s'; … COMMIT;`
- 回退脚本：删四个函数和两张表。安全闸同 046 回退：逐公司数 `koi_photo_scores` 的行，有任何行就拒绝并提示先备份（写法照 `rollback/046_koi_fish_video_down.sql`）。

- [ ] **Step 1: 写失败的测试**（夹具和连接方式照 `tests/farm/test_koi_fish_video_046_postgres.py`）

```python
def test_table_rls_and_grants():
    # 运行角色：SELECT、INSERT 有；UPDATE、DELETE 没有；koi_score_worker 无任何表权限
    assert privileges("huahai_farm_runtime", "farm.koi_photo_scores") == {"SELECT", "INSERT"}
    assert privileges("huahai_farm_runtime", "farm.koi_score_worker") == set()
    assert rls_forced("farm.koi_photo_scores")

def test_claim_finish_roundtrip_across_companies():
    # 两家公司各插一条 QUEUED（用各自公司上下文）；以运行角色、不带公司上下文调用
    first = claim("koi-rank-20261205")
    assert first["organization_id"] in (ORG_A, ORG_B) and first["asset_id"] and first["length_cm"]
    assert finish(first["score_id"], first["lease_token"],
                  {"state": "SUCCEEDED", "score": 82, "band": "TOP25", "reference_count": 153,
                   "raw_score": 0.91, "elapsed_ms": 30000}) is True
    assert state_of(first["score_id"]) == "SUCCEEDED"
    assert finish(first["score_id"], first["lease_token"], {"state": "FAILED", "failure_code": "X"}) is False  # 已结束
    # 运行角色在公司 A 的上下文里直接 SELECT，看不到公司 B 的行
    assert visible_orgs(as_company=ORG_A) == {ORG_A}

def test_claim_sweeps():
    # p_fresh → RUNNING 变 FAILED/INTERRUPTED；租约过期 → TIMEOUT；别的模型版本 → MODEL_CHANGED；照片作废 → PHOTO_GONE
    ...每种各一条，assert failure_code

def test_once_index_allows_retry_after_failed():
    # 同照片、同模型、同体长：第二条非 FAILED 报唯一冲突；第一条改 FAILED 后可再插
    ...

def test_service_ready_follows_heartbeat():
    assert service() is None
    beat("koi-rank-20261205", {"KOHAKU": [[8, 95]]})
    assert service() == {"model_version": "koi-rank-20261205", "supported": {"KOHAKU": [[8, 95]]}, "ready": True}
    age_heartbeat(seconds=121); assert service()["ready"] is False

def test_rerun_and_down_guard():
    # 重复执行 048 不报错；表里有行时回退脚本拒绝；清空后回退成功，再执行 048 恢复（结束时库停在 048）
    ...
```

- [ ] **Step 2: 运行，确认失败**

Run: `scripts/dev/live_test_db.sh up && uv run pytest tests/farm/test_koi_photo_scores_048_postgres.py -q`
Expected: FAIL（表不存在）

- [ ] **Step 3: 写迁移和回退脚本**（约定 D）。

- [ ] **Step 4: 在本地库执行迁移并运行测试** — Expected: PASS；另跑 `uv run pytest tests/farm/test_koi_fish_video_046_postgres.py -q` 确认没碰坏 046（PASS）。

- [ ] **Step 5: 提交**

```bash
git add sql/baseline/next/048_koi_photo_scores.sql sql/baseline/next/rollback/048_koi_photo_scores_down.sql tests/farm/test_koi_photo_scores_048_postgres.py
git commit -m "feat(koi): 迁移 048 品相评分表与评分进程函数"
```

---

### Task 4: 平台接口（发起评分、读结果、鱼详情里的分数）

依赖 Task 3。可与 Task 5 同时做（文件不重叠）。

**Files:**
- Create: `src/huahai_iot_farm/koi_scores.py`
- Modify: `src/huahai_iot_farm/models.py`（加 `KoiPhotoScoreIn(KoiCommand)`）
- Modify: `src/huahai_iot_farm/api.py`（两条路由，放在 `koi_fish_photo_length` 后面）
- Modify: `src/huahai_iot_farm/koi_fish.py`（`detail` 加 `scoring`、`score_trend`，照片项加 `score`）
- Modify: `src/huahai_iot_farm/runtime.py`（启动检查：`farm.koi_photo_scores` 表和 `farm.koi_score_service()` 函数不存在 → `RuntimeError("FARM_KOI_SCORE_CONTRACT_REQUIRED")`，写法照 046 那段）
- Modify: `deploy/farm/nginx-farm-route-map.conf.example`（POST `…/koi/fish-photos/{uuid}/scores`、GET `…/koi/fish-photos/{uuid}/score` 各一行，正则写法照相邻的 `/length` 行）
- Test: `tests/farm/test_koi_scores_postgres.py`；Modify: `tests/admin/test_production_farm_startup.py`

**Interfaces:**
- Consumes: 约定 D 的表和 `farm.koi_score_service()`；`koi_fish.visible_fish`、`koi_fish_photos._photo`、`koi_manual.require_koi`、`MANAGE` / `READ`。
- Produces（约定 A、E）：
  - `koi_scores.REASON_TEXT: dict[str, str]`、`BAND_LABEL: dict[str, str]`
  - `koi_scores.service_state(tx) -> dict | None`
  - `koi_scores.request(tx, photo_id, body) -> dict`（ScoreView；整段检查和插入在 `tx.command(f"koi-photo-score:{photo_id}", body, apply)` 里，照片行加锁）
  - `koi_scores.current(tx, photo_id) -> dict`（GET 的返回）
  - `koi_scores.for_fish(tx, fish_id, photos: list[dict]) -> tuple[dict, list[dict]]`：返回（`{photo_id: 照片项的 score}`，`score_trend`）；`koi_fish.detail` 调它。

- [ ] **Step 1: 写失败的测试**（夹具照 `tests/farm/test_koi_fish_photos_postgres.py`：`koi_clients`、`env`、`fish_in`、`upload`、`register`、`member`、`detail`；评分进程用 `owner()` 连接直接调 `farm.koi_score_beat` / `koi_score_claim` / `koi_score_finish` 模拟）

```python
READY = {"KOHAKU": [[8, 95]]}

def test_request_then_result_shows_in_detail(koi_clients, env):
    photo = photo_with_length(admin, env, variety="KOHAKU", length=45)
    beat(READY)
    view = request_score(admin, photo).json()["data"]
    assert view["state"] == "QUEUED" and view["length_cm"] == 45.0 and view["current_model"] is True
    assert request_score(admin, photo).json()["data"]["score_id"] == view["score_id"]      # 新命令编号也不重复建
    finish_as_worker(view["score_id"], score=82, band="TOP25", reference_count=153)
    got = get_score(admin, photo)
    assert got["score"]["score"] == 82 and got["score"]["band_label"] == "前 25%" and got["available"] is True
    d = detail(admin, fish_id)
    assert d["scoring"] == {"available": True, "model_version": "koi-rank-20261205"}
    assert d["photos"][0]["score"]["score"] == 82
    assert d["score_trend"] == [{"date": TAKEN_DAY, "score": 82, "band": "TOP25", "band_label": "前 25%",
                                 "photo_count": 1, "model_version": "koi-rank-20261205", "current_model": True}]
    assert "probab" not in json.dumps(d).lower() and "概率" not in json.dumps(d, ensure_ascii=False)

def test_same_day_photos_are_averaged(koi_clients, env):
    # 同一天两张：80 和 85 → 一项，score 83（82.5 四舍五入），photo_count 2，band 按 83 → TOP25
    ...

def test_length_change_marks_stale_and_allows_rescore(koi_clients, env):     # Review Focus 2
    ...评完 45cm → set_length 50 → GET: score.length_stale is True
    again = request_score(admin, photo).json()["data"]
    assert again["score_id"] != first["score_id"] and again["length_cm"] == 50.0 and again["state"] == "QUEUED"

def test_precheck_errors(koi_clients, env):
    # 没报到 → 503 KOI_SCORING_UNAVAILABLE；报到后：
    # 金银鳞的鱼 → 409 KOI_SCORE_VARIETY_UNSUPPORTED；没体长 → 409 KOI_SCORE_LENGTH_REQUIRED；
    # 体长 120 → 409 KOI_SCORE_SIZE_UNSUPPORTED；视频 → 422；第 6 张排队 → 409 KOI_SCORE_QUEUE_FULL
    ...

def test_failed_can_retry_and_rejected_shows_reasons(koi_clients, env):
    ...finish FAILED/TIMEOUT → GET failure_text == "评分没有完成，请稍后重试"；再 POST 得到新的 score_id
    ...finish REJECTED ["TOUCHES_BORDER"] → reject_reasons == [{"code": "TOUCHES_BORDER", "text": "鱼没有拍完整，碰到了照片边缘"}]；再 POST 返回同一条

def test_permissions(database, tmp_path, koi_clients, env):                   # Review Focus 4
    other_pool, *_ = member(database, tmp_path, env, scoped=True)             # 只负责别的鱼池
    assert request_score(other_pool, photo, expect=None).status_code == 404
    assert get_score_raw(other_pool, photo).status_code == 404
    assert request_score(other_company_client, photo, expect=None).status_code in (403, 404)
    viewer = 只有 photos.read 没有 koi.fish.manage 的成员
    assert request_score(viewer, photo, expect=None).status_code == 403 and get_score_raw(viewer, photo).status_code == 200
    void(admin, photo); assert get_score_raw(admin, photo).status_code == 404

def test_service_down_keeps_old_results(koi_clients, env):                    # Review Focus 5
    ...评完一张 → 心跳改成 3 分钟前 → detail.scoring.available is False，照片的 score 仍在；POST 另一张 → 503
```
`tests/admin/test_production_farm_startup.py`：照 046 那条用例加一条——缺 048 时启动报 `FARM_KOI_SCORE_CONTRACT_REQUIRED`。

- [ ] **Step 2: 运行，确认失败** — Run: `uv run pytest tests/farm/test_koi_scores_postgres.py -q`；Expected: FAIL

- [ ] **Step 3: 实现**（Interfaces 和约定 E）。`request` 里检查顺序按约定 E 的表；回执存 ScoreView。

- [ ] **Step 4: 运行相关测试**

Run: `uv run pytest tests/farm/test_koi_scores_postgres.py tests/farm/test_koi_fish_photos_postgres.py tests/farm/test_koi_fish_video_postgres.py tests/farm/test_koi_fish_postgres.py tests/admin/test_production_farm_startup.py tests/admin/test_farm_deployment_assets.py tests/farm/test_alert_nginx_routes.py -q`
Expected: PASS（原有鱼档案用例不变；后两个文件会读 nginx 路由白名单，若它们列举了路由就把新增的两条补进去）

- [ ] **Step 5: 提交**

```bash
git add src/huahai_iot_farm deploy/farm/nginx-farm-route-map.conf.example tests/farm/test_koi_scores_postgres.py tests/admin/test_production_farm_startup.py
git commit -m "feat(koi): 品相评分接口与鱼详情里的分数"
```

---

### Task 5: 领任务进程（拉起模型子进程、领取、写结果、心跳）

依赖 Task 3；用假的子进程测试，不依赖 Task 2 的真实模型。

**Files:**
- Create: `src/huahai_iot_farm/koi_score_worker.py`
- Test: `tests/farm/test_koi_score_worker.py`（不需要数据库）、`tests/farm/test_koi_score_worker_postgres.py`、`tests/farm/fixtures/fake_koi_scorer.py`（按约定 C 说话的假子进程，行为由命令行参数控制：`ok` 固定回 SUCCEEDED、82 分、`TOP25`、参照 153、`raw_score` 0.91 / `crash_on=N` 第 N 个请求时直接退出 / `hang` 不回应；测试里 `fake(mode)` 返回它的启动命令）

**Interfaces:**
- Consumes: 约定 C 的协议、约定 D 的 `koi_score_claim` / `koi_score_finish` / `koi_score_beat`；`service.repository.run(None, None, …)`（跨公司调用，同 `pond_map_worker`）；`service.private_storage_root`。
- Produces:
  - `ScorerProcess(command: list[str], *, start_timeout=180, request_timeout=300)`：`.start() -> dict`（读到 hello 行，`ready` 不为真或超时抛 `RuntimeError`）、`.score(job: dict) -> dict`（`job` 是约定 C 的请求行 `{"id", "path", "variety", "length_cm"}`；超时或子进程退出时杀掉子进程，返回 `{"state": "FAILED", "failure_code": "TIMEOUT" 或 "SCORER_ERROR"}`，下次 `.score` 前自动重新 `.start()`）、`.close()`。
  - `run_once(service, scorer, state) -> bool`：需要时报心跳（距上次 ≥30 秒）；领一个任务（进程启动后的第一次领取 `p_fresh=true`）；照片路径 = `private_storage_root / asset_id`；打分；`koi_score_finish`。处理了任务返回 True。
  - `run_forever(service, scorer, *, poll_seconds, stopping)`：空闲时等 `poll_seconds`；收到停止信号时把手上的任务做完再退出。
  - `main(argv=None, *, service_factory=None) -> int`，命令行：`python -m huahai_iot_farm.koi_score_worker --scorer-python PATH --model-dir DIR [--poll-seconds 2] [--execute] [--once]`。不带 `--execute`：只检查参数、数据库任务身份（`task_scopes.check`）、`PATH` 可执行、`DIR/manifest.json` 可读，打印检查通过，不拉起子进程、不领任务。服务装配照 `water_analysis.main`（`service_factory(load_alert_provider_from_environment=False, task="evaluate")`）。子进程命令 = `[PATH, "-c", BOOTSTRAP, "--model-dir", DIR]`，环境变量加 `OMP_NUM_THREADS=1`。`BOOTSTRAP` 按包目录的绝对路径加载 `huahai_koi_scoring`，**不用 `PYTHONPATH`**（否则平台环境里的第三方包会盖住评分环境里锁定的版本）。不带 `--execute` 的检查也要确认 `PACKAGE / "serve.py"` 存在。

    ```python
    PACKAGE = Path(__file__).resolve().parents[1] / "huahai_koi_scoring"      # 与 huahai_iot_farm 同级
    BOOTSTRAP = (
        "import importlib.util as u, sys\n"
        f"s = u.spec_from_file_location('huahai_koi_scoring', {str(PACKAGE / '__init__.py')!r}, "
        f"submodule_search_locations=[{str(PACKAGE)!r}])\n"
        "m = u.module_from_spec(s); sys.modules[s.name] = m; s.loader.exec_module(m)\n"
        "from huahai_koi_scoring.serve import main; sys.exit(main(sys.argv[1:]))\n"
    )
    ```
  - 日志不写照片路径以外的业务内容，不写异常原文（同 `water_analysis` 的做法）。

- [ ] **Step 1: 写失败的测试**

```python
# tests/farm/test_koi_score_worker.py
def test_scorer_process_roundtrip():
    p = ScorerProcess(fake("ok")); hello = p.start()
    assert hello["model_version"] == "koi-rank-20261205"
    assert p.score({"id": "a", "path": "/x", "variety": "KOHAKU", "length_cm": 45.0})["state"] == "SUCCEEDED"

def test_child_crash_fails_job_and_restarts():                       # Review Focus 3
    p = ScorerProcess(fake("crash_on=2")); p.start()
    assert p.score(JOB("a"))["state"] == "SUCCEEDED"
    assert p.score(JOB("b")) == {"state": "FAILED", "failure_code": "SCORER_ERROR"}
    assert p.score(JOB("c"))["state"] == "SUCCEEDED"                  # 已自动重新拉起

def test_child_hang_times_out():
    p = ScorerProcess(fake("hang"), request_timeout=1); p.start()
    assert p.score(JOB("a")) == {"state": "FAILED", "failure_code": "TIMEOUT"}

def test_check_mode_starts_nothing(tmp_path, capsys):
    assert main(["--scorer-python", sys.executable, "--model-dir", str(dir_with_manifest(tmp_path))],
                service_factory=lambda **_: FakeService()) == 0
    assert "检查通过" in capsys.readouterr().out and FakeService.calls == ["check"]
```

```python
# tests/farm/test_koi_score_worker_postgres.py
def test_queued_job_gets_scored(koi_clients, env):
    photo = photo_with_length(admin, env, variety="KOHAKU", length=45)
    scorer = ScorerProcess(fake("ok")); state = {}
    run_once(service, scorer, state)                                  # 第一次：报心跳，没有任务
    view = request_score(admin, photo).json()["data"]
    assert run_once(service, scorer, state) is True
    got = get_score(admin, photo)["score"]
    assert got["state"] == "SUCCEEDED" and got["score"] == 82 and got["band"] == "TOP25"
```

- [ ] **Step 2: 运行，确认失败** — Run: `uv run pytest tests/farm/test_koi_score_worker.py tests/farm/test_koi_score_worker_postgres.py -q`；Expected: FAIL

- [ ] **Step 3: 实现** `koi_score_worker.py` 和假子进程夹具。读子进程输出用单独线程加队列，保证超时能生效。

- [ ] **Step 4: 运行，确认通过** — 同上命令；Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add src/huahai_iot_farm/koi_score_worker.py tests/farm/test_koi_score_worker.py tests/farm/test_koi_score_worker_postgres.py tests/farm/fixtures/fake_koi_scorer.py
git commit -m "feat(koi): 品相评分领任务进程"
```

---

### Task 6: 部署文件和部署说明

依赖 Task 2（依赖清单、模型包）、Task 4（nginx 行）、Task 5（命令行）。

**Files:**
- Create: `deploy/farm/huahai-farm-koi-scoring.service.example`、`deploy/farm/farm-koi-scoring.env.example`
- Modify: `scripts/release/deploy.py`（`UNITS` 末尾加 `"huahai-farm-koi-scoring"`）、`scripts/release/test_deploy.py`、`docs/operations/deploy-script.md`（单元清单）
- Modify: `docs/DEPLOYMENT.md`（新增第 17 节“锦鲤品相评分（迁移 048）”）
- Test: `tests/farm/test_koi_scoring_deploy.py`（写法照 `tests/farm/test_water_analysis_deploy.py`）、`scripts/release/test_deploy.py`

**Interfaces:**
- Consumes: Task 5 的命令行；模型包目录结构（Task 2）。
- 单元文件要点（其余加固项照 `huahai-farm-water-analysis.service.example`）：
  - `ExecStart=/opt/huahai-iot-platform/.venv/bin/python -m huahai_iot_farm.koi_score_worker --scorer-python ${HUAI_KOI_SCORING_PYTHON} --model-dir ${HUAI_KOI_SCORING_MODEL_DIR} --poll-seconds 2 --execute`
  - `EnvironmentFile=/etc/huahai-iot-admin/farm-common.env`、`/etc/huahai-iot-admin/farm-koi-scoring.env`
  - `MemoryMax=3G`、`MemoryHigh=2600M`、`CPUQuota=100%`、`Nice=10`、`IOSchedulingClass=idle`、`TimeoutStopSec=150s`、`Restart=on-failure`、`RestartSec=10s`
  - **不写** `MemoryDenyWriteExecute`（注释说明：torch / onnxruntime 需要可执行内存映射）。
  - 不放开任何可写目录；私有文件目录和 `/data/huahai-koi-scoring` 只读即可。
  - `RequiresMountsFor=/data`（模型包在数据盘）。
- 环境文件示例：`HUAI_KOI_SCORING_PYTHON=/data/huahai-koi-scoring/venv/bin/python`、`HUAI_KOI_SCORING_MODEL_DIR=/data/huahai-koi-scoring/models/koi-rank-20261205`。
- `docs/DEPLOYMENT.md` 新一节必须写清（都是给执行部署的人照做的命令）：
  1. **前提与确认点**：L2；执行迁移前、改 nginx 前各向用户确认一次；发布前核对线上 `RELEASE-SHA` 是 main 的祖先。
  2. **备份**：`pg_dump -Fc` 到 `/data/backups/huahai-koi-scoring-<日期>/`。
  3. **迁移 048** 的执行和核对（表、RLS、四个函数、运行角色权限）；回退脚本和它的安全闸。
  4. **评分环境**：服务器主机不能上外网。torch 的 CPU 版安装包在边缘机从 `https://download.pytorch.org/whl/cpu/` 下载（Python 3.12、manylinux x86_64、版本同锁文件），传到主机，`pip install --no-index --find-links <目录> torch==<版本>`；其余包走阿里云内网镜像 `http://mirrors.cloud.aliyuncs.com/pypi/simple/`（`--trusted-host mirrors.cloud.aliyuncs.com`）。环境用平台环境同一个 Python 3.12 解释器建在 `/data/huahai-koi-scoring/venv`，属主 root、其他用户只读。
  5. **模型包**：从本机 `/Users/jamesheden/Desktop/锦鲤/model-packages/koi-rank-20261205/` 分片上传到 `/data/huahai-koi-scoring/models/koi-rank-20261205/`，传完用 `manifest.json` 逐个核对 sha256；属主 root，`huahai-iot-admin` 只读。
  6. **服务器实测（过关线）**：在主机上用评分环境直接跑 `python -m huahai_koi_scoring.serve`（`PYTHONPATH` 指向当前 release 的 `src` 目录，那里只有本项目的包），喂模型包 `samples/` 的 3 张照片（不用生产数据），`raw_score` 与对比记录里的数相差应小于 0.05，在与单元相同的限制下（`systemd-run --scope -p MemoryMax=3G -p CPUQuota=100%`）记录每张耗时和内存峰值。**单张超过 90 秒或内存峰值超过 2.6G → 停下回报**，不启动服务。
  7. **安装单元**：放单元文件和环境文件，`daemon-reload`；不带 `--execute` 先跑一次检查；再按发布脚本发布后端（单元已在 `UNITS` 里，随发布切到新 release 并启动）。写清第一次安装时单元文件要先于发布脚本就位。
  8. **nginx**：路由白名单在 `nginx-farm-route-map.conf.example`（Task 4 已加两行）；生产上边缘机和中继两层各有一份，都要加这两行，分别 `nginx -t` 后 reload。
  9. **核对**：单元 active、日志无报错；`SELECT farm.koi_score_service()` 的 `ready` 为 true；其他单元负载和内存正常；未登录调用新接口返回 401。
  10. **回退**：`systemctl disable --now huahai-farm-koi-scoring`（入口自动消失，已有结果仍可看）；代码按发布脚本回滚；需要删表时先备份再跑回退脚本。
  11. **以后换模型**：新目录放新模型包，改环境文件的 `HUAI_KOI_SCORING_MODEL_DIR`，重启单元；旧分数保留。

- [ ] **Step 1: 写失败的测试**

```python
# tests/farm/test_koi_scoring_deploy.py
def test_unit_limits_and_command():
    unit = (FARM / "huahai-farm-koi-scoring.service.example").read_text(encoding="utf-8")
    assert "-m huahai_iot_farm.koi_score_worker" in unit and "--execute" in unit
    for line in ("MemoryMax=3G", "CPUQuota=100%", "Nice=10", "IOSchedulingClass=idle", "User=huahai-iot-admin",
                 "ProtectSystem=strict", "EnvironmentFile=/etc/huahai-iot-admin/farm-koi-scoring.env"):
        assert line in unit
    assert "MemoryDenyWriteExecute=true" not in unit and "ReadWritePaths" not in unit

def test_env_example_and_deployment_doc():
    env = (FARM / "farm-koi-scoring.env.example").read_text(encoding="utf-8")
    assert "HUAI_KOI_SCORING_PYTHON=" in env and "HUAI_KOI_SCORING_MODEL_DIR=" in env
    doc = (ROOT / "docs/DEPLOYMENT.md").read_text(encoding="utf-8")
    assert "048_koi_photo_scores_down.sql" in doc and "huahai-farm-koi-scoring" in doc and "90 秒" in doc
```
`scripts/release/test_deploy.py`：断言单元清单的用例改成 11 个单元、`huahai-farm-koi-scoring` 在末尾、`huahai-iot-admin` 仍是第一个（没有这样的用例就加一条）。

Run: `uv run pytest tests/farm/test_koi_scoring_deploy.py scripts/release/test_deploy.py -q`
Expected: FAIL

- [ ] **Step 2: 写单元文件、环境文件示例，改 `deploy.py` 的 `UNITS`**（`grep -rn "huahai-farm-water-analysis" scripts docs/operations/deploy-script.md` 找出所有列单元清单的地方一并改；`docs/operations/deploy-history.md` 是历史记录，不改）

- [ ] **Step 3: 写 `docs/DEPLOYMENT.md` 第 17 节**（上面 11 点）

- [ ] **Step 4: 运行，确认通过** — 同 Step 1 的命令；Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add deploy/farm scripts/release docs/DEPLOYMENT.md docs/operations/deploy-script.md tests
git commit -m "feat(deploy): 品相评分单元、环境文件与部署说明"
```

---

### Task 7: 小程序——接口封装和评分结果页

小程序仓库。可与平台 Task 4–6 同时做（接口以本计划“约定 E”为准）。

**Files:**
- Modify: `miniprogram/services/koi-fish.js`
- Create: `miniprogram/koi/fish/score/index.js`、`index.json`、`index.wxml`、`index.wxss`
- Modify: `miniprogram/app.json`（koi 分包 pages 加 `"fish/score/index"`，放在 `fish/play/index` 后）
- Test: `tests/koi-fish-score-service.test.cjs`、`tests/koi-fish-score-page.test.cjs`

**Interfaces:**
- Consumes: 约定 E 的两条接口。
- Produces（`services/koi-fish.js` 导出）：
  - `api.requestScore(f, photoId, commandId)` → `POST /koi/fish-photos/{id}/scores`，body `{ command_id }`
  - `api.score(f, photoId)` → `GET /koi/fish-photos/{id}/score`
  - `scoreBadge(score) -> string`：null → `''`；SUCCEEDED → `'82 分'`；QUEUED / RUNNING → `'评分中'`；REJECTED → `'没法评分'`；FAILED → `'评分失败'`
  - `scorePending(score) -> boolean`（QUEUED 或 RUNNING）
  - `SCORE_PAGE = '/koi/fish/score/index'`
- 结果页参数：只有 `photo_id`。第一次发起评分在鱼详情页做（Task 8）；结果页只读结果、轮询，以及下面几个按钮的重新发起。
- 结果页行为：
  - 进页面：`score`（GET）。`score` 为 null（还没评过）时显示“这张照片还没有评分”。
  - 状态是 QUEUED / RUNNING：显示“正在评分，大约需要 1 分钟，可以先离开，回来再看”，每 3 秒读一次；`onHide` / `onUnload` 停止；连续 5 分钟仍未完成 → 停止并显示“还在排队，稍后回来看”。
  - SUCCEEDED：照片小图（`f.files.download` 取 `thumb_asset_id || asset_id`）、“品相评分 82 分”、“在同品种、同尺寸的品评会参赛鱼里，大约排在前 25%。”（档位 REST 时写“大约排在后 50%。”）、“{variety_label} · 体长 {score.length_cm}cm · {照片拍摄日期}”、固定小字“评分只根据这张照片的花纹和体型轮廓，看不到体型厚度、皮肤质感和成长潜力，仅作挑选参考。同一天多拍几张一起评，结果更稳。”、“模型版本 {model_version}”。
  - REJECTED：标题“这张照片没法评分”，逐条列 `reject_reasons[].text`，下面“请用蓝盆俯拍，整条鱼完整入画，头朝上或朝下都可以。”
  - FAILED：`failure_text` + “重试”按钮（`can_manage && available` 才显示）。
  - `length_stale`：提示“体长已改，这个分数是按 {score.length_cm}cm 算的”+ 按钮“按新体长重新评分”；`current_model === false`：标“旧版本”+ 按钮“用新模型重新评分”。按钮都调 `requestScore`（每个按钮一个新命令编号，失败后再点沿用同一个），成功后进入轮询。按钮只在 `can_manage && available` 时显示。
  - 接口报错：`displayError(error)` 显示在页面上，`AUTH_REQUIRED` 交给 `f.error`（同 `koi/fish/play`）。
  - 页面上不出现“概率”二字。
- 样式用现有卡片和按钮类（`card`、`btn`、`ui-feedback`），不新造配色。

- [ ] **Step 1: 建 worktree**

```bash
cd /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-koi-20261126 && git fetch origin
git worktree add -b claude/mini-koi-scoring ../huahai-iot-miniapp-koi-scoring-20261205 origin/main
```

- [ ] **Step 2: 写失败的测试**（页面测试的装载方式照 `tests/koi-fish-play-page.test.cjs`：`vm.runInNewContext` + `production-page-harness`；定时器用可手动推进的假 `setTimeout`）

```js
// tests/koi-fish-score-service.test.cjs
test('scoreBadge 各状态', () => {
  assert.equal(fish.scoreBadge(null), '')
  assert.equal(fish.scoreBadge({ state: 'SUCCEEDED', score: 82 }), '82 分')
  assert.equal(fish.scoreBadge({ state: 'RUNNING' }), '评分中')
  assert.equal(fish.scoreBadge({ state: 'REJECTED' }), '没法评分')
  assert.equal(fish.scoreBadge({ state: 'FAILED' }), '评分失败')
})
test('requestScore / score 的路径和 body', async () => { /* POST …/koi/fish-photos/p1/scores {command_id}，GET …/koi/fish-photos/p1/score */ })

// tests/koi-fish-score-page.test.cjs
test('排队中：每 3 秒读一次，出分后停止并显示分数和档位', async () => {
  // 第 1 次 GET 返回 QUEUED，推进 3 秒后第 2 次返回 SUCCEEDED 82 / TOP25
  assert.equal(p.data.pending, true); tick(3000); await flush()
  assert.equal(p.data.scoreText, '82 分'); assert.match(p.data.rankText, /前 25%/); assert.equal(timers.active(), 0)
})
test('离开页面后不再轮询，晚到的结果丢弃', async () => { /* onUnload 后 tick，不再发请求、不 setData */ })
test('REJECTED 列出原因和重拍建议；没有重试按钮', async () => {})
test('FAILED 显示重试；点了用新的命令编号重新发起', async () => {})
test('体长已改：显示提示和“按新体长重新评分”；available=false 或 can_manage=false 时不显示按钮', async () => {})
test('wxml 和 js 里没有“概率”', () => {})
```

- [ ] **Step 3: 运行，确认失败** — Run: `TZ=Asia/Shanghai node --test tests/koi-fish-score-service.test.cjs tests/koi-fish-score-page.test.cjs`；Expected: FAIL

- [ ] **Step 4: 实现**

- [ ] **Step 5: 运行，确认通过**；再跑 `TZ=Asia/Shanghai node --test tests/koi-fish-service.test.cjs tests/koi-fish-play-page.test.cjs`（原有用例不变，PASS）

- [ ] **Step 6: 提交**

```bash
git add miniprogram/services/koi-fish.js miniprogram/koi/fish/score miniprogram/app.json tests/koi-fish-score-service.test.cjs tests/koi-fish-score-page.test.cjs
git commit -m "feat(miniapp/koi): 品相评分结果页与接口封装"
```

---

### Task 8: 小程序——鱼详情里的评分入口、照片上的分数、分数变化

依赖 Task 7。

**Files:**
- Modify: `miniprogram/koi/fish/detail/index.js`、`index.wxml`、`index.wxss`
- Test: Modify `tests/koi-fish-detail-page.test.cjs`

**Interfaces:**
- Consumes: 详情接口新增的 `scoring`、`photos[i].score`、`score_trend`（约定 E）；Task 7 的 `scoreBadge`、`SCORE_PAGE`、`api.requestScore`。
- 行为：
  - `photoView` 加 `score`（原样保留）、`scoreBadge`（`fish.scoreBadge(row.score)`）；data 加 `scoringAvailable`、`scoreLatest`、`scoreTrend`。
  - 照片格子右下角显示 `scoreBadge`（有才显示），点它进结果页 `SCORE_PAGE?photo_id=…`（任何能看详情的人都能点）。
  - `scoringAvailable = !!(detail.scoring && detail.scoring.available)`（旧后端没有 `scoring` 字段时为 false，入口不出现）。
  - `photoMenu`（只对照片，`canManage` 时）按这张照片的 `score` 加一项：

    | 照片的 `score` | `scoringAvailable` | 菜单项 | 点了以后 |
    |---|---|---|---|
    | 没有 | 是 | 品相评分 | 发起 |
    | 没有 | 否 | 不加 | — |
    | 有，且 `length_stale` | 是 | 按新体长重新评分 | 发起 |
    | 有，其他情况（含评分不可用时的 `length_stale`） | — | 品相评分 | 打开结果页 `SCORE_PAGE?photo_id=…` |
  - “发起”（`startScore`）：照片没有体长 → 先走现有 `editLength`，保存成功后继续，用户取消或没填则停。然后用现有 `act` 调 `fish.api.requestScore(f, photo.id, commandId)`（命令编号按 `'score:' + photo.id + ':' + 体长` 存在页面实例上，失败重试沿用，写法同 `voidCommands`），成功后进结果页。后端拒绝时（品种不支持、尺寸不支持、排队太多、服务不可用）由 `act` 按现有方式提示后端返回的文字，不跳转。
  - 从结果页返回（`onShow`）照常重读详情，角标随之更新。
  - 新卡片“品相评分”（`scoreTrend.length` 大于 0 才显示，放在“成长记录”卡片后面）：第一行大字显示最新一项（优先 `current_model` 为 true 的最后一项）“82 分 · 前 25%”；下面逐行列出 `scoreTrend`（新的在上）：`{date} · {score} 分 · {band_label}`，`photo_count > 1` 时加“（{n} 张平均）”，`current_model === false` 的行加“旧版本”标记并排在当前版本各行之后；卡片底部小字“仅作挑选参考”。
  - 视频格子不显示角标，菜单不变。

- [ ] **Step 1: 写失败的测试**（在现有 `tests/koi-fish-detail-page.test.cjs` 里加，用它已有的装载函数）

```js
test('照片带评分：格子显示“82 分”；菜单“品相评分”直接打开结果页、不发 POST；点角标也进结果页', async () => {})
test('没评分且评分可用：点“品相评分”先 POST 再进结果页；后端回 409 时提示后端的文字、不跳转', async () => {})
test('没评分且没体长：先补体长，保存后发起并进结果页；取消补体长则不发起', async () => {})
test('体长已改：菜单项是“按新体长重新评分”，点了发起新任务', async () => {})
test('评分不可用或旧后端没有 scoring 字段：没评分的照片菜单里没有“品相评分”，已有评分的仍能打开结果页', async () => {})   // Review Focus 5
test('分数变化卡片：同日多张显示“（3 张平均）”，旧版本单独标出；没有分数时不显示卡片', async () => {})
test('视频格子没有评分角标，菜单仍只有“作废这段”', async () => {})
```

- [ ] **Step 2: 运行，确认失败** — Run: `TZ=Asia/Shanghai node --test tests/koi-fish-detail-page.test.cjs`；Expected: 新用例 FAIL，原有用例 PASS

- [ ] **Step 3: 实现**

- [ ] **Step 4: 运行全部小程序测试** — Run: `TZ=Asia/Shanghai node scripts/ci-test.js`；Expected: 阻断测试全部通过，没有清单外的新失败

- [ ] **Step 5: 提交**

```bash
git add miniprogram/koi/fish/detail tests/koi-fish-detail-page.test.cjs
git commit -m "feat(miniapp/koi): 鱼详情的评分入口、照片分数与分数变化"
```

---

### Task 9: 本地联调验收

依赖 Task 1–8 全部完成并合到各自分支。

**Files:**
- Create: `docs/plans/KOI_SCORING_ACCEPTANCE_20261205.md`

- [ ] **Step 1: 真模型走一遍**。本地测试库（已执行 048）+ 本地起平台 API + 真实领任务进程：

```bash
uv run python -m huahai_iot_farm.koi_score_worker \
  --scorer-python .local/koi-scoring-venv/bin/python \
  --model-dir /Users/jamesheden/Desktop/锦鲤/model-packages/koi-rank-20261205 --poll-seconds 2 --execute
```
在演练的锦鲤公司里建一条紅白的鱼，传一张数据集里的标准照片（`/Users/jamesheden/Desktop/锦鲤/koi_champion_dataset/show_entries/images/` 里取 `seg_ok==1` 的一张）并填体长，发起评分。
Expected: 约 1 分钟内状态变 SUCCEEDED，分数 0–99，详情里 `photos[].score` 和 `score_trend` 都有；记录耗时和进程内存峰值。

- [ ] **Step 2: 不合格照片**：传一张不是单条鱼俯拍的照片（例如从 `/Users/jamesheden/Desktop/锦鲤/演示视频/` 某段视频里截一帧整池鱼的画面），发起评分。Expected: REJECTED，原因文字来自约定 A。

- [ ] **Step 3: 权限**：只负责别的鱼池的员工、另一家公司的账号，对同一张照片 POST 和 GET 都拿不到（404 / 403）；水产公司账号调用 → 409 `KOI_ONLY`。

- [ ] **Step 4: 服务停掉**：停掉领任务进程，等 2 分钟。Expected: 详情 `scoring.available=false`，POST 503，已有分数仍在。

- [ ] **Step 5: 杀子进程**：评分进行中 `kill -9` 模型子进程。Expected: 这一张 FAILED，可重试；下一张照常评出。

- [ ] **Step 6: 全量测试各跑一次**

Run（平台）: `uv run pytest tests/farm -q`（一次，约 6–19 分钟）和 `uv run pytest tests -q --ignore=tests/farm`
Run（小程序）: `TZ=Asia/Shanghai node scripts/ci-test.js`
Expected: 没有新增失败（既有失败以 `scripts/ci/known_failures.txt`、`tests/legacy-known-failures.txt` 为准）。

- [ ] **Step 7: 写验收记录**：每一步的实际结果、耗时与内存、没做的事（服务器实测、真机、开发者工具目测）、上线前待用户确认的事项清单（迁移 048、nginx 两行、新单元、评分环境安装）。提交：

```bash
git add docs/plans/KOI_SCORING_ACCEPTANCE_20261205.md
git commit -m "docs(koi): 品相评分本地验收记录"
```

---

## 任务依赖

```
Task 1 → Task 2 ─────────────┐
Task 3 → Task 4 ─┐           ├→ Task 6 → Task 9
       └→ Task 5 ┴───────────┘
Task 7 → Task 8 ───────────────────────→ Task 9
```
可同时进行的：{Task 1→2}、{Task 3}、{Task 7→8}；Task 3 完成后 {Task 4}、{Task 5} 同时。同时做的任务各用独立 worktree / 分支，做完合回 `claude/koi-scoring`（小程序合回 `claude/mini-koi-scoring`）。

## 不在本计划内（都要用户另行同意）

- 推送分支、开 PR、合并到 main。
- 生产执行迁移 048、改 nginx、装评分环境和模型包、启动新单元、服务器实测。
- 小程序上传开发版。
- 用华海锦鲤的演示鱼试评、根据场里照片的通过率调整检查标准。
