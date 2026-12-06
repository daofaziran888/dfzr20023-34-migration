"""重量计量协议：把随表保存的文本用量（0.8t、120kg）统一为带原值的公斤计量。

协议约定
--------
新工作台提交纯数字时按公斤入库；旧工作台仍可提交 ``0.8t`` / ``120kg`` 这类文本。
无论来源是哪一端，业务记录都同时保留：

* ``<field>``            —— 原输入（旧页面读到的仍是原来的文本，旧导出顶部数字不变义）
* ``<field>_kg``         —— 解析/录入的公斤数值（新计量页与对账单按公斤核算）
* ``<field>_unit``       —— 识别到的单位，无法辨认时为 ``unknown``
* ``<field>_source``     —— ``legacy_text``（旧文本解析）或 ``kg_entry``（新页面公斤录入）
"""
from __future__ import annotations

import re
from typing import Any

# 单位 -> 公斤倍数。市斤按 0.5kg 处理；克换算到公斤。
UNIT_FACTORS: dict[str, float] = {
    "kg": 1.0,
    "kgs": 1.0,
    "公斤": 1.0,
    "千克": 1.0,
    "g": 0.001,
    "克": 0.001,
    "t": 1000.0,
    "ton": 1000.0,
    "tons": 1000.0,
    "吨": 1000.0,
    "斤": 0.5,
    "市斤": 0.5,
}

# 长单位必须排在短单位前面，避免 “公斤” 被 “公”/“kg” 之类的片段截胡。
_UNIT_PATTERN = re.compile(
    r"^\s*([0-9]+(?:\.[0-9]+)?)\s*("
    + "|".join(sorted(UNIT_FACTORS, key=len, reverse=True))
    + r")?\s*$",
    re.IGNORECASE,
)
_NUMBER_PATTERN = re.compile(r"[0-9]+(?:\.[0-9]+)?")


class WeightParseError(ValueError):
    """重量文本无法按已知单位解析。"""


def _round_kg(value: float) -> float:
    """公斤值最多保留三位小数；整数值返回 int，方便对账单按整数核对。"""
    rounded = round(value, 3)
    return int(rounded) if float(rounded).is_integer() else rounded


def parse_weight(raw: Any) -> dict[str, Any]:
    """把任意重量输入解析为协议字段。

    纯数字（int/float 或无单位数字串）按公斤处理；带单位文本按单位换算。
    无法辨认单位（例如只有数字的 ``0.8`` 业务上无法判断是吨还是公斤）时
    抛出 :class:`WeightParseError`，由调用方挂起核查而不是猜单位。
    """
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        kg = _round_kg(float(raw))
        return {"kg": kg, "unit": "kg", "source": "kg_entry", "raw": raw}

    text = str(raw or "").strip()
    if not text:
        raise WeightParseError("重量为空")

    match = _UNIT_PATTERN.match(text)
    if not match:
        raise WeightParseError(f"无法辨认的重量格式：{text}")

    number_text, unit_text = match.group(1), match.group(2)
    number = float(number_text)
    if unit_text is None:
        # 数字串在新页面明确是公斤；存量文本没有单位时不能猜，由调用方区分。
        kg = _round_kg(number)
        return {"kg": kg, "unit": "kg", "source": "kg_entry", "raw": text}

    unit_key = unit_text.lower()
    if unit_key not in UNIT_FACTORS:  # 中文单位不会命中 lower 分支，再原样查一次
        unit_key = unit_text
    if unit_key not in UNIT_FACTORS:
        raise WeightParseError(f"无法辨认的重量单位：{unit_text}")

    return {
        "kg": _round_kg(number * UNIT_FACTORS[unit_key]),
        "unit": unit_key,
        "source": "legacy_text",
        "raw": text,
    }


def parse_legacy_text(raw: Any) -> dict[str, Any]:
    """专用于存量回填：没有单位的文本不允许按公斤猜，直接挂起核查。"""
    parsed = parse_weight(raw)
    if isinstance(raw, str) and _NUMBER_PATTERN.fullmatch(raw.strip()):
        raise WeightParseError(f"存量文本缺少单位，无法确认计量口径：{raw.strip()}")
    if parsed["source"] == "kg_entry" and isinstance(raw, str):
        raise WeightParseError(f"存量文本缺少单位，无法确认计量口径：{raw.strip()}")
    return parsed


def parse_or_none(raw: Any) -> dict[str, Any] | None:
    """供查询侧容错使用：解析失败返回 None，不影响旧数据读取。"""
    try:
        return parse_weight(raw)
    except WeightParseError:
        return None


def weight_kg(raw: Any) -> float | None:
    """取一个重量输入对应的公斤值，无法解析时返回 None。"""
    parsed = parse_or_none(raw)
    return parsed["kg"] if parsed else None


def format_kg(kg: Any) -> str:
    """公斤值的展示文本，例如 800 -> ``800kg``。"""
    if kg is None:
        return ""
    if isinstance(kg, float) and kg.is_integer():
        kg = int(kg)
    return f"{kg}kg"


def apply_weight_fields(values: dict[str, Any], field: str) -> dict[str, Any]:
    """新/旧页面登记入口：把协议四元组写进提交值，原值保留在 ``field`` 上。"""
    parsed = parse_weight(values.get(field))
    updated = dict(values)
    updated[field] = parsed["raw"]
    updated[f"{field}_kg"] = parsed["kg"]
    updated[f"{field}_unit"] = parsed["unit"]
    updated[f"{field}_source"] = parsed["source"]
    return updated
