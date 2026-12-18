"""快照导入与导出。输入仅作为数据，不执行公式。"""

from collections import Counter
from datetime import datetime
from io import BytesIO
import re
from zipfile import ZipFile
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

from business import FMT, HEADERS, FIELDS, STATUSES, ADVICE


def read_table(raw, now):
    if len(raw) > 4_000_000:
        raise ValueError("文件过大，最多 4 MB。")
    with ZipFile(BytesIO(raw)) as z:
        if sum(i.file_size for i in z.infolist()) > 25_000_000:
            raise ValueError("工作簿解压后超过 25 MB。")
    book = load_workbook(BytesIO(raw), read_only=True, keep_links=False)
    try:
        sheet = book.worksheets[0]
        data = sheet.iter_rows(max_col=32, max_row=5002, values_only=True)
        headers = [str(v).strip() for v in next(data, [])]
        if any(headers.count(k) != 1 for k in HEADERS):
            raise ValueError("请检查首张表的表头，需各包含一列：" + "、".join(HEADERS))
        positions = [headers.index(k) for k in HEADERS]
        rows, ids, ways = [], set(), set()
        for n, line in enumerate(data, 2):
            if not any(v is not None for v in line):
                continue
            if n > 5001:
                raise ValueError("一次最多导入 5000 行。")
            item = {}
            for key, name, pos in zip(FIELDS, HEADERS, positions):
                value = line[pos]
                if value is None:
                    raise ValueError("第 %d 行缺少%s。" % (n, name))
                if key in ["updated", "shipped"]:
                    try:
                        if not isinstance(value, datetime):
                            value = datetime.strptime(str(value).strip(), FMT)
                        value = value.strftime(FMT)
                    except ValueError:
                        raise ValueError("第 %d 行%s格式应为 YYYY-MM-DD HH:MM。" % (n, name))
                value = str(value).strip()
                if (
                    not value
                    or len(value) > 48
                    or value[0] in "=+-@"
                    or re.search(r"[\x00-\x1f<>]", value)
                ):
                    raise ValueError("第 %d 行%s内容无效，请使用纯文本。" % (n, name))
                if key in ["id", "waybill"]:
                    if not re.fullmatch("[A-Za-z0-9_-]+", value):
                        raise ValueError("第 %d 行单号请用字母、数字、横线或下划线。" % n)
                    value = value.upper()
                item[key] = value
            if item["id"] in ids or item["waybill"] in ways:
                raise ValueError("第 %d 行订单号或运单号重复，请核对后重试。" % n)
            if item["status"] not in STATUSES:
                raise ValueError("第 %d 行状态须为%s之一。" % (n, "、".join(STATUSES)))
            if not item["shipped"] <= item["updated"] <= now.strftime(FMT):
                raise ValueError("第 %d 行时间错误，须满足出库时间 ≤ 更新时间 ≤ 当前时间。" % n)
            ids.add(item["id"])
            ways.add(item["waybill"])
            rows.append(item)
        if not rows:
            raise ValueError("没有订单数据。")
        return rows
    finally:
        book.close()


def write_table(rows, now, template=False):
    wb = Workbook()
    sheet = wb.active
    sheet.title = "出库明细" if template else "订单明细"
    extra = ["异常类型", "停留分钟", "工单编号", "工单状态", "跟进建议", "快照时间", "最近跟进"]
    sheet.append(HEADERS if template else HEADERS + extra)
    counts = Counter()
    for r in rows:
        line = [r[k] for k in FIELDS]
        if not template:
            line += [
                r["kind"],
                r["minutes"],
                r.get("ticket", ""),
                r.get("progress", ""),
                ADVICE.get(r["kind"], ""),
                now.strftime(FMT),
                (
                    "{created} {author} · {body}".format(**r["followups"][0])
                    if r.get("followups")
                    else ""
                ),
            ]
            counts[(r["warehouse"], r["carrier"], r["kind"])] += 1
        sheet.append(line)
    if not template:
        summary = wb.create_sheet("分组统计")
        summary.append(["仓库", "快递公司", "异常类型", "订单数量"])
        for key, count in sorted(counts.items()):
            summary.append([*key, count])
    for ws in wb:
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = ws.dimensions
        ws.row_dimensions[1].height = 28
        for i, cell in enumerate(ws[1], 1):
            ws.column_dimensions[get_column_letter(i)].width = 63 if cell.value == "跟进建议" else 23
            cell.font = Font(name="Microsoft YaHei", bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="315FDE")
            cell.alignment = Alignment(vertical="center", horizontal="center")
    result = BytesIO()
    wb.save(result)
    return result.getvalue()
