"""WorkSummaryService 单元测试

直接调 Service, 走临时库。覆盖: 日报（空记录 / 三段格式 / 退库不写毛重净用量 /
默认今天）与周报（按日排序 / 三段格式 / 空周 / 非法周）。
夹具日期按 ISO 周推算, 保证周一的周一和周二落在同一周。
"""
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app  # noqa: F401  确保应用工厂可导入
from config import Config
from database import init_db, get_db_connection
from services.work_summary_service import WorkSummaryService

# 以 2099-12-05 所在 ISO 周的周一/周二为夹具日期
_MONDAY = datetime(2099, 12, 5) - timedelta(days=datetime(2099, 12, 5).weekday())
DAY = _MONDAY.strftime('%Y-%m-%d')                            # 周一
DAY2 = (_MONDAY + timedelta(days=1)).strftime('%Y-%m-%d')     # 周二
SUNDAY = (_MONDAY + timedelta(days=6)).strftime('%Y-%m-%d')
WEEK = _MONDAY.strftime('%G-W%V')
EMPTY_DAY = '2099-11-01'
EMPTY_WEEK = '2099-W40'

HEAD = '今日工作小结:\n1、仓库日常温湿度检查,室温正常,冷藏柜正常。'


class TestWorkSummaryService(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.old_db_path = Config.DATABASE_PATH
        cls.tmp_dir = tempfile.mkdtemp()
        Config.DATABASE_PATH = os.path.join(cls.tmp_dir, 'test_work_summary.db')
        init_db()

        cls.suffix = str(int(time.time() * 1000) % 1000000)
        cls.supplier = f'测试供应商{cls.suffix}'
        with get_db_connection() as conn:
            c = conn.cursor()
            c.execute(
                "INSERT INTO material (code, name, unit, manufacturer, spec) VALUES (?, ?, ?, ?, ?)",
                (f'WS{cls.suffix}', '铜丝', 'g', '华冶', '0.1mm')
            )
            cls.material_id = c.lastrowid
            c.execute("INSERT INTO supplier (name) VALUES (?)", (cls.supplier,))
            cls.supplier_id = c.lastrowid

            # 入库单 (周一)
            c.execute(
                "INSERT INTO in_order (order_no, supplier_id, status, receiver, receiver_date)"
                " VALUES (?, ?, 'approved', '王五', ?)", (f'RK-WS{cls.suffix}', cls.supplier_id, DAY)
            )
            c.execute(
                "INSERT INTO in_order_item (order_id, material_id, batch_no, quantity)"
                " VALUES (?, ?, 'B1', 100)", (c.lastrowid, cls.material_id)
            )

            # 出库单 (周一)
            c.execute(
                "INSERT INTO out_order (order_no, status, department, receiver, purpose, receiver_date)"
                " VALUES (?, 'approved', '工程部', '张三', '生产', ?)", (f'CK-WS{cls.suffix}', DAY)
            )
            c.execute(
                "INSERT INTO out_order_item (order_id, material_id, batch_no, actual_quantity)"
                " VALUES (?, ?, 'B1', 3)", (c.lastrowid, cls.material_id)
            )
            cls.out_item_id = c.lastrowid

            # 出库单 (周二, 验证周报按日排序)
            c.execute(
                "INSERT INTO out_order (order_no, status, department, receiver, purpose, receiver_date)"
                " VALUES (?, 'approved', '生产部', '李四', '生产', ?)", (f'CK2-WS{cls.suffix}', DAY2)
            )
            c.execute(
                "INSERT INTO out_order_item (order_id, material_id, batch_no, actual_quantity)"
                " VALUES (?, ?, 'B1', 2)", (c.lastrowid, cls.material_id)
            )

            # 退库单 (周一)
            c.execute(
                "INSERT INTO return_order (order_no, status, receiver, receiver_date)"
                " VALUES (?, 'approved', '李四', ?)", (f'TK-WS{cls.suffix}', DAY)
            )
            c.execute(
                "INSERT INTO return_order_item"
                " (return_order_id, out_order_item_id, material_id, batch_no, quantity,"
                "  return_gross_weight, actual_net_weight)"
                " VALUES (?, ?, ?, 'B1', 2, 9.9, 7.7)",
                (c.lastrowid, cls.out_item_id, cls.material_id)
            )
            conn.commit()

    @classmethod
    def tearDownClass(cls):
        Config.DATABASE_PATH = cls.old_db_path
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    # --- 日报 ---

    def test_empty_day_only_fixed_lines(self):
        """无任何记录: 只保留标题和温湿度检查, 三段全部跳过"""
        result = WorkSummaryService.get_daily_summary(EMPTY_DAY)
        self.assertEqual(result['date'], EMPTY_DAY)
        self.assertEqual(result['content'], HEAD)

    def test_full_template(self):
        """三段齐全时的完整格式"""
        expected = '\n'.join([
            HEAD,
            '2、出库:',
            '2.1 工程部张三领用了华冶品牌铜丝，规格0.1mm，数量3g，用于生产。',
            '3、入库：',
            f'3.1 王五入库华冶品牌铜丝，规格0.1mm，数量100g，供应商为{self.supplier}。',
            '4、退库：',
            '4.1 李四退库华冶品牌铜丝。',
        ])
        self.assertEqual(WorkSummaryService.get_daily_summary(DAY)['content'], expected)

    def test_return_line_has_no_weights(self):
        """退库行不写退回毛重、实际净用量"""
        content = WorkSummaryService.get_daily_summary(DAY)['content']
        self.assertNotIn('毛重', content)
        self.assertNotIn('净用量', content)
        self.assertNotIn('9.9', content)
        self.assertNotIn('7.7', content)

    def test_default_day_is_today(self):
        """不传日期时取今天"""
        result = WorkSummaryService.get_daily_summary()
        self.assertRegex(result['date'], r'^\d{4}-\d{2}-\d{2}$')

    # --- 周报 ---

    def test_weekly_format_and_day_order(self):
        """三段格式 + 同一周内按日期升序"""
        expected = '\n'.join([
            f'工作周报:{DAY} ~ {SUNDAY}',
            '一、入库：',
            f'1、{DAY} 王五入库华冶品牌铜丝,规格0.1mm，数量100g。',
            '二、出库:',
            f'1、{DAY}工程部张三领用华冶品牌铜丝，规格0.1mm，数量3g。',
            f'2、{DAY2}生产部李四领用华冶品牌铜丝，规格0.1mm，数量2g。',
            '三、退库：',
            f'1、{DAY}李四退库华冶品牌铜丝,规格0.1mm，数量2g。',
        ])
        result = WorkSummaryService.get_weekly_summary(WEEK)
        self.assertEqual(result['week'], WEEK)
        self.assertEqual(result['start'], DAY)
        self.assertEqual(result['end'], SUNDAY)
        self.assertEqual(result['content'], expected)

    def test_weekly_empty_week_only_header(self):
        """空周只留标题行"""
        result = WorkSummaryService.get_weekly_summary(EMPTY_WEEK)
        self.assertEqual(result['content'], f"工作周报:{result['start']} ~ {result['end']}")

    def test_weekly_invalid_week_raises(self):
        with self.assertRaises(ValueError):
            WorkSummaryService.get_weekly_summary('2099-12')

    def test_weekly_default_is_current_week(self):
        """不传周时取本周"""
        result = WorkSummaryService.get_weekly_summary()
        self.assertRegex(result['week'], r'^\d{4}-W\d{2}$')


if __name__ == '__main__':
    unittest.main()
