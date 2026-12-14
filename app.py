"""Local Galgame review server. Run with Python 3.9 or newer."""

import argparse
from datetime import datetime, timezone
from difflib import SequenceMatcher
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from collections import Counter
from itertools import zip_longest
import json
import os
from pathlib import Path
import re
from threading import RLock, Timer
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4
import webbrowser


ROOT = Path(__file__).resolve().parent
CHAPTERS = ROOT / "data" / "chapters"
PROMPTS = ROOT / "data" / "prompts.json"
LOCK = RLock()
STATES = {"reviewing", "needs_ai", "revised", "final"}
CATEGORIES = {
    "style": "文风与禁词铁律",
    "character": "角色人设与声线锚点",
    "lore": "世界观与进度",
    "lesson": "审稿熔炼教训库",
}
PRIORITIES = {"high": "高", "medium": "中", "low": "低"}
PREFLIGHT = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
ID_PATTERN = re.compile(r"[^\W_][\w-]{0,79}", re.UNICODE)
RESERVED = re.compile(r"con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³]", re.I)
CN_DIGITS = dict(zip("零一二三四五六七八九", range(10)))
CN_DIGITS.update({"〇": 0, "两": 2})
CN_UNITS = {"十": 10, "百": 100, "千": 1000}
NUMBERS = re.compile(r"(\d+|[零〇一二两三四五六七八九十百千万亿]+)")


