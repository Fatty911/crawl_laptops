"""Run the real range and filter functions with a tiny, offline DOM fixture."""
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_range_precision_unknowns_and_bound_validation():
    src = (Path(__file__).resolve().parents[1] / "docs/app.js").read_text(encoding="utf-8")
    js = src.replace("  load();", """
    state.items = [{screen_size:15.6}, {screen_size:16}];
    assert(rangeField("screenMin","screenMax","Screen","in").includes('step="0.1"'));
    assert(inRange(15.6,15.6,16));
    assert(inRange(null,null,null));
    assert(!inRange(null,0,16));
    assert(!inRange(17,null,16));
    assert(!inRange(14,15.6,null));
    assert(!inRange(quote({price:null}),0,9999));
    assert(inRange(quote({price:null,historical_price:6500}),6000,9000));
    const field = (key,value) => ({dataset:{filter:key}, value:String(value),
      type:"number",valueAsNumber:value,validity:{valid:true},setAttribute(){}});
    const lo=field("priceMin",8000), hi=field("priceMax",5000);
    const pair={querySelectorAll:()=>[lo,hi],nextElementSibling:{}};
    document.querySelectorAll = s => s===".range-row" ? [pair] : [lo,hi];
    assert.strictEqual(onFilterChange(),false);
    assert(pair.nextElementSibling.textContent);
    assert.strictEqual(state.filters.priceMin,null);
    assert.strictEqual(hi.min,8000);
    """)
    prelude = """
    const assert = require('node:assert/strict');
    const window={matchMedia:()=>({matches:false})}, localStorage={getItem:()=>null};
    const document={addEventListener(){},querySelector:()=>({value:""})};
    """
    subprocess.run(["node", "-"], input=(prelude + js).encode(), timeout=10, check=True)
