"""AI 拍照识别 Task 8：训练数据导出的纯函数（照片组去重、平台判断优先、不含个人信息）。"""

import json

from huahai_iot_farm.kb_recognition_export import pick_labels

SHA_A, SHA_B, SHA_C = "a" * 64, "b" * 64, "c" * 64


def _result(entry_id):
    return {
        "outcome": "CANDIDATES",
        "image_kind": "PHONE_PHOTO",
        "image_clear": True,
        "candidates": [{"species_key": "fish", "entry_id": entry_id, "name": "小瓜虫", "latin": "x",
                        "likelihood": "HIGH", "reason": "白点", "thumb": "t.webp"}],
        "no_match_reason": None,
    }


def _review(origin, at, verdict="WRONG", answer=None):
    return {"verdict": verdict, "answer": answer or {"type": "NOT_IN_LIBRARY", "name": "烂鳃"},
            "reviewer_origin": origin, "created_at": f"2026-12-05T{at}:00+08:00"}


def _row(job_id, images, reviews, entry_id, created="10:00"):
    return {
        "job_id": job_id, "species_key": "fish", "model": "qwen3.8-flash", "knowledge_version": "k1",
        "image_kind": "PHONE_PHOTO", "result": _result(entry_id),
        "created_at": f"2026-12-05T{created}:00+08:00",
        "images": [{"position": i, "asset_id": f"00000000-0000-0000-0000-00000000000{i}", "sha256": sha,
                    "content_type": "image/jpeg"} for i, sha in enumerate(images)],
        "reviews": reviews,
    }


def test_pick_labels_platform_wins_and_groups_dedupe():
    # 任务 2 是任务 1 的重新识别（同一组照片，顺序不同也算同一组）
    rows = [
        _row("j1", [SHA_B, SHA_A], [_review("COMPANY", "12:00")], "ich"),
        _row("j2", [SHA_A, SHA_B], [_review("COMPANY", "13:00"), _review("PLATFORM", "11:00", "CORRECT",
                                                                         {"type": "UNCLEAR"})], "gill_rot",
             created="10:30"),
        # 只有公司判断：取最新那条
        _row("j3", [SHA_C], [_review("COMPANY", "09:00", "CORRECT", {"type": "UNCLEAR"}),
                             _review("COMPANY", "14:00")], "ich"),
    ]
    labels = pick_labels(rows)
    assert len(labels) == 2
    merged = next(item for item in labels if item["photo_group"] == SHA_A + SHA_B)
    assert merged["label"] == {
        "verdict": "CORRECT", "answer": {"type": "UNCLEAR"}, "reviewer_origin": "PLATFORM",
    }
    assert merged["ai_result"] == {"outcome": "CANDIDATES", "candidates": [{"entry_id": "gill_rot",
                                                                            "likelihood": "HIGH"}]}
    assert merged["images"] == [f"{SHA_A}.jpg", f"{SHA_B}.jpg"]
    assert set(merged) == {"photo_group", "images", "species_key", "image_kind", "ai_result", "label",
                           "model", "knowledge_version", "created_at"}
    single = next(item for item in labels if item["photo_group"] == SHA_C)
    assert single["label"]["reviewer_origin"] == "COMPANY" and single["label"]["verdict"] == "WRONG"


def test_labels_contain_no_personal_fields():
    row = _row("j1", [SHA_A], [_review("COMPANY", "12:00")], "ich")
    # 即使上游多给了个人字段，也不进入输出
    row.update({"note": "备注张三", "created_by": "u-1", "user_id": "u-1", "creator_name": "张三",
                "phone": "13800000000"})
    row["reviews"][0].update({"reviewer_name": "李四", "reviewer_id": "u-2"})
    text = json.dumps(pick_labels([row]), ensure_ascii=False)
    for forbidden in ("张三", "李四", "note", "phone", "user_id", "created_by", "13800000000", "reviewer_id",
                      "asset_id", "白点"):
        assert forbidden not in text
