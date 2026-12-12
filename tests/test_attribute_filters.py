"""Exercise the published selector code against small, offline SKU fixtures."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")


def run_js(checks):
    app = (ROOT / "docs/app.js").read_text(encoding="utf-8")
    config = json.loads((ROOT / "config/filter_conditions.json").read_text(encoding="utf-8"))
    prelude = """
    const assert = require('node:assert/strict');
    const window={matchMedia:()=>({matches:false})}, localStorage={getItem:()=>null};
    const document={addEventListener(){}};
    """ + "const config=" + json.dumps(config) + ";\n"
    assert "  load();" in app
    subprocess.run(["node", "-"], input=(prelude + app.replace("  load();", checks)).encode(),
                   check=True, timeout=10)


def test_default_boundaries_missing_brightness_and_clear():
    run_js("""
    renderResults = updateActiveFilterCount = () => {};
    const base = {memory_gb:24, storage_gb:1024, dedicated_gpu:false};
    const levels = [350, 500, null, undefined, "", "未标明", "350 nit", 0, 349, "300", "300 尼特"];
    state.items = levels.map(brightness => ({...base, brightness}));
    state.items.push(...[{memory_gb:null}, {storage_gb:null}, {memory_gb:16}, {storage_gb:512},
                         {dedicated_gpu:true}].map(diff => ({...base, ...diff})));
    state.hardware = state.items.map(hardwareChoices);
    state.filters = {search:"", ...defaultFilters(config)};
    applyFilters();
    assert.deepEqual(state.filtered, state.items.slice(0,7));
    state.filters.gpuType = "";
    applyFilters();
    assert.equal(state.filtered.length,8);
    state.filters = {search:""};
    applyFilters();
    assert.deepEqual(state.filtered, state.items);
    state.rules = [{field:"memory_gb",op:"gte",value:"24"}, {field:"brightness",op:"lt",value:"350"}];
    applyFilters();
    assert.deepEqual(state.filtered.map(row => row.brightness), [0, 349, "300"]);
    """)


def test_cpu_gpu_cascade_uses_explicit_models_and_keeps_variants():
    run_js("""
    const cpu = (cpu, extra) => cpuChoices({cpu,...extra});
    assert.deepEqual(cpu("Ultra7 255HX"),cpu("Intel 酷睿Ultra 7 Processor 255HX"));
    assert.equal(cpu("Intel 酷睿Ultra X7 358H").cpuFamily,"Ultra X7");
    assert.equal(cpu("i7-13700H",{cpu_family:"i3"}).cpuFamily,"i7");
    assert.deepEqual(cpu("12700H",{cpu_family:"i7"}),cpu("i7 12700H"));
    assert.deepEqual(cpu("R9-9955HX"),cpu("Ryzen 9 9955HX",{cpu_brand:"Intel"}));
    assert.equal(cpu("R9-9955HX").cpuBrand,"AMD");
    const dual=hardwareChoices({dedicated_gpu:true, gpu:"NVIDIA GeForce RTX5070Ti+Intel UHD Graphics",
                                cpu:"i7-14650HX"});
    assert(hardwareMatches(dual,{cpuBrand:"Intel",cpuFamily:"i7",cpuModel:"i7-14650HX",
                                 gpuType:"dedicated",gpuModel:"RTX 5070 Ti"}));
    assert(!hardwareMatches(dual,{gpuModel:"RTX 5070"}));
    assert(!hardwareMatches(dual,{gpuType:"integrated"}));
    assert(!hardwareMatches(dual,{cpuFamily:"Ultra 7"}));
    assert.deepEqual(dual.gpuModel, ["RTX 5070 Ti"]);
    const igpu = hardwareChoices({dedicated_gpu:false, gpu:"AMD Radeon 780M"});
    assert(hardwareMatches(igpu,{gpuType:"integrated",gpuModel:"AMD Radeon 780M"}));
    assert(!hardwareMatches(igpu,{gpuType:"dedicated"}));
    assert(hardwareMatches(hardwareChoices({gpu:""}),{gpuModel:"型号未标明"}));
    """)


def test_dynamic_nested_fields_operators_and_sparse_values():
    run_js("""
    const row = {ports:["HDMI", "USB-C"], source_ranks:{ZOL:12}, brightness:null,
                 battery_wh:60.5, dedicated_gpu:false, future:[{speed:20}], model:"RTX 5070"};
    const fields=attributePaths([{price:1},row]);
    for (const key of ["price","ports","source_ranks","source_ranks.ZOL","future.speed","brightness"])
      assert(fields.includes(key));
    const match = (field,op,value="") => matchesRule(row,{field,op,value});
    assert(match("ports","contains","usb"));
    assert(match("ports","not_contains","VGA"));
    assert(!match("ports","not_contains","HDMI"));
    assert(match("source_ranks.ZOL","gt","11"));
    assert(match("source_ranks.ZOL","lte","12"));
    assert(match("future.speed","gte","20"));
    assert(match("battery_wh","lt","61"));
    assert(match("battery_wh","equals","60.50"));
    assert(match("battery_wh","not_equals","60"));
    assert(match("dedicated_gpu","equals","否"));
    assert(match("dedicated_gpu","present"));
    assert(match("brightness","missing"));
    assert(!match("brightness","lte","350"));
    assert(!match("brightness","not_contains","0"));
    assert(!match("model","gt","50"));
    assert(!match("battery_wh","gt","unknown"));
    assert(!match("constructor","present"));
    """)
