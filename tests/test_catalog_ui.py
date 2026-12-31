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
        subprocess.run(["node", "--unhandled-rejections=strict", "-"], input=script.encode(), check=True, timeout=10)
    return run


def test_explicit_year_aliases_and_ime_commit_only_once(check):
    check(r"""
    const row={title:"微星 泰坦16 AI 2025(Ultra 7 255HX/16GB/1TB/RTX5070Ti)",brand:"微星",
      source_product_id:"80013",listing_evidence:{PConline:{source_product_id:"915627"}}};
    for(const q of ["MSI泰坦16","微星 泰坦16 25年款","MSI 255HX 5070Ti","915627","８００１３","２５款"]){
      assert(matchesSearch(row,q),q);
    }
    assert(!matchesSearch(row,"26年款"));
    assert(!matchesSearch(row,"HP"));
    assert(matchesSearch({title:"HP(惠普)暗影精灵 16",brand:"惠普"},"惠普暗影精灵"));
    assert(matchesSearch({title:"Acer宏碁 暗影骑士",brand:"宏碁"},"Acer 暗影骑士"));
    assert(!matchesSearch({title:"测试本 16"},"2016"));
    const events={},values=[];
    const input={value:"",addEventListener(k,fn){events[k]=fn;}};
    bindSearch(input,()=>{state.filters.search=input.value;values.push(input.value);});
    events.compositionstart();
    input.value="wei";events.input({isComposing:true});
    assert.equal(values.length,0);
    input.value="微星";events.compositionend();events.input({});
    assert.deepEqual(values,["微星"]);
    state.filters.search="";events.input({});
    assert.equal(values.length,2);
    """)


def test_page_windows_and_audit_respect_row_scope_dates_and_csv_safety(check):
    check(r"""
    assert.deepEqual(pageWindow(433,12,50),{page:9,count:9,first:400,end:433});
    assert.equal(pageWindow(0,5,50).end,0);
    assert.deepEqual(pageWindow(433,3,0),{page:1,count:1,first:0,end:433});
    const zol="https://detail.zol.com.cn/notebook/index333.shtml";
    const pc="https://product.pconline.com.cn/notebook/msi/444.html";
    const z={source:"ZOL",url:zol,value:2,checked_at:"2026-12-01T00:00:00Z"};
    const b={...z,source:"PConline",url:pc};
    const row={title:"=1+1",source_url:zol,atomic_source_names:["ZOL","PConline"],source_urls:{ZOL:zol,PConline:pc},
      keyboard_backlight:false,weight_kg:2,field_evidence:{weight_kg:[z,z,b]},
      field_history:{weight_kg:[{...z,value:2.1,checked_at:"2026-11-01T00:00:00Z"}]}};
    const data=coverage([row,{}, {...row,conflicts:{weight_kg:"有差异"}}]);
    assert.equal(data.length,25);
    const rec=data.find(r=>r.key==="weight_kg");
    assert.deepEqual([rec.multiple,rec.agreed,rec.missing,rec.conflict],[2,1,1,1]);
    assert.equal(data.find(r=>r.key==="keyboard_backlight").missing,1);
    const totals=auditCSV([row],false);
    assert(totals.startsWith("\ufeff") && totals.includes("100.0%"));
    const details=auditCSV([row],true);
    assert(details.includes("'=1+1") && details.includes("2.1") && details.includes(pc));
    assert(csvCell(" \u200b＋123").startsWith("\"'"));
    assert.equal(csvCell('a"b'),'"a""b"');
    row.field_evidence.weight_kg=[z,{...b,url:zol},{...b,checked_at:"2026-12-29T00:00:00Z"},
      {...b,checked_at:"invalid"},{...b,url:"https://example.invalid/x"}];
    const reread=auditField(row,"weight_kg",new Set());
    assert(!reread.agreed && reread.platforms.size===1);
    assert(!auditCSV([row],true).includes("example.invalid"));
    const withArchive={...row, fetched_at:z.checked_at, field_evidence:{weight_kg:[b]},
      archive_evidence:{checked_at:z.checked_at,readings:{weight_kg:{...z,raw:"源站存档 2 kg"}}}};
    assert(auditField(withArchive,"weight_kg",new Set()).agreed);
    assert(auditCSV([withArchive],true).includes("源站存档 2 kg"));
    withArchive.fetched_at="2026-12-02T00:00:00Z";
    assert(!auditField(withArchive,"weight_kg",new Set()).agreed);
    """)


