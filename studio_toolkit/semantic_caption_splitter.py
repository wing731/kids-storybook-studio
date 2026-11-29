"""
================================================================================
studio_toolkit / semantic_caption_splitter.py
kids-storybook-studio · v5.0 Universal · ASS 拆屏字幕语义断句铁律
================================================================================

通用字幕语义断句铁律（与项目无关）：

  1. 必须 **先按原始标点（，。？！……；：、）切分语义子句，再剥离标点**。
     绝不允许先删标点再按字数一刀切。
  2. **1–2 字短子句**（语气词 嘘/笃笃/咦/哎呀/诶/哇，以及「晚安」这类短语）
     必须与相邻子句合并，且中间 **保留 1 个半角空格**。
  3. 分屏只能发生在 **语义块边界**，绝不切断单个语义块。
     每屏 5–9 字降为 **软目标**；语义完整优先于字数齐整。
  4. `is_ma_moment=True` 的「間」留白镜：全部语义块合并为 **单屏**（空格分隔），
     且字幕只铺在干声区间 `[vocal_in, vocal_out]`，留白区无字幕。
  5. Gate 4 新增 `ASS_NO_BROKEN_SYNTAX` 断言：
     除最后一屏外，末尾字符严禁为悬空系动词/助词（是/的/把/被/和/与/在/有 …）；
     且每屏必须可由完整语义块序列重建（无腰斩）。

【v5.0 修正 3 · 单行无标点字幕硬红线】
  - 每屏字幕必须严格 **单行**（`<= 9 字`），严禁多行字幕墙遮挡画面；
  - 剥离全部标点；
  - 全片仅烧录 **1 次** 字幕流，严禁二次叠烧重影（在合成器层由字幕流唯一性断言兜底）。

本模块只做纯文本计算与断言，不依赖第三方库、不执行 ffmpeg（0 Flow 积分）。

用法：
    from semantic_caption_splitter import split_screens, assert_no_broken_syntax, assert_single_line
    screens, blocks = split_screens("咦，小红叶，是你敲的窗吗？")
    assert_no_broken_syntax(screens, blocks)
    assert_single_line(screens)
================================================================================
"""
from __future__ import annotations
import re

RULESET_VERSION = "5.0.0-universal"

# 原始标点：子句切分符（保留切分边界信息后再剥离）
CLAUSE_BOUNDARY_RE = re.compile(r"[，。？！…；：、]+")
# 全部需剥离的中文标点（含引号 / 书名号 / 括号 / 破折号）
PUNCT_CHARS = set("，。？！、…；：“”‘’《》〈〉（）【】·—")
# 明确枚举的语气词（用于留痕与断言，不再作为硬编码白名单来切句）
INTERJECTIONS = frozenset({
    "嘘", "笃笃", "咦", "哎呀", "诶", "哇", "嗯", "哎", "哦", "啊", "呀",
    "啦", "喏", "嘿", "喂", "瞧", "看", "听",
})
# 悬空系动词 / 助词：出现在「非最后一屏」末尾即判病句
BROKEN_TAIL_CHARS = frozenset("是的把被和与在有将于把从对给让使得之其")
SOFT_MIN_CHARS = 5
SOFT_MAX_CHARS = 9
SPACE = " "
# v5.0 单行字幕硬上限（每屏严格单行，≤9 字，禁多行字幕墙）
SINGLE_LINE_MAX_CHARS = 9


class CaptionSyntaxViolation(RuntimeError):
    """违反 v3.3 ASS 语义断句铁律。"""


def strip_punct(s: str) -> str:
    """剥离全部中文标点，保留汉字/字母/数字/半角空格。"""
    return "".join(ch for ch in s if ch not in PUNCT_CHARS).strip()


def split_clauses(text: str) -> list:
    """【铁律 1】先按原始标点切语义子句，再逐条剥离标点。"""
    raw = [c for c in CLAUSE_BOUNDARY_RE.split(text) if c and c.strip()]
    out = []
    for c in raw:
        c = strip_punct(c)
        if c:
            out.append(c)
    return out


def merge_short_clauses(clauses: list) -> list:
    """【铁律 2】1–2 字短子句与相邻子句合并，中间保留 1 个半角空格。

    - 短子句在中间/开头 -> 与下一子句合并
    - 短子句在末尾     -> 与上一子句合并
    - 连续短子句       -> 先彼此合并，再与下一子句合并
    返回语义块列表（块内部可能含半角空格，但块是分屏的最小不可切单位）。
    """
    if not clauses:
        return []
    blocks = []
    pending = []
    for c in clauses:
        if len(c) <= 2:
            pending.append(c)
            continue
        if pending:
            blocks.append(SPACE.join(pending + [c]))
            pending = []
        else:
            blocks.append(c)
    if pending:
        if blocks:
            blocks[-1] = blocks[-1] + SPACE + SPACE.join(pending)
        else:
            blocks.append(SPACE.join(pending))
    return blocks


