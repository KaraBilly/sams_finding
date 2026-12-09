"""命令行入口的测试：参数解析、各子命令的流程与退出码。识别与网络均使用假对象。"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from xhs_price.cli import build_parser
from xhs_price.commands import _collect_images, print_json_results, run_analyze, run_notify_feishu, run_note
from xhs_price.feishu_notifier import FeishuError
from xhs_price.models import PricePair, PriceResult
from xhs_price.xhs_client import DownloadedImage, Note, NoteImage, XhsError


def _result(index: int, name: str | None = "商品", *pairs, collage: bool = False, error=None) -> PriceResult:
    return PriceResult(
        image=f"images/{index:03d}.webp",
        index=index,
        pairs=[PricePair(*pair) for pair in pairs],
        product_name=name,
        collage=collage,
        error=error,
        elapsed=0.5,
    )


def _run(argv: list[str]) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    args = build_parser().parse_args(argv)
    handler = {
        "analyze": run_analyze,
        "note": run_note,
        "notify-feishu": run_notify_feishu,
    }[args.command]
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = handler(args)
    return code, stdout.getvalue(), stderr.getvalue()


class ParserTest(unittest.TestCase):
    def test_analyze(self):
        args = build_parser().parse_args(["analyze", "a.webp", "b.jpg", "--print-json"])
        self.assertEqual(args.command, "analyze")
        self.assertEqual(args.images, ["a.webp", "b.jpg"])
        self.assertTrue(args.print_json)
        self.assertFalse(args.skip_analysis)

    def test_note_requires_feed_id_and_token(self):
        args = build_parser().parse_args(["note", "--feed-id", "f", "--xsec-token", "t"])
        self.assertEqual((args.feed_id, args.xsec_token), ("f", "t"))
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                build_parser().parse_args(["note"])

    def test_notify_feishu_defaults_title(self):
        args = build_parser().parse_args(["notify-feishu", "images"])
        self.assertEqual(args.title, "山姆特价汇总")
        self.assertEqual(args.images, ["images"])


class CollectImagesTest(unittest.TestCase):
    def test_expands_directories_and_skips_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a").mkdir()
            (root / "a" / "002.jpg").write_bytes(b"")
            (root / "a" / "001.webp").write_bytes(b"")
            (root / "a" / "notes.txt").write_text("x")
            (root / "b.png").write_bytes(b"")
            stderr = io.StringIO()

            with redirect_stderr(stderr):
                paths = _collect_images([str(root / "a"), str(root / "b.png"), str(root / "missing.webp")])

        self.assertEqual([p.name for p in paths], ["001.webp", "002.jpg", "b.png"])
        self.assertIn("missing.webp", stderr.getvalue())


class AnalyzeCommandTest(unittest.TestCase):
    def test_analyze_prints_report_and_json(self):
        results = [_result(1, "商品甲", (100, 80)), _result(2, None, collage=True)]
        with patch("xhs_price.commands.ProductAnalyzer") as analyzer:
            analyzer.return_value.available = True
            analyzer.return_value.searcher.available = True
            analyzer.return_value.analyze_many.return_value = results
            code, stdout, stderr = _run(["analyze", "images", "--print-json"])

        self.assertEqual(code, 0)
        self.assertIn("商品甲", stdout)
        self.assertIn("识别到价格：1/1 张", stdout)
        self.assertEqual(json.loads(stdout.split("JSON 输出：\n", 1)[1])[0]["product_name"], "商品甲")
        self.assertEqual(len(json.loads(stdout.split("JSON 输出：\n", 1)[1])), 1)  # 合集图不输出

    def test_analyze_without_images_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            empty = Path(directory) / "empty"
            empty.mkdir()
            code, _, stderr = _run(["analyze", str(empty)])
        self.assertEqual(code, 1)
        self.assertIn("找不到图片", stderr)


class NoteCommandTest(unittest.TestCase):
    def _note(self) -> Note:
        image = NoteImage(index=1, url="https://example.com/001.webp")
        return Note(title="特价笔记", desc="", author="", images=[image])

    def test_note_downloads_then_analyzes(self):
        downloaded = [DownloadedImage(image=self._note().images[0], path=Path("images/001.webp"))]
        results = [_result(1, "商品甲", (100, 80))]
        with (
            patch("xhs_price.commands.XhsClient") as client,
            patch("xhs_price.commands.download_images", return_value=downloaded) as download,
            patch("xhs_price.commands.ProductAnalyzer") as analyzer,
        ):
            client.return_value.fetch_note.return_value = self._note()
            analyzer.return_value.available = True
            analyzer.return_value.searcher.available = True
            analyzer.return_value.analyze_many.return_value = results
            code, stdout, _ = _run(["note", "--feed-id", "f", "--xsec-token", "t"])

        self.assertEqual(code, 0)
        client.return_value.fetch_note.assert_called_once_with("f", "t")
        download.assert_called_once_with(self._note().images, "images")
        self.assertIn("特价笔记", stdout)
        self.assertIn("商品甲", stdout)

    def test_note_skip_analysis_only_downloads(self):
        downloaded = [DownloadedImage(image=self._note().images[0], path=Path("images/001.webp"))]
        with (
            patch("xhs_price.commands.XhsClient") as client,
            patch("xhs_price.commands.download_images", return_value=downloaded),
            patch("xhs_price.commands.ProductAnalyzer") as analyzer,
        ):
            client.return_value.fetch_note.return_value = self._note()
            code, stdout, _ = _run(["note", "--feed-id", "f", "--xsec-token", "t", "--skip-analysis"])

        self.assertEqual(code, 0)
        analyzer.assert_not_called()
        self.assertIn("图片下载完成：1 张", stdout)

    def test_note_reports_mcp_errors(self):
        with patch("xhs_price.commands.XhsClient") as client:
            client.return_value.fetch_note.side_effect = XhsError("无法连接 xiaohongshu-mcp")
            code, _, stderr = _run(["note", "--feed-id", "f", "--xsec-token", "t"])

        self.assertEqual(code, 1)
        self.assertIn("无法连接 xiaohongshu-mcp", stderr)


class NotifyFeishuCommandTest(unittest.TestCase):
    def test_notify_sends_summary_and_returns_zero(self):
        results = [_result(1, None, collage=True), _result(2, "商品甲", (100, 80))]
        with (
            patch("xhs_price.commands.ProductAnalyzer") as analyzer,
            patch("xhs_price.commands.FeishuNotifier") as notifier,
        ):
            analyzer.return_value.available = True
            analyzer.return_value.searcher.available = True
            analyzer.return_value.analyze_many.return_value = results
            notifier.from_env.return_value.notify.return_value = True
            code, stdout, _ = _run(["notify-feishu", "images", "--title", "今日特价"])

        self.assertEqual(code, 0)
        entries = notifier.from_env.return_value.notify.call_args.args
        self.assertEqual(entries[0], "今日特价")
        self.assertEqual(entries[1], [results[1]])  # 合集图只当封面，不进明细
        self.assertEqual(entries[2], "images/001.webp")
        self.assertIn("成功发送 1 条汇总消息", stdout)

    def test_notify_without_complete_pairs_fails(self):
        with patch("xhs_price.commands.ProductAnalyzer") as analyzer:
            analyzer.return_value.available = True
            analyzer.return_value.searcher.available = True
            analyzer.return_value.analyze_many.return_value = [_result(1, "商品", (100, None))]
            code, _, stderr = _run(["notify-feishu", "images"])

        self.assertEqual(code, 1)
        self.assertIn("没有完整价格对", stderr)

    def test_notify_reports_missing_feishu_config(self):
        with (
            patch("xhs_price.commands.ProductAnalyzer") as analyzer,
            patch("xhs_price.commands.FeishuNotifier") as notifier,
        ):
            analyzer.return_value.available = True
            analyzer.return_value.searcher.available = True
            analyzer.return_value.analyze_many.return_value = [_result(1, "商品", (100, 80))]
            notifier.from_env.side_effect = FeishuError("缺少环境变量：FEISHU_APP_ID")
            code, _, stderr = _run(["notify-feishu", "images"])

        self.assertEqual(code, 1)
        self.assertIn("FEISHU_APP_ID", stderr)


if __name__ == "__main__":
    unittest.main()
