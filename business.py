"""订单快照与业务规则。每一行代表一张出库单和一票运单。"""

from collections import Counter
from datetime import datetime, timedelta
import random

FMT = "%Y-%m-%d %H:%M"
FIELDS = ["id", "waybill", "warehouse", "carrier", "shipped", "status", "updated"]
HEADERS = ["订单号", "运单号", "仓库", "快递公司", "出库时间", "物流状态", "最后更新时间"]
CARRIERS = ["顺丰速运", "中通快递", "圆通速递", "京东物流", "韵达快递"]
PICK, TRANSIT, DELIVERY, OK = "揽收超时", "运输停滞", "派送异常", "正常"
STATUSES = ["待揽收", "运输中", "派送中", "派送异常", "已签收"]
ADVICE = {
    PICK: "请核对仓库交接记录及首次揽收扫描，反馈实际揽收情况与预计更新时间。",
    TRANSIT: "请核实包裹所在网点和中转情况，反馈下一站及预计更新时间。",
    DELIVERY: "请核查派送异常原因，确认能否重新派送并反馈处理进度。",
}


def demo(now):
    rng = random.Random(922)
    rows = []
    # 以快照时刻为准，预留一组昨天出库且超时的北京仓样例。
    for i in range(1286):
        wh = rng.choice(["上海仓", "广州仓", "北京仓", "成都仓"])
        carrier = rng.randrange(5)
        if i < 12:
            wh = "北京仓"
            carrier = [0] * 5 + [1] * 3 + [2] * 2 + [3, 4]
            carrier = carrier[i]
            age = 1440 + int((now.hour * 60 + now.minute) * (i + 1) / 13)
            age = max(1441, age)
            status, idle = "待揽收", age
        elif i < 42:
            if wh == "北京仓":
                wh = "上海仓"
            age = rng.randint(1450, 3740)
            status, idle = "待揽收", age
        elif i < 70:
            idle = rng.randint(2890, 4020)
            age, status = idle + rng.randint(85, 1380), "运输中"
        elif i < 86:
            idle = rng.randint(1440, 3360)
            age, status = idle + rng.randint(380, 1970), "派送异常"
        else:
            age = rng.randint(15, 9800)
            if age < 500:
                status, idle = "待揽收", age
            else:
                status = "已签收" if age > 3400 else rng.choice(["派送中", "运输中"])
                idle = rng.randint(1, min(1870, age - 1))
        # 少数跨三天的待核实问题。仅生成演练数据，导入时不裁剪真实时长。
        if i in (15, 32):
            age = idle = rng.randint(4000, 4800)
        elif i in (43, 63):
            idle = rng.randint(4400, 5590)
            age = idle + 790
        elif i == 73:
            idle = rng.randint(4110, 4590)
            age = idle + 1065
        shipped = now - timedelta(minutes=age)
        rows.append(
            dict(
                zip(
                    FIELDS,
                    [
                        "SO" + shipped.strftime("%y%m%d") + str(1000 + (i * 739) % 8009),
                        ["SF", "ZT", "YT", "JD", "YD"][carrier] + str(752618300091 + i * 179),
                        wh,
                        CARRIERS[carrier],
                        shipped.strftime(FMT),
                        status,
                        (now - timedelta(minutes=idle)).strftime(FMT),
                    ],
                )
            )
        )
    return rows


def evaluate(rows, now, hours=None):
    for row in rows:
        status = row["status"]
        start = row["shipped"] if status == "待揽收" else row["updated"]
        minutes = int((now - datetime.strptime(start, FMT)).total_seconds() // 60)
        kind = OK
        if status == "待揽收" and minutes > 60 * (24 if hours is None else hours):
            kind = PICK
        elif status in ("运输中", "派送中") and minutes > 60 * (48 if hours is None else hours):
            kind = TRANSIT
        elif status == "派送异常":
            kind = DELIVERY
        yield dict(row, kind=kind, minutes=0 if status == "已签收" else minutes)


def match(row, f, now):
    status = f.get("status")
    if status == "未签收":
        if row["status"] == "已签收":
            return False
    elif status and row["status"] != status:
        return False
    if f.get("ids") and not {row["id"], row["waybill"]}.intersection(f["ids"]):
        return False
    for key in ("warehouse", "carrier"):
        if f.get(key) and row[key] != f[key]:
            return False
        if f.get(key + "s") and row[key] not in f[key + "s"]:
            return False
        if row[key] in f.get("exclude_" + key + "s", []):
            return False
    if f.get("day") and row["shipped"][:10] != f["day"]:
        return False
    if f.get("days") and (now.date() - datetime.strptime(row["shipped"], FMT).date()).days >= f["days"]:
        return False
    if f.get("start") and row["shipped"][:10] < f["start"]:
        return False
    if f.get("end") and row["shipped"][:10] > f["end"]:
        return False
    if f.get("max_hours") is not None and row["minutes"] > f["max_hours"] * 60:
        return False
    if (
        f.get("hours") is not None
        and f.get("kind") not in (PICK, TRANSIT)
        and row["minutes"] <= f["hours"] * 60
    ):
        return False
    k = f.get("kind", "异常")
    if k == "异常":
        return row["kind"] != OK
    return k == "全部" or row["kind"] == k


def duration(row, f):
    if f.get("measure") == "超时":
        standard = (
            f.get("hours", 24 if row["kind"] == PICK else 48)
            if f["kind"] in (PICK, TRANSIT)
            else (24 if row["kind"] == PICK else 48)
        )
        return max(0, row["minutes"] - standard * 60)
    return row["minutes"]


def query(rows, f, now, meta=None):
    threshold = f.get("hours") if f.get("kind") in (PICK, TRANSIT) else None
    found = [r for r in evaluate(rows, now, threshold) if match(r, f, now)]
    if f.get("measure") == "超时":
        found = [r for r in found if r["kind"] in (PICK, TRANSIT)]
    if f.get("order"):
        found = [r for r in found if r["status"] != "已签收"]
    direction = 1 if f.get("order") == "最短" else -1
    found.sort(key=lambda r: (direction * duration(r, f), r["id"]))
    if meta is not None:
        meta["matched"] = len(found)
    if f.get("limit"):
        if f.get("each") and f.get("group"):
            seen = Counter()
            kept = []
            for r in found:
                key = r[f["group"]]
                if seen[key] < f["limit"]:
                    seen[key] += 1
                    kept.append(r)
            found = kept
        else:
            found = found[: f["limit"]]
    return found


def draft(rows):
    groups = Counter(r["kind"] for r in rows)
    company = rows[0]["carrier"]
    return (
        "您好，{}，有 {} 票包裹需要协助核实。\n".format(company, len(rows))
        + "\n".join("{} {} 票，{}".format(k, n, ADVICE[k]) for k, n in groups.items())
        + "\n运单号："
        + "、".join(r["waybill"] for r in rows)
    )
