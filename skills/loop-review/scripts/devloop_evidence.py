#!/usr/bin/env python3
"""Strict handoff evidence and doc-sync note placeholder guards. Stdlib only."""

from __future__ import annotations

import re
import unicodedata

PLACEHOLDER_TEXTS = frozenset({"", "待填", "无", "none", "tbd", "todo", "...", "n/a", "-"})
DOC_PLACEHOLDER_TEXTS = PLACEHOLDER_TEXTS | frozenset({"无变更"})

_MAX_EVIDENCE_LEN = 20000
_ZW_RE = re.compile(r"[\u200b-\u200f\u2060\ufeff]")
_CLI_PAYLOAD_RE = re.compile(r'(?<=\s-[ckme]\s)(?:"[^"\r\n]{1,120}"|\'[^\'\r\n]{1,120}\')')
_SEG_SPLIT_RE = re.compile(r"<br\s*/?>|[\r\n;]", re.I)
_LIST_PREFIX_RE = re.compile(r"^(?:[-*•]+|\d+[.)]|\[[ xX]?\])\s*")
_NOTE_PENDING_RE = re.compile(r"^(?:待填|待回填|待补充|待补全|待补|待验证|待定|(?:tbd|todo|placeholder)\b)", re.I)
_SLOT_RE = re.compile(
    r"(?<!['\"])<(?:待[^<>\r\n]{0,24}|命令[^<>\r\n]{0,30}|自测命令[^<>\r\n]{0,24}|"
    r"输出[^<>\r\n]{0,24}|command|exit\s*0|tbd|todo)>(?!['\"])",
    re.I,
)
_DEFER_RES = (
    re.compile(r"(?:由|交由?|留待|待)\s*`?/?loop-build`?[^;,\r\n]{0,10}(?:回填|补充|填写|执行|运行|验证|补测)", re.I),
    re.compile(r"(?:编码|实现|开发|实施|完成)后再?(?:回填|补充|填写|补填|补测)"),
    re.compile(r"(?:稍后|后续|下轮|准备|拟|即将|将要|将会|将来)[^;,\r\n]{0,6}(?:执行|运行|验证|测试|补测|再跑|回填)"),
    re.compile(r"将由[^;,\r\n]{0,12}(?:执行|运行|验证|测试|补测|回填)"),
    re.compile(r"(?:计划|预计)(?:执行|运行|验证|测试|通过|\s*[:=]?\s*(?:exit|pass|ok|\d))", re.I),
    re.compile(r"(?:^|[\s:(\[【;,])(?:预期\s*(?:结果|输出|通过|全绿|为|是|[:=]|exit|pass|ok|\d)|expected\s*[:=\s]\s*(?:exit|pass|ok|\d))", re.I),
    re.compile(r"(?:^|[\s(\[【;,`])(?:示例\s*[:`\s]|placeholder\s*[:`\s]|example\s*[:`])", re.I),
    re.compile(r"^\s*`?命令\s*(?:->|→|:)\s*exit\s*0`?\s*$", re.I),
)
_UNFINISHED_ZH_RE = re.compile(
    r"待回填|待填写|待填|待补充|待补全|待补测|待验证|待运行|待执行|待测试|待编码|待实现|待完成|待定|"
    r"暂未运行|暂未执行|暂未验证|暂未测试|尚未运行|尚未执行|尚未验证|尚未测试|未跑|"
    r"待补(?![\u4e00-\u9fff])|未(?:运行|执行|验证|测试|测运行态?)(?![^;,\r\n]{0,12}(?:时|场景|用例|分支))"
)
_ZERO_PENDING_RE = re.compile(r"(?<!\d)0\s+pending\b|\bpending\s*[:=]\s*0(?:\b|[^\d])", re.I)
_UNFINISHED_EN_RES = (
    re.compile(r"(?<![\w./-])(?:tbd|todo)(?![\w./-])", re.I),
    re.compile(r"\bto\s+be\s+(?:filled|verified|run|tested|executed|completed|added)\b", re.I),
    re.compile(r"\bnot\s+(?:yet\s+)?(?:run|executed|tested|verified)(?:\s+yet)?\b", re.I),
    re.compile(r"(?<![\w./-])pending\s+(?:run|execution|verification|build|evidence)(?![\w./-])", re.I),
    re.compile(r"(?:^|[\s(\[【*,]|->|→|:)\s*pending(?:\s*$|[.,)\]】!?])", re.I),
)
_POSITIVE_RES = (
    re.compile(r"(?:exit(?:\s*(?:code|status))?|exitcode|returncode|return\s*code|rc|code|status|退出码|返回码)\s*(?:[:=为是]\s*|\s+)0(?:\b|[^\d])", re.I),
    re.compile(r"(?<!\w)(?:passed|pass)(?!\w)", re.I),
    re.compile(r"(?<!\w)(?:ok(?!\?)|success)(?!\w)", re.I),
    re.compile(r"(?<!\d)0\s*(?:failed|failures?|errors?|issues?|失败|报错)|(?:fail(?:ed)?|failures?|errors?|issues?|失败|报错)\s*[:=]\s*0(?:\b|[^\d])|(?:fail(?:ed)?|failures?|errors?)\s+0(?:\b|[^\d])|无报错|无失败|零失败", re.I),
    re.compile(r"(?<![未不没])通过|(?<!非)全绿"),
    re.compile(r"\bHTTP(?:/[\d.]+)?\s+20[0-6]\b", re.I),
)
_SEG_FAIL_RE = re.compile(
    r"(?:exit(?:\s*(?:code|status))?|exitcode|returncode|return\s*code|rc|退出码|返回码)\s*(?:[:=为是]\s*|\s+)[1-9]\d*(?:\b|[^\d])|"
    r"(?<!\d)[1-9]\d*\s*(?:failed|failures?|errors?|fail\b|项失败|条失败|个失败|失败)|"
    r"(?:failed|failures?|errors?|fail|失败)\s*[:=]\s*[1-9]\d*(?:\b|[^\d])|"
    r"失败\s+[1-9]\d*(?!\s*/\s*\d)(?:\b|[^\d])|"
    r"未通过|不通过|没通过|非全绿|通过率\s*0+(?:\.0+)?%|"
    r"\bnot\s+ok\b|\bok\s*[:=\s]\s*(?:false|0(?:\b|[^\d]))|"
    r"(?<!\d)0\s*pass(?:ed)?\b|\bpass(?:ed)?\s*[:=\s]\s*0(?:\b|[^\d])",
    re.I,
)
_BOILERPLATE_RE = re.compile(r"^(?:已|全部?|都|均|命令|command|示例|example|placeholder)+$")


