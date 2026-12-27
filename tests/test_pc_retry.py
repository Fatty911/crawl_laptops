"""PConline gap detail recovery uses only the original ranked observations."""
from collections import Counter
from copy import deepcopy
import json

import pytest
import requests

from scripts import aws_collect as source
from scripts.aws_batch import check_rows


def card(n, *, target=True):
    return dict(source="PConline", source_product_id=str(n), source_rank=n,
                source_url=f"https://product.pconline.com.cn/notebook/hp/{n}.html",
                atomic_source_names=["PConline"], title=f"惠普测试 {n}", gap_target=target)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(source, "check_live", lambda: 2)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send",
                        lambda *a, **kw: pytest.fail("unexpected network"))


def run(cards, *, gap=True, previous=None, pacer=None, deadline=None):
    return source.parallel_details("PConline", {r["source_product_id"]: r for r in cards},
                                   previous or {}, deadline if deadline is not None else source.time.monotonic() + 120,
                                   gap=gap, pacer=pacer or source.RequestPacer())


def stats(capsys):
    prefix = "PConline gap detail retry "
    return json.loads(next(line[len(prefix):] for line in capsys.readouterr().out.splitlines()
                           if line.startswith(prefix)))


def test_first_pass_finishes_then_retry_follows_target_priority_and_cap(monkeypatch, capsys):
    cards = [card(n) for n in range(14, 0, -1)]
    original = deepcopy(cards)
    history = {c["source_product_id"]: dict(c, evidence={"cpu": "old"}, fetched_at=source.datetime.now(
        source.timezone.utc).isoformat(), price=5000) for c in cards}
    calls, second = Counter(), []

    def detail(session, row, delay):
        key = row["source_product_id"]
        assert row == original[14 - int(key)]
        calls[key] += 1
        if calls[key] == 1:
            row["atomic_source_names"].append("bad")
            row["bad"] = True
            row["atomic_source_names"] = ["PConline"]
            return dict(row, crawl_warning="detail_failed:ProxyError")
        assert len(calls) == len(cards)
        second.append(key)
        return dict(row, evidence={"cpu": "new"})

    monkeypatch.setattr(source.pc, "enrich_item", detail)
    result = run(cards, previous=history)
    assert cards == original
    assert second == [str(n) for n in range(14, 6, -1)]
    assert len(result) == len(calls) == len(cards) and max(calls.values()) == 2
    assert [r["source_rank"] for r in result] == list(range(1, 15))
    for record in result:
        if record["source_product_id"] in second:
            assert "bad" not in record and "crawl_warning" not in record
            assert record["detail_retry"] == "detail_failed:ProxyError"
            assert record["evidence"] == {"cpu": "new"}
    assert stats(capsys) == dict(eligible=14, attempted=8, recovered=8, deferred=6, ranking_only=0)


def test_only_named_temporary_errors_get_one_extra_attempt(monkeypatch, capsys):
    warnings = ["detail_failed:" + why for why in (
        "ProxyError", "ConnectTimeout", "ReadTimeout", "Timeout", "ConnectionError", "http_403",
        "http_429", "http_401", "http_503", "SSLError")]
    warnings.extend(["detail_delisted", "detail_specs_unavailable", "detail_risk_verification"])
    calls = Counter()

    def detail(session, row, delay):
        rank = row["source_rank"]
        calls[rank] += 1
        return dict(row, crawl_warning=warnings[rank - 1])

    monkeypatch.setattr(source.pc, "enrich_item", detail)
    result = run([card(n) for n in range(1, len(warnings) + 1)] + [card(50, target=False)])
    assert calls == Counter({i: 2 if i <= 3 else 1 for i in range(1, len(warnings) + 1)})
    assert [r["crawl_warning"] for r in result] == warnings + ["ranking_only"]
    assert stats(capsys)["recovered"] == 0