def test_release_verification_retries_mixed_files_and_rejects_bad_manifests(check):
    check(r"""
    (async()=>{
      const {createHash,webcrypto}=require("node:crypto");
      const digest=x=>createHash("sha256").update(x).digest("hex");
      const data=JSON.stringify({count:1,items:[{brand:"测试"}]})+"\n", config='{"defaults":{},"forced":{}}';
      const m={files:{latestJson:"data/latest.json",filterConditions:"data/filter_conditions.json"},
        rowCount:1,latestSha256:digest(data),filterSha256:digest(config)};
      let calls=0;
      const source=(obj,bad)=>async (path,options)=>{
        calls++;
        assert.equal(options.redirect,"error");
        const name=path.split("?")[0];
        assert(["data/manifest.json",m.files.latestJson,m.files.filterConditions].includes(name));
        const bytes=name==="data/manifest.json"?JSON.stringify(obj):name===m.files.latestJson?data:config;
        return {ok:true,arrayBuffer:async()=>new TextEncoder().encode(bytes+(bad(path)?" ":"")).buffer};
      };
      assert.equal((await readRelease(source(m,p=>p===m.files.latestJson),webcrypto.subtle)).payload.count,1);
      assert.equal(calls,6);
      for(const variant of [{...m,rowCount:2},{...m,filterSha256:"a".repeat(64)},{...m,files:{}},
        {...m,assetHashes:{"data/latest.json":m.latestSha256,"data/filter_conditions.json":"b".repeat(64)}}]) {
        calls=0;
        await assert.rejects(readRelease(source(variant,()=>false),webcrypto.subtle),/校验未通过/);
        assert.equal(calls,6);
      }
      await assert.rejects(readRelease(source(m,p=>p.includes("filter_conditions")),webcrypto.subtle));
      const legacy={...m,filterSha256:undefined,assetHashes:{
        "data/latest.json":m.latestSha256,"data/filter_conditions.json":m.filterSha256}};
      await readRelease(source(legacy,()=>false),webcrypto.subtle);
    })();
    """)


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


