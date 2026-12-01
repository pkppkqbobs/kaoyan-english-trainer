"""Build the daily quiz with stdlib only; never execute issue text or call a paid API."""
from __future__ import annotations
import argparse
import copy
import hashlib
import html
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import time
from datetime import date, datetime, timedelta
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo("Asia/Shanghai")
EXP_KEYS = ("trans", "structure", "other", "meaning", "rest")
UNDERLINE_REFERENCE = re.compile(r"\bunderlined\s+(?:word|phrase|clause)\b", re.I)
STRUCTURE = {"nested", "relative", "with"}
ALIASES = {
    "subject": ("subject",), "reference": ("these", "such", "回指", "原词复现"),
    "relative": ("which", "whom", "介词 +", "preposition"),
    "nested": ("who 定语", "从句边界"), "unpretentious": ("unpretentious",),
    "faint": ("faint",), "point": ("miss the point", "point 熟词"),
    "even": ("even",), "account": ("account",), "with": ("with +",),
    "compromise": ("compromise",), "standard": ("standard",),
    "remote": ("remote",), "conceivably": ("conceivably",), "tone": ("tone",),
    "conditions": ("so long as", "in case"), "end-up": ("end up",),
    "logic": ("because / unless", "整句逻辑"),
    "transition": ("similarly / conversely",),
    "parallel-governance": ("共同动词支配",),
    "summary-location": ("总结词定位",),
    "result-direction": ("result from", "result in"),
    "have-little-use-for": ("have little use for",),
}


def load(path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else copy.deepcopy(default)


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def canonical(label):
    label = label.lower().strip()
    # Standalone preposition skills are not relative-clause evidence.
    # The broad historical "preposition" alias is only a fallback.
    if label in {"calendar-temperature-prepositions", "spatial-preposition"}:
        return label
    for family, names in ALIASES.items():
        if label == family or any(name.lower() in label for name in names):
            return family
    return label


def prompt_mark_ranges(q, *, required=True):
    """Resolve literal text occurrences, never HTML or inferred grammar targets.

    Occurrences avoid sharing Unicode offsets between Python and JavaScript.
    Historical snapshots may omit marks; new source-bank questions may not.
    """
    marks = q.get("prompt_marks", [])
    assert isinstance(marks, list), f"Invalid prompt_marks: {q.get('id')}"
    ranges = []
    for mark in marks:
        assert isinstance(mark, dict) and mark.get("type") == "underline", f"Invalid prompt mark: {q.get('id')}"
        text = mark.get("text")
        assert isinstance(text, str) and text, f"Empty prompt mark: {q.get('id')}"
        occurrence = mark.get("occurrence", 0)
        assert type(occurrence) is int and occurrence >= 0, f"Invalid occurrence: {q.get('id')}"
        starts, offset = [], 0
        while (start := q["q"].find(text, offset)) >= 0:
            starts.append(start)
            offset = start + len(text)
        assert starts and occurrence < len(starts), f"Prompt mark not found: {q.get('id')}"
        assert "occurrence" in mark or len(starts) == 1, f"Ambiguous prompt mark: {q.get('id')}"
        ranges.append((starts[occurrence], starts[occurrence] + len(text)))
    ranges.sort()
    assert all(a[1] <= b[0] for a, b in zip(ranges, ranges[1:])), f"Overlapping prompt marks: {q.get('id')}"
    assert not (required and UNDERLINE_REFERENCE.search(q["q"]) and not ranges), f"Missing underline target: {q.get('id')}"
    return ranges


def validate_presentations(root, items=None):
    metadata = load(root / "data/question-presentations.json", {})
    if not metadata:
        return
    assert metadata.get("schema_version") == 1 and isinstance(metadata.get("questions"), dict), "Invalid presentation metadata"
    passages = metadata.get("passage_questions", {})
    assert isinstance(passages, dict), "Invalid passage presentation metadata"
    by_id = {q["id"]: q for q in items} if items is not None else None
    for qid, entry in passages.items():
        if by_id is not None:
            q = by_id.get(qid)
            assert q and (q["family"], q["q"], q.get("passage")) == (
                entry["family"], entry["prompt"], entry["passage"]), f"Stale passage target: {qid}"
        target = entry["text"]
        assert target.strip() == target and target, f"Empty passage target: {qid}"
        hits = re.findall(r"(?<!\w)" + re.escape(target) + r"(?!\w)", entry["passage"], re.I)
        occurrence = entry.get("occurrence", 0)
        assert type(occurrence) is int and 0 <= occurrence < len(hits), f"Missing passage target: {qid}"
        assert "occurrence" in entry or len(hits) == 1, f"Ambiguous passage target: {qid}"
    rules = load(root / "data/quality-exclusions.json", [])
    for qid, entry in metadata["questions"].items():
        assert re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,100}", qid), "Invalid presentation qid"
        prompt_mark_ranges({"id": qid, "q": entry["prompt"], "prompt_marks": entry["prompt_marks"]})
        for scope in entry.get("invalid_rounds", []):
            date.fromisoformat(scope["date"])
            assert scope["module"] in {"daily", "article", "passage"}, "Invalid presentation module"
            assert re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", scope["storageId"]), "Invalid presentation storageId"
            assert any(rule.get("date") == scope["date"] and rule.get("qid") == qid
                       and rule["family"] == entry["family"] for rule in rules), "Presentation notice lacks a quality exclusion"


