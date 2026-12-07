"""AI 拍照识别：知识库候选快照、提示词与模型结果校验（库外/重复 id、药名清空、代码块剥离）。"""

import json
from pathlib import Path

import pytest

from huahai_iot_farm import kb_recognition_knowledge as k

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "species"


@pytest.fixture
def species(monkeypatch):
    from huahai_iot_admin import species_knowledge

    monkeypatch.setattr(species_knowledge, "CROP_PATH", FIXTURES / "crop_pest_fixture.json")
    monkeypatch.setattr(species_knowledge, "TILAPIA_PATH", FIXTURES / "tilapia_fixture.json")
    species_knowledge._cache.clear()
    yield species_knowledge
    species_knowledge._cache.clear()


def _raw(outcome="CANDIDATES", candidates=None, **extra):
    return json.dumps({"outcome": outcome, "candidates": candidates or [], **extra}, ensure_ascii=False)


def test_snapshot_fish_and_crop_and_tilapia(species):
    s = k.snapshot("fish")
    assert s.version.startswith("pathogen:") and "ich" in {c.entry_id for c in s.entries}
    assert all(len(c.summary) <= 150 for c in s.entries)
    tilapia = k.snapshot("tilapia")
    assert tilapia.version.startswith("tilapia:") and "+pathogen:" in tilapia.version
    assert k.snapshot("lychee").version == "crop:fixture-c1"
    with pytest.raises(k.UnknownSpecies):
        k.snapshot("nope")


def test_prompt_lists_only_selected_species_ids(species):
    snap = k.snapshot("lychee")
    p = k.build_prompt(snap)
    for c in snap.entries:
        assert c.entry_id in p
    assert "ich" not in p
    assert "百分比" in p and "药" in p and "NO_MATCH" in p and "UNCLEAR" in p


def test_validate_accepts_fenced_json_and_snapshots_names(species):
    raw = ('```json\n{"outcome":"CANDIDATES","image_kind":"MICROSCOPE","candidates":['
           '{"entry_id":"ich","likelihood":"LOW","reason":"圆形虫体","name":"编的病名","percent":80},'
           '{"entry_id":"trichodina","likelihood":"HIGH","reason":"车轮状"}]}\n```')
    r = k.validate(raw, k.snapshot("fish"))
    assert [c["entry_id"] for c in r["candidates"]] == ["trichodina", "ich"]
    assert r["candidates"][1]["name"] == "小瓜虫"
    assert "percent" not in r["candidates"][1] and r["no_match_reason"] is None
    assert r["image_kind"] == "MICROSCOPE" and r["image_clear"] is True


def test_validate_rejects_unknown_duplicate_or_too_many_ids(species):
    snap = k.snapshot("fish")
    ids = [c.entry_id for c in snap.entries]

    def cand(entry_id, reason="症状相符"):
        return {"entry_id": entry_id, "likelihood": "HIGH", "reason": reason}

    bad = [
        _raw(candidates=[cand("made-up")]),
        _raw(candidates=[cand("ich"), cand("ich")]),
        _raw(candidates=[cand(i) for i in ids[:4]]),
        _raw(candidates=[cand("ich", "字" * 61)]),
        _raw("NO_MATCH", candidates=[cand("ich")]),
    ]
    for raw in bad:
        with pytest.raises(k.InvalidResult):
            k.validate(raw, snap)


@pytest.mark.parametrize("raw", [
    '{"outcome":["CANDIDATES"],"candidates":[]}',
    '{"outcome":"NO_MATCH","image_kind":{}}',
    '{"outcome":"CANDIDATES","candidates":[{"entry_id":"ich","likelihood":["HIGH"],"reason":""}]}',
    "[" * 100000 + "]" * 100000,
])
def test_validate_rejects_non_string_enum_values(species, raw):
    with pytest.raises(k.InvalidResult):
        k.validate(raw, k.snapshot("fish"))


def test_validate_scrubs_drug_text_keeps_candidate(species):
    snap = k.snapshot("fish")
    for reason in ("建议用敌百虫泼洒", "水温 3MG"):
        r = k.validate(_raw(candidates=[{"entry_id": "ich", "likelihood": "MEDIUM", "reason": reason}]), snap)
        assert r["candidates"][0]["entry_id"] == "ich" and r["candidates"][0]["reason"] == ""
    r = k.validate(_raw("NO_MATCH", no_match_reason="看不出来，注意剂量"), snap)
    assert r["outcome"] == "NO_MATCH" and r["candidates"] == [] and r["no_match_reason"] == ""