def pack_screens(blocks: list, target_screens: int = 2,
                 is_ma_moment: bool = False) -> list:
    """【铁律 3/4】只在语义块边界分屏，绝不切开单个块。

    - Ma 留白镜 -> 全部块合并为单屏。
    - 其余：把块序列划成 target_screens 个连续组，切点按累计字数最接近
      均匀分配的位置选取（仍严格落在块边界）。
    - 块数不足时自动减少屏数，绝不为了凑屏数而造字或切块。
    """
    if not blocks:
        return []
    if is_ma_moment:
        return [SPACE.join(blocks)]
    n = min(target_screens, len(blocks))
    if n <= 1:
        return [SPACE.join(blocks)]
    lens = [len(b.replace(SPACE, "")) for b in blocks]
    total = sum(lens)
    # 理想切点（累计字数）
    ideals = [total * k / float(n) for k in range(1, n)]
    cum, cuts = 0, []
    for k, ideal in enumerate(ideals):
        best_j, best_d = None, None
        acc = 0
        for j, L in enumerate(lens):
            acc += L
            if j + 1 <= (cuts[-1] if cuts else 0):
                continue
            if j + 1 >= len(blocks):      # 必须给后面每组留至少 1 块
                continue
            if cuts and j + 1 <= cuts[-1]:
                continue
            d = abs(acc - ideal)
            if best_d is None or d < best_d:
                best_j, best_d = j + 1, d
        if best_j is None:
            best_j = (cuts[-1] if cuts else 0) + 1
        cuts.append(best_j)
    screens, start = [], 0
    for c in cuts + [len(blocks)]:
        screens.append(SPACE.join(blocks[start:c]))
        start = c
    return [s for s in screens if s]


def split_screens(text: str, is_ma_moment: bool = False,
                  target_screens: int = 2, strict: bool = True) -> tuple:
    """完整流程：原始台词 -> (屏文本列表, 语义块列表)。"""
    clauses = split_clauses(text)
    blocks = merge_short_clauses(clauses)
    screens = pack_screens(blocks, target_screens, is_ma_moment)
    if strict:
        assert_no_broken_syntax(screens, blocks)
    return screens, blocks


def assert_no_broken_syntax(screens: list, blocks: list) -> dict:
    """【铁律 5 / Gate 4 `ASS_NO_BROKEN_SYNTAX`】硬断言。

    1. 无任何中文标点残留；
    2. 除最后一屏，末尾字符不得为悬空系动词/助词；
    3. 每屏必须由 **连续且完整** 的语义块序列重建（绝无腰斩）；
    4. 语气词/短子句后必须紧跟 1 个半角空格（不得粘连无空格）；
    5. 不得出现空屏。
    """
    errs = []
    # 1. 标点残留
    for i, s in enumerate(screens, 1):
        bad = [c for c in s if c in PUNCT_CHARS]
        if bad:
            errs.append("屏%d 残留标点 %s: %r" % (i, bad, s))
    # 2. 悬空系动词 / 助词
    for i, s in enumerate(screens[:-1], 1):
        core = s.replace(SPACE, "")
        if core and core[-1] in BROKEN_TAIL_CHARS:
            errs.append("屏%d 末尾悬空系动词/助词 %r（宾语被劈到下一屏）: %r"
                        % (i, core[-1], s))
    # 3. 每屏 = 连续完整语义块序列（重建校验）
    cursor = 0
    for i, s in enumerate(screens, 1):
        matched = False
        for m in range(1, len(blocks) - cursor + 1):
            if SPACE.join(blocks[cursor:cursor + m]) == s:
                cursor += m
                matched = True
                break
        if not matched:
            errs.append("屏%d 无法由完整语义块重建（疑似腰斩）: %r" % (i, s))
    if cursor != len(blocks):
        errs.append("语义块未被全部消费: %d/%d" % (cursor, len(blocks)))
    # 4. 段间空格规范（按语义块 + 屏两级检查，无前缀歧义）
    #    恰好 1 个半角空格分隔；不得粘连、不得连续空格、不得首尾空格。
    for label, seq in (("语义块", blocks), ("屏", screens)):
        for s in seq:
            if SPACE + SPACE in s or s.startswith(SPACE) or s.endswith(SPACE):
                errs.append("%s %r 空格异常（段间须恰好 1 个半角空格）" % (label, s))
            if any(not p for p in s.split(SPACE)):
                errs.append("%s %r 含空段" % (label, s))
    # 5. 空屏 / 短子句孤立成屏
    if any(not s.strip() for s in screens):
        errs.append("存在空屏")
    for i, s in enumerate(screens, 1):
        if len(s.replace(SPACE, "")) <= 2:
            errs.append("屏%d 仅 %d 字，短子句未与相邻子句合并: %r"
                        % (i, len(s.replace(SPACE, "")), s))
    if errs:
        raise CaptionSyntaxViolation("ASS_NO_BROKEN_SYNTAX FAIL:\n  - " +
                                     "\n  - ".join(errs))
    return {
        "ruleset": RULESET_VERSION,
        "check": "ASS_NO_BROKEN_SYNTAX",
        "status": "PASS",
        "screens": len(screens),
        "blocks": len(blocks),
        "all_blocks_consumed_by_full_boundaries": True,
        "soft_char_range": [SOFT_MIN_CHARS, SOFT_MAX_CHARS],
        "soft_char_range_violations": [
            i + 1 for i, s in enumerate(screens)
            if not (SOFT_MIN_CHARS <= len(s.replace(SPACE, "")) <= SOFT_MAX_CHARS)
        ],
        "errors": [],
    }


