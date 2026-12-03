import logging
from datetime import datetime, timedelta

from database import get_db_connection

logger = logging.getLogger(__name__)

# 出库 / 入库 / 退库 三段, 按 receiver_date 区间取数 (日报传同一天)
# 无记录时整段跳过但不改序号
_OUT_SQL = """
    SELECT o.receiver_date AS day, o.department, o.receiver, o.purpose,
           i.actual_quantity AS qty,
           m.manufacturer, m.name AS material_name, m.spec, m.unit
    FROM out_order_item i
    JOIN out_order o ON i.order_id = o.id
    JOIN material m ON i.material_id = m.id
    WHERE o.status IN ('approved', 'completed') AND o.receiver_date BETWEEN ? AND ?
    ORDER BY o.receiver_date, o.id, i.id
"""

_IN_SQL = """
    SELECT o.receiver_date AS day, o.receiver, COALESCE(s.name, '') AS supplier,
           i.quantity AS qty,
           m.manufacturer, m.name AS material_name, m.spec, m.unit
    FROM in_order_item i
    JOIN in_order o ON i.order_id = o.id
    JOIN material m ON i.material_id = m.id
    LEFT JOIN supplier s ON o.supplier_id = s.id
    WHERE o.status = 'approved' AND o.receiver_date BETWEEN ? AND ?
    ORDER BY o.receiver_date, o.id, i.id
"""

_RETURN_SQL = """
    SELECT r.receiver_date AS day, r.receiver, i.quantity AS qty,
           m.manufacturer, m.name AS material_name, m.spec, m.unit
    FROM return_order_item i
    JOIN return_order r ON i.return_order_id = r.id
    JOIN material m ON i.material_id = m.id
    WHERE r.status = 'approved' AND r.receiver_date BETWEEN ? AND ?
    ORDER BY r.receiver_date, r.id, i.id
"""


def _qty(value):
    """数量显示: 整数不带小数, 否则保留 2 位"""
    value = round(value or 0, 2)
    return str(int(value)) if value == int(value) else f'{value:g}'


def _text(value):
    return (value or '').strip()


def _qty_unit(row):
    """数量带单位, 如 200g"""
    return f"{_qty(row['qty'])}{_text(row['unit'])}"


class WorkSummaryService:
    @staticmethod
    def _rows(cursor, sql, start, end=None):
        cursor.execute(sql, (start, end or start))
        return [dict(row) for row in cursor.fetchall()]

    @staticmethod
    def get_daily_summary(day=None):
        """按日生成工作小结文本。day 为 YYYY-MM-DD, 默认今天。"""
        day = day or datetime.now().strftime('%Y-%m-%d')

        with get_db_connection() as conn:
            cursor = conn.cursor()
            outs = WorkSummaryService._rows(cursor, _OUT_SQL, day)
            ins = WorkSummaryService._rows(cursor, _IN_SQL, day)
            returns = WorkSummaryService._rows(cursor, _RETURN_SQL, day)

        lines = [
            '今日工作小结:',
            '1、仓库日常温湿度检查,室温正常,冷藏柜正常。',
        ]

        if outs:
            lines.append('2、出库:')
            for n, r in enumerate(outs, 1):
                lines.append(
                    f"2.{n} {_text(r['department'])}{_text(r['receiver'])}领用了"
                    f"{_text(r['manufacturer'])}品牌{_text(r['material_name'])}，"
                    f"规格{_text(r['spec'])}，数量{_qty_unit(r)}，用于{_text(r['purpose'])}。"
                )

        if ins:
            lines.append('3、入库：')
            for n, r in enumerate(ins, 1):
                lines.append(
                    f"3.{n} {_text(r['receiver'])}入库"
                    f"{_text(r['manufacturer'])}品牌{_text(r['material_name'])}，"
                    f"规格{_text(r['spec'])}，数量{_qty_unit(r)}，"
                    f"供应商为{_text(r['supplier'])}。"
                )

        if returns:
            lines.append('4、退库：')
            for n, r in enumerate(returns, 1):
                lines.append(
                    f"4.{n} {_text(r['receiver'])}退库"
                    f"{_text(r['manufacturer'])}品牌{_text(r['material_name'])}。"
                )

        return {'date': day, 'content': '\n'.join(lines)}

    @staticmethod
    def _week_range(week=None):
        """ISO 周 'YYYY-Www' → (周一, 周日, 归一后的周标签)。不传取本周。"""
        if week:
            try:
                monday = datetime.strptime(week + '-1', '%G-W%V-%u')
            except ValueError:
                raise ValueError('周格式不正确，应为 YYYY-Www（如 2026-W49）')
        else:
            today = datetime.now()
            day = today - timedelta(days=today.weekday())
            monday = datetime(day.year, day.month, day.day)

        sunday = monday + timedelta(days=6)
        return (monday.strftime('%Y-%m-%d'), sunday.strftime('%Y-%m-%d'),
                monday.strftime('%G-W%V'))

    @staticmethod
    def get_weekly_summary(week=None):
        """按周生成工作周报文本。week 为 ISO 周 'YYYY-Www', 默认本周。

        按日统计: 每行以日期开头, 三段各自按日期升序。
        """
        start, end, label = WorkSummaryService._week_range(week)

        with get_db_connection() as conn:
            cursor = conn.cursor()
            outs = WorkSummaryService._rows(cursor, _OUT_SQL, start, end)
            ins = WorkSummaryService._rows(cursor, _IN_SQL, start, end)
            returns = WorkSummaryService._rows(cursor, _RETURN_SQL, start, end)

        lines = [f'工作周报:{start} ~ {end}']

        if ins:
            lines.append('一、入库：')
            for n, r in enumerate(ins, 1):
                lines.append(
                    f"{n}、{r['day']} {_text(r['receiver'])}入库"
                    f"{_text(r['manufacturer'])}品牌{_text(r['material_name'])},"
                    f"规格{_text(r['spec'])}，数量{_qty_unit(r)}。"
                )

        if outs:
            lines.append('二、出库:')
            for n, r in enumerate(outs, 1):
                lines.append(
                    f"{n}、{r['day']}{_text(r['department'])}{_text(r['receiver'])}领用"
                    f"{_text(r['manufacturer'])}品牌{_text(r['material_name'])}，"
                    f"规格{_text(r['spec'])}，数量{_qty_unit(r)}。"
                )

        if returns:
            lines.append('三、退库：')
            for n, r in enumerate(returns, 1):
                lines.append(
                    f"{n}、{r['day']}{_text(r['receiver'])}退库"
                    f"{_text(r['manufacturer'])}品牌{_text(r['material_name'])},"
                    f"规格{_text(r['spec'])}，数量{_qty_unit(r)}。"
                )

        return {'week': label, 'start': start, 'end': end, 'content': '\n'.join(lines)}
