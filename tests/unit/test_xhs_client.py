"""sams/xhs_client.py：xiaohongshu-mcp HTTP 客户端。"""

import pytest

from sams import xhs_client
from sams.utils import fmt_ts


@pytest.fixture
def fake_http(monkeypatch):
    """替换 http_json；responses 为按顺序返回的响应（或异常），空列表表示一直返回 {}。"""
    state = {"responses": [], "calls": [], "sleeps": []}

    def fake_http_json(method, url, body=None, timeout=120):
        state["calls"].append({"method": method, "url": url, "body": body, "timeout": timeout})
        if state["responses"]:
            result = state["responses"].pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        return {}

    monkeypatch.setattr(xhs_client, "http_json", fake_http_json)
    monkeypatch.setattr(xhs_client.time, "sleep", lambda seconds: state["sleeps"].append(seconds))
    return state


def note(title="标题", desc="正文", ts_ms=1_763_000_000_000, images=("u1",)):
    return {
        "title": title,
        "desc": desc,
        "time": ts_ms,
        "user": {"nickname": "山姆特价"},
        "imageList": [{"urlDefault": url} for url in images],
    }


def test_login_status_gets_base_url(monkeypatch, fake_http):
    monkeypatch.setattr(xhs_client, "XHS_MCP_BASE", "http://127.0.0.1:18060")
    fake_http["responses"] = [{"success": True, "data": {"is_logged_in": True}}]

    assert xhs_client.login_status() == {"success": True, "data": {"is_logged_in": True}}
    assert fake_http["calls"][0]["method"] == "GET"
    assert fake_http["calls"][0]["url"] == "http://127.0.0.1:18060/api/v1/login/status"


def test_request_retries_once_after_failure(fake_http):
    fake_http["responses"] = [RuntimeError("浏览器启动中"), {"success": True}]

    assert xhs_client._request("GET", "/x") == {"success": True}
    assert len(fake_http["calls"]) == 2
    assert fake_http["sleeps"] == [3]


def test_request_raises_last_error_after_retries(fake_http):
    fake_http["responses"] = [RuntimeError("第一次"), RuntimeError("第二次")]

    with pytest.raises(RuntimeError, match="第二次"):
        xhs_client._request("GET", "/x", retries=1)
    assert len(fake_http["calls"]) == 2


def test_search_sends_keyword_and_filters(fake_http):
    fake_http["responses"] = [{"success": True, "data": {"feeds": [{"id": "f1"}]}}]

    assert xhs_client.search("山姆特价", "综合") == [{"id": "f1"}]
    assert fake_http["calls"][0]["method"] == "POST"
    assert fake_http["calls"][0]["url"].endswith("/api/v1/feeds/search")
    assert fake_http["calls"][0]["body"] == {"keyword": "山姆特价", "filters": {"sort_by": "综合"}}


def test_search_without_sort_omits_filters(fake_http):
    fake_http["responses"] = [{"success": True, "data": {"feeds": []}}]

    assert xhs_client.search("山姆特价") == []
    assert fake_http["calls"][0]["body"] == {"keyword": "山姆特价"}


@pytest.mark.parametrize("response", [
    {"success": False, "data": {"feeds": [{"id": "f1"}]}},
    {"success": True, "data": None},
])
def test_search_returns_empty_when_unsuccessful(fake_http, response):
    fake_http["responses"] = [response]

    assert xhs_client.search("山姆特价") == []


def test_profile_returns_user_and_feeds(fake_http):
    fake_http["responses"] = [{"success": True, "data": {"data": {
        "userBasicInfo": {"redId": "r1", "nickname": "山姆"},
        "feeds": [{"id": "f1"}],
    }}}]

    info, feeds = xhs_client.profile("u1", "tk")

    assert info == {"redId": "r1", "nickname": "山姆"}
    assert feeds == [{"id": "f1"}]
    assert fake_http["calls"][0]["body"] == {"user_id": "u1", "xsec_token": "tk", "tab": "note"}


def test_profile_returns_empty_when_unsuccessful(fake_http):
    fake_http["responses"] = [{"success": False}]

    assert xhs_client.profile("u1", "tk") == ({}, [])


def test_detail_returns_note(fake_http):
    fake_http["responses"] = [{"success": True, "data": {"data": {"note": note()}}}]

    assert xhs_client.detail("f1", "tk")["title"] == "标题"
    assert fake_http["calls"][0]["body"] == {"feed_id": "f1", "xsec_token": "tk"}


@pytest.mark.parametrize("response", [
    {"success": False},
    {"success": True, "data": {"data": {}}},
])
def test_detail_returns_none_when_missing(fake_http, response):
    fake_http["responses"] = [response]

    assert xhs_client.detail("f1", "tk") is None


def test_resolve_uses_configured_user_when_red_id_matches(monkeypatch):
    monkeypatch.setattr(xhs_client, "profile", lambda user_id, token, tab: (
        {"redId": "r1", "nickname": "山姆"}, [{"id": "f1"}]))
    monkeypatch.setattr(xhs_client, "search", lambda *a, **k: pytest.fail("匹配时不应再搜索"))

    assert xhs_client.resolve("r1", "u1", "tk") == {
        "red_id": "r1", "user_id": "u1", "nickname": "山姆", "feeds": [{"id": "f1"}],
    }


