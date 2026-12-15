#!/usr/bin/env python3
"""Manage one interview plan locally. Read JSON requests on stdin. No network calls."""
import argparse
import csv
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
import sys
import tempfile
from pathlib import Path

STAGES = ("主问", "追问一", "追问二")
GRADES = ("正确", "部分正确", "错误", "不会")
FIELDS = ("question", "answer", "topic", "stage", "grade", "response", "reason", "key", "hinted")


def require(value, msg):
    if not value:
        raise ValueError(msg)


def strings(obj, names):
    require(isinstance(obj, dict), "需要 JSON 对象")
    for k in names.split():
        require(isinstance(obj.get(k), str) and obj[k].strip(), f"请检查 {k}")


def validate(s):
    strings(s, "company role resume")
    require(s.get("schema") == 1, "进度文件格式不支持")
    topics = s["topics"]
    require(isinstance(topics, list) and topics, "缺少训练清单")
    require(isinstance(s.get("gaps"), list), "请列出待补项，无则填空数组")
    seen = set()
    for t in topics:
        strings(t, "term priority match need evidence")
        require(t["priority"] in ("P0", "P1", "P2"), "优先级有误")
        require(t["match"] in ("直接重合", "能力迁移", "补充练习"), "匹配类型有误")
        label = t["term"].strip().casefold()
        require(label not in seen, "清单包含重复项")
        seen.add(label)
    require(isinstance(s["records"], list) and len(s["records"]) <= 3*len(topics), "答题数异常")
    require(type(s["revision"]) is int and s["revision"] >= 0, "版本号有误")
    for i, r in enumerate(s["records"]):
        strings(r, "topic stage question response grade reason key answer")
        require(r["topic"] == topics[i//3]["term"] and r["stage"] == STAGES[i%3], "题目次序不符")
        require(r["grade"] in GRADES and type(r["hinted"]) is bool, "判定或提示状态有误")
    require(isinstance(s["pending"], str) and type(s["hinted"]) is bool, "待答题状态有误")
    require(not s["hinted"] or s["pending"], "没有提示对应的问题")
    require(len(s["records"]) < 3*len(topics) or not s["pending"], "清单已结束")


def summary(s):
    total = len(s["topics"])
    count = len(s["records"])
    done, stage = divmod(count, 3)
    result = {"company": s["company"], "role": s["role"], "total": total, "completed": done,
              "cursor": f'{s["revision"]}/{count}', "current": None, "after": None,
              "pending": s["pending"], "hinted": s["hinted"], "mastery": {}, "review": []}
    for n, t in enumerate(s["topics"][:done]):
        rows = s["records"][3*n:3*n+3]
        hits = sum(r["grade"] == "正确" and not r["hinted"] for r in rows)
        grade = ("需强化" if any(r["grade"] in GRADES[2:] for r in rows) or hits < 2
                 else "掌握" if hits == 3 else "基本掌握")
        result["mastery"][t["term"]] = grade
        if grade != "掌握":
            result["review"].append({"index": n+1, "term": t["term"], "priority": t["priority"],
                                      "level": grade, "focus": [r["reason"] for r in rows
                                      if r["grade"] != "正确" or r["hinted"]]})
    result["review"].sort(key=lambda v: (v["priority"], v["level"] != "需强化", v["index"]))
    for k, i in (("current", count), ("after", count+1)):
        if i < total*3:
            result[k] = {"index": i//3+1, "stage": STAGES[i%3], "topic": s["topics"][i//3]}
    return result


def apply(s, event):
    where = summary(s)
    require(where["current"] is not None, "本轮已完成")
    require(event["cursor"] == where["cursor"], "进度已改变，请重新查看 status")
    t = where["current"]["topic"]["term"]
    require(event["topic"] == t and event["stage"] == where["current"]["stage"], "当前考点或阶段不符")
    op = event["action"]
    if op == "ask":
        require(not s["pending"], "已有一道待答题，请直接复述")
        strings(event, "question")
        s["pending"] = event["question"].strip()
    elif op == "hint":
        require(s["pending"], "请先出题")
        s["hinted"] = True
    elif op == "grade":
        require(s["pending"], "请先出题")
        strings(event, "response grade reason key answer")
        require(event["grade"] in GRADES, "无效判定")
        s["records"].append({**{k: event[k] for k in FIELDS if k not in ("question", "hinted")},
                             "question": s["pending"], "hinted": s["hinted"]})
        s["pending"], s["hinted"] = "", False
        if "next" in event:
            nxt = event["next"]
            expected = where["after"]
            strings(nxt, "topic stage question")
            require(expected and nxt["topic"] == expected["topic"]["term"] and
                    nxt["stage"] == expected["stage"], "下一题跳项或多追问")
            s["pending"] = nxt["question"].strip()
    else:
        raise ValueError("不支持的操作")
    s["revision"] += 1
    validate(s)


def persist(path, s, fresh):
    data = json.dumps(s, ensure_ascii=False, indent=2) + "\n"
    if fresh:
        with path.open("x", encoding="utf-8") as f:
            f.write(data)
    else:
        with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as f:
            f.write(data)
        try:
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def json_name(s, brand=None, day=None):
    label = brand or s.get("company_short") or s["company"]
    require(isinstance(label, str), "未找到招聘公司名称")
    label = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", label).strip(" .-")
    require(label and label not in ("模拟面试YMS-v1", "jd-interview-coach"), "请使用 JD 中的公司名称")
    when = date.fromisoformat(day) if day else datetime.now(timezone(timedelta(hours=8))).date()
    return f"{label}-{len(s['records'])}题-{when:%m.%d}.json"


def export(s, target):
    rows = s["records"]
    fields = ("question", "answer")
    suffix = target.suffix.lower()
    require(suffix in (".md", ".csv", ".json"), "导出格式为 md、csv 或 json")
    require(rows, "没有已讲评的问题")
    with target.open("x", encoding="utf-8-sig" if suffix == ".csv" else "utf-8", newline="") as f:
        if suffix == ".csv":
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            for r in rows:
                writer.writerow({k: ("'" + v if isinstance(v, str) and
                                 v.lstrip().startswith(("=", "+", "-", "@")) else v) for k, v in r.items() if k in fields})
        elif suffix == ".json":
            json.dump([{k: r[k] for k in fields} for r in rows], f, ensure_ascii=False, indent=2)
        else:
            f.write(f'# {s["company"]} · {s["role"]}面试复盘\n\n')
            f.write(f'已讲评 {len(rows)} 问，完成 {len(rows)//3}/{len(s["topics"])} 项。\n\n')
            for i, r in enumerate(rows):
                if i%3 == 0:
                    f.write(f'## {i//3+1}. {r["topic"]}\n\n')
                note = "，用过提示" if r["hinted"] else ""
                f.write(f'**{r["stage"]} · {r["grade"]}{note}**　{r["question"]}\n\n')
                for label, key in (("回答摘要","response"),("判断依据","reason"),("知识要点","key"),("参考答法","answer")):
                    f.write(f'**{label}**　{r[key]}\n\n')
            todo = summary(s)["review"]
            if todo:
                f.write("## 建议再练\n\n")
                for t in todo:
                    f.write(f'- {t["priority"]} {t["term"]}　{" / ".join(t["focus"])}\n')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["new", "status", "step", "export"])
    ap.add_argument("path", type=Path)
    ap.add_argument("output", nargs="?", type=Path)
    ap.add_argument("--company-short", help="本轮 JD 的招聘公司简称")
    ap.add_argument("--date", help="用户当地日期 YYYY-MM-DD，默认北京时间")
    a = ap.parse_args()
    if a.command == "new":
        s = json.load(sys.stdin)
        require(not (set(s) & {"schema","revision","records","pending","hinted"}), "新轮次不可带入旧进度")
        s.update(schema=1, revision=0, records=[], pending="", hinted=False)
        validate(s)
        persist(a.path, s, True)
    else:
        s = json.loads(a.path.read_text(encoding="utf-8-sig"))
        validate(s)
        if a.command == "step":
            apply(s, json.load(sys.stdin))
            persist(a.path, s, False)
        elif a.command == "export":
            target = a.output or a.path.parent
            if target.is_dir():
                target = target / json_name(s, a.company_short, a.date)
            export(s, target)
            print(json.dumps({"export_path": str(target), "count": len(s["records"])}, ensure_ascii=False))
            return
    print(json.dumps(summary(s), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError) as e:
        sys.exit(f"请检查输入或进度文件，{e}")
