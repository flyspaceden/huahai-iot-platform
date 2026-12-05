# 锦鲤品相评分：新推理库与原 predict.py 打分对比（2026-12-05）

模型版本 `koi-rank-20261205`。模型包在仓库外（`/Users/jamesheden/Desktop/锦鲤/model-packages/koi-rank-20261205/`，16 个文件，约 0.96 GB，参照 8,997 条），不进 git。

## 做法

- 照片：`entries.csv` 里 `split=='test'`、`seg_ok==1`、品种在约定 B 里，固定种子 20261205 取 30 张，加模型包 `samples/` 的 3 张，共 33 张。
- 对照（旧）：锦鲤目录 `.venv-ml` 直接调原 `scripts/predict.py` 的 `crop_fish` / `final_score`（赛事类型 `alljapan`、非雄鱼组、体长 = `size_bu`；rembg 抠图，本机 MPS）。只取 z，不跑校准器。
- 新：本机评分环境（`.local/koi-scoring-venv`）跑 `huahai_koi_scoring.model.Scorer.score_file`（直接跑 ISNet ONNX、纯 CPU、torch 单线程），取 `raw_score`。
- 命令见 `scripts/koi_scoring/compare_with_predict.py` 文件头。

## 结果（过关）

| 指标 | 过关线 | 实测 |
|---|---|---|
| 被拒 / 失败 | ≤ 3 张 | 0 张 |
| 平均 \|新 − 旧\| | ≤ 0.1 | 0.0238（最大 0.1662） |
| Spearman | ≥ 0.97 | 0.9970 |
| 加载模型包（含 sha256 核对） | — | 14.9 s |
| 单张平均耗时（CPU 单线程，本机） | — | 5.67 s（最慢 7.34 s） |
| 进程内存峰值 | — | 2077 MB（限额 3G） |

多数照片差 < 0.02，有 2 张约 0.16。5 张差为 0.0000，说明打分部分（骨干、打分头、上下文向量）与原脚本一致；其余差异推测来自抠图（原脚本走 rembg + CoreML、新库直接跑 ONNX + CPU，掩膜边缘个别像素不同），未逐张核实。

## 逐张

