"""Tests for extensible hardware defect blocklist filtering and UI disclosure."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.audit_pages_payload import audit_payload
from scripts.hardware_blocklist import (
    active_block_reasons,
    blocked_hardware_reasons,
    load_hardware_blocklist,
    public_hardware_blocklist,
)
from scripts.merge_data import meets_publish_requirements, merge_records, revalidate_payload
from scripts.preserve_publish_baseline import preserve


ROOT = Path(__file__).resolve().parents[1]


def eligible(cpu: str = "Intel Core i7-13700H", **extra):
    row = {
        "brand": "联想",
        "title": f"测试本 ({cpu}/32GB/1TB)",
        "model": f"测试本 ({cpu})",
        "cpu": cpu,
        "gpu": "AMD Radeon 780M",
        "dedicated_gpu": False,
        "numeric_keypad": True,
        "keyboard_backlight": True,
        "source": "ZOL",
        "atomic_source_names": ["ZOL"],
        "source_count": 1,
        "source_url": "https://detail.zol.com.cn/notebook/index100001.shtml",
        "source_urls": {"ZOL": "https://detail.zol.com.cn/notebook/index100001.shtml"},
    }
    row.update(extra)
    return row


@pytest.mark.parametrize(
    "cpu",
    [
        "AMD Ryzen 7 6800H",
        "R7-6800H",
        "R7 6800H",
        "锐龙 7 6800H",
        "AMD Ryzen 7 6800HS",
        "AMD Ryzen 7 PRO 6850H",
        "AMD Ryzen 5 6600H",
        "R5-6600H",
        "AMD Ryzen 5 6600HS",
        "AMD Ryzen 5 PRO 6650H",
        "AMD Ryzen 9 6900HX",
        "AMD Ryzen 9 6900HS",
        "AMD Ryzen 9 PRO 6950H",
        "AMD Ryzen 9 6980HX",
        "AMD Ryzen 9 6980HS",
        "AMD Ryzen 7 7735H",
        "AMD Ryzen 7 7735HS",
        "R7-7735H",
        "AMD Ryzen 5 7535H",
        "AMD Ryzen 5 7535HS",
        "AMD Ryzen 7 7435H",
        "AMD Ryzen 7 7435HS",
        "AMD Ryzen 5 7235H",
        "AMD Ryzen 5 7235HS",
    ],
)
def test_rembrandt_h_family_is_blocked_at_publish_gate(cpu):
    allowed, reasons = meets_publish_requirements(eligible(cpu))
    assert allowed is False
    assert "blocked_cpu:amd_rembrandt_zen3plus" in reasons


@pytest.mark.parametrize(
    "cpu",
    [
        "AMD Ryzen 7 170",
        "Ryzen 7 170",
        "R7 170",
        "R7-170",
        "锐龙 R7 170",
        "锐龙7 170",
        "AMD Ryzen 5 150",
        "Ryzen 5 150",
        "R5 150",
        "R5-150",
        "锐龙 5 150",
    ],
)
def test_ryzen_100_series_rembrandt_rebrands_are_matched(cpu):
    reasons = blocked_hardware_reasons(eligible(cpu))
    assert reasons == ["blocked_cpu:amd_rembrandt_zen3plus"]
    allowed, gate_reasons = meets_publish_requirements(eligible(cpu))
    assert allowed is False
    assert "blocked_cpu:amd_rembrandt_zen3plus" in gate_reasons


@pytest.mark.parametrize(
    ("cpu", "title"),
    [
        ("AMD Ryzen 7 7745HX", "联想拯救者 R9000P (R7 7745HX/16GB/1TB)"),
        ("AMD Ryzen 7 7840H", "联想小新 Pro 16 (R7 7840H/32GB/1TB/170Hz)"),
        ("AMD Ryzen 7 7840HS", "华硕无畏Pro 16 (R7 7840HS/32GB/1TB)"),
        ("AMD Ryzen 7 8745H", "机械革命无界15X (R7 8745H/24GB/1TB)"),
        ("AMD Ryzen 7 8845H", "ThinkBook 16+ (R7 8845H/32GB/1TB)"),
        ("AMD Ryzen 7 8845HS", "惠普战66 (R7 8845HS/32GB/1TB)"),
        ("AMD Ryzen 9 7940H", "华硕天选4 (R9 7940H/16GB/1TB)"),
        ("AMD Ryzen 9 7945HX", "机械革命蛟龙16 Pro (R9 7945HX/32GB/1TB)"),
        ("AMD Ryzen 9 8945HX", "华硕天选6 Pro (R9 8945HX/32GB/1TB)"),
        ("AMD Ryzen 9 9955HX", "机械革命苍龙16 Pro (R9 9955HX/32GB/1TB)"),
        ("AMD Ryzen 7 7445HS", "测试本 (R7 7445HS/16GB/1TB)"),
        ("AMD Ryzen 7 5800H", "联想拯救者 R7000P 2021 (R7 5800H/16GB/512GB)"),
        ("Intel Core i7-13700H", "惠普战66 (i7-13700H/32GB/1TB)"),
        ("Intel Core i9-14900HX", "联想拯救者 Y9000P (i9-14900HX/32GB/1TB)"),
        ("Intel Core Ultra 7 155H", "ThinkBook 16+ (Ultra 7 155H/32GB/1TB)"),
        ("Intel Core 5 220H", "测试本 (Intel 酷睿5 220H/16GB/1TB)"),
    ],
)
def test_non_rembrandt_cpus_are_not_false_blocked(cpu, title):
    row = eligible(cpu, title=title)
    assert blocked_hardware_reasons(row) == []
    assert meets_publish_requirements(row) == (True, [])


def test_ryzen_7_1700_desktop_cpu_is_not_confused_with_ryzen_7_170():
    row = eligible(
        "AMD Ryzen 7 1700",
        title="Asus ROG Strix GL702ZC (Ryzen 7 1700) Laptop",
        source_category="ZOL notebook",
        product_form="gaming laptop notebook chassis",
        evidence={
            "cpu": "desktop-range Ryzen architecture; gaming laptop with 8-core CPU",
            "numeric_keypad": "number pad",
            "keyboard_backlight": "Keyboard Light: yes",
        },
    )
    assert blocked_hardware_reasons(row) == []
    assert meets_publish_requirements(row) == (True, [])


def test_blocklist_catches_title_or_evidence_cpu_mentions():
    from_title = eligible(
        "R7",
        title="机械革命蛟龙16(R7 6800H/16GB/512GB/RTX3070Ti)",
        model="机械革命蛟龙16",
    )
    from_field_evidence = eligible(
        "AMD Ryzen 7 8845H",
        field_evidence={"cpu": [{"source": "ZOL", "value": "Ryzen 7 7735H"}]},
    )
    assert blocked_hardware_reasons(from_title) == ["blocked_cpu:amd_rembrandt_zen3plus"]
    assert blocked_hardware_reasons(from_field_evidence) == ["blocked_cpu:amd_rembrandt_zen3plus"]


def test_extensible_blocklist_supports_future_gpu_and_cpu_entries(tmp_path):
    custom_path = tmp_path / "hardware_blocklist.json"
    custom_path.write_text(
        json.dumps(
            {
                "version": 1,
                "updated_at": "2027-01-02",
                "entries": [
                    {
                        "id": "nvidia_example_gpu",
                        "component": "gpu",
                        "vendor": "NVIDIA",
                        "architecture": "Example Architecture",
                        "label": "示例通病显卡",
                        "models": ["RTX 9990", "RTX 9990 Ti"],
                        "reason": "测试用显卡通病规则",
                    },
                    {
                        "id": "intel_example_cpu",
                        "component": "cpu",
                        "vendor": "Intel",
                        "architecture": "Example Core",
                        "label": "示例通病 CPU",
                        "models": ["i9-99999HX"],
                        "reason": "测试用 CPU 通病规则",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    custom = load_hardware_blocklist(custom_path)
    gpu_row = eligible("Intel Core i7-13700H", gpu="NVIDIA GeForce RTX9990Ti", dedicated_gpu=True)
    cpu_row = eligible("Intel Core i9-99999HX")
    clean_row = eligible("Intel Core i7-13700H", gpu="RTX 5060", dedicated_gpu=True)

    assert blocked_hardware_reasons(gpu_row, custom) == ["blocked_gpu:nvidia_example_gpu"]
    assert blocked_hardware_reasons(cpu_row, custom) == ["blocked_cpu:intel_example_cpu"]
    assert blocked_hardware_reasons(clean_row, custom) == []
    assert active_block_reasons(custom) == {
        "blocked_gpu:nvidia_example_gpu",
        "blocked_cpu:intel_example_cpu",
    }
    summary = public_hardware_blocklist(custom)
    assert len(summary["entries"]) == 2
    assert all("patterns" not in entry for entry in summary["entries"])


def test_merge_revalidate_preserve_and_audit_reject_blocked_hardware():
    good = eligible("AMD Ryzen 7 8845H", source_url="https://detail.zol.com.cn/notebook/index100001.shtml")
    bad = eligible("AMD Ryzen 7 6800H", source_url="https://detail.zol.com.cn/notebook/index100002.shtml")
    bad["source_urls"] = {"ZOL": bad["source_url"]}

    accepted, rejected = merge_records([good, bad])
    assert len(accepted) == 1
    assert accepted[0]["cpu"] == "Ryzen 7 8845H"
    assert len(rejected) == 1
    assert "blocked_cpu:amd_rembrandt_zen3plus" in rejected[0]["reasons"]

    baseline = {
        "schema_version": 1,
        "generated_at": "2027-01-01T00:00:00+00:00",
        "count": 2,
        "sources": ["ZOL"],
        "items": [
            {**good, "identity_key": "good-key", "cpu_voltage_type": "standard_performance"},
            {**bad, "identity_key": "bad-key", "cpu_voltage_type": "standard_performance"},
        ],
    }
    # Audit fails if a blocked CPU appears in a payload.
    errors = audit_payload(baseline)
    assert any("blocked_cpu:amd_rembrandt_zen3plus" in err for err in errors)

    # Revalidate quarantines the blocked CPU and records baseline_recheck.
    checked, quarantine = revalidate_payload(baseline)
    assert checked["count"] == 1
    assert checked["items"][0]["cpu"] == "AMD Ryzen 7 8845H"
    assert len(quarantine) == 1
    assert quarantine[0]["reasons"] == ["blocked_cpu:amd_rembrandt_zen3plus"]
    assert checked["pipeline"]["baseline_recheck"] == {
        "examined": 2,
        "eligible": 1,
        "quarantined": 1,
    }

    # Preserve does not resurrect blocked hardware from baseline.
    preserved = preserve({"items": accepted}, baseline)
    assert preserved["count"] == 1
    assert all("6800H" not in row["cpu"] for row in preserved["items"])


def test_prepare_pages_strips_blocked_hardware_and_publishes_blocklist_config(tmp_path):
    good = eligible("AMD Ryzen 7 8845H", identity_key="good-key")
    bad = eligible("AMD Ryzen 7 7735H", identity_key="bad-key")
    bad["source_url"] = "https://detail.zol.com.cn/notebook/index100002.shtml"
    bad["source_urls"] = {"ZOL": bad["source_url"]}
    payload = {
        "schema_version": 1,
        "generated_at": "2027-01-02T01:02:03+00:00",
        "count": 2,
        "sources": ["ZOL"],
        "items": [good, bad],
    }
    input_path = tmp_path / "laptops-latest.json"
    docs_dir = tmp_path / "docs"
    report_path = tmp_path / "recheck.json"
    input_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "prepare_pages_payload.py"),
            "--input",
            str(input_path),
            "--config",
            str(ROOT / "config" / "filter_conditions.json"),
            "--recheck-report",
            str(report_path),
            "--docs-dir",
            str(docs_dir),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    staged = json.loads((docs_dir / "data" / "latest.json").read_text(encoding="utf-8"))
    assert staged["count"] == 1
    assert staged["items"][0]["cpu"] == "AMD Ryzen 7 8845H"
    recheck = json.loads(report_path.read_text(encoding="utf-8"))
    assert len(recheck) == 1
    assert recheck[0]["reasons"] == ["blocked_cpu:amd_rembrandt_zen3plus"]

    staged_config = json.loads((docs_dir / "data" / "filter_conditions.json").read_text(encoding="utf-8"))
    entries = staged_config["hardware_blocklist"]["entries"]
    assert any(entry["id"] == "amd_rembrandt_zen3plus" for entry in entries)
    assert all("patterns" not in entry for entry in entries)


def test_hero_contains_defect_policy_notice_and_js_renders_and_escapes():
    html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    assert "数字小键盘 · 键盘背光 · H 系或已核验的桌面级处理器" in html
    assert 'id="defect-policy-toggle"' in html
    assert 'id="defect-policy-panel"' in html
    assert "屏蔽通病说明" in html

    if not shutil.which("node"):
        pytest.skip("needs Node.js")
    app = (ROOT / "docs" / "app.js").read_text(encoding="utf-8")
    assert app.count("  load();") == 1
    script = (
        """
        const assert = require('node:assert/strict');
        const window={matchMedia:()=>({matches:false})}, localStorage={getItem:()=>null};
        const document={addEventListener(){}};
        """
        + app.replace(
            "  load();",
            """
            const out = hardwareBlocklistHtml({
              entries: [
                {
                  id: 'amd_rembrandt_zen3plus',
                  component: 'cpu',
                  architecture: 'Rembrandt / Rembrandt-R',
                  label: 'AMD 6800H <script>',
                  models: ['6800H', '7735H', 'Ryzen 7 170'],
                  reason: '高发缩肛 <img onerror=1>'
                },
                {
                  id: 'gpu_demo',
                  component: 'gpu',
                  architecture: 'Demo GPU Arch',
                  label: '示例显卡',
                  models: ['RTX 9990'],
                  reason: '显存虚焊'
                }
              ]
            });
            assert(out.includes('AMD 6800H &lt;script&gt;'));
            assert(!out.includes('<script>'));
            assert(out.includes('&lt;img onerror=1&gt;'));
            assert(out.includes('>CPU<') && out.includes('>显卡<'));
            assert(out.includes('6800H、7735H、Ryzen 7 170'));
            assert(hardwareBlocklistHtml({entries: []}).includes('暂无'));
            """,
        )
    )
    subprocess.run(["node", "--unhandled-rejections=strict", "-"], input=script.encode(), check=True, timeout=10)


def test_reprocess_withdrawal_allows_active_blocklist_and_rejects_unproven_loss():
    from scripts.process_aws_batch import _withdrawal_authorized
    from scripts.zol_provenance import HISTORY_SHA

    allowed = active_block_reasons()
    assert _withdrawal_authorized({"reasons": ["blocked_cpu:amd_rembrandt_zen3plus"]}, allowed) is True
    assert _withdrawal_authorized({"reasons": ["blocked_cpu:unknown_rule"]}, allowed) is False
    assert _withdrawal_authorized({"reasons": ["numeric_keypad_not_confirmed"]}, allowed) is False
    assert _withdrawal_authorized(
        {
            "reasons": ["numeric_keypad_not_confirmed", "blocked_cpu:amd_rembrandt_zen3plus"],
            "native_recheck": {"sha256": HISTORY_SHA, "fields": ["numeric_keypad"]},
        },
        allowed,
    ) is True
    assert _withdrawal_authorized({"reasons": []}, allowed) is False

