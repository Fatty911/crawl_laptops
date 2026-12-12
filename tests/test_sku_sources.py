"""Offline checks for the SKU disclosures and the shared compact controls."""
import shutil
import subprocess
from pathlib import Path

import pytest
from bs4 import BeautifulSoup


DOCS = Path(__file__).resolve().parents[1] / "docs"


def test_core_controls_are_not_duplicate_filter_inputs():
    page = BeautifulSoup((DOCS / "index.html").read_text(encoding="utf-8"), "html.parser")
    controls = page.select(".core-filters [data-core]")
    assert len(controls) == 12
    assert {el["data-core"] for el in controls} == {
        "brand", "cpuBrand", "cpuFamily", "cpuModel", "gpuType", "gpuModel",
        "screen", "memory", "storage", "brightness", "price", "multiOnly"
    }
    assert not page.select(".core-filters [data-filter]")
    assert page.select_one('#add-filter[aria-controls="attribute-filters"]')
    assert page.select_one('#attribute-filters')
    assert len(page.select("#reset-filters")) == len(page.select("#clear-filters")) == 1
    assert page.select_one("#forced-filters")
    source_line = "聚合 ZOL 热度榜、京东销量榜与 PConline 热门榜"
    assert page.get_text().count(source_line) == 1
    assert source_line in page.footer.get_text()


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_independent_disclosures_and_native_links():
    app = (DOCS / "app.js").read_text(encoding="utf-8")
    checks = r"""
    const zol = 'https://detail.zol.com.cn/notebook/index123.shtml';
    const pc = 'https://product.pconline.com.cn/notebook/hp/456.html';
    const first = {identity_key:'shared', title:'Model <A>', atomic_source_names:['ZOL','PConline'],
                   source_urls:{ZOL:zol, PConline:pc}, keyboard_unverified_sources:['PConline']};
    const second = {...first, memory_gb:64};
    state.skuIds.set(first, 0);
    state.skuIds.set(second, 1);
    state.expandedSkus.add(0);
    assert(skuButton(first, 'table').includes('aria-expanded="true"'));
    assert(skuButton(second, 'table').includes('aria-expanded="false"'));
    assert(skuButton(first, 'card').includes('aria-controls="card-sources-0"'));
    assert(skuButton(first, 'card').includes('&lt;A&gt;'));
    assert(!skuSources(second, 'table').includes('href='));
    const links = sourceList(first);
    assert(links.includes(zol) && links.includes(pc) && links.includes('未验证键盘'));
    assert.strictEqual(links.match(/target="_blank" rel="noopener noreferrer"/g).length, 2);
    for (const unsafe of ['javascript:alert(1)', 'https://detail.zol.com.cn.evil.test/notebook/index1.shtml', pc, '']) {
      const result = sourceList({atomic_source_names:['ZOL'],source_urls:{ZOL:unsafe}});
      assert(!result.includes('href=') && result.includes('暂无可确认'));
    }
    """
    prelude = """
    const assert = require('node:assert/strict');
    const window={matchMedia:()=>({matches:false})}, localStorage={getItem:()=>null};
    const document={addEventListener(){}};
    """
    assert "  load();" in app
    subprocess.run(["node", "-"], input=(prelude + app.replace("  load();", checks)).encode(),
                   check=True, timeout=10)