def test_sku_only_discloses_open_questions_in_both_views(check):
    check(r"""
    const url='https://detail.zol.com.cn/notebook/index345.shtml';
    const reading={source:'ZOL',url,value:2.1,checked_at:'2026-12-18T00:00:00Z'};
    const clean={title:'样机',atomic_source_names:['ZOL'],source_urls:{ZOL:url},
      evidence:{cpu:'CPU原文',numeric_keypad:'键盘说明'},
      field_evidence:{cpu:[{...reading,raw:'无关读数'}],weight_kg:[reading,reading]},
      comparison_notes:{ports:'接口说明'},weight_kg:2.2,
      offers:[{kind:'reference',price:6400,url},{kind:'historical',price:5500,url}]};
    const mixed={...clean,conflicts:{weight_kg:'来源读数不同'}};
    for (const item of [clean,mixed]) {
      state.skuIds.set(item,0);
      state.expandedSkus.add(0);
      for (const view of ['table','card']) {
        const html=skuSources(item,view);
        assert(html.includes(url) && !html.includes('offer-details'));
        for(const phrase of ['CPU原文','键盘说明','无关读数','接口说明','历史价']) assert(!html.includes(phrase));
        assert.equal(html.includes('field-proof'),item===mixed);
        assert.equal(html.includes('来源读数不同'),item===mixed);
      }
      assert(priceCell(item).includes('查看 2 条报价'));
    }
    assert.equal(fieldDetails(clean),'');
    assert.equal((fieldDetails(mixed).match(/2\.1</g)||[]).length,1);
    assert.equal(issueGroups({gpu_conflict:true}).length,1);
    assert(fieldDetails({dedicated_gpu_state:'conflict'}).includes('显卡信息不一致'));
    const gpu={conflicts:{dedicated_gpu:'独显有差异',gpu:'型号有差异',cpu:'处理器不同'}};
    assert.equal(issueGroups(gpu).length,2);
    assert(tags(gpu).includes('2 项待核'));
    const details=fieldDetails(gpu);
    assert.equal(details.split('<dt>').length-1,2);
    for(const reason of Object.values(gpu.conflicts)) assert(details.includes(reason));
    assert(!fieldDetails({dedicated_gpu_state:'optional'}));
    const kbd={conflicts:{numeric_keypad:'需确认键盘'},evidence:{
      numeric_keypad_fact:'全键盘 <未写明>',numeric_keypad_fact_url:'https://www.hpstore.cn/test.html',
      keyboard_backlight_fact:'另一个字段'}};
    const proof=fieldDetails(kbd);
    assert(proof.includes('全键盘 &lt;未写明&gt;') && proof.includes('href="https://www.hpstore.cn/test.html"'));
    assert(!proof.includes('另一个字段') && !fieldDetails({...kbd,conflicts:{}}));
    kbd.evidence.numeric_keypad_fact_url='https://www.hpstore.cn/token=HIDDEN';
    assert(!fieldDetails(kbd).includes('HIDDEN'));
    """)


def test_independent_listing_and_field_sources(check):
    check("""
    const zol='https://detail.zol.com.cn/notebook/index123.shtml', pc='https://product.pconline.com.cn/asus/456.html';
    const key='https://product.pconline.com.cn/notebook/asus/456.html';
    const a={atomic_source_names:['ZOL','ZOL'],source_urls:{ZOL:zol}};
    const b={atomic_source_names:['ZOL','PConline'],source_urls:{ZOL:zol,PConline:key}};
    const missing={atomic_source_names:['PConline'],source_urls:{PConline:pc}};
    renderResults = updateActiveFilterCount = () => {};
    state.items=[a,b,missing];
    state.hardware=state.items.map(hardwareChoices);
    for (const [mode,expected] of [['single',[a]],['multi',[b]],[true,[b]],['',[a,b,missing]]]) {
      state.filters={search:'', multiOnly:mode};
      applyFilters();
      assert.deepEqual(state.filtered,expected);
    }
    const checked_at='2026-12-12T00:00:00+00:00';
    const x={source:'ZOL',url:zol,checked_at}, y={source:'PConline',url:key,checked_at};
    const historic={source:'历史合并记录',url:zol,checked_at};
    assert.equal(traceCount(b,[historic,{source:'ZOL',url:key}]),0);
    assert.equal(traceCount(b,[x,x,historic,{...y,url:key.replace('456','789')}]),1);
    assert.equal(traceCount(b,[x,y,historic]),2);
    const insecure=key.replace('https:', 'http:');
    const httpRow={...b,source_urls:{ZOL:zol,PConline:insecure}};
    assert.equal(linkCount(httpRow),1);
    assert.equal(traceCount(httpRow,[x,{...y,url:insecure}]),1);
    assert.equal(traceCount(b,[{...x,checked_at:null},{...y,checked_at:'2026-12'}]),0);
    assert.equal(traceCount(a,[x,y]),1);
    for (const kind of ['cross_source','within_source','historical','uncertain']) {
      const row={...b,weight_kg:2.3,conflicts:{weight_kg:'版本待核'},conflict_kinds:{weight_kg:kind},
        field_evidence:{weight_kg:[x,x,historic]}, comparison_notes:{weight_kg:'条件不同 <script>'}};
      assert(commonMatches(row,{conflictKind:kind,proof:'conflict'}));
      assert(!commonMatches(row,{conflictKind:kind==='historical'?'uncertain':'historical'}));
      const html=fieldDetails(row);
      assert(html.includes(disputeLabels[kind]) && html.includes('1 个可追溯平台'));
      assert(html.includes('采用 2.3') && html.includes('条件不同 &lt;script&gt;'));
    }
    assert(commonMatches({gpu_conflict:true},{conflictKind:'uncertain'}));
    assert(!commonMatches({comparison_notes:{screen_type:'可兼容'}},{proof:'conflict'}));
    """)