@pytest.mark.parametrize("reason, expected", [
    ("吻合度约90%", ""), ("约九成可能", ""), ("建议喷杀菌剂防治", ""), ("可用杀虫剂", ""),
    ("建议用1000倍液喷雾", ""), ("按每立方米2克", ""),
    ("圆形虫体，可见马蹄形大核", "圆形虫体，可见马蹄形大核"),
])
def test_validate_scrubs_percent_and_dose_advice(species, reason, expected):
    r = k.validate(_raw(candidates=[{"entry_id": "ich", "likelihood": "HIGH", "reason": reason}]),
                   k.snapshot("fish"))
    assert r["candidates"][0]["entry_id"] == "ich" and r["candidates"][0]["reason"] == expected


def test_drug_terms_cover_core_names():
    # 用真实三份资料（夹具里没有代森锰锌、唑醚·代森联）
    t = k.drug_terms()
    assert "代森锰锌" in t and "硫酸铜硫酸亚铁粉" in t and "唑醚" in t and "mg" in t


def test_koi_snapshot_options_and_prompt(species):
    from huahai_iot_admin import koi_disease_guide
    s = k.snapshot("koi")
    ids = {c.entry_id for c in s.entries}
    assert len(s.entries) == len(koi_disease_guide.catalog()["entries"])
    assert {"khv", "svc", "cev", "columnaris", "argulus", "ich"} <= ids
    assert s.version.startswith("koi:") and "+pathogen:" in s.version
    assert k.find_entry("koi", "khv").name == "锦鲤疱疹病毒病"
    assert k.find_entry("koi", "ich").name == "小瓜虫"          # 引用条目的名称取病原库
    assert "koi" not in [o["key"] for o in k.species_options()]
    # 12-07：锦鲤公司只保留锦鲤；名称表仍含全部品种（旧记录照样显示中文名）
    assert k.species_options(koi=True) == [{"key": "koi", "name": "锦鲤"}]
    assert [o["key"] for o in k.species_options()] == [i["key"] for i in species.species_list()]
    assert k.species_names()["koi"] == "锦鲤" and k.species_names()["fish"] == "鱼类通用"
    assert "本次品种：锦鲤。" in k.build_prompt(s)
    r = k.validate(_raw(candidates=[{"entry_id": "khv", "likelihood": "HIGH", "reason": "鳃坏死"}]), s)
    assert r["candidates"][0]["species_key"] == "koi" and r["candidates"][0]["name"] == "锦鲤疱疹病毒病"


def test_report_notice():
    koi = lambda *ids: [{"species_key": "koi", "entry_id": i} for i in ids]
    assert k.REPORT_NOTICE == ("疑似二类动物疫病：照片只能提示疑似，确诊须送检（如 PCR）。"
                               "疑似时请先向当地农业农村主管部门报告，不要自行用药，不要转移鱼和水。")
    assert k.report_notice(koi("ich", "cev")) == k.REPORT_NOTICE
    assert k.report_notice(koi("aeromonas", "khv")) == k.REPORT_NOTICE
    assert k.report_notice(koi("aeromonas")) == k.REPORT_NOTICE.replace("（如 PCR）", "")
    assert k.report_notice(koi("ich", "columnaris")) is None
    assert k.report_notice([{"species_key": "fish", "entry_id": "aeromonas"}]) is None
    assert k.report_notice([]) is None


def test_broken_koi_catalog_only_affects_koi(species, monkeypatch, tmp_path):
    from huahai_iot_admin import koi_disease_guide
    monkeypatch.setattr(koi_disease_guide, "CATALOG_PATH", tmp_path / "missing.json")
    monkeypatch.setattr(koi_disease_guide, "_cache", None)
    assert k.species_options(koi=True) == []   # 不回退到其他品种
    with pytest.raises(k.KnowledgeUnavailable):
        k.snapshot("koi")
    assert k.report_notice([{"species_key": "koi", "entry_id": "khv"}]) is None
    assert k.snapshot("fish").entries and k.drug_terms("fish")   # 其他品种照常
