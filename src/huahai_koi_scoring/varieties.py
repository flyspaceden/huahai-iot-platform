"""平台品种码 → 模型训练用的品种名。不在表里的品种（KINGINRIN / KAWARIGOI / OTHER）不支持评分。"""

MODEL_VARIETY: dict[str, str] = {
    "KOHAKU": "紅白",
    "SANKE": "大正三色",
    "SHOWA": "昭和三色",
    "SHIRO_UTSURI": "白写り",
    "SHUSUI": "秋翠",
    "ASAGI": "浅黄",
    "BEKKO": "別甲",
    "KOROMO": "衣",
    "GOSHIKI": "五色",
    "HIKARI_MUJI": "光り無地",
    "HIKARI_UTSURI": "光り写り",
    "HIKARI_MOYO": "光り模様",
    "TANCHO": "丹頂",
    "DOITSU": "ドイツ鯉",
}