def audit(text: str, is_ma_moment: bool = False,
          target_screens: int = 2) -> dict:
    """返回可落盘的完整审计记录（供 Gate 4 / QA 报告）。"""
    clauses = split_clauses(text)
    blocks = merge_short_clauses(clauses)
    screens = pack_screens(blocks, target_screens, is_ma_moment)
    verdict = assert_no_broken_syntax(screens, blocks)
    single = assert_single_line(screens)
    return {
        "ruleset": RULESET_VERSION,
        "original_text": text,
        "step1_clauses_by_punctuation": clauses,
        "step2_semantic_blocks": blocks,
        "step3_screens": screens,
        "is_ma_moment": is_ma_moment,
        "punctuation_stripped_after_clause_split": True,
        "split_only_at_block_boundaries": True,
        "single_line_enforced": single["status"] == "PASS",
        "verdict": verdict,
    }


def assert_single_line(screens: list) -> dict:
    """【v5.0 修正 3 / Gate 4 `ASS_SINGLE_LINE_NO_PUNCT`】单行无标点字幕硬断言。

    1. 每屏必须严格单行（去空格后 `<= SINGLE_LINE_MAX_CHARS` 字），禁多行字幕墙；
    2. 每屏 0 中文标点残留（剥离全部标点）；
    3. 每屏无换行符（`\\n`），严禁在单屏内手动断行。
    返回 PASS 或抛 CaptionSyntaxViolation。
    """
    errs = []
    for i, s in enumerate(screens, 1):
        core = s.replace(SPACE, "")
        if "\n" in s or "\r" in s:
            errs.append("屏%d 含换行符，违反单行硬红线: %r" % (i, s))
        if len(core) > SINGLE_LINE_MAX_CHARS:
            errs.append("屏%d 超过 %d 字（%d 字），违反单行字幕硬红线（禁多行字幕墙遮挡画面）: %r"
                        % (i, SINGLE_LINE_MAX_CHARS, len(core), s))
        bad = [c for c in s if c in PUNCT_CHARS]
        if bad:
            errs.append("屏%d 残留标点 %s（须剥离全部标点）: %r" % (i, bad, s))
    if errs:
        raise CaptionSyntaxViolation("ASS_SINGLE_LINE_NO_PUNCT FAIL:\n  - " +
                                     "\n  - ".join(errs))
    return {
        "ruleset": RULESET_VERSION,
        "check": "ASS_SINGLE_LINE_NO_PUNCT",
        "status": "PASS",
        "screens": len(screens),
        "single_line_max_chars": SINGLE_LINE_MAX_CHARS,
        "errors": [],
    }


if __name__ == "__main__":
    import json
    demo = [
        ("咦，天上的月亮，怎么不见啦？", False),
        ("瞧，水桶里，有个月亮呀！", False),
        ("看，圆圆的月亮，掉进桶里喽。", False),
        ("我们一起去，找一找吧。", False),
        ("风儿轻轻吹。", True),
        ("嘘，这么晚了，是谁在敲门呀？", False),
        ("原来是你呀，我的好朋友。", False),
        ("盖好小被子，晚安喽。", False),
    ]
    print(json.dumps({
        "ruleset": RULESET_VERSION,
        "shots": [{"text": t, **audit(t, ma)} for t, ma in demo],
    }, ensure_ascii=False, indent=2))