def _norm(raw: str) -> str:
    return _ZW_RE.sub("", unicodedata.normalize("NFKC", raw)).strip()


def _strip_seg_prefix(seg: str) -> str:
    cur = seg.strip("*` \t")
    for _ in range(3):
        nxt = _LIST_PREFIX_RE.sub("", cur).strip("*` \t")
        if nxt == cur:
            break
        cur = nxt
    return cur


def _has_unfinished_segment(scan_text: str) -> bool:
    for raw_seg in _SEG_SPLIT_RE.split(scan_text):
        seg = _strip_seg_prefix(raw_seg)
        if not seg:
            continue
        if _UNFINISHED_ZH_RE.search(seg):
            return True
        en_seg = _ZERO_PENDING_RE.sub(" ", seg)
        if any(pat.search(en_seg) for pat in _UNFINISHED_EN_RES):
            return True
    return False


def _has_context(non_fail_segs: list[str]) -> bool:
    combined = " ".join(non_fail_segs)
    for pat in _POSITIVE_RES:
        combined = pat.sub(" ", combined)
    cleaned = re.sub(r"[\s`*_.,:;!?()\[\]{}<>/\\|+=~\-→'\"，。；：（）【】、]+", "", combined)
    cleaned = _BOILERPLATE_RE.sub("", cleaned)
    return len(cleaned) >= 2


def _passes_positive_gate(text: str) -> tuple[bool, str]:
    last_pass, last_fail, clean_segs = -1, -1, []
    for idx, raw_seg in enumerate(_SEG_SPLIT_RE.split(text)):
        seg = _strip_seg_prefix(raw_seg)
        if not seg:
            continue
        if _SEG_FAIL_RE.search(seg):
            last_fail = idx
        elif any(pat.search(seg) for pat in _POSITIVE_RES):
            clean_segs.append(seg)
            if _has_context(clean_segs):
                last_pass = idx
        else:
            clean_segs.append(seg)
    if last_pass < 0:
        return False, "missing_passing_evidence"
    return (False, "trailing_failure") if last_fail > last_pass else (True, "ok")


def is_placeholder_note(text: str) -> bool:
    """Return True if a doc-sync summary note is empty, template-wrapped, or pending."""
    if not isinstance(text, str):
        return True
    cleaned = _norm(text).strip("`").strip()
    if not cleaned or len(cleaned) < 4:
        return True
    if (cleaned.startswith("<") and cleaned.endswith(">")) or cleaned.lower() in DOC_PLACEHOLDER_TEXTS:
        return True
    return bool(_NOTE_PENDING_RE.match(cleaned))


def diagnose_evidence(raw: str) -> tuple[bool, str]:
    """Validate handoff self-test evidence, returning (is_valid, reason_code)."""
    if not isinstance(raw, str):
        return False, "placeholder"
    text = _norm(raw)
    cleaned = text.strip("`").strip()
    wrapped = cleaned.startswith("<") and cleaned.endswith(">")
    if not cleaned or len(text) > _MAX_EVIDENCE_LEN or wrapped or cleaned.lower() in PLACEHOLDER_TEXTS:
        return False, "placeholder"
    scan_text = _CLI_PAYLOAD_RE.sub(" ", text)
    if _SLOT_RE.search(scan_text):
        return False, "template_slot"
    if any(pat.search(scan_text) for pat in _DEFER_RES):
        return False, "deferred_phrase"
    if _has_unfinished_segment(scan_text):
        return False, "unfinished_segment"
    return _passes_positive_gate(text)


def is_valid_evidence(raw: str) -> bool:
    """Return True only when handoff evidence records concrete passing command results."""
    return diagnose_evidence(raw)[0]
