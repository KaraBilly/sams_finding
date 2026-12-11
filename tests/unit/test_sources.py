"""sams/sources.py：数据源配置、抓取、降价判定、图片下载。"""

import json
import subprocess
import urllib.error

import pytest

from sams import sources


class FakeResponse:
    def __init__(self, data=b"image-bytes", status=200):
        self._data = data
        self.status = status

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def sources_file(tmp_path, monkeypatch):
    path = tmp_path / "sources.json"
    path.write_text(json.dumps({
        "accounts": [
            {"red_id": "r1", "nickname": "山姆特价", "user_id": "u1", "xsec_token": "t1"},
            {"red_id": "r2"},
        ],
        "keywords": [
            {"keyword": "上海山姆特价", "sort": "综合", "top": 6},
            {"keyword": "山姆好价", "top": 3},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(sources, "SOURCES_FILE", path)
    return path


def test_load_sources_tags_accounts_then_keywords(sources_file):
    result = sources.load_sources()

    assert result == [
        {"tag": "A", "label": "账号 山姆特价", "kind": "account", "arg": "r1",
         "user_id": "u1", "xsec_token": "t1"},
        {"tag": "B", "label": "账号 r2", "kind": "account", "arg": "r2",
         "user_id": "", "xsec_token": ""},
        {"tag": "K1", "label": "关键词「上海山姆特价」前6篇", "kind": "keyword",
         "arg": "上海山姆特价", "sort": "综合", "top": 6},
        {"tag": "K2", "label": "关键词「山姆好价」前3篇", "kind": "keyword",
         "arg": "山姆好价", "sort": None, "top": 3},
    ]


@pytest.mark.parametrize("rec,expected", [
    ({"title": "山姆降价清单", "desc": ""}, True),
    ({"title": "", "desc": "今天特价"}, True),
    ({"title": "DISCOUNT 大促", "desc": ""}, True),
    ({"title": "原价 199", "desc": ""}, True),
    ({"title": "", "desc": "199→99"}, True),
    ({"title": "", "desc": "99块现价88"}, True),
    ({"title": "新品上市", "desc": "常规标价 99"}, False),
    ({"title": "", "desc": ""}, False),
    ({}, False),
])
def test_judge_detects_discount_signals(rec, expected):
    assert sources.judge(rec) is expected


def test_fetch_source_for_account(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr(sources, "resolve", lambda red_id, user_id, token: captured.update(
        resolve=(red_id, user_id, token)) or {"feeds": [
            {"id": "f1", "xsecToken": "tk1", "noteCard": {"displayTitle": "标题1"}},
            {"id": "f2", "noteCard": {}},
        ]})
    monkeypatch.setattr(sources, "collect", lambda recs, days, now: captured.update(
        collect=(recs, days, now)) or [{"id": "f1"}])
    monkeypatch.setattr(sources, "now_ts", lambda: 1_763_000_000)

    found = sources.fetch_source(
        {"tag": "A", "kind": "account", "arg": "r1", "user_id": "u1", "xsec_token": "t1"},
        2, tmp_path,
    )

    assert found == [{"id": "f1"}]
    assert captured["resolve"] == ("r1", "u1", "t1")
    assert captured["collect"] == (
        [{"id": "f1", "token": "tk1", "title": "标题1"}, {"id": "f2", "token": "", "title": ""}],
        2, 1_763_000_000,
    )
    assert json.loads((tmp_path / "src_A.json").read_text(encoding="utf-8")) == {
        "source": "r1", "found": [{"id": "f1"}],
    }


def test_fetch_source_for_keyword_sorts_and_truncates(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr(sources, "search", lambda keyword, sort: captured.update(
        search=(keyword, sort)) or [
        {"id": "f3", "index": 2, "noteCard": {"displayTitle": "t3"}},
        {"id": "f1", "index": 0, "noteCard": {"displayTitle": "t1"}},
        {"id": "f2", "index": 1, "noteCard": {"displayTitle": "t2"}},
        {"id": "f4", "noteCard": {"displayTitle": "t4"}},  # 无 index 排最后
    ])
    monkeypatch.setattr(sources, "collect", lambda recs, days, now: captured.update(recs=recs) or [])
    monkeypatch.setattr(sources, "now_ts", lambda: 1_763_000_000)

    sources.fetch_source(
        {"tag": "K1", "kind": "keyword", "arg": "山姆特价", "sort": "综合", "top": 2}, 1, tmp_path,
    )

    assert captured["search"] == ("山姆特价", "综合")
    assert [rec["id"] for rec in captured["recs"]] == ["f1", "f2"]


def test_download_one_converts_webp_to_jpg(monkeypatch, tmp_path):
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["headers"] = request.headers
        captured["timeout"] = timeout
        return FakeResponse(b"webp-bytes")

    def fake_run(cmd, capture_output=False, text=False):
        captured["cmd"] = cmd
        with open(cmd[-1], "wb") as handle:  # --out 是最后一个参数
            handle.write(b"jpg-bytes")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(sources.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(sources.subprocess, "run", fake_run)

    path = sources._download_one("https://img/1.webp", tmp_path / "p1_0")

    assert path == tmp_path / "p1_0.jpg"
    assert path.read_bytes() == b"jpg-bytes"
    assert not (tmp_path / "p1_0.webp").exists()
    assert captured["headers"]["Referer"] == sources.XHS_REFERER
    assert captured["timeout"] == 30
    assert captured["cmd"][:6] == ["sips", "-s", "format", "jpeg", "-s", "formatOptions"]


def test_download_one_keeps_webp_when_conversion_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(sources.urllib.request, "urlopen",
                        lambda request, timeout=None: FakeResponse(b"webp-bytes"))
    monkeypatch.setattr(sources.subprocess, "run",
                        lambda cmd, capture_output=False, text=False: subprocess.CompletedProcess(cmd, 1))

    path = sources._download_one("https://img/1.webp", tmp_path / "p1_0")

    assert path == tmp_path / "p1_0.webp"
    assert path.read_bytes() == b"webp-bytes"


def test_download_one_returns_none_on_non_200(monkeypatch, tmp_path):
    monkeypatch.setattr(sources.urllib.request, "urlopen",
                        lambda request, timeout=None: FakeResponse(b"", status=403))
    monkeypatch.setattr(sources.subprocess, "run",
                        lambda *a, **k: pytest.fail("非 200 不应转码"))

    assert sources._download_one("https://img/1.webp", tmp_path / "p1_0") is None
    assert not (tmp_path / "p1_0.webp").exists()


def test_download_one_returns_none_on_network_error(monkeypatch, tmp_path):
    def boom(request, timeout=None):
        raise urllib.error.URLError("timeout")

    monkeypatch.setattr(sources.urllib.request, "urlopen", boom)

    assert sources._download_one("https://img/1.webp", tmp_path / "p1_0") is None


def test_download_images_groups_paths_by_post(monkeypatch, tmp_path):
    monkeypatch.setattr(sources, "_download_one", lambda url, base: (
        base.with_suffix(".jpg") if url != "bad" else None
    ))
    posts = [
        {"id": "p1", "imgs": ["u1", "bad", "", "u2"]},
        {"id": "p2", "imgs": ["bad"]},
        {"id": "p3", "imgs": []},
    ]

    by_post = sources.download_images(posts, tmp_path)

    assert by_post == {"p1": [tmp_path / "imgs" / "p1_0.jpg", tmp_path / "imgs" / "p1_3.jpg"]}
    assert (tmp_path / "imgs").is_dir()
