"""按 Dota 2 提示框的规则，从物品脚本和本地化文本生成物品的实际数值。

  - 属性行：AbilityValues 里有本地化键 DOTA_Tooltip_ability_<物品>_<键> 的值才显示，值为 0 的不显示。
    模板开头的 % 表示百分比，+ / - 表示带符号，$xxx 换成 dota_ability_variable_xxx 的文字。
  - 技能说明：DOTA_Tooltip_ability_<物品>_Description，其中 %键% 换成数值，%% 是百分号，
    <h1>…</h1> 是技能标题（如「主动：奔袭冲撞」）。
  - 多级数值（如达贡 1~5 级）按 ItemBaseLevel 取对应的一级。
"""
from __future__ import annotations

import re

VAL_OPEN, VAL_CLOSE = "\u27e6", "\u27e7"  # 说明文字里数值的标记，界面上加粗显示
_KEY = r"([A-Za-z_][A-Za-z0-9_]*)"


def _num(s: str) -> str:
    """'16.0' → '16'，'2.50' → '2.5'；不是数字的原样返回。"""
    try:
        f = float(s)
    except ValueError:
        return s
    if f == int(f) and abs(f) < 1e15:
        return str(int(f))
    return f"{f:.4f}".rstrip("0").rstrip(".")


def _strip_tags(s: str) -> str:
    return re.sub(r"<[^>]*>", "", s)


def _clean(s: str) -> str:
    s = _strip_tags(s).replace("&nbsp;", " ")
    lines = [re.sub(r"[ \t\u3000]+", " ", line).strip() for line in s.split("\n")]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def _is_zero(v: str) -> bool:
    try:
        return all(float(x) == 0 for x in v.replace("/", " ").replace("%", " ").split())
    except ValueError:
        return False


class _Values:
    def __init__(self, body: dict):
        self.vals = {k.lower(): v for k, v in (body.get("AbilityValues") or {}).items()}
        self.top = {k.lower(): v for k, v in body.items() if isinstance(v, str)}
        lvl = str(body.get("ItemBaseLevel") or "").strip()
        self.level = int(lvl) if lvl.isdigit() else 0

    def get(self, key: str) -> str | None:
        key = key.lower()
        v = self.vals.get(key, self.top.get(key))
        if isinstance(v, dict):
            v = v.get("value")
        if v is None or not str(v).strip():
            return None
        parts = str(v).split()
        if len(parts) > 1 and 0 < self.level <= len(parts):
            parts = [parts[self.level - 1]]
        parts = [_num(p) for p in parts]
        return parts[0] if len(set(parts)) == 1 else " / ".join(parts)


def _fill(text: str, vals: _Values) -> str:
    """%键% 换成数值、%% 换成百分号；从左往右一次扫描，「%键%%%」才能正确变成「数值%」。"""
    def rep(m):
        key = m.group(1) or m.group(2)
        if key is None:
            return "%"
        v = vals.get(key)
        return f"{VAL_OPEN}{v}{VAL_CLOSE}" if v is not None else "?"

    return re.sub("%" + _KEY + "%|%%|" + r"\{[sdf]:" + _KEY + r"\}", rep, text)


def _abilities(desc: str, vals: _Values) -> list[dict]:
    if not desc:
        return []
    text = re.sub(r"<br\s*/?>", "\n", _fill(desc, vals))
    parts = re.split(r"<h1>(.*?)</h1>", text, flags=re.S)
    out = []
    lead = _clean(parts[0])
    if lead:
        out.append({"title": "", "text": lead})
    for i in range(1, len(parts), 2):
        title = _clean(parts[i])
        body = _clean(parts[i + 1]) if i + 1 < len(parts) else ""
        if title or body:
            out.append({"title": title, "text": body})
    return out


# 活动里有少数物品没写属性行的提示文本，按常见数值键补上（模板写法同本地化：% 百分比，+ 带符号）
FALLBACK_TEMPLATES = {
    "bonus_strength": "+$str", "bonus_agility": "+$agi", "bonus_intellect": "+$int", "bonus_all_stats": "+$all",
    "bonus_health": "+$health", "bonus_mana": "+$mana", "bonus_armor": "+$armor", "bonus_damage": "+$damage",
    "bonus_attack_speed": "+$attack", "bonus_health_regen": "+$hp_regen", "bonus_mana_regen": "+$mana_regen",
    "bonus_move_speed": "+$move_speed", "bonus_movement_speed": "+$move_speed", "bonus_evasion": "%+$evasion",
    "bonus_magic_resistance": "%+$spell_resist", "status_resistance": "%+$status_resist",
    "slow_resistance": "%+$slow_resistance", "spell_amp": "%+$spell_amp", "bonus_lifesteal": "%+$lifesteal",
    "cast_range_bonus": "+$cast_range",
}
def _line(tpl: str, value: str, variables: dict) -> dict:
    t = tpl.strip()
    pct = t.startswith("%")
    if pct:
        t = t[1:]
    sign = ""
    if t[:1] in ("+", "-"):
        sign, t = t[0], t[1:]
    label = re.sub(r"\$([a-z_]+)", lambda m: variables.get(m.group(1), m.group(1)), t)
    label = re.sub(r"\s+", " ", _strip_tags(label)).strip().rstrip("：:").strip()
    if value.startswith("-"):
        sign = ""
    return {"sign": sign, "value": value + ("%" if pct else ""), "label": label}


def build(name: str, body: dict, loc: dict, variables: dict) -> dict | None:
    """loc：本地化（键已小写）；variables：dota_ability_variable_ 后缀 → 文字。"""
    pre = f"dota_tooltip_ability_{name}".lower()
    vals = _Values(body)
    keys = list(body.get("AbilityValues") or {})
    templates = {k: loc.get(f"{pre}_{k}".lower()) for k in keys}
    if not any(templates.values()):
        templates = {k: FALLBACK_TEMPLATES.get(k.lower()) for k in keys}
    lines = []
    for key in keys:
        tpl = templates.get(key)
        value = vals.get(key) if tpl else None
        if tpl and value is not None and not _is_zero(value):
            lines.append(_line(tpl, value, variables))
    # 臂甲、极、艾莫克之鞋这类「所选属性 + 其余属性」的物品，「+$all」实际是其他两种属性
    selected, all_attr = variables.get("selected_attrib", "所选属性"), variables.get("all", "全属性")
    if any(line["label"] == selected for line in lines):
        for line in lines:
            if line["label"] == all_attr:
                line["label"] = "其他两种属性"

    notes = []
    for i in range(10):
        note = loc.get(f"{pre}_note{i}")
        if note:
            note = _clean(re.sub(r"<br\s*/?>", "\n", _fill(note, vals)))
            if note:
                notes.append(note)
    out = {"lines": lines, "abilities": _abilities(loc.get(f"{pre}_description", ""), vals), "notes": notes}
    for field, key in (("cooldown", "AbilityCooldown"), ("manacost", "AbilityManaCost")):
        v = vals.get(key)
        if v and not _is_zero(v):
            out[field] = v
    if not (lines or out["abilities"] or notes or "cooldown" in out):
        return None
    return out


def variables_from(loc: dict) -> dict:
    prefix = "dota_ability_variable_"
    return {k[len(prefix):]: re.sub(r"\s+", " ", _strip_tags(v)).strip()
            for k, v in loc.items() if k.startswith(prefix)}
