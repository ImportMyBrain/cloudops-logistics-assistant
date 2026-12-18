"""只用当前批次的真实计算结果组织答案，模型不负责生成业务数字。"""

from collections import Counter, defaultdict
from datetime import timedelta
import re
from business import PICK, TRANSIT, OK, duration, match, query

GROUPS = {"carrier": "承运商", "warehouse": "仓库", "kind": "异常类型", "status": "物流状态"}
SORT_FIELDS = ("order", "limit", "measure", "each")
DATES = ("day", "days", "start", "end")
STATS = ("数量", "均值", "占比", "异常率", "日报", "分布")
NUMBER = r"[0-9一二三四五六七八九十两]+"


def number(v):
    if v.isdigit():
        return int(v)
    digit = {x: i for i, x in enumerate("零一二三四五六七八九")}
    digit["两"] = 2
    if "十" in v:
        a, b = v.split("十", 1)
        return digit.get(a, 1) * 10 + digit.get(b, 0)
    if v not in digit:
        raise ValueError("请用阿拉伯数字指定数量。")
    return digit[v]


def enrich(text, p, now):
    """本地规则同时用于离线模式和校正模型明确参数。"""
    text = re.sub(r"\s+", "", text)
    recent = re.search(r"(?:过去|近|最近)(" + NUMBER + r")天", text)
    if recent:
        p["days"] = number(recent[1])
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", text)
    if len(dates) == 2:
        p["start"], p["end"] = dates
    if "昨天" in text and "今天" in text:
        p["days"] = 2
    if "前天" in text and "昨天" in text:
        p["start"] = (now.date() - timedelta(days=2)).isoformat()
        p["end"] = (now.date() - timedelta(days=1)).isoformat()
    if "start" in p or "days" in p:
        p.pop("day", None)
    between = re.search(r"(\d+)(?:小时)?(?:至|到|[-~～])(\d+)小时", text)
    ceiling = re.search(r"(?:不超过|最多)(\d+)小时|(\d+)小时(?:以内|之内|以下)", text)
    if between:
        p["hours"], p["max_hours"] = map(int, between.groups())
    elif ceiling:
        p.pop("hours", None)
        p["max_hours"] = int(ceiling[1] or ceiling[2])
    if re.search("按仓|各仓|哪个仓|哪些仓|哪家仓|每个仓|每仓|分仓|仓库分布|各个仓", text) or p.get(
        "warehouses"
    ):
        p["group"] = "warehouse"
    if re.search(
        "各快递|哪家快递|哪个快递|哪家承运商|各承运|每家|每个快递|按快递|按承运|承运商分布|分快递|快递公司.*[最分]",
        text,
    ) or p.get("carriers"):
        p["group"] = "carrier"
    if re.search("按异常|哪种异常|各类异常|异常类型分布|按类型", text):
        p["group"] = "kind"
    if re.search("按状态|状态分布|各状态", text):
        p["group"] = "status"
    if re.search("平均|均值", text):
        p["stat"] = "均值"
    elif "异常率" in text:
        p["stat"] = "异常率"
    elif re.search("占比|百分比|比例", text):
        p["stat"] = "占比"
    elif re.search("日报|简报|总结|概况|概览|汇报|情况怎么样", text):
        p["stat"] = "日报"
    elif re.search("分布|分类|分组|对比|比较|分别|各有|最多|最少|汇总", text):
        p["stat"] = "分布"
    rank = re.search(
        r"(?:前|top)(" + NUMBER + r")(?![0-9一二三四五六七八九十天日周月年]|个?小时)", text, re.I
    )
    shortest = bool(re.search("最短|最少时间|从短到长|升序|由短到长", text))
    longest = bool(
        re.search("最长|最久|最慢|最严重|从长到短|降序|由长到短|积压最久|时间最久|最急", text)
    )
    if rank or shortest or longest or re.search("按.*时长排序", text):
        p["order"] = "最短" if shortest else "最长"
        if rank:
            p["limit"] = number(rank[1])
        elif not re.search("全部列|排序|升序|降序|从短到长|从长到短", text):
            count = re.search(r"(" + NUMBER + r")(?:票|单|个|条)(?!小时)", text)
            p["limit"] = number(count[1]) if count else 1
        if re.search("每家|各自|每个仓|各仓|每仓|分别.*最|各取|每个快递", text):
            p["each"] = True
        if re.search("超时(?:时长|时间|最)|超出.*最|逾期最", text):
            p["measure"] = "超时"
        elif re.search("停留|等待|滞留|卡了|没动", text):
            p["measure"] = "停留"
    if re.search("超时时长|超时多久|超出时限", text):
        p["measure"] = "超时"
    if re.search("异常率|异常订单|异常件", text) and not p.get("kind"):
        p["kind"] = "异常"
    if re.search("所有数据|全局|不分仓|全部仓库|全仓|所有仓库", text):
        p["warehouse"] = "全部"
    if re.search("所有日期|不限日期|不分日期|不限时间|不限制日期|不限出库", text):
        p["day"] = "全部"
    if re.search("不限时长|去掉.*小时|不限制时长|取消.*小时", text):
        p["clear_hours"] = True
    return p


def fmt(minutes):
    h, m = divmod(round(minutes), 60)
    return f"{h} 小时 {m:02d} 分"


