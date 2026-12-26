"""Exercise the actual single-file UI with offline observations and deterministic time."""
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture
def check():
    if not shutil.which("node"):
        pytest.skip("needs Node.js")
    source = (Path(__file__).parents[1] / "docs/app.js").read_text(encoding="utf-8")
    assert source.count("  load();") == 1
    prelude = """
    const assert = require('node:assert/strict');
    const window={matchMedia:()=>({matches:false})}, localStorage={getItem:()=>null};
    const document={addEventListener(){}};
    Date.now=()=>Date.parse("2026-12-25T00:00:00Z");
    """

    def run(code):
        script = prelude + source.replace("  load();", code)
        subprocess.run(["node", "-"], input=script.encode(), check=True, timeout=10)
    return run


def test_quote_scope_is_shared_by_budget_sort_display_and_details(check):
    check("""
    const retail={kind:'retail',source:'JD',price:6200,checked_at:'2026-11-25T00:00:00Z'};
    const reference={kind:'reference',source:'ZOL',price:6800,checked_at:'2026-12-01T00:00:00Z'};
    const archive={kind:'historical',price:5600,checked_at:'2026-08'};
    const row={offers:[archive,reference,retail]};
    assert(recent(retail));
    for(const checked_at of [undefined,'','2026-12','bad','2026-11-24T23:59:59Z','2026-12-26T00:00:00Z'])
      assert(!recent({...retail,checked_at}));
    assert(!recent({...archive, checked_at:retail.checked_at}));
    assert.equal(quote(row),6800);
    assert.equal(sortFieldValue(row,'price'),6800);
    assert(priceLabel(row).includes('参考价'));
    assert(offerDetails(row).includes('商城价') && offerDetails(row).includes('历史价'));
    const stale={offers:[{...retail, checked_at:null}]}, unknown={};
    assert(priceLabel(stale).includes('历史价'));
    renderResults = updateActiveFilterCount = () => {};
    state.items=[row,stale,unknown];
    state.hardware=state.items.map(hardwareChoices);
    state.filters={search:'',priceMode:'recent',priceMax:6600};
    applyFilters(); assert.deepEqual(state.filtered,[]);
    state.filters.priceMax=6900;
    applyFilters(); assert.deepEqual(state.filtered,[row]);
    assert(!offerDetails(row).includes('历史价'));
    assert.equal(quote(stale),undefined);
    state.filters={search:'',priceMode:'missing'};
    applyFilters(); assert.deepEqual(state.filtered,[unknown]);
    """)


def test_hardware_and_evidence_scopes_are_independent(check):
    check("""
    const row={atomic_source_names:['ZOL','JD'], source_urls:{
      ZOL:'https://detail.zol.com.cn/notebook/index123.shtml',JD:'https://item.jd.com/123.html'},
      usb4:true,usb_pd:false,thunderbolt_version:4,port_bandwidth_gbps:40,
      memory_expandable:false,storage_slots:2,hdr_brightness:600,brightness:300};
    assert(multiLinked(row) && !multiLinked({...row, source_urls:{ZOL:row.source_urls.ZOL}}));
    assert(!commonMatches(row,{proof:'verified'}) && !commonMatches(row,{proof:'official'}));
    assert(commonMatches({...row,multi_verified:true},{proof:'verified'}));
    assert(commonMatches({...row,keyboard_fact_sources:['hp-official']},{proof:'official'}));
    assert(commonMatches(row,{usb4:'yes',usb_pd:'no',video_output:'unknown',thunderbolt_version:'4',
      port_bandwidth_gbps:'40',memory_expandable:'no',storage_slots:'2',hdr_brightness:'600'}));
    for(const f of [{thunderbolt_version:'5'},{video_output:'no'},{memory_expandable:'yes'},
                    {storage_slots:'3'},{port_bandwidth_gbps:'80'},{hdr_brightness:'1000'}])
      assert(!commonMatches(row,f));
    for(const evidence of [{gpu_conflict:true},{dedicated_gpu_state:'optional'},{conflicts:{gpu:'不一致'}}]){
      const hw=hardwareChoices({...evidence,dedicated_gpu:false,gpu_type:'integrated'});
      assert(!hardwareMatches(hw,{gpuType:'integrated'}));
    }
    const conflict={conflicts:{brightness:'冲突<b>说明'},brightness:400,
      field_evidence:{brightness:[{source:'<i>',url:'https://item.jd.com.evil/123',raw:'<img>',value:600}]}};
    assert(commonMatches(conflict,{proof:'conflict'}));
    const html=sourceList(conflict);
    assert(html.includes('&lt;img&gt;') && html.includes('冲突&lt;b&gt;说明') && html.includes('采用 400'));
    assert(!html.includes('href=') && !html.includes('<i>'));
    """)


def test_series_empty_columns_and_scoped_reset(check):
    check("""
    const a={title:'同系列',series_key:'a',series_name:'系列 A',memory_gb:24};
    const b={...a,title:'异名',memory_gb:32};
    assert.equal(groupRowsBySpu([a,b,{...a,series_key:'c'}]).length,2);
    assert.equal(groupRowsBySpu([a,b])[0].name,'系列 A');
    assert(emptyColumns([a,b],[]).includes(5));
    assert(!emptyColumns([a,b],[{field:'brightness',op:'missing'}]).includes(5));
    assert(!emptyColumns([a,{hdr_brightness:500}],[]).includes(5));
    assert(!emptyColumns([a,{usb4:false}],[]).includes(9));
    const field=(filter,value)=>({dataset:{filter},value});
    const inputs=[field('gpuType','dedicated'),field('priceMax',7000),field('usb4','yes'),field('priceMode','missing')];
    document.querySelectorAll=()=>inputs;
    document.querySelector=()=>({replaceChildren(){}});
    onFilterChange=()=>{};
    state.config={defaults:{common:{priceMode:'recent'}}};
    resetFilters(false,true);
    assert.deepEqual(inputs.map(i=>i.value),['dedicated',7000,'','']);
    resetFilters(true,true);
    assert.deepEqual(inputs.map(i=>i.value),['dedicated',7000,'','recent']);
    resetFilters(true);
    assert.deepEqual(inputs.map(i=>i.value),['integrated','','','recent']);
    """)
