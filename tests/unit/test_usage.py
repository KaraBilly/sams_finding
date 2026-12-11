"""sams/usage.py：JSONL 记账与本次运行总量。"""

import json
import threading


def read_entries(usage_module):
    return [json.loads(line) for line in usage_module.USAGE_LOG.read_text(encoding="utf-8").splitlines()]


def test_log_usage_appends_jsonl(usage_module):
    usage_module.log_usage({"kind": "llm", "purpose": "vision"})
    usage_module.log_usage({"kind": "llm_error", "error": "HTTP 500"})

    entries = read_entries(usage_module)
    assert [entry["kind"] for entry in entries] == ["llm", "llm_error"]
    assert entries[0]["purpose"] == "vision"


def test_log_usage_creates_parent_directory(usage_module, tmp_path):
    usage_module.USAGE_LOG = tmp_path / "nested" / "usage.jsonl"

    usage_module.log_usage({"kind": "llm"})

    assert usage_module.USAGE_LOG.exists()


def test_totals_accumulate_llm_tokens(usage_module):
    usage_module.log_usage({"kind": "llm", "prompt_tokens": 10, "completion_tokens": 5,
                            "reasoning_tokens": 3, "total_tokens": 15})
    usage_module.log_usage({"kind": "llm", "prompt_tokens": 1, "completion_tokens": 1,
                            "reasoning_tokens": 0, "total_tokens": 2})

    assert usage_module.usage_totals() == {
        "llm_calls": 2, "llm_errors": 0, "prompt_tokens": 11, "completion_tokens": 6,
        "reasoning_tokens": 3, "total_tokens": 17, "search_calls": 0,
    }


def test_totals_treat_missing_tokens_as_zero(usage_module):
    usage_module.log_usage({"kind": "llm", "prompt_tokens": None})

    totals = usage_module.usage_totals()
    assert totals["llm_calls"] == 1
    assert totals["prompt_tokens"] == 0


def test_totals_count_errors_and_searches(usage_module):
    usage_module.log_usage({"kind": "llm_error", "error": "x"})
    usage_module.log_usage({"kind": "yuanbao_search", "query": "山姆"})

    totals = usage_module.usage_totals()
    assert totals["llm_errors"] == 1
    assert totals["search_calls"] == 1
    assert totals["llm_calls"] == 0


def test_usage_totals_returns_a_copy(usage_module):
    totals = usage_module.usage_totals()
    totals["llm_calls"] = 99

    assert usage_module.usage_totals()["llm_calls"] == 0


def test_usage_summary_text(usage_module):
    usage_module.log_usage({"kind": "llm", "prompt_tokens": 10, "completion_tokens": 5,
                            "reasoning_tokens": 3, "total_tokens": 15})
    usage_module.log_usage({"kind": "llm_error"})
    usage_module.log_usage({"kind": "yuanbao_search"})

    summary = usage_module.usage_summary()

    assert "LLM 1 次成功 / 1 次失败" in summary
    assert "prompt 10 / completion 5（其中 reasoning 3）/ 合计 15 tokens" in summary
    assert "元宝搜索 1 次" in summary


def test_log_usage_is_thread_safe(usage_module):
    def worker():
        for _ in range(20):
            usage_module.log_usage({"kind": "llm", "prompt_tokens": 1, "completion_tokens": 1,
                                    "total_tokens": 2})

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(read_entries(usage_module)) == 100
    totals = usage_module.usage_totals()
    assert totals["llm_calls"] == 100
    assert totals["total_tokens"] == 200