def validate(q):
    assert isinstance(q, dict), "Question must be an object"
    assert re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,100}", q["id"]), q.get("id")
    assert isinstance(q["family"], str) and q["family"], q["id"]
    assert isinstance(q["q"], str) and len(q["q"]) > 12, q["id"]
    assert isinstance(q["target"], str) and q["target"], q["id"]
    assert len(q["o"]) == 4 and len(set(q["o"])) == 4, q["id"]
    assert all(isinstance(x, str) and x for x in q["o"]), q["id"]
    assert type(q["a"]) is int and 0 <= q["a"] < 4, q["id"]
    assert all(isinstance(q["exp"].get(k), str) and q["exp"][k].strip() for k in EXP_KEYS), q["id"]
    if q.get("format") == "english1_reading":
        assert isinstance(q.get("passage"), str) and len(q["passage"].split()) >= 70, "Reading material is missing or too short"
        assert len(q["q"].split()) <= 40 and not re.search(r"[\u4e00-\u9fff]", q["q"]), "Reading stem must be a concise English question"
        assert isinstance(q.get("answer_support"), str) and q["answer_support"] in q["passage"], "Answer needs a locatable passage basis"
        assert type(q.get("reading_budget")) is int and 60 <= q["reading_budget"] <= 600, "Reading time allowance must be explicit"
    # Keep legacy immutable snapshots readable. The source bank below requires
    # every underlined reference to carry its own explicit target.
    prompt_mark_ranges(q, required=False)
    if q.get("introduced"):
        date.fromisoformat(q["introduced"])
    if q.get("published_on"):
        date.fromisoformat(q["published_on"])
    return q


def bank(root):
    """Import the existing JSON bank once, without importing its mismatched RETRY explanations."""
    base = root / "data/base-bank.json"
    if not base.exists():
        old = (root / "today.html").read_text(encoding="utf-8")
        marker = "const BANK = "
        if marker not in old:
            raise ValueError("Bootstrap expects the existing JSON BANK; refusing to overwrite an unknown page")
        imported, _ = json.JSONDecoder().raw_decode(old.split(marker, 1)[1].lstrip())
        items = []
        for q in imported:
            # The old refund-verification sentence could permit both subject forms.
            if q["id"] == "subject":
                continue
            q = copy.deepcopy(q)
            q["family"] = canonical(q["skill"])
            q["introduced"] = "2026-09-29" if q.get("source") == "today" else None
            q["id"] = "legacy-" + q["id"]
            q["budget"] = 60 if q["family"] in STRUCTURE else 35
            # Correct the old passive/continuous predicate labels.
            if q["family"] == "point":
                q["exp"]["structure"] = "第一句：The committee（主语）+ spent（谓语）+ twenty minutes（宾语）；arguing...说明时间花在何事上。while连接对比；whether the bridge was safe作表语从句。第二句：They（主语）+ were missing（现在进行时谓语）+ the point（宾语）。"
            if q["family"] == "faint":
                q["exp"]["structure"] = "Maya（主语）+ said（谓语）+ 引语（内容）。问句 Her remark is best described as... 中 is described是被动谓语，不是is加形容词表语。引语主干为the slides were readable；at least限制了肯定的力度。"
            items.append(validate(q))
        archive = root / "archive/2026-09-29-before-automation.html"
        archive.parent.mkdir(parents=True, exist_ok=True)
        if not archive.exists():
            archive.write_text(old, encoding="utf-8")
        save(base, items)
    items = load(base, [])
    for path in sorted((root / "data/questions").glob("*.json")):
        extra = load(path)
        if not isinstance(extra, list):
            raise ValueError(f"{path} must contain a question array")
        items += extra
    ids, stems = set(), set()
    for q in items:
        validate(q)
        prompt_mark_ranges(q)
        stem = (q.get("passage"), q["q"])
        if q["id"] in ids or stem in stems:
            raise ValueError("Duplicate question id or exact stem: " + q["id"])
        ids.add(q["id"])
        stems.add(stem)
    if len({q["family"] for q in items}) < 8:
        raise ValueError("At least eight target families are required")
    validate_presentations(root, items)
    # Maintenance metadata affects variant spacing only, never scoring or learning dates.
    contexts = load(root / "data/question-contexts.json", {}).get("contexts", {})
    for q in items:
        if q["id"] in contexts:
            q["context_id"] = contexts[q["id"]]
    retirements = load(root / "data/question-retirements.json", {}).get("questions", {})
    by_id = {q["id"]: q for q in items}
    for qid, entry in retirements.items():
        assert qid in by_id and entry["family"] == by_id[qid]["family"], "Retirement must identify an existing question"
        date.fromisoformat(entry["retired_on"])
        by_id[qid]["retired_on"] = entry["retired_on"]
    return items


def available(q, day):
    stamp = day.isoformat() if isinstance(day, date) else day
    return (all(not q.get(field) or q[field] <= stamp for field in ("introduced", "published_on"))
            and (not q.get("retired_on") or stamp < q["retired_on"]))


def variant_history(root, day, daily=None):
    """Published rounds inform variant spacing and the single waiting reserve."""
    history = {stamp: list(ids) for stamp, ids in (daily or {}).items() if stamp <= day.isoformat()}
    for path in sorted((root / "data/article-reviews").glob("*.json")):
        payload = load(path)
        if payload["date"] <= day.isoformat():
            history.setdefault(payload["date"], []).extend(q["id"] for q in payload["questions"])
    for path in sorted(root.glob("passage-drill-*.html")):
        text = path.read_text(encoding="utf-8")
        if "window.REVIEW_DATA=" in text:
            payload, _ = json.JSONDecoder().raw_decode(text.split("window.REVIEW_DATA=", 1)[1].lstrip())
            if payload["date"] <= day.isoformat():
                history.setdefault(payload["date"], []).extend(q["id"] for q in payload["questions"])
    return {stamp: sorted(set(ids)) for stamp, ids in history.items()}