| 照片 | 品种 | 体长 | 旧 z | 新 raw_score | 差 | 新结果 |
|---|---|---|---|---|---|---|
| young42/young42_1354-23010.jpg | GOSHIKI | 23 | -0.8065 | -0.8684 | 0.0619 | 21 REST（参照 183） |
| young41/young41_1185-13003.jpg | KOROMO | 38 | 0.1509 | 0.142 | 0.0089 | 57 TOP50（参照 99） |
| alljapan56/alljapan56_1262-08085.jpg | ASAGI | 65 | -0.7422 | -0.7582 | 0.0160 | 4 REST（参照 43） |
| alljapan56/alljapan56_1912-23016.jpg | GOSHIKI | 65 | 1.3476 | 1.3616 | 0.0140 | 84 TOP25（参照 84） |
| young42/young42_1448-23016.jpg | SHUSUI | 63 | 1.9314 | 1.9273 | 0.0041 | 65 TOP50（参照 43） |
| alljapan56/alljapan56_1535-14001.jpg | SHOWA | 20 | -0.6557 | -0.6554 | 0.0003 | 49 REST（参照 409） |
| young42/young42_1989-32005.jpg | KOHAKU | 58 | 1.3288 | 1.3315 | 0.0027 | 63 TOP50（参照 341） |
| hokuriku26/hokuriku26_0185-10002.jpg | KOHAKU | 80 | 2.1739 | 2.2079 | 0.0340 | 79 TOP25（参照 234） |
| young42/young42_1344-23010.jpg | GOSHIKI | 43 | 0.5581 | 0.5581 | 0.0000 | 69 TOP50（参照 184） |
| alljapan56/alljapan56_1147-08056.jpg | SHOWA | 60 | 0.2216 | 0.2216 | 0.0000 | 24 REST（参照 223） |
| junior13/junior13_1743-15267.jpg | SANKE | 24 | 0.2114 | 0.1954 | 0.0160 | 69 TOP50（参照 429） |
| junior13/junior13_2269-69123.jpg | TANCHO | 24 | -1.0260 | -1.026 | 0.0000 | 35 REST（参照 211） |
| young41/young41_1585-23016.jpg | KOROMO | 18 | 0.4207 | 0.4165 | 0.0042 | 95 TOP10（参照 164） |
| young42/young42_2178-34010.jpg | SHIRO_UTSURI | 23 | 0.0653 | 0.0863 | 0.0210 | 82 TOP25（参照 196） |
| alljapan56/alljapan56_1013-08001.jpg | KOHAKU | 60 | 1.2749 | 1.2749 | 0.0000 | 55 TOP50（参照 395） |
| junior13/junior13_2005-23016.jpg | SHOWA | 33 | -0.6963 | -0.5301 | 0.1662 | 26 REST（参照 379） |
| junior13/junior13_2100-34001.jpg | KOHAKU | 36 | 0.1602 | 0.1457 | 0.0145 | 41 REST（参照 386） |
| alljapan56/alljapan56_1685-23010.jpg | GOSHIKI | 25 | 0.2545 | 0.2652 | 0.0107 | 87 TOP25（参照 201） |
| alljapan56/alljapan56_2438-34010.jpg | TANCHO | 80 | 2.5402 | 2.5444 | 0.0042 | 99 TOP10（参照 56） |
| young39/young39_1028-08001.jpg | SANKE | 58 | 1.8430 | 1.796 | 0.0470 | 86 TOP25（参照 217） |
| alljapan56/alljapan56_2150-32005.jpg | KOHAKU | 80 | 1.1873 | 1.1984 | 0.0111 | 35 REST（参照 234） |
| young42/young42_1405-23015.jpg | HIKARI_UTSURI | 23 | -1.2406 | -1.226 | 0.0146 | 50 TOP50（参照 120） |
| junior13/junior13_1809-23010.jpg | GOSHIKI | 30 | 0.7024 | 0.7392 | 0.0368 | 95 TOP10（参照 213） |
| young42/young42_1492-23016.jpg | SHOWA | 48 | 0.0897 | 0.0673 | 0.0224 | 29 REST（参照 191） |
| alljapan56/alljapan56_2161-32005.jpg | KOHAKU | 80 | 1.8750 | 2.0397 | 0.1647 | 76 TOP25（参照 234） |
| young42/young42_1507-23016.jpg | KOHAKU | 53 | 1.8792 | 1.94 | 0.0608 | 92 TOP10（参照 327） |
| young42/young42_2169-34010.jpg | SHIRO_UTSURI | 15 | -0.2331 | -0.2341 | 0.0010 | 79 TOP25（参照 153） |
| junior13/junior13_2659-73428.jpg | TANCHO | 18 | -0.4604 | -0.4595 | 0.0009 | 75 TOP25（参照 198） |
| junior13/junior13_2504-71475.jpg | HIKARI_MOYO | 30 | 0.4684 | 0.4669 | 0.0015 | 85 TOP25（参照 122） |
| junior13/junior13_2007-23016.jpg | SANKE | 33 | 0.4183 | 0.4113 | 0.0070 | 65 TOP50（参照 388） |
| samples/kohaku.jpg | KOHAKU | 45 | 0.4333 | 0.4009 | 0.0324 | 38 REST（参照 294） |
| samples/sanke.jpg | SANKE | 40 | 0.1150 | 0.116 | 0.0010 | 41 REST（参照 285） |
| samples/showa.jpg | SHOWA | 63 | 0.6933 | 0.6979 | 0.0046 | 35 REST（参照 196） |

## 服务器实测对照（模型包 `samples/`）

| 样本 | 原图 | 品种 | 体长 | 本机 raw_score | 本机结果 |
|---|---|---|---|---|---|
| `samples/kohaku.jpg` | alljapan56/alljapan56_2673-40013.jpg | KOHAKU | 45 | 0.4009 | 38 REST（参照 294） |
| `samples/sanke.jpg` | alljapan56/alljapan56_1796-23016.jpg | SANKE | 40 | 0.1160 | 41 REST（参照 285） |
| `samples/showa.jpg` | young42/young42_1420-23016.jpg | SHOWA | 63 | 0.6979 | 35 REST（参照 196） |

服务器上同一模型包跑这 3 张，`raw_score` 与上表的差应在 0.05 以内（Linux 和 macOS 的 CPU 计算内核不同，掩膜可能差几个像素）；差超过 0.05 就停下回报，不要上线。

## 支持区间（导出时打印）

紅白 / 大正三色 / 昭和三色 均为 5–95 cm（窗口 ±10、至少 30 条；紅白最小参照尺寸 12 部 27 条 + 15 部 51 条，故下限是 5，不是计划里写的 8）。