def test_real_paced_adapter_keeps_only_initial_connection_retries(monkeypatch, capsys):
    deadline = source.time.monotonic() + 120
    pacer = source.RequestPacer()
    clocks = []
    monkeypatch.setattr(pacer, "wait", lambda stop: clocks.append(stop) or True)

    def send(adapter, request, **kwargs):
        assert kwargs["proxies"]["https"] == source.PROXY
        assert request.headers["Connection"] == "close"
        assert not adapter.max_retries.is_retry("GET", 429, has_retry_after=True)
        assert adapter.max_retries.total == adapter.max_retries.connect == (3 if len(clocks) == 1 else 0)
        assert not adapter.max_retries.is_retry("GET", 503, has_retry_after=True)
        if len(clocks) == 1:
            raise requests.exceptions.ProxyError("temporary")
        response = requests.Response()
        response.status_code = 429
        response._content = b""
        response.url = request.url
        response.request = request
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    result = run([card(710)], pacer=pacer, deadline=deadline)
    assert clocks == [deadline, deadline]
    assert result[0]["crawl_warning"] == "detail_failed:http_429"
    assert result[0]["detail_retry"] == "detail_failed:ProxyError"
    assert stats(capsys)["recovered"] == 0


def test_expired_clock_preserves_real_ranking_without_detail_evidence(monkeypatch, capsys):
    monkeypatch.setattr(source.pc, "enrich_item", lambda *a: pytest.fail("deadline"))
    result = run([card(n) for n in range(1, 51)], deadline=0)
    check_rows("PConline", result)
    assert all(not row["gap_target"] and row["crawl_warning"] == "ranking_only" for row in result)
    assert stats(capsys)["ranking_only"] == 50


def test_mid_batch_expiry_keeps_completed_rows_and_original_partial_ranking(monkeypatch, capsys):
    clock = [1.0]
    monkeypatch.setattr(source.time, "monotonic", lambda: clock[0])

    def detail(session, row, delay):
        clock[0] = 90.0
        return dict(row, evidence={"cpu": "observed"})

    monkeypatch.setattr(source.pc, "enrich_item", detail)
    result = run([card(n) for n in range(1, 51)], deadline=85.0)
    check_rows("PConline", result)
    successes = [row for row in result if row.get("evidence")]
    assert 1 <= len(successes) <= 2 and all(row["gap_target"] for row in successes)
    assert stats(capsys)["ranking_only"] == 50 - len(successes)
    assert not any(row.get("evidence") for row in result if not row["gap_target"])


def test_pacer_busy_at_retry_keeps_first_failure(monkeypatch, capsys):
    deadline = source.time.monotonic() + 200
    pacer = source.RequestPacer()

    def detail(session, row, delay):
        pacer.next_start = deadline
        return dict(row, crawl_warning="detail_failed:ReadTimeout")

    monkeypatch.setattr(source.pc, "enrich_item", detail)
    result = run([card(10)], pacer=pacer, deadline=deadline)
    assert result[0]["crawl_warning"] == "detail_failed:ReadTimeout" and "detail_retry" not in result[0]
    assert stats(capsys)["deferred"] == 1


def test_retry_can_never_change_source_identity_or_use_cache(monkeypatch, capsys):
    calls = Counter()

    def detail(session, row, delay):
        key = row["source_product_id"]
        calls[key] += 1
        if calls[key] == 1:
            return dict(row, crawl_warning="detail_failed:ConnectTimeout")
        return dict(row, source_product_id="2") if key == "1" else dict(row, cache_fallback="cached")

    monkeypatch.setattr(source.pc, "enrich_item", detail)
    result = run([card(1), card(2)])
    assert [r["source_product_id"] for r in result] == ["1", "2"]
    assert all(r["crawl_warning"] == "detail_identity_mismatch" for r in result)
    assert stats(capsys)["recovered"] == 0


def test_increment_keeps_existing_transport_and_single_application_pass(monkeypatch, capsys):
    def detail(session, row, delay):
        assert session.get_adapter(row["source_url"]).max_retries.total == 3
        return dict(row, crawl_warning="detail_failed:ProxyError")

    monkeypatch.setattr(source.pc, "enrich_item", detail)
    result = run([card(i) for i in range(1, 51)], gap=False)
    assert len(result) == 50 and all("detail_retry" not in r for r in result)
    assert "gap detail retry" not in capsys.readouterr().out