def report(rows, found, f, now, meta):
    """表格、统计、导出共用同一组条件，历史记录仅保留小型摘要。"""
    parts = []
    if meta.get("notice"):
        parts.append(meta["notice"])
    n = len(found)
    label = f.get("measure", "停留")
    if not n and f.get("stat") != "异常率":
        if f.get("hours") and f["kind"] in ("异常", PICK, TRANSIT):
            alt = {k: v for k, v in f.items() if k not in {"hours", *SORT_FIELDS}}
            candidates = query(rows, alt, now)
            if candidates:
                parts.append(
                    f"当前范围没有超过 {f['hours']} 小时的匹配项。按默认时限有 {len(candidates)} 单，最长停留 {fmt(candidates[0]['minutes'])}。"
                )
                meta["suggest"] = "查看最长的一单，去掉额外小时限制"
        if f.get("day") == str(now.date() - timedelta(days=1)) and f.get("hours", 0) >= 48:
            parts.append("昨天出库的包裹到快照时刻还不满 48 小时。可以改查前天或更早出库的订单。")
        meta["summary"] = "\n".join(parts)
        return meta
    if f.get("order") or f.get("limit"):
        parts.append(
            f"从 {meta['matched']} 单中按{label}时间取{'各组' if f.get('each') else ''}{f.get('order', '最长')}的 {n} 单。"
            if not f.get("each")
            else f"共匹配 {meta['matched']} 单，每组最多取 {f['limit']} 单。"
        )
    if n == 1 or f.get("order"):
        for i, r in enumerate(found[:5], 1):
            detail = "已签收" if r["status"] == "已签收" else f"{r['kind']} · 停留 {fmt(r['minutes'])}"
            line = f"{r['id']} · {r['waybill']}\n{r['warehouse']} · {r['carrier']} · {detail}"
            if r["kind"] in (PICK, TRANSIT):
                gate = (
                    f.get("hours", 24 if r["kind"] == PICK else 48)
                    if f["kind"] in (PICK, TRANSIT)
                    else (24 if r["kind"] == PICK else 48)
                )
                line += f"，超出 {gate} 小时门槛 {fmt(r['minutes'] - gate * 60)}"
            parts.append((f"{i}. " if n > 1 else "") + line)
        if n > 5:
            parts.append("这里只列前 5 单，完整结果见明细。")
    group = f.get("group", "carrier")
    stat = f.get("stat", "数量")
    groups = defaultdict(list)
    for row in found:
        groups[row[group]].append(row)
    labels = {k: len(v) for k, v in groups.items()}
    if stat == "均值":
        active = [r for r in found if r["status"] != "已签收"]
        if not active:
            meta["summary"] = "全部订单已签收，没有可计算当前停留时长的订单。"
            return meta
        if len(active) != n:
            parts.append(f"计算时排除 {n - len(active)} 单已签收订单。")
        overall = sum(duration(r, f) for r in active) / len(active)
        if "group" in f:
            groups = defaultdict(list)
            for row in active:
                groups[row[group]].append(row)
            means = {k: sum(duration(r, f) for r in v) / len(v) for k, v in groups.items()}
            ranked = sorted(means, key=means.get, reverse=True)
            first, last = ranked[0], ranked[-1]
            if len(ranked) > 1:
                delta = means[first] - means[last]
                if delta == 0:
                    headline = f"各组平均{label}时长相同。"
                else:
                    diff = f"约 {fmt(delta)}" if delta >= 1 else "不到 1 分钟"
                    headline = f"{first}的平均{label}时间比{last}长{diff}。"
                parts.insert(0, headline)
            for key in ranked[:8]:
                parts.append(f"{key}（{len(groups[key])} 单）平均{label} {fmt(means[key])}。")
            for key in f.get(group + "s", []):
                if key not in means:
                    parts.append(f"{key}没有可计算时长的订单。")
            labels = {k: round(v / 60, 2) for k, v in means.items()}
            meta["durations"] = {k: fmt(means[k]) for k in ranked[:12]}
            meta["unit"] = "小时"
        if "group" not in f or len(groups) > 1:
            parts.append(f"全部 {len(active)} 单平均{label} {fmt(overall)}。")
    if stat == "占比":
        labels = {k: round(100 * len(v) / n, 1) for k, v in groups.items()}
        meta["unit"] = "%"
        parts.append(f"占比以当前 {n} 单为分母。")
    if stat == "异常率":
        bounds = {k: v for k, v in f.items() if k not in {"kind", "hours", "max_hours"}}
        scope = [r for r in rows if match(r, dict(bounds, kind="全部"), now)]
        total = len(scope)
        if not total:
            meta["summary"] = "该范围内没有订单，无法计算异常率。"
            return meta
        parts.append(f"该范围内共 {total} 单，异常 {n} 单，异常率 {100 * n / total:.2f}%。")
        denom = Counter(r[group] for r in scope)
        labels = {k: round(100 * len(groups[k]) / v, 2) for k, v in denom.items()}
        meta["unit"] = "%"
    if stat == "日报":
        counts = Counter(r["kind"] for r in found)
        parts.append("本次查询内，" + "，".join(f"{k} {v} 单" for k, v in counts.items()) + "。")
        parts.append(
            f"待首次跟进 {sum(not r.get('ticket') and r['kind'] != OK for r in found)} 单。请先核对交接扫描和长时间未更新的运单。"
        )
    if stat != "均值" and len(labels) > 1 and ("group" in f or stat != "数量"):
        maximum = max(labels.values())
        top = [k for k, v in labels.items() if v == maximum]
        title = {"均值": "平均时长最高", "占比": "占比最高", "异常率": "异常率最高"}.get(
            stat, "订单最多"
        )
        parts.append(f"{title}的是{'、'.join(top[:4])}（{maximum}{meta.get('unit', ' 单')}）。")
    meta["chart"] = dict(sorted(labels.items(), key=lambda x: -x[1])[:12])
    meta["group_title"] = GROUPS[group]
    meta["summary"] = "\n".join(parts)
    return meta