class APIError(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def natural_key(title):
    def number(value):
        if value.isdecimal():
            return int(value)
        if all(char in CN_DIGITS for char in value):
            return int("".join(str(CN_DIGITS[char]) for char in value))
        total = section = digit = 0
        for char in value:
            if char in CN_DIGITS:
                digit = CN_DIGITS[char]
            elif char in CN_UNITS:
                section += (digit or 1) * CN_UNITS[char]
                digit = 0
            elif char == "万":
                section = (section + digit or 1) * 10000
                digit = 0
            else:
                total = (total + section + digit or 1) * 100000000
                section = digit = 0
        return total + section + digit

    return tuple(
        (1, number(part)) if index % 2 else (0, part.casefold())
        for index, part in enumerate(NUMBERS.split(title))
    )


def chapter_path(chapter_id):
    if not isinstance(chapter_id, str) or not ID_PATTERN.fullmatch(chapter_id) or RESERVED.fullmatch(chapter_id):
        raise APIError(400, "章节 ID 须为 1–80 个字母、数字、下划线或连字符，并以字母或数字开头。")
    return CHAPTERS / (chapter_id + ".json")


def load(chapter_id):
    path = chapter_path(chapter_id)
    try:
        with LOCK:
            return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise APIError(404, "章节不存在。")


def write_json(path, value):
    temp = path.with_name("." + uuid4().hex + ".tmp")
    try:
        with temp.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def save(chapter):
    chapter["updated_at"] = now()
    write_json(chapter_path(chapter["id"]), chapter)
    return chapter


def string(data, key, default=None, *, limit=None, nonempty=False):
    value = data.get(key, default)
    if not isinstance(value, str) or (nonempty and not value.strip()):
        raise APIError(400, f"{key} 必须是{'非空' if nonempty else ''}字符串。")
    if limit is not None and len(value) > limit:
        raise APIError(400, f"{key} 最多允许 {limit} 字。")
    return value


def integer(data, key):
    value = data.get(key)
    if type(value) is not int:
        raise APIError(400, f"{key} 必须是整数。")
    return value


def paragraphs(content):
    return [part for part in re.split(r"\n[ \t]*\n(?:[ \t]*\n)*", content) if part.strip(" \t\n")]


def summary(chapter):
    return {
        **{key: chapter[key] for key in ("id", "title", "status", "current_version", "updated_at")},
        "version_count": len(chapter["versions"]),
        "open_annotations": sum(a["status"] == "open" for a in chapter["annotations"]),
    }


def get_version(chapter, version):
    if type(version) is int and 1 <= version <= len(chapter["versions"]):
        return chapter["versions"][version - 1]
    raise APIError(404, "版本不存在。")


def new_version(data, version, default_author):
    return {
        "version": version,
        "content": string(data, "content").replace("\r\n", "\n").replace("\r", "\n"),
        "note": string(data, "note", "", limit=2000),
        "author": string(data, "author", default_author, limit=100, nonempty=True).strip(),
        "created_at": now(),
    }


def annotation_style(annotation, data):
    for field, limit in (("comment", 10000), ("tag", 40), ("color", 7)):
        if field in data or field not in annotation:
            annotation[field] = string(data, field, limit=limit, nonempty=True).strip()
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", annotation["color"]):
        raise APIError(400, "color 须为 #RRGGBB 格式。")
    status = string(data, "status", annotation.get("status", "open"))
    if status not in {"open", "resolved"}:
        raise APIError(400, "批注状态须为 open 或 resolved。")
    annotation["status"] = status


def add_annotation(chapter, data):
    version = integer(data, "version")
    paragraph_index = integer(data, "paragraph_index")
    start = integer(data, "start_offset")
    end = integer(data, "end_offset")
    blocks = paragraphs(get_version(chapter, version)["content"])
    if not 0 <= paragraph_index < len(blocks):
        raise APIError(400, "正文段落不存在。")
    paragraph = blocks[paragraph_index]
    quote = string(data, "quote", nonempty=True)
    if not 0 <= start < end <= len(paragraph) or paragraph[start:end] != quote:
        raise APIError(400, "选中文字与版本原文不一致，请重新划选。")
    annotation = {
        "id": uuid4().hex,
        "version": version,
        "paragraph_index": paragraph_index,
        "start_offset": start,
        "end_offset": end,
        "quote": quote,
        "context_before": paragraph[max(0, start - 30):start],
        "context_after": paragraph[end:end + 30],
        "created_at": now(),
    }
    annotation_style(annotation, data)
    chapter["annotations"].append(annotation)
    save(chapter)
    return annotation


def character_changes(left, right):
    if left == right:
        return [], []
    if not left:
        return [], [[0, len(right)]]
    if not right:
        return [[0, len(left)]], []
    # Keep the fine-grained matcher focused on the part that can differ.
    prefix = 0
    limit = min(len(left), len(right))
    while prefix < limit and left[prefix] == right[prefix]:
        prefix += 1
    suffix = 0
    while suffix < limit - prefix and left[-1 - suffix] == right[-1 - suffix]:
        suffix += 1
    old_text = left[prefix:len(left) - suffix]
    new_text = right[prefix:len(right) - suffix]
    old, new = [], []
    for tag, start, end, other_start, other_end in SequenceMatcher(None, old_text, new_text, autojunk=False).get_opcodes():
        if tag != "equal":
            if start < end:
                old.append([prefix + start, prefix + end])
            if other_start < other_end:
                new.append([prefix + other_start, prefix + other_end])
    return old, new


def diff(chapter, left_number, right_number):
    left = paragraphs(get_version(chapter, left_number)["content"])
    right = paragraphs(get_version(chapter, right_number)["content"])
    rows = []

    def append(old_index, new_index):
        old_text = left[old_index] if old_index is not None else ""
        new_text = right[new_index] if new_index is not None else ""
        old_changes, new_changes = character_changes(old_text, new_text)
        kind = "insert" if old_index is None else "delete" if new_index is None else (
            "equal" if old_text == new_text else "replace"
        )
        rows.append({
            "type": kind,
            "left": None if old_index is None else {"paragraph_index": old_index, "text": old_text, "ranges": old_changes},
            "right": None if new_index is None else {"paragraph_index": new_index, "text": new_text, "ranges": new_changes},
        })

    for _, start, end, other_start, other_end in paragraph_opcodes(left, right):
        for old_index, new_index in zip_longest(range(start, end), range(other_start, other_end)):
            append(old_index, new_index)
    return {"left_version": left_number, "right_version": right_number, "rows": rows}


def query_version(query, field, default):
    value = query.get(field, [str(default)])[0]
    if not re.fullmatch(r"[0-9]{1,9}", value):
        raise APIError(400, f"{field} 须为版本号。")
    return int(value)


def paragraph_opcodes(before, after):
    if before == after:
        return [("equal", 0, len(before), 0, len(after))]
    return SequenceMatcher(None, before, after, autojunk=False).get_opcodes()


def paragraph_links(before, after):
    """Map source indices to uniquely aligned indices in the next version."""
    links = {}
    for kind, i, stop, j, end in paragraph_opcodes(before, after):
        if kind in {"equal", "delete"} or (kind == "replace" and stop - i == end - j == 1):
            for old, new in zip_longest(range(i, stop), range(j, end)):
                links[old] = ("deleted", None) if new is None else ("matched", new)
        elif kind == "replace" and max(stop - i, end - j) <= 24:
            # In mixed rewrites, require a clear match in both directions.
            scores = {(old, new): SequenceMatcher(
                None, before[old][:320], after[new][:320], autojunk=False
            ).ratio() for old in range(i, stop) for new in range(j, end)}

            def best(choices):
                ranked = sorted(choices, reverse=True)
                score, index = ranked[0]
                return index if score >= 0.48 and (len(ranked) == 1 or score - ranked[1][0] >= 0.08) else None

            for old in range(i, stop):
                new = best((scores[old, candidate], candidate) for candidate in range(j, end))
                if new is not None and best((scores[candidate, new], candidate) for candidate in range(i, stop)) == old:
                    links[old] = ("matched", new)
    # A uniquely occurring verbatim paragraph can also move outside its original block.
    old_counts, new_counts = Counter(before), Counter(after)
    targets = {part: i for i, part in enumerate(after) if new_counts[part] == 1}
    used = {index for status, index in links.values() if status == "matched"}
    for i, part in enumerate(before):
        if links.get(i, (None, None))[0] != "matched" and old_counts[part] == 1:
            target = targets.get(part)
            if target is not None and target not in used:
                links[i] = ("matched", target)
    return links


def compact(text, limit, offset=0):
    start = max(0, offset - limit // 3)
    snippet = " ".join(text[start:start + limit].split())
    return ("…" if start else "") + snippet + ("…" if len(text) > start + limit else "")


def distill_source(chapter, first, last):
    get_version(chapter, first)
    get_version(chapter, last)
    if first > last:
        raise APIError(400, "起始版本不能晚于结束版本。")
    blocks = {v["version"]: paragraphs(v["content"]) for v in chapter["versions"][first - 1:last]}
    versions = [
        {k: v[k] for k in ("version", "note", "author")}
        for v in chapter["versions"][first - 1:last]
    ]
    annotations = sorted(
        (a for a in chapter["annotations"] if first <= a["version"] <= last),
        key=lambda a: (a["version"], a["paragraph_index"], a["start_offset"]),
    )
    oldest_annotation = annotations[0]["version"] if annotations else last
    links = {n: paragraph_links(blocks[n], blocks[n + 1]) for n in range(oldest_annotation, last)}
    comparisons = {}
    grouped = {}
    for a in annotations:
        version, index = a["version"], a["paragraph_index"]
        key = f"{version}:{index}"
        if key not in comparisons:
            before = blocks[version][index]
            target_index = index
            status = "no_later_version" if version == last else "matched"
            for n in range(version, last):
                status, target_index = links[n].get(target_index, ("unmatched", None))
                if status != "matched":
                    break
            after = None
            if status == "matched":
                after = blocks[last][target_index]
                status = "unchanged" if before == after else "modified"
            comparisons[key] = {
                "from_version": version, "from_paragraph_index": index, "before": before,
                "to_version": last, "to_paragraph_index": target_index if after is not None else None,
                "after": after, "status": status,
            }
        group = grouped.setdefault((a["tag"], a["color"].lower()), [])
        group.append({k: a[k] for k in (
            "id", "version", "paragraph_index", "start_offset", "end_offset", "quote",
            "comment", "tag", "color", "status",
        )} | {"comparison_id": key})

    counts = dict(modified=0, inserted=0, deleted=0)
    for kind, i, end, j, stop in paragraph_opcodes(blocks[first], blocks[last]):
        if kind != "equal":
            paired = min(end - i, stop - j)
            counts["modified"] += paired
            counts["deleted"] += end - i - paired
            counts["inserted"] += stop - j - paired
    groups = [{"tag": tag, "color": color, "annotations": items} for (tag, color), items in grouped.items()]
    title = " ".join(chapter["title"].split())
    md = [
        f"# {title} · v{first}→v{last}",
        f"批注 {len(annotations)} 条。区间净变化：改写 {counts['modified']} 段，"
        f"新增 {counts['inserted']} 段，删除 {counts['deleted']} 段。",
    ]
    notes = [f"- v{v['version']} {compact(v['note'], 160)}" for v in versions if v["note"].strip()]
    if notes:
        md.extend(["", "## 版本说明", *notes])
    labels = {
        "deleted": "后续版本已删除该段。",
        "unmatched": "后续版本未找到可可靠对应的段落。",
        "no_later_version": "所选区间内暂无后续版本。",
        "unchanged": "对应段落正文未变。",
    }
    for group in groups:
        md.extend(["", f"## {' '.join(group['tag'].split())} · {group['color']}"])
        for a in group["annotations"]:
            c = comparisons[a["comparison_id"]]
            status = "已解决" if a["status"] == "resolved" else "待处理"
            md.append(f"- v{a['version']} 第 {a['paragraph_index'] + 1} 段 · {status} · 「{compact(a['quote'], 120)}」")
            md.append(f"  - 批注：{compact(a['comment'], 180)}")
            if c["status"] == "modified":
                first_change = next((i for i, (l, r) in enumerate(zip(c["before"], c["after"])) if l != r),
                                    min(len(c["before"]), len(c["after"])))
                md.append(f"  - 原段：{compact(c['before'], 145, first_change)}")
                md.append(f"  - v{last} 新段：{compact(c['after'], 180, first_change)}")
            else:
                md.append(f"  - {labels[c['status']]}")
    if not annotations:
        md.extend(["", "所选版本区间暂无批注。"])
    return {
        "chapter_id": chapter["id"], "title": chapter["title"], "from_version": first, "to_version": last,
        "annotation_count": len(annotations), "change_summary": counts, "versions": versions, "groups": groups,
        "comparisons": comparisons, "markdown": "\n".join(md) + "\n",
    }


def read_prompts():
    try:
        with LOCK:
            entries = json.loads(PROMPTS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except json.JSONDecodeError as error:
        raise OSError("data/prompts.json is not valid JSON") from error
    if not isinstance(entries, list):
        raise OSError("data/prompts.json must contain a JSON array")
    return entries


def prompt_fields(body, previous):
    result = {}
    for key, limit, required, default in (
        ("title", 200, True, None), ("category", 20, True, None),
        ("content", 24000, True, None), ("priority", 10, True, "medium"),
        ("source_chapter", 250, False, ""),
    ):
        result[key] = string(body, key, previous.get(key, default), limit=limit, nonempty=required).strip()
    if result["category"] not in CATEGORIES:
        raise APIError(400, "category 须为 style、character、lore 或 lesson。")
    if result["priority"] not in PRIORITIES:
        raise APIError(400, "priority 须为 high、medium 或 low。")
    result["enabled"] = body.get("enabled", previous.get("enabled", True))
    if type(result["enabled"]) is not bool:
        raise APIError(400, "enabled 须为布尔值。")
    tags = body.get("tags", previous.get("tags", []))
    if not isinstance(tags, list) or len(tags) > 30 or any(
        not isinstance(tag, str) or not tag.strip() or len(tag.strip()) > 40 for tag in tags
    ):
        raise APIError(400, "tags 须为最多 30 个非空字符串的数组，单项最多 40 字。")
    result["tags"] = list(dict.fromkeys(tag.strip() for tag in tags))
    return result


def prompt_order(entry):
    return (tuple(CATEGORIES).index(entry["category"]), tuple(PRIORITIES).index(entry["priority"]),
            natural_key(entry["title"]), entry["id"])


def prompt_bundle(entries, fmt):
    active = [entry for entry in entries if entry["enabled"]]
    sections = [{"category": category, "label": label, "entries": [
        {key: entry[key] for key in ("title", "content", "priority", "tags", "source_chapter")}
        for entry in active if entry["category"] == category
    ]} for category, label in CATEGORIES.items()]
    if fmt == "json":
        return {"count": len(active), "categories": sections}
    blocks = ["# 写作总纲"]
    for section in sections:
        if not section["entries"]:
            continue
        blocks.append("## " + section["label"])
        for entry in section["entries"]:
            title = " ".join(entry["title"].split())
            blocks.append(f"### {title}\n\n{entry['content']}")
    if not active:
        blocks.append("暂无已启用的秘典条目。")
    return "\n\n".join(blocks) + "\n"


def prompt_route(method, parts, query, body):
    if parts == ["prompts", "bundle"]:
        if method != "GET":
            raise APIError(405, "此接口不支持该方法。")
        fmt = query.get("format", ["md"])[0]
        if fmt not in {"md", "json"}:
            raise APIError(400, "format 须为 md 或 json。")
        return 200, prompt_bundle(sorted(read_prompts(), key=prompt_order), fmt)
    if len(parts) == 1 and method == "GET":
        category = query.get("category", ["all"])[0]
        enabled = query.get("enabled", ["all"])[0]
        if category not in {"all", *CATEGORIES} or enabled not in {"all", "true"}:
            raise APIError(400, "筛选分类或启用状态无效。")
        return 200, sorted((entry for entry in read_prompts()
                            if (category == "all" or entry["category"] == category)
                            and (enabled == "all" or entry["enabled"])), key=prompt_order)
    if len(parts) == 1 and method == "POST":
        created = now()
        entry = {**prompt_fields(body, {}), "id": uuid4().hex, "created_at": created, "updated_at": created}
        entries = read_prompts()
        entries.append(entry)
        write_json(PROMPTS, entries)
        return 201, entry
    if len(parts) == 2 and method in {"PUT", "DELETE"}:
        entries = read_prompts()
        index = next((i for i, entry in enumerate(entries) if entry["id"] == parts[1]), None)
        if index is None:
            raise APIError(404, "秘典条目不存在。")
        if method == "DELETE":
            removed = entries.pop(index)
            write_json(PROMPTS, entries)
            return 200, {"id": removed["id"], "deleted": True}
        entry = entries[index]
        entry.update(prompt_fields(body, entry), updated_at=now())
        write_json(PROMPTS, entries)
        return 200, entry
    raise APIError(405 if len(parts) <= 2 else 404, "接口不存在或请求方法无效。")


def route(method, parts, query, body):
    if parts[:1] == ["prompts"]:
        return prompt_route(method, parts, query, body)
    if parts[:1] != ["chapters"]:
        raise APIError(404, "接口不存在。")
    if len(parts) == 1:
        if method == "GET":
            order = query.get("sort", ["updated"])[0]
            if order not in {"updated", "name"}:
                raise APIError(400, "sort 须为 updated 或 name。")
            with LOCK:
                chapters = [summary(load(file.stem)) for file in CHAPTERS.glob("*.json")]
            if order == "name":
                return 200, sorted(chapters, key=lambda c: (natural_key(c["title"]), c["id"]))
            return 200, sorted(chapters, key=lambda c: c["updated_at"], reverse=True)
        if method == "POST":
            chapter_id = body.get("id", uuid4().hex)
            path = chapter_path(chapter_id)
            if path.exists():
                raise APIError(409, "章节 ID 已存在。")
            version = new_version(body, 1, "作者")
            return 201, save({
                "id": chapter_id, "title": string(body, "title", limit=200, nonempty=True).strip(),
                "status": "reviewing", "current_version": 1, "created_at": version["created_at"],
                "versions": [version], "annotations": [],
            })
        raise APIError(405, "此接口不支持该方法。")

    chapter = load(parts[1])
    if len(parts) == 2:
        if method == "GET":
            return 200, chapter
        if method == "PATCH":
            if "title" in body:
                chapter["title"] = string(body, "title", limit=200, nonempty=True).strip()
            if "status" in body:
                status = string(body, "status")
                if status not in STATES:
                    raise APIError(400, "章节状态无效。")
                chapter["status"] = status
            return 200, save(chapter)
        if method == "DELETE":
            chapter_path(chapter["id"]).unlink()
            return 200, {"id": chapter["id"], "deleted": True}
        raise APIError(405, "此接口不支持该方法。")

    if parts[2:] == ["revisions"] and method == "POST":
        ids = body.get("resolved_annotation_ids", [])
        if not isinstance(ids, list) or any(not isinstance(value, str) for value in ids):
            raise APIError(400, "resolved_annotation_ids 须为批注 ID 字符串数组。")
        ids = set(ids)
        if ids - {annotation["id"] for annotation in chapter["annotations"]}:
            raise APIError(400, "resolved_annotation_ids 含有本章不存在的批注。")
        version = new_version(body, chapter["current_version"] + 1, "AI")
        chapter["versions"].append(version)
        chapter["current_version"] = version["version"]
        chapter["status"] = "revised"
        for annotation in chapter["annotations"]:
            if annotation["id"] in ids:
                annotation["status"] = "resolved"
        return 201, save(chapter)

    if parts[2:] == ["diff"] and method == "GET":
        current = chapter["current_version"]
        return 200, diff(chapter, query_version(query, "left", max(1, current - 1)), query_version(query, "right", current))

    if parts[2:] == ["distill-source"] and method == "GET":
        return 200, distill_source(chapter, query_version(query, "from", 1),
                                   query_version(query, "to", chapter["current_version"]))

    if parts[2:] == ["annotations"]:
        if method == "GET":
            status = query.get("status", ["open"])[0]
            if status not in {"open", "all"}:
                raise APIError(400, "status 须为 open 或 all。")
            return 200, [
                {k: v for k, v in a.items() if k != "created_at"}
                for a in chapter["annotations"] if status == "all" or a["status"] == "open"
            ]
        if method == "POST":
            return 201, add_annotation(chapter, body)

    if len(parts) == 4 and parts[2] == "annotations":
        annotation = next((a for a in chapter["annotations"] if a["id"] == parts[3]), None)
        if annotation is None:
            raise APIError(404, "批注不存在。")
        if method == "PUT":
            annotation_style(annotation, body)
            save(chapter)
            return 200, annotation
        if method == "DELETE":
            chapter["annotations"].remove(annotation)
            save(chapter)
            return 200, {"id": annotation["id"], "deleted": True}
    raise APIError(404, "接口不存在或请求方法无效。")


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, payload=b"", mime="application/json; charset=utf-8", *, api=True):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        if api:
            origin = self.headers.get("Origin")
            self.send_header("Vary", "Origin")
            if origin and local_origin(origin):
                self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", PREFLIGHT)
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise APIError(411, "请求须包含 Content-Length。")
        if length < 0 or length > 8 * 1024 * 1024:
            raise APIError(413, "请求体上限为 8 MiB。")
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8-sig"))
            # Reject lone UTF-16 surrogates before disk or response encoding.
            json.dumps(value, ensure_ascii=False).encode("utf-8")
        except (ValueError, RecursionError):
            raise APIError(400, "请求体须为有效的 UTF-8 JSON。")
        if not isinstance(value, dict):
            raise APIError(400, "请求体须为 JSON 对象。")
        return value

    def handle_request(self):
        try:
            if not local_origin("http://" + self.headers.get("Host", "")):
                raise APIError(403, "请通过 127.0.0.1 或 localhost 访问。")
            url = urlsplit(self.path)
            if self.command in {"GET", "HEAD"} and url.path in {"/", "/index.html"}:
                self.reply(200, (ROOT / "index.html").read_bytes(), "text/html; charset=utf-8", api=False)
                return
            if not url.path.startswith("/api/"):
                raise APIError(404, "页面不存在。")
            origin = self.headers.get("Origin")
            if origin and not local_origin(origin):
                raise APIError(403, "跨域请求须来自本机回环地址。")
            if self.command == "OPTIONS":
                self.reply(204)
                return
            body = self.read_json() if self.command in {"POST", "PUT", "PATCH"} else {}
            parts = [unquote(part, errors="strict") for part in url.path[5:].strip("/").split("/")]
            method = "GET" if self.command == "HEAD" else self.command
            if method == "GET":
                status, result = route(method, parts, parse_qs(url.query), body)
            else:
                with LOCK:
                    status, result = route(method, parts, parse_qs(url.query), body)
        except APIError as error:
            status, result = error.status, {"error": error.message}
        except (UnicodeError, ValueError):
            status, result = 400, {"error": "请求格式无效。"}
        except OSError as error:
            self.log_error("%s", error)
            status, result = 500, {"error": "本地文件操作失败。"}
        if isinstance(result, str):
            self.reply(status, result.encode("utf-8"), "text/markdown; charset=utf-8")
        else:
            self.reply(status, json.dumps(result, ensure_ascii=False).encode("utf-8"))

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = handle_request


def local_origin(origin):
    try:
        url = urlsplit(origin)
        port = url.port
        return (
            url.scheme in {"http", "https"} and url.hostname in {"127.0.0.1", "localhost", "::1"}
            and url.username is None and not (url.path or url.query or url.fragment)
            and (port is None or port > 0)
        )
    except ValueError:
        return False


def main():
    parser = argparse.ArgumentParser(description="Galgame 文本审稿与划词批注工作台")
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    CHAPTERS.mkdir(parents=True, exist_ok=True)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as error:
        parser.exit(1, f"Could not bind 127.0.0.1:{args.port}: {error}\n")
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Galgame Review | {url}", flush=True)
    with server:
        if not args.no_browser:
            timer = Timer(0.2, webbrowser.open, args=(url,))
            timer.daemon = True
            timer.start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