def test_official_matching_retains_disagreements_without_promoting_family_or_stale_claims(check):
    check(r"""
    (async () => {
    const url='https://www.asus.com.cn/laptops/test/techspec/';
    const fact={url,model:'样机 <em>',scope:'sku',status:'disagrees',value:2.3,
      raw:'<img onerror=run()>2.3kg',note:'& 核对',sha256:'a'.repeat(64),checked_at:'2026-12-23T00:00:00Z'};
    const row={brand:"华硕",title:"测试配置",screen_size:18,weight_kg:2.2,
        manufacturer_evidence:{weight_kg:fact},conflicts:{weight_kg:'两项不同'}};
    const {createHash,webcrypto}=require('node:crypto');
    if(!globalThis.crypto) globalThis.crypto=webcrypto;
    const bind = item => createHash("sha256").update("[" + identityParts(item)
      .map((v,i)=>i===8?"18.0":JSON.stringify(v)).join(", ") + "]").digest("hex");
    fact.binding=bind(row);
    const wrong={...row,title:"另一配置"};
    await bindManufacturerEvidence([row,wrong]);
    assert(!commonMatches(wrong,{maker:"exact"}));
    assert(!makerStatus({...fact,binding:undefined},row));
    assert(!makerStatus({...fact,sha256:1234},row));
    assert(!makerStatus({...fact,url:"https://www.honor.com/cn/laptops/"},row));
    assert(!makerStatus({...fact,binding:"f".repeat(64)},row));
    assert(!commonMatches(row,{proof:'official'}) && !commonMatches(row,{proof:'verified'}));
    assert(commonMatches(row,{maker:'exact'}) && commonMatches(row,{maker:'disagrees'}));
    assert(!commonMatches(row,{maker:'confirmed'}));
    assert.equal(makerStatus({...fact,status:'confirmed'},row),'confirmed');
    assert.equal(makerStatus({...fact,status:'ambiguous'},row),'ambiguous');
    assert.equal(makerStatus({...fact,scope:'series'},row),'family_only');
    for (const host of ['mall.mechrevo.com','s.lenovo.com.cn','mactivity.lenovo.com.cn','psref.lenovo.com','mitem.lenovo.com.cn']) {
      const branded={...row,brand:host.startsWith('mall.')?'机械革命':'ThinkPad'};
      await bindManufacturerEvidence([branded]);
      const other={...fact,url:'https://'+host+'/products/specs',binding:bind(branded)};
      assert.equal(makerStatus(other,branded),'disagrees');
      assert.equal(makerStatus(other,row),'');
    }
    const rog={...row,brand:"ROG"};
    await bindManufacturerEvidence([rog]);
    assert.equal(makerStatus({...fact,binding:bind(rog)},rog),'disagrees');
    const slug='ghp_'+'x'.repeat(28);
    for(const path of ['/','//','/./','/laptops/../','/token=HIDDEN/laptops','/a\x01b','/a\n',
      '/a?sessionid=HIDDEN','/session/HIDDEN','/a/%2574oken','/'+slug+'/specs','/a#HIDDEN']){
      assert(!makerStatus({...fact,url:'https://www.asus.com.cn'+path},row));
      assert.equal(evidenceLink('https://item.jd.com'+path,'查看'),'查看');
    }
    const leak='https://product.pconline.com.cn/notebook/'+slug+'/123.html';
    assert.equal(listingUrl({source_url:leak},'PConline'),'');
    assert.equal(publicHost('https://www.acer.com.cn/product.html?productid=123abc'),'www.acer.com.cn');
    assert(!publicHost('https://www.acer.com.cn/product.html?productid=123abc&sid=HIDDEN'));
    const stale={...fact,checked_at:'2026-09-25T23:59:59Z'};
    assert.equal(makerStatus(stale,row),'expired');
    assert.equal(makerStatus({...fact,checked_at:'2026-09-26T00:00:00Z'},row),'disagrees');
    for(const patch of [{scope:'series'}, {status:'family_only'}, {status:'ambiguous'},stale,{sha256:'a'},
                        {scope:'model'},{raw:''},{model:''},{value:null},{checked_at:'2026-11-31T00:00:00Z'},
                        {checked_at:'2026-12-26T00:00:00Z'},{checked_at:'2026-12-01'}]){
      assert(!["confirmed","disagrees"].includes(makerStatus({...fact,...patch},row)));
    }
    for (const unsafe of ['https://www.asus.com.cn.evil.test/a','http://www.asus.com.cn/a','javascript:alert(1)',
      'https://www.asus.com.cn@evil.test/a','https://www.asus.com.cn:9443/a','https://evil.test/https://www.asus.com.cn/a',
      'https://www.asus.com.cn/a"onclick=x','https://www.asus.com.cn\\@evil.test/a']){
      assert.equal(makerDetail({...fact,url:unsafe},row),"");
    }
    state.skuIds.set(row, 0); state.expandedSkus.add(0);
    for (const content of [rowTemplate(row),cardTemplate(row)]) {
      assert(content.includes('采用 2.2') && content.includes('与官网有分歧 · 2.3') && content.includes('官网有分歧'));
      assert(content.includes('href="'+url+'" target="_blank" rel="noopener noreferrer"'));
      assert(content.includes('样机 &lt;em&gt;') && content.includes('&lt;img') && !content.includes('<img'));
      assert(content.includes('&amp; 核对') && content.includes('2026-12-23') && !content.includes('官网键盘核验'));
    }
    const only={...row,conflicts:{},manufacturer_evidence:{weight_kg:fact}};
    await bindManufacturerEvidence([only]);
    assert(commonMatches(only,{proof:'conflict'}));
    assert(fieldDetails(only).includes('与官网有分歧'));
    assert(!fieldDetails(only).includes("显卡信息不一致"));
    for(const variant of [stale,{...fact,status:'confirmed'},{...fact,status:'family_only'},
      {...fact,scope:'series'},{...fact,status:'ambiguous'},{...fact,binding:''}]){
      only.manufacturer_evidence.weight_kg=variant;
      assert(!commonMatches(only,{proof:'conflict'}));
      assert.equal(fieldDetails(only),'');
      assert(!sourceList(only).includes('maker-reading'));
    }
    for(const key of ["gpu","dedicated_gpu"]){
      const candidate={...row,conflicts:{},gpu:"RTX 5060",dedicated_gpu:true,manufacturer_evidence:{}};
      candidate.manufacturer_evidence[key]={...fact,binding:bind(candidate),value:key==="gpu"?"RTX 5070":"无独显"};
      await bindManufacturerEvidence([candidate]);
      assert.deepEqual(pendingFields(candidate),[key]);
      assert(hardwareMatches(hardwareChoices(candidate),{gpuType:"conflict"}));
      assert(!hardwareMatches(hardwareChoices(candidate),{gpuType:"dedicated"}));
      assert(commonMatches(candidate,{proof:'conflict'}) && tags(candidate).includes("显卡待核"));
      candidate.manufacturer_evidence[key].status="confirmed";
      assert(hardwareMatches(hardwareChoices(candidate),{gpuType:"dedicated"}));
      assert(!fieldDetails(candidate));
    }
    only.manufacturer_evidence.weight_kg={...fact,status:'confirmed'};
    assert(sourceList(only).includes(url));
    only.conflicts={weight_kg:'历史差异待核'};
    assert(fieldDetails(only).includes('历史差异待核'));
    assert(!fieldDetails(only).includes('官网核对一致'));
    row.title='改变后的配置'; assert(!makerStatus(fact,row));
    })();
    """)
