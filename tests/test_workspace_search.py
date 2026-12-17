"""资料查找索引（workspace_search）：归一化、排序、过期重建、概览与真实目录上的命中率评测。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[1]
import workspace_search as W

ROOT = Path(_ROOT)
EVAL = ROOT / "tests" / "fixtures" / "资料搜索评测.json"


def material(title, type_="习题", **extra):
    return {"id": title, "title": title, "type": type_, "path": f"教学资料/备课/{title}.docx", "folder": "备课", "shelf": "全品学练考",
            "book": "必修第一册", "preview": "pdf", **extra}


class TestNormalization(unittest.TestCase):
    def test_numbers_and_units(self):
        self.assertEqual(W.norm("滚动习题（三）"), "滚动习题( 3 )")
        self.assertEqual(W.norm("第三章 测评卷"), "第3章 测评卷")
        self.assertEqual(W.norm("滚动习题(十二)"), "滚动习题( 12 )")
        self.assertEqual(W.cn_value("二十一"), 21)
        for word in ("三角函数", "一元二次不等式", "统一", "唯一", "一数数学"):      # 词里的数字不转
            self.assertEqual(W.norm(word), word)
        self.assertEqual(W.number_key("02"), "2")
        self.assertEqual(W.numbers("滚动习题 3 范围2.1~2.3"), ({"3", "2.1", "2.3"}, {"2"}))

    def test_parse_query(self):
        self.assertEqual(W.parse_query("滚动3"), (["滚动"], {"3"}, False))
        self.assertEqual(W.parse_query("第三章的测评卷"), (["第3章", "测评卷"], set(), False))
        self.assertEqual(W.parse_query("周考02 答案")[1:], ({"2"}, True))
        self.assertEqual(W.parse_query("有没有那份 正切 导学案")[0], ["正切", "导学案"])


class TestSearch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "工作台").mkdir()
        (self.root / "工作区.json").write_text(json.dumps({"question_bank": {"index": "题库/必修1/index.json"}}), encoding="utf-8")
        items = [material("滚动习题(三) [范围2.1~2.3] 【正文】练习册"), material("滚动习题(三) [范围2.1~2.3] 【答案】练习册", answer=True),
                 material("滚动习题(四) [范围3.1~3.2] 【正文】练习册", chapter=3), material("滚动习题(一) [范围1.1~1.3] 【正文】练习册"),
                 material("08-滚动习题（三） 范围2.1～2.3", "课件"), material("单元素养测评卷(三)[第三章] 【正文】测评卷", "试卷", chapter=3),
                 material("5.4.3 正切函数的性质与图象 【正文】导学案", "学案", chapter=5), material("三角函数的概念 【正文】导学案", "学案", chapter=5),
                 material("周考02", "试卷")]
        self.write_catalog(items)
        paper = self.root / "考试" / "周考02" / "试卷.json"
        paper.parent.mkdir(parents=True)
        paper.write_text(json.dumps({"exam": "周考02", "scope": ["1.1", "2.3"], "items": [{}] * 20, "full_total": 100}), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def write_catalog(self, items):
        (self.root / "工作台" / "catalog.json").write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")

    def titles(self, query, **kw):
        return [r["title"] for r in W.search(self.root, query, kinds=["资料"], **kw)["资料"]]

    def test_short_names_and_numbers(self):
        self.assertIn("滚动习题(三) [范围2.1~2.3] 【正文】练习册", self.titles("滚动3")[:2])
        self.assertTrue(all("3" in W.norm(t) for t in self.titles("滚动3")))                  # (四)、(一) 不混进来
        self.assertIn("答案", self.titles("滚动习题三 答案")[0])
        self.assertNotIn("答案", self.titles("滚动习题三")[0])                                  # 没问答案时正文在前
        self.assertEqual(self.titles("第三章 测评卷")[0], "单元素养测评卷(三)[第三章] 【正文】测评卷")
        self.assertEqual(self.titles("单元卷3")[0], "单元素养测评卷(三)[第三章] 【正文】测评卷")    # 别名
        self.assertEqual(self.titles("正切 学案")[0], "5.4.3 正切函数的性质与图象 【正文】导学案")
        self.assertEqual(self.titles("滚动 ppt"), ["08-滚动习题（三） 范围2.1～2.3"])
        self.assertEqual(self.titles("滚动", type="课件"), ["08-滚动习题（三） 范围2.1～2.3"])

    def test_exam_and_groups(self):
        result = W.search(self.root, "周考2")
        self.assertEqual(result["考次"][0]["exam"], "周考02")
        self.assertEqual(result["考次"][0]["items"], 20)
        self.assertEqual(result["资料"][0]["title"], "周考02")
        self.assertEqual(result["题组"], [])                                                   # 没有 qb 时题组为空
        self.assertFalse(result["stale"])

    def test_nothing_found_and_empty_query(self):
        result = W.search(self.root, "椭圆 二级结论")
        self.assertEqual((result["资料"], result["资料_total"]), ([], 0))
        with self.assertRaises(ValueError):
            W.search(self.root, "  的 ")

    def test_rebuilds_when_catalog_changes(self):
        self.assertEqual(self.titles("对勾函数"), [])
        time.sleep(0.02)
        self.write_catalog([material("拓展微课(一) 对勾函数的图象与性质 【正文】练习册")])
        later = time.time() + 1
        os.utime(self.root / "工作台" / "catalog.json", (later, later))
        self.assertEqual(self.titles("对勾函数"), ["拓展微课(一) 对勾函数的图象与性质 【正文】练习册"])

    def test_overview(self):
        data = W.overview(self.root)
        self.assertEqual(data["counts"], {"资料": 9, "题组": 0, "考次": 1})
        self.assertIn({"name": "滚动习题", "numbers": [1, 3, 4]}, data["系列"])
        self.assertEqual(data["资料"]["by_type"]["习题"], 4)

    def test_cross_chapter_source_group_can_be_found_without_changing_its_id(self):
        lessons = [{"file_id": "gz", "title": "工作站导入题组", "part": "工作站", "chapter": None,
                    "chapters": [3, 4], "section": None, "sections": ["3.2", "4.2"], "lesson": None, "count": 2}]
        with patch.object(W, "_qb_lessons", return_value=lessons):
            W.build_search(self.root)
        result = W.search(self.root, "工作站 第三章", kinds=["题组"], chapter=3)
        self.assertEqual([row["set"] for row in result["题组"]], ["gz"])
        self.assertEqual(result["题组"][0]["chapters"], [3, 4])
        self.assertNotIn("chapter", result["题组"][0])
        self.assertEqual(W.search(self.root, "工作站", kinds=["题组"], chapter=2)["题组"], [])

    def test_cross_chapter_material_is_found_for_each_chapter_it_covers(self):
        stage = "阶段素养测评卷[第一章~第三章] 【正文】测评卷"
        self.write_catalog([material(stage, "试卷", chapters=[1, 2, 3]), material("单元素养测评卷(四)[第四章] 【正文】测评卷", "试卷", chapter=4)])
        W.build_search(self.root)
        self.assertEqual(self.titles("第二章"), [stage])                           # 只写章也能从所跨各章找到
        self.assertEqual(self.titles("测评卷", chapter=3), [stage])
        self.assertNotIn(stage, self.titles("测评卷", chapter=4))
        row = W.search(self.root, "阶段测评卷", kinds=["资料"])["资料"][0]
        self.assertEqual(row["chapters"], [1, 2, 3])
        self.assertNotIn("chapter", row)

    def test_deletion_invalidates_search_even_with_an_old_catalog(self):
        title = "周考02"
        self.assertIn(title, self.titles("周考02"))
        deleted = self.root / "资料删除记录.json"
        deleted.write_text(json.dumps({"version": 1, "items": [{"path": material(title)["path"], "title": title}]}), encoding="utf-8")
        future = time.time() + 1
        os.utime(deleted, (future, future))
        self.assertNotIn(title, self.titles("周考02"))
        deleted.write_text('{"version":1,"items":[]}', encoding="utf-8")
        os.utime(deleted, (future + 1, future + 1))
        self.assertIn(title, self.titles("周考02"))
        deleted.write_text('{"items":false}', encoding="utf-8")
        with self.assertRaises(ValueError):
            W.build_search(self.root)

    def test_deleted_questions_are_excluded_from_stale_snapshot_counts(self):
        directory = self.root / "工作台/题库"
        directory.mkdir()
        (directory / "目录.json").write_text('{"shelves":[{"file":"一.json"}]}', encoding="utf-8")
        (directory / "一.json").write_text(json.dumps({"items": [
            {"id": "by-demo-q01", "usable": True}, {"id": "by-demo-q02", "usable": True}]}), encoding="utf-8")
        state = self.root / "题库/必修1/删除记录.json"
        state.parent.mkdir(parents=True)
        state.write_text('{"schema_version":1,"items":{"by-demo-q01":{}}}', encoding="utf-8")
        _, usable = W._bank_originals(self.root, [{"file_id": "by-demo"}])
        self.assertEqual(usable["by-demo"], 1)
        self.assertIn(state, W.sources(self.root))

    def test_bank_index_contract_and_snapshot_file_id_override_legacy_prefix(self):
        directory = self.root / "工作台/题库"
        directory.mkdir()
        (directory / "目录.json").write_text('{"shelves":[{"file":"一.json"}]}', encoding="utf-8")
        (directory / "一.json").write_text(json.dumps({"items": [
            {"id": "by-demo-q01", "file_id": "other", "usable": True, "original": "原件.docx"},
            {"id": "by-demo-q02", "usable": True},
            {"id": "by-demo-q03", "file_id": "other", "usable": True}]}), encoding="utf-8")
        bank = self.root / "题库/自定义册"
        bank.mkdir(parents=True)
        index = bank / "目录.json"
        index.write_text('{"items":[]}', encoding="utf-8")
        state = bank / "删除记录.json"
        state.write_text('{"schema_version":1,"items":{"by-demo-q03":{}}}', encoding="utf-8")
        (self.root / "工作区.json").write_text(json.dumps({"question_bank": {"index": "题库/自定义册/目录.json"}}), encoding="utf-8")
        originals, usable = W._bank_originals(self.root, [{"file_id": "by-demo"}, {"file_id": "other"}])
        self.assertEqual(dict(usable), {"other": 1, "by-demo": 1})
        self.assertEqual(originals['other'], {'教学资料/原件.docx'})
        self.assertTrue({index, state, self.root / "工作区.json"} <= set(W.sources(self.root)))
        before = W._deletion_revision(self.root)
        state.write_text('{"schema_version":1,"items":{}}', encoding="utf-8")
        self.assertNotEqual(before, W._deletion_revision(self.root))

    def test_search_build_rejects_a_concurrent_deletion(self):
        self.assertIn("周考02", self.titles("周考02"))
        before = (self.root / "工作台/search.sqlite").read_bytes()
        documents = W._documents(self.root)

        def concurrent_delete(root):
            (root / "资料删除记录.json").write_text(json.dumps({"version": 1, "items": [{"path": material("周考02")["path"]}]}), encoding="utf-8")
            return documents

        with patch.object(W, "_documents", side_effect=concurrent_delete), self.assertRaises(ValueError):
            W.build_search(self.root)
        self.assertEqual((self.root / "工作台/search.sqlite").read_bytes(), before)
        self.assertNotIn("周考02", self.titles("周考02"))

    def test_cli_prints_one_json_line(self):
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        out = subprocess.run([sys.executable, str(ROOT / "workspace.py"), "search", "--help"], capture_output=True, env=env, check=True)
        self.assertIn("--overview", out.stdout.decode("utf-8"))