def test_resolve_falls_back_to_search(monkeypatch):
    profiles = []

    def fake_profile(user_id, token, tab):
        profiles.append((user_id, token, tab))
        if token == "tk":  # 配置里的 token 已失效，返回的是别的账号
            return {"redId": "someone-else", "nickname": "别人"}, []
        return {"redId": "r1", "nickname": "山姆"}, [{"id": "f9"}]

    monkeypatch.setattr(xhs_client, "profile", fake_profile)
    monkeypatch.setattr(xhs_client, "search", lambda red_id: [
        {"noteCard": {"user": {}}},                                   # 没有 userId，跳过
        {"noteCard": {"user": {"userId": "other"}}, "xsecToken": "t0"},  # 与配置的 user_id 不符
        {"noteCard": {"user": {"userId": "u1"}}, "xsecToken": "t1"},
    ])

    assert xhs_client.resolve("r1", "u1", "tk") == {
        "red_id": "r1", "user_id": "u1", "nickname": "山姆", "feeds": [{"id": "f9"}],
    }
    assert profiles == [("u1", "tk", "note"), ("u1", "t1", "note")]


def test_resolve_without_configured_user_takes_first_hit(monkeypatch):
    monkeypatch.setattr(xhs_client, "profile", lambda user_id, token, tab: (
        {"redId": "r1", "nickname": "山姆"}, []))
    monkeypatch.setattr(xhs_client, "search", lambda red_id: [
        {"noteCard": {"user": {"userId": "u9"}}, "xsecToken": "t9"},
    ])

    result = xhs_client.resolve("r1")

    assert result["user_id"] == "u9"


def test_resolve_raises_when_account_not_found(monkeypatch):
    monkeypatch.setattr(xhs_client, "profile", lambda user_id, token, tab: ({}, []))
    monkeypatch.setattr(xhs_client, "search", lambda red_id: [
        {"noteCard": {"user": {"userId": "other"}}},
    ])

    with pytest.raises(RuntimeError, match="未定位到账号 r1"):
        xhs_client.resolve("r1", "u1", "tk")


def test_collect_filters_by_window_and_normalizes_notes(monkeypatch):
    notes = {
        "f1": note(title="新帖", desc="正文", ts_ms=1_763_000_000_000, images=("u1", "u2")),
        "f2": note(title="旧帖", ts_ms=1_762_000_000_000),
        "f3": None,
        "f4": note(title="无图", images=()),
    }
    monkeypatch.setattr(xhs_client, "detail", lambda feed_id, token: notes[feed_id])
    sleeps = []
    monkeypatch.setattr(xhs_client.time, "sleep", lambda seconds: sleeps.append(seconds))

    now = 1_763_000_000
    found = xhs_client.collect(
        [{"id": "f1", "token": "tk1", "title": "列表标题"},
         {"id": "f2", "token": "tk2"},
         {"id": "f3", "token": "tk3"},
         {"id": "f4", "token": "tk4", "title": "兜底标题"}],
        days=1, now=now,
    )

    assert [rec["id"] for rec in found] == ["f1", "f4"]
    assert found[0] == {
        "id": "f1", "token": "tk1", "title": "新帖", "desc": "正文",
        "time": fmt_ts(1_763_000_000, "%Y-%m-%d %H:%M"), "ts": 1_763_000_000,
        "user": "山姆特价", "imgs": ["u1", "u2"],
    }
    assert found[1]["title"] == "无图"  # 详情有标题则用详情
    assert found[1]["imgs"] == []
    assert sleeps == [0.3, 0.3]  # 只在成功取到详情后停顿


def test_collect_falls_back_to_list_title_and_respects_max_detail(monkeypatch):
    monkeypatch.setattr(xhs_client, "detail", lambda feed_id, token: note(title="", ts_ms=1_763_000_000_000))
    monkeypatch.setattr(xhs_client.time, "sleep", lambda seconds: None)
    recs = [{"id": f"f{index}", "token": "", "title": f"列表{index}"} for index in range(5)]

    found = xhs_client.collect(recs, days=1, now=1_763_000_000, max_detail=2)

    assert [rec["title"] for rec in found] == ["列表0", "列表1"]


def test_collect_uses_days_to_compute_cutoff(monkeypatch):
    monkeypatch.setattr(xhs_client, "detail", lambda feed_id, token: note(ts_ms=1_763_000_000_000))
    monkeypatch.setattr(xhs_client.time, "sleep", lambda seconds: None)

    # 3 天窗口：cutoff = now - 3 天，帖子刚好在窗口内
    assert len(xhs_client.collect([{"id": "f1"}], days=3, now=1_763_000_000 + 2 * 86400)) == 1
    # 1 天窗口：同一帖子已出窗口
    assert xhs_client.collect([{"id": "f1"}], days=1, now=1_763_000_000 + 2 * 86400) == []