def choose_variant(variants, history, rng, *, avoid_ids=(), prefer_date=None, primary_history=None, context_by_qid=None):
    variants = list(variants)
    all_contexts = dict(context_by_qid or {})
    all_contexts.update((q["id"], q.get("context_id", q["id"])) for q in variants)
    rng.shuffle(variants)
    unseen = [q for q in variants if q["id"] not in avoid_ids]
    variants = unseen or variants
    if prefer_date:
        dated = [q for q in variants if q.get("introduced") == prefer_date]
        variants = dated or variants
    last_shown, context_last = {}, {}
    # Include avoided variants when measuring context exposure; a new qid with the
    # same evidence path must not appear unseen simply because its sibling was used.
    for stamp, ids in history.items():
        for qid in ids:
            last_shown[qid] = max(stamp, last_shown.get(qid, ""))
            if qid in all_contexts:
                ctx = all_contexts[qid]
                context_last[ctx] = max(stamp, context_last.get(ctx, ""))
    primary_last, primary_context = {}, {}
    for stamp, ids in (primary_history or {}).items():
        for qid in ids:
            primary_last[qid] = max(stamp, primary_last.get(qid, ""))
            if qid in all_contexts:
                ctx = all_contexts[qid]
                primary_context[ctx] = max(stamp, primary_context.get(ctx, ""))
    # A same-day article may make both contexts equally recent globally. Break
    # that tie using this selector's own history before trying an unseen sibling
    # qid; otherwise yesterday's daily context can be randomly repeated.
    # If exposure is otherwise identical, avoid a correct option that is
    # uniquely the longest. This is only a tie-breaker, not a family exclusion
    # or a change to already recorded attempts.
    def length_cue(q):
        lengths = [len(option) for option in q["o"]]
        maximum = max(lengths)
        return (int(lengths[q["a"]] == maximum and lengths.count(maximum) == 1),
                maximum - min(lengths))
    return copy.deepcopy(min(variants, key=lambda q: (context_last.get(q.get("context_id", q["id"]), ""),
                                                       primary_context.get(q.get("context_id", q["id"]), ""),
                                                       last_shown.get(q["id"], ""),
                                                       primary_last.get(q["id"], ""),
                                                       *length_cue(q))))


def retry_variants(items, question, day):
    """Different qids are not automatically a fresh migration context."""
    context = question.get("context_id", question["id"])
    return [copy.deepcopy(q) for q in items if q["family"] == question["family"]
            and q["id"] != question["id"] and available(q, day)
            and q.get("context_id", q["id"]) != context]


def get_issues(repo):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "kaoyan-daily-review"}
    token = os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    all_issues = []
    for page in range(1, 101):
        url = f"https://api.github.com/repos/{repo}/issues?state=all&per_page=100&page={page}"
        for attempt in range(3):
            try:
                with urlopen(Request(url, headers=headers), timeout=30) as response:
                    batch = json.load(response)
                break
            except (HTTPError, URLError):
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)
        if not isinstance(batch, list):
            raise ValueError("Unexpected issues response")
        all_issues.extend(batch)
        if len(batch) < 100:
            return all_issues
    raise RuntimeError("Issue pagination limit reached; refusing a partial history")


def published_question(root, report, qid):
    """Resolve the immutable published question, not today's mutable source bank."""
    module, storage_id = report.get("module"), report.get("storageId")
    payloads = []
    if module is not None or storage_id is not None:
        if module not in {"daily", "article", "passage"} or not isinstance(storage_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", storage_id):
            raise ValueError("Invalid multiple-choice module/storageId")
        if module == "daily":
            if storage_id != report["date"]:
                raise ValueError("Daily storageId differs from its published date")
            payloads = [load(root / f"data/days/{storage_id}.json", {})]
        elif module == "article":
            payloads = [load(root / f"data/article-reviews/{storage_id}.json", {})]
    else:
        payloads = [load(root / f"data/days/{report['date']}.json", {})]
        payloads += [load(p) for p in sorted((root / "data/article-reviews").glob("*.json"))]
    if module in (None, "passage"):
        for path in sorted(root.glob("passage-drill-*.html")):
            text = path.read_text(encoding="utf-8")
            if "window.REVIEW_DATA=" not in text:
                continue
            payload, _ = json.JSONDecoder().raw_decode(text.split("window.REVIEW_DATA=", 1)[1].lstrip())
            if module is None or payload.get("storageId", payload["date"]) == storage_id:
                payloads.append(payload)
    matches = [q for p in payloads if p.get("date") == report["date"]
               for q in p.get("questions", []) if q["id"] == qid]
    definitions = {(q["family"], tuple(q["o"]), q["a"]) for q in matches}
    if len(definitions) != 1:
        raise ValueError("Unknown or ambiguous published question; refresh its original training page")
    return matches[0]


def issue_report_day(issue):
    """Bound an edited report by its server revision time, not its initial creation."""
    stamps = [issue["created_at"], issue.get("updated_at") or issue["created_at"]]
    moments = [datetime.fromisoformat(stamp.replace("Z", "+00:00")) for stamp in stamps]
    if any(moment.tzinfo is None for moment in moments):
        raise ValueError("GitHub report timestamps must include a timezone")
    return max(moments).astimezone(TZ).date()


def parse_issue(issue, root=ROOT):
    """Return one report id and evidence rows. Aggregate-only reports do not fabricate item order."""
    body = issue.get("body") or ""
    stamp = datetime.fromisoformat(issue["created_at"].replace("Z", "+00:00")).astimezone(TZ).date().isoformat()
    title_date = re.search(r"\d{4}-\d{2}-\d{2}", issue.get("title", ""))
    if title_date:
        stamp = title_date.group()
    issue_day = issue_report_day(issue)
    markers = re.findall(r"<!--\s*review-json:(v\d+)", body)
    if markers and (len(markers) != 1 or markers[0] not in {"v3", "v4"}):
        raise ValueError("Ambiguous or unsupported structured report")
    ordering = re.search(r"<!-- review-json:v4\s*\n(.*?)\n-->", body, re.S)
    if markers == ["v4"] and not ordering:
        raise ValueError("Incomplete review-json:v4 block")
    if ordering:
        from partb_review import parse_report
        return parse_report(json.loads(ordering.group(1)), issue, root)
    structured = re.search(r"<!-- review-json:v3\s*\n(.*?)\n-->", body, re.S)
    if markers == ["v3"] and not structured:
        raise ValueError("Incomplete review-json:v3 block")
    if structured:
        obj = json.loads(structured.group(1))
        if not isinstance(obj, dict) or obj.get("version", 3) != 3:
            raise ValueError("Malformed review-json:v3 object")
        if not isinstance(obj.get("roundId"), str) or not obj["roundId"].strip():
            raise ValueError("Malformed structured report id")
        if not isinstance(obj.get("answers"), list):
            raise ValueError("Malformed structured answers")
        paper_day = date.fromisoformat(obj["date"])
        if paper_day > issue_day:
            raise ValueError("Report cannot claim a future learning date")
        rows, qids = [], set()
        for row in obj["answers"]:
            if not isinstance(row, dict):
                raise ValueError("Malformed structured answer")
            kind = row.get("kind", "main")
            if kind not in {"main", "retry"}:
                raise ValueError("Unknown structured answer kind")
            if kind != "main":
                continue
            if not isinstance(row.get("family"), str) or not row["family"].strip():
                raise ValueError("Malformed structured family")
            if "qid" in row and (not isinstance(row["qid"], str) or not row["qid"].strip()):
                raise ValueError("Malformed structured question id")
            family = canonical(row["family"])
            if row.get("qid") and row["qid"] in qids:
                raise ValueError("Duplicate main question in one report")
            if row.get("qid"):
                qids.add(row["qid"])
            if type(row.get("pick")) is not int or not 0 <= row["pick"] < 4:
                raise ValueError("Malformed structured choice")
            if type(row.get("expected")) is not int or not 0 <= row["expected"] < 4:
                raise ValueError("Malformed structured answer key")
            if type(row.get("ok")) is not bool:
                raise ValueError("Malformed structured correctness flag")
            verified = "optionOrder" in row or "pickText" in row or "expectedText" in row
            if (obj.get("module") is not None or obj.get("storageId") is not None) and not verified:
                raise ValueError("Published-page report must include its saved option permutation/text")
            ok = row["pick"] == row["expected"]
            if verified:
                q = published_question(root, obj, row.get("qid"))
                if canonical(q["family"]) != family:
                    raise ValueError("Reported family differs from the published question")
                if "optionOrder" in row:
                    order = row["optionOrder"]
                    if not isinstance(order, list) or len(order) != 4 or any(type(x) is not int for x in order) or set(order) != set(range(4)):
                        raise ValueError("Malformed option permutation")
                    if row["expected"] != order.index(q["a"]):
                        raise ValueError("Supplied answer key differs from the published key")
                    ok = order[row["pick"]] == q["a"]
                else:
                    if row.get("pickText") not in q["o"] or row.get("expectedText") != q["o"][q["a"]]:
                        raise ValueError("Choice text differs from the published options/key")
                    ok = row["pickText"] == q["o"][q["a"]]
                    if ok != (row["pick"] == row["expected"]):
                        raise ValueError("Choice text contradicts the saved first indices")
            elif row["ok"] != ok:
                # Historical v3 reports did not save the shuffled option order.
                # Keep their original evidence; never invent a missing permutation.
                raise ValueError("Structured answer does not match its choice and key")
            if "uncertain" in row and type(row["uncertain"]) is not bool:
                raise ValueError("Malformed uncertain flag")
            if type(row.get("ms")) not in (int, float) or not math.isfinite(row["ms"]) or not 0 <= row["ms"] <= 3600000:
                raise ValueError("Malformed answer time")
            unknown_day = verified and "answeredOn" not in row
            answered_day = issue_day if unknown_day else date.fromisoformat(row.get("answeredOn", obj["date"]))
            if not paper_day <= answered_day <= issue_day:
                raise ValueError("Answer date is outside publication/submission dates")
            parsed = {"date": answered_day.isoformat(), "family": family,
                      "ok": ok, "ms": row["ms"],
                      "uncertain": row.get("uncertain", False), "origin": issue["number"]}
            if "qid" in row:
                parsed["qid"] = row["qid"]
            if verified:
                parsed["round_id"] = obj["roundId"]
                parsed["source_date"] = obj["date"]
                if q.get("format") == "english1_reading":
                    parsed["slow_threshold_ms"] = q["reading_budget"] * 1000
                if unknown_day:
                    # Submission is a known date; the original answer day is not.
                    # This can inform review, but never adds a mastery day.
                    parsed["date_unverified"] = True
            rows.append(parsed)
        if (obj.get("module") is not None or obj.get("storageId") is not None) and not rows:
            raise ValueError("Published-page report contains no primary answers")
        return str(obj["roundId"]), rows
    if date.fromisoformat(stamp) > issue_day:
        raise ValueError("Legacy report cannot claim a future learning date")
    rows, detailed = [], set()
    for line in body.splitlines():
        match = re.match(r"Q\d+\s+(?:\[[^\]]+\]\s*)?(.+?)：选([ABCD])→正确([ABCD])；.*?([0-9.]+)s\s*$", line)
        if match:
            family = canonical(match[1])
            detailed.add(family)
            rows.append({"date": stamp, "family": family, "ok": match[2] == match[3], "ms": float(match[4]) * 1000,
                         "uncertain": bool(re.search(r"不确定|猜答|猜对|蒙", line)), "origin": issue["number"]})
    for line in body.splitlines():
        match = re.match(r"(.+?)：(\d+)/(\d+)，平均\s*([0-9.]+)s", line)
        if match:
            family = canonical(match[1])
            if family not in detailed:
                correct, attempts = int(match[2]), int(match[3])
                if attempts <= 0 or correct < 0 or correct > attempts:
                    raise ValueError("Malformed aggregate result")
                rows.append({"date": stamp, "family": family, "ok": correct == attempts, "ms": float(match[4]) * 1000,
                             "uncertain": bool(re.search(r"不确定|猜答|猜对|蒙", line)), "aggregate": True,
                             "attempts": attempts, "errors": attempts - correct, "origin": issue["number"]})
    return "legacy-issue-" + str(issue["number"]), rows


def evidence(issues, owner, root=ROOT, *, rejected=None, fallback=None):
    rows, seen, accepted = [], set(), []
    for issue in sorted(issues, key=lambda x: (x.get("created_at", ""), x.get("number", 0))):
        if issue.get("pull_request") or issue.get("user", {}).get("login", "").lower() != owner.lower():
            continue
        if not issue.get("title", "").startswith("[TRAINING_RESULT]"):
            continue
        if "<!-- kaoyan-english-training-result -->" not in (issue.get("body") or ""):
            continue
        try:
            report_id, report_rows = parse_issue(issue, root)
            if not report_rows and (fallback or {}).get(issue["number"]):
                raise ValueError("Previously scored report no longer contains primary answers")
        except (ValueError, KeyError, TypeError, AttributeError, AssertionError) as error:
            if rejected is None:
                raise
            retained = issue["number"] in (fallback or {})
            rejected.append({"issue": issue["number"], "reason": str(error), "retained_previous": retained})
            if retained:
                seen.update(r["round_id"] for r in fallback[issue["number"]] if r.get("round_id"))
                rows.extend(copy.deepcopy(fallback[issue["number"]]))
                accepted.append(issue["number"])
            continue
        if report_id in seen:
            continue
        seen.add(report_id)
        rows.extend(report_rows)
        accepted.append(issue["number"])
    return rows, accepted


NOTE_PRIORITIES = {"user_reported_wrong": 3, "correct_but_uncertain": 2,
                   "user_reported_confusion": 2, "translation_difficulty": 1}


def note_priority(note):
    """An observation affects scheduling, never the scored attempt/error counters."""
    if note.get("review_importance") == "low":
        return 0.25
    return NOTE_PRIORITIES.get(note.get("kind"), 2)


def observation_dates(note, day):
    """Keep the learning event separate from when its evidence became available."""
    stamp = day.isoformat()
    clarified = note.get("clarified_on", note["date"])
    # A later clarification cannot change an earlier as-of calculation.
    learned = max(note["date"], clarified if clarified <= stamp else note["date"])
    received = max(learned, note.get("received_on", learned))
    return learned, received


def make_stats(items, rows, notes, day):
    result = {}
    for family in sorted({q["family"] for q in items}):
        per_day = {}
        threshold = max(q.get("budget", 60 if family in STRUCTURE else 35) for q in items if q["family"] == family) * 1000
        for row in rows:
            if row["family"] == family and row["date"] <= day.isoformat():
                per_day.setdefault(row["date"], []).append(row)
        streak, errors, slow = 0, 0, False
        last = None
        for stamp in sorted(per_day):
            observations = per_day[stamp]
            day_errors = sum(x.get("errors", int(not x["ok"])) for x in observations)
            ok = day_errors == 0
            day_slow = any(x["ms"] > x.get("slow_threshold_ms", threshold) or x.get("uncertain", False) for x in observations)
            errors += day_errors
            slow = slow or day_slow
            known_day = any(not x.get("date_unverified") for x in observations)
            if not ok or day_slow:
                streak = 0
            elif known_day:
                streak += 1
            if known_day or not ok or day_slow:
                last = stamp
        # Chat observations are evidence of confusion, not fictitious scored attempts.
        family_notes = [n for n in notes if n["family"] == family
                        and observation_dates(n, day)[1] <= day.isoformat()]
        latest_note = max((observation_dates(n, day)[0] for n in family_notes), default=None)
        clear_days = 0
        if latest_note:
            for stamp in sorted(per_day):
                if stamp <= latest_note:
                    continue
                observations = per_day[stamp]
                day_errors = sum(x.get("errors", int(not x["ok"])) for x in observations)
                day_slow = any(x["ms"] > x.get("slow_threshold_ms", threshold) or x.get("uncertain", False) for x in observations)
                if not any(not x.get("date_unverified") for x in observations):
                    if day_errors or day_slow:
                        clear_days = 0
                    continue
                clear_days = clear_days + 1 if day_errors == 0 and not day_slow else 0
        active_notes = bool(family_notes and clear_days < 2)
        if active_notes:
            streak = 0
        elif family_notes:
            # Once the new difficulty clears, old successes from before it must
            # not immediately restore an obsolete long maintenance interval.
            streak = min(streak, clear_days)
        interval = [1, 2, 4, 7, 14, 21][min(streak, 5)]
        due = (date.fromisoformat(last) + timedelta(days=interval)).isoformat() if last else day.isoformat()
        if active_notes:
            due = min(due, day.isoformat())
        result[family] = {"streak": streak, "errors": errors, "last": last, "due": due,
                          "slow_or_uncertain": slow, "reported_confusion": active_notes,
                          "observed_days": sum(any(not x.get("date_unverified") for x in group) for group in per_day.values()),
                          "observation_priority": max((note_priority(n) for n in family_notes), default=0) if active_notes else 0}
    return result


def pending_observation_reviews(items, stats, notes, rows, history, day):
    """Queue first daily opportunities, separately from scores and variant exposure.

    Publishing an article is not evidence that its learning targets were reviewed.
    A later daily opportunity or a verified later answer in any module satisfies
    this first-offer queue, without clearing confusion or increasing mastery.
    """
    stamp = day.isoformat()
    available_since = {}
    family_for = {q["id"]: q["family"] for q in items}
    for q in items:
        if available(q, day):
            family = q["family"]
            since = max((q[k] for k in ("introduced", "published_on") if q.get(k)), default=date.min.isoformat())
            available_since[family] = min(since, available_since.get(family, since))
    daily_last, answered_last = {}, {}
    for shown_on, ids in history.items():
        if shown_on <= stamp:
            for qid in ids:
                if qid in family_for:
                    f = family_for[qid]
                    daily_last[f] = max(shown_on, daily_last.get(f, ""))
    for row in rows:
        if row["date"] <= stamp and not row.get("date_unverified"):
            f = row["family"]
            answered_last[f] = max(row["date"], answered_last.get(f, ""))
    pending = {}
    for note in notes:
        f = note["family"]
        priority = note_priority(note)
        # Translation-only and low-importance notes retain ordinary weighting.
        if (priority < 2 or f not in available_since
                or not stats[f]["reported_confusion"]):
            continue
        learned_on, observed_on = observation_dates(note, day)
        if observed_on > stamp:
            continue
        # Same-day ordering is unknown. Do not assume the morning daily came
        # after an evening handoff, or that an undated old answer reviewed it.
        if (daily_last.get(f, "") > observed_on
                or answered_last.get(f, "") > learned_on):
            continue
        since = max(observed_on, available_since[f])
        previous = pending.get(f, {"since": since, "latest": observed_on, "priority": priority})
        pending[f] = {"since": min(since, previous["since"]),
                      "latest": max(observed_on, previous["latest"]),
                      "priority": max(priority, previous["priority"])}
    return pending


def recent_result_followups(verified_rows, last_offer, day):
    """Prioritize a first opportunity after a verified recent miss or uncertainty."""
    first = (day - timedelta(days=7)).isoformat()
    latest = {}
    for row in verified_rows:
        stamp = row["date"]
        if stamp < first:
            continue
        family = row["family"]
        priority = 2 if row.get("errors", int(not row["ok"])) else int(bool(row.get("uncertain")))
        latest[family] = max(latest.get(family, ("", 0)), (stamp, priority))
    waiting = [f for f, (stamp, priority) in latest.items() if priority and last_offer.get(f, "") <= stamp]
    recent = (day - timedelta(days=3)).isoformat()
    return sorted(waiting, key=lambda f: (-latest[f][1], latest[f][0] < recent, latest[f][0], f))


def choose(items, stats, history, day, *, count=8, seed=None, include_today=False, variant_shown=None,
           initial_reviews=None, scored_rows=None):
    """Select variants. Daily rounds use accepted results for spacing and follow-up."""
    if not 1 <= count <= 8:
        raise ValueError("Review count must be between one and eight")
    stamp = day.isoformat()
    rng = random.Random(seed or "kaoyan-review:" + stamp)
    daily = scored_rows is not None
    verified = [row for row in scored_rows or () if row["date"] < stamp and not row.get("date_unverified")]
    groups = {}
    for q in items:
        if available(q, day):
            groups.setdefault(q["family"], []).append(q)
    family_for = {q["id"]: q["family"] for q in items}
    primary = {date_: ids for date_, ids in history.items()
               if date_ < stamp or (include_today and date_ == stamp)}
    last_daily, exposure = {}, {}
    recent = (day - timedelta(days=3)).isoformat()
    for date_, ids in primary.items():
        for qid in ids:
            family = family_for.get(qid)
            if family in groups:
                last_daily[family] = max(date_, last_daily.get(family, ""))
                if date_ >= recent:
                    exposure[family] = exposure.get(family, 0) + 1

    def age(f):
        dates = [q.get("introduced") for q in groups[f]]
        return 9999 if None in dates else (day - date.fromisoformat(min(dates))).days

    def due(f):
        return stats[f]["due"] <= stamp

    def rank(f):
        s = stats[f]
        overdue = max(0, (day - date.fromisoformat(s["due"])).days)
        note_weight = s.get("observation_priority", 2) / 2 if s["reported_confusion"] else 0
        stable = 1 + s["streak"] if s["streak"] >= 2 and not s["reported_confusion"] else 1
        weight = (3 + (min(s["errors"], 4) * 3 + 2 * s["slow_or_uncertain"]) / stable
                  + 5 * note_weight + min(overdue, 10)) / (1 + exposure.get(f, 0))
        return (due(f), weight + rng.random())
    def urgent_rank(f):
        s = stats[f]
        overdue = max(0, (day - date.fromisoformat(s["due"])).days)
        # A weak family must not disappear behind a large pool of merely due items.
        # Errors are strongest evidence; explicit confusion and slow/uncertain answers
        # remain high priority even after a later same-day or next-day correct answer.
        note_weight = s.get("observation_priority", 2) / 2 if s["reported_confusion"] else 0
        stable = 1 + s["streak"] if s["streak"] >= 2 and not s["reported_confusion"] else 1
        return ((min(s["errors"], 4) * 8 + 12 * bool(s["slow_or_uncertain"])) / stable
                + 9 * note_weight + min(overdue, 10)
                - min(exposure.get(f, 0) * 0.5, 2) + rng.random())
    ranked = sorted(groups, key=rank, reverse=True)
    urgent = sorted(groups, key=urgent_rank, reverse=True)
    # The single anti-starvation slot must not reuse the urgency ranking: a
    # persistent cluster of slow/error targets can otherwise take it forever.
    # A published opportunity is not an attempt; it only resets this queue age.
    family_shown = last_daily.copy()
    shown = {date_: list(ids) for date_, ids in primary.items()}
    context_by_qid = None
    if daily:
        # An optional page can be published without ever being opened. Only
        # daily offers and verified practice count toward daily spacing.
        context_by_qid = {q["id"]: q.get("context_id", q["id"]) for q in items}
        for row in verified:
            f, date_ = row["family"], row["date"]
            family_shown[f] = max(date_, family_shown.get(f, ""))
            if row.get("qid"):
                shown.setdefault(date_, []).append(row["qid"])
    elif variant_shown is not None:
        shown = {date_: ids for date_, ids in variant_shown.items()
                 if date_ < stamp or (include_today and date_ == stamp)}
        for date_, ids in shown.items():
            for qid in ids:
                if qid in family_for:
                    f = family_for[qid]
                    family_shown[f] = max(date_, family_shown.get(f, ""))

    def waiting(f):
        activity = [stamp for stamp in (family_shown.get(f), stats[f].get('last')) if stamp]
        available_dates = [max(stamps) for q in groups[f]
                           if (stamps := [q[k] for k in ('introduced', 'published_on') if q.get(k)])]
        since = max(activity) if activity else min(available_dates, default=day.isoformat())
        return max(0, (day - date.fromisoformat(since)).days)
    def recent_followup(f):
        s = stats[f]
        # Existing scored errors plus a recent, still-unstable answer need a
        # prompt opportunity. This is not a claim that the latest answer was
        # wrong: an old error followed by a slow correct answer also qualifies.
        # A later publication resets waiting, preventing repeat reserve claims.
        return (s['errors'] > 0 and s['streak'] == 0 and s.get('last') is not None
                and 2 <= (day - date.fromisoformat(s['last'])).days <= 3
                and waiting(f) >= 2)
    # Preserve the legacy shared reserve for optional reviews, but do not let
    # untested observations outrank a confirmed old error indefinitely. Within
    # each priority tier, the longest wait for any published opportunity wins.
    neglected = sorted(
        urgent,
        key=lambda f: (
            not daily and recent_followup(f),
            bool(stats[f]["errors"] or stats[f]["slow_or_uncertain"]),
            waiting(f),
        ),
        reverse=True,
    )
    chosen = []
    enforce_spacing = daily
    spacing_since = (day - timedelta(days=2)).isoformat()

    def partb(f):
        return f.startswith(("paragraph-order-", "heading-"))
    def allowed(f):
        # Full Part B tasks have their own page; ordering and heading mechanisms
        # share at most one maintenance slot in this selector.
        partb_slot = not partb(f) or not any(partb(x) for x in chosen)
        spaced = not enforce_spacing or family_shown.get(f, "") < spacing_since
        return (partb_slot and spaced and f not in chosen
                and (f not in STRUCTURE or sum(x in STRUCTURE for x in chosen) < 2)
                and (age(f) != 0 or sum(age(x) == 0 for x in chosen) < 2))

    def take(count, predicate, order=None):
        for f in (ranked if order is None else order):
            if count <= 0 or len(chosen) == requested:
                return
            if allowed(f) and predicate(f):
                chosen.append(f)
                count -= 1
    requested = count
    urgent_budget = min(4, max(1, requested - 2))
    if initial_reviews:
        # Use at most two of the existing urgent slots, never extra questions.
        # One recent target keeps new feedback timely; the oldest pending target
        # prevents a stream of new notes from permanently hiding the backlog.
        pending = sorted((f for f in groups if f in initial_reviews),
                         key=lambda f: (initial_reviews[f]["since"],
                                        -initial_reviews[f]["priority"], f))
        recent_notes = sorted(pending, key=lambda f: (-initial_reviews[f]["priority"],
                                                       initial_reviews[f]["since"], f))
        take(1, lambda f: due(f) and recent <= initial_reviews[f]["latest"] <= stamp, recent_notes)
        take(min(2, urgent_budget) - len(chosen), due, pending)
    if daily:
        followups = [f for f in recent_result_followups(verified, last_daily, day) if f in groups]
        take(min(1, urgent_budget - len(chosen)), due, followups)
    take(urgent_budget - len(chosen), lambda f: (due(f)
                       and (stats[f]["errors"] > 0 or stats[f]["reported_confusion"] or stats[f]["slow_or_uncertain"])), urgent)
    # Translation-only observations keep their normal rank, but cannot displace
    # a real error/slow answer or explicit uncertainty in this one reserve.
    take(1, lambda f: (due(f) and (waiting(f) >= 3 or (not daily and recent_followup(f)))
                       and (stats[f]['errors'] > 0 or stats[f]['slow_or_uncertain']
                            or (stats[f]['reported_confusion'] and stats[f].get('observation_priority', 2) >= 2))), neglected)
    take(1, lambda f: f in STRUCTURE and (not daily or due(f)))
    take(max(0, 3 - sum(age(f) > 3 for f in chosen)), lambda f: age(f) > 3 and (not daily or due(f)))
    take(2, lambda f: 1 <= age(f) <= 3 and (not daily or due(f)))
    take(1, lambda f: stats[f]["streak"] >= 2 and due(f))
    take(requested - len(chosen), due)
    if daily and len(chosen) < requested:
        enforce_spacing = False
        take(requested - len(chosen), due)
    take(requested - len(chosen), lambda f: True)
    if len(chosen) != requested:
        raise ValueError("Insufficient diverse questions; old page retained instead of publishing an invalid quiz")
    for _ in range(100):
        rng.shuffle(chosen)
        if all(not (age(a) == 0 and age(b) == 0) for a, b in zip(chosen, chosen[1:])):
            break
    selected = []
    for f in chosen:
        selected.append(choose_variant(groups[f], shown, rng, primary_history=primary, context_by_qid=context_by_qid))
    return selected


def build(root, day, sync=False, repo="pkppkqbobs/kaoyan-english-trainer"):
    existing = load(root / "data/daily.json", {})
    if existing.get("date", "") > day.isoformat():
        raise ValueError("Refusing to rewind the live daily quiz/state to an older date")
    locked = load(root / f"data/days/{day.isoformat()}.json", {})
    items = bank(root)
    if sync:
        previous = load(root / "data/result-evidence.json", {"rows": [], "issues": []})
        saved_rows = previous["rows"] + load(root / "data/excluded-evidence.json", [])
        fallback = {number: [r for r in saved_rows if r["origin"] == number] for number in previous["issues"]}
        rejected = []
        rows, accepted = evidence(get_issues(repo), repo.split("/")[0], root, rejected=rejected, fallback=fallback)
        if rejected or (root / "data/rejected-results.json").exists():
            save(root / "data/rejected-results.json", {"issues": rejected})
        if rejected:
            print(json.dumps({"rejected_reports": rejected}, ensure_ascii=False))
        save(root / "data/result-evidence.json", {"rows": rows, "issues": accepted})
    evidence_data = load(root / "data/result-evidence.json", {"rows": [], "issues": []})
    notes = load(root / "data/learning-notes.json", [])
    stats = make_stats(items, evidence_data["rows"], notes, day)
    unmapped = sorted({r["family"] for r in evidence_data["rows"]} - set(stats))
    save(root / "data/review-state.json", {"as_of": day.isoformat(), "issues": evidence_data["issues"], "families": stats, "unmapped_targets": unmapped})
    history = load(root / "data/daily-history.json", {})
    # A submitted result or an evening bank expansion must not replace a quiz mid-session.
    if locked.get("date") == day.isoformat() or existing.get("date") == day.isoformat():
        payload = locked if locked.get("date") == day.isoformat() else existing
    else:
        initial_reviews = pending_observation_reviews(items, stats, notes, evidence_data["rows"], history, day)
        selected = choose(items, stats, history, day, initial_reviews=initial_reviews, scored_rows=evidence_data["rows"])
        payload = {"date": day.isoformat(), "repo": repo, "questions": selected,
                   "retry": {q["family"]: retry_variants(items, q, day) for q in selected},
                   "issues_used": evidence_data["issues"], "engine": 3}
        history[day.isoformat()] = [q["id"] for q in selected]
        save(root / "data/daily-history.json", history)
    payload["issues_used"] = evidence_data["issues"]
    save(root / "data/daily.json", payload)
    save(root / f"data/days/{day.isoformat()}.json", payload)
    script = root / "web/review.js"
    # Only the current today.html alias updates its script cache key. The JSON
    # question sheet and dated snapshot remain locked; a JS submission fix must
    # reach browsers immediately instead of being cached under an old version.
    version = hashlib.sha256(script.read_bytes()).hexdigest()[:12]
    embedded = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    page = '''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>今日定制8题 · 考研英语</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f5f6fb;color:#192336;font-family:system-ui,"Microsoft YaHei",sans-serif}main{max-width:900px;margin:auto;padding:20px}h1{font-size:23px;margin:0 0 8px}.card{background:white;border:1px solid #e3e7ef;border-radius:16px;padding:22px;margin:16px 0}.muted{color:#667085;font-size:14px;line-height:1.6}.target{display:inline-block;padding:8px 12px;background:#eef2ff;color:#3045a0;border-radius:12px;font-weight:700}.sentence{white-space:pre-wrap;font-size:19px;line-height:1.8;margin:18px 0}.choices{display:grid;gap:10px}button,a.button{border:1px solid #dfe4ee;border-radius:10px;padding:12px 16px;background:#fff;color:#172033;font:inherit;cursor:pointer;text-decoration:none}button:hover,a.button:hover{border-color:#3157d5}button:focus-visible,a:focus-visible{outline:3px solid #f59e0b;outline-offset:3px}button:disabled{cursor:default}.choice{text-align:left;line-height:1.6}.primary{background:#3157d5;color:white}.good{background:#e9f9ef}.bad{background:#fff0ee}.actions{display:flex;flex-wrap:wrap;gap:10px;margin-top:18px}.explanation{line-height:1.8;white-space:pre-wrap}.explanation h3{font-size:16px;margin:15px 0 3px}.hidden{display:none!important}.notice{padding:10px;background:#fff7e6;line-height:1.6}.review{border-top:1px solid #e4e7ee;padding-top:18px;margin-top:18px}@media(max-width:600px){main{padding:12px}.card{padding:16px}.sentence{font-size:17px}}
</style></head><body><main id="app"></main><noscript>请启用浏览器JavaScript后做题。</noscript>
<script>window.REVIEW_DATA=__DATA__;</script><script src="./web/review.js?v=__VERSION__"></script></body></html>'''
    (root / "today.html").write_text(page.replace("__DATA__", embedded).replace("__VERSION__", version), encoding="utf-8")
    site = root / "_site"
    if site.exists():
        shutil.rmtree(site)
    site.mkdir()
    for p in root.iterdir():
        if p.is_file() and p.suffix in {".html", ".css", ".js", ".png", ".svg", ".ico"}:
            shutil.copy2(p, site / p.name)
    for directory in ("web", "archive"):
        if (root / directory).exists():
            shutil.copytree(root / directory, site / directory)
    (site / ".nojekyll").touch()
    print(json.dumps({"date": day.isoformat(), "questions": len(payload["questions"]), "bank_size": len(items), "families": len(stats), "issues_used": evidence_data["issues"], "unmapped_targets": unmapped}, ensure_ascii=False))
    return payload


def published_script_version(page, fallback, asset="review.js"):
    """Keep immutable page bytes; the shared asset URL still serves compatible fixes.

    New rounds use the current hash. Existing rounds keep their URL/query and
    local storage IDs instead of rewriting every historical HTML on a JS fix.
    """
    if page.exists():
        match = re.search(r'(?:src|href)="\./web/' + re.escape(asset) + r'\?v=([a-f0-9]{12})"', page.read_text(encoding="utf-8"))
        if match:
            return match.group(1)
    return fallback


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sync", action="store_true")
    parser.add_argument("--date", default=datetime.now(TZ).date().isoformat())
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "pkppkqbobs/kaoyan-english-trainer"))
    args = parser.parse_args()
    build(ROOT, date.fromisoformat(args.date), args.sync, args.repo)
