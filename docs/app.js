(() => {
  "use strict";

  const state = {
    items: [],
    filtered: [],
    hardware: [],
    rules: [],
    config: null,
    view: window.matchMedia("(max-width: 780px)").matches ? "cards" : (localStorage.getItem("nb-view") || "table"),
    expandedSeries: new Set(),
    // Identity keys can span several RAM/GPU variants. Use the original payload row.
    skuIds: new WeakMap(),
    expandedSkus: new Set(),
    sortRules: [{ field: "source_rank", dir: "asc" }],
    filters: {
      search: "",
      cpuBrand: "",
      gpuType: "",
      brand: "",
      screenMin: null,
      refreshMin: null,
      memoryMin: null,
      storageMin: null,
      batteryMin: null,
      priceMin: null,
      priceMax: null,
    },
  };

  const $ = (selector) => document.querySelector(selector);
  const escapeHtml = (value) => String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");

  const display = (value, suffix = "") =>
    value === null || value === undefined || value === "" ? "—" : `${escapeHtml(value)}${suffix}`;

  const quote = (item) => [item.price, item.historical_price].find(
    n => typeof n === "number" && Number.isFinite(n) && n > 0
  );
  const priceLabel = (item) => {
    if (!quote(item)) return "";
    if (!(item.price > 0)) return "ZOL 历史报价 · 2026-08";
    const date = item.price_checked_at ? " · " + stamp(item.price_checked_at).slice(0, 10) : "";
    const label = "参考报价" + date;
    return /^https:\/\/(?:product\.pconline\.com\.cn|detail\.zol\.com\.cn|item\.jd\.com)\//i.test(item.price_url)
      ? `<a href="${escapeHtml(item.price_url)}" target="_blank" rel="noopener">${label}</a>` : label;
  };
  const stamp = (iso) => {
    if (!iso || !Number.isFinite(Date.parse(iso))) return "待更新";
    return new Intl.DateTimeFormat("sv-SE", {
      timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", hourCycle: "h23"
    }).format(new Date(iso));
  };
  const money = (value) => {
    const number = Number(value);
    return Number.isFinite(number) && number > 0
      ? `¥${new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 }).format(number)}`
      : "暂无报价";
  };

  const fieldTemplates = {
    cpu_brand: () => selectField("cpuBrand", "CPU 品牌", [["", "全部"]]),
    cpu_family: () => selectField("cpuFamily", "CPU 系列", [["", "全部"]]) +
      selectField("cpuModel", "CPU 型号", [["", "全部"]]),
    gpu_type: () => selectField("gpuType", "显卡类型", [
      ["", "全部"], ["dedicated", "带独立显卡"], ["integrated", "不带独立显卡"]
    ]),
    gpu: () => selectField("gpuModel", "显卡型号", [["", "全部"]]),
    screen_size: () => numberField("screenMin"),
    resolution: () => selectField("resolution", "分辨率", [["", "全部"]]),
    brightness: () => numberField("brightnessMin") + '<small>保留未标明亮度的配置</small>',
    storage_protocol: () => selectField("protocol", "硬盘协议", [["", "全部"]]),
    refresh_rate: () => numberField("refreshMin"),
    memory_gb: () => numberField("memoryMin"),
    storage_gb: () => numberField("storageMin"),
    numeric_keypad: () => "",
    keyboard_backlight: () => "",
    battery_wh: () => numberField("batteryMin"),
    ports: () => selectField("portMode", "接口匹配", [["has", "包含"], ["exclude", "不包含"]]) +
      '<label class="field">接口关键词<input data-filter="portText" type="search" placeholder="USB / HDMI"></label>',
    price: () => rangeField("priceMin", "priceMax", "价格区间", "¥"),
    brand: () => selectField("brand", "品牌", [["", "全部"]]),
    multi_source: () => checkField("multiOnly", "仅多源交叉验证", false),
  };

  function selectField(key, label, options) {
    return `<label class="select-field"><span>${label}</span><select data-filter="${key}">${
      options.map(([value, text]) => `<option value="${escapeHtml(value)}">${escapeHtml(text)}</option>`).join("")
    }</select></label>`;
  }

  const ranges = {
    screen: ["screen_size", "屏幕尺寸", "英寸"], refresh: ["refresh_rate", "刷新率", "Hz"],
    memory: ["memory_gb", "内存", "GB"], storage: ["storage_gb", "存储", "GB"],
    battery: ["battery_wh", "电池容量", "Wh"], brightness: ["brightness", "亮度", "nits"],
    price: ["price", "价格", "¥"],
  };

  function numberField(key) {
    const prefix = key.slice(0, -3);
    const [, label, unit] = ranges[prefix];
    return rangeField(key, prefix + "Max", label, unit);
  }

  function rangeField(minKey, maxKey, label, unit) {
    const field = ranges[minKey.slice(0, -3)][0];
    const decimals = state.items.reduce((max, item) => {
      const n = field === "price" ? quote(item) : item[field];
      return Math.max(max, String(n).split(".")[1]?.length || 0);
    }, 0);
    const step = 10 ** -Math.min(3, decimals);
    return `<div class="field"><label>${label} · ${unit}</label><div class="range-row">
      <input data-filter="${minKey}" aria-label="${label}下限" type="number" min="0" step="${step}" placeholder="最低">
      <input data-filter="${maxKey}" aria-label="${label}上限" type="number" min="0" step="${step}" placeholder="最高">
    </div><small role="alert"></small></div>`;
  }

  function checkField(key, label, checked) {
    return `<label class="check-row"><input data-filter="${key}" type="checkbox" ${checked ? "checked" : ""}>${label}</label>`;
  }

  const listingPatterns = {
    ZOL: /^https?:\/\/detail\.zol\.com\.cn\/notebook\/index\d+\.shtml$/i,
    PConline: /^https?:\/\/product\.pconline\.com\.cn\/notebook\/[\w-]+\/\d+\.html$/i,
    JD: /^https?:\/\/item\.jd\.com\/\d+\.html$/i,
    Machinike: /^https?:\/\/www\.machenike\.com\/product\/\d+\.html$/i,
  };

  function listingUrl(item, source) {
    const pattern = Object.hasOwn(listingPatterns, source) && listingPatterns[source];
    const url = item.source_urls?.[source] || item.source_url;
    return pattern && typeof url === "string" && pattern.test(url) ? url : "";
  }

  function sourceBadges(item) {
    const sources = item.atomic_source_names || [];
    return `<div class="source-badges ${sources.length > 1 ? "multi" : ""}">${
      sources.map(source => {
        const note = item.keyboard_unverified_sources?.includes(source) ? "(未验证键盘)" : "";
        return `<span class="source-badge">${escapeHtml(source)}${note}</span>`;
      }).join("")
    }</div>`;
  }

  function sourceList(item) {
    const names = { ZOL: "中关村在线", PConline: "太平洋电脑网", JD: "京东", Machinike: "机械师官网" };
    const links = (item.atomic_source_names || []).map(source => {
      const url = listingUrl(item, source);
      const label = escapeHtml(source) + (Object.hasOwn(names, source) ? " · " + names[source] : "");
      const rank = item.source_ranks?.[source];
      const note = item.keyboard_unverified_sources?.includes(source) ? "该来源未验证键盘" : "";
      const caption = [Number.isInteger(rank) && rank > 0 ? "榜单 #" + rank : "", note].filter(Boolean).join(" · ");
      const content = url
        ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${label} ↗</a>`
        : `<span>${label} · 暂无可确认的商品链接</span>`;
      return `<li>${content}${caption ? `<small>${caption}</small>` : ""}</li>`;
    }).join("");
    return `<div class="source-list"><strong>数据来源</strong><ul>${links || "<li>暂无可确认的商品链接</li>"}</ul></div>`;
  }

  function skuButton(item, view) {
    const id = state.skuIds.get(item);
    return `<button type="button" class="model-name sku-toggle" aria-controls="${view}-sources-${id}"
      aria-expanded="${state.expandedSkus.has(id)}">${escapeHtml(item.title || item.model)}</button>`;
  }

  function skuSources(item, view) {
    const id = state.skuIds.get(item);
    const open = state.expandedSkus.has(id);
    const attrs = `class="sku-sources" id="${view}-sources-${id}" ${open ? "" : "hidden"}`;
    const content = open ? sourceList(item) : "";
    return view === "table" ? `<tr ${attrs}><td colspan="12">${content}</td></tr>` : `<div ${attrs}>${content}</div>`;
  }

  function tags(item) {
    const values = [
      [
        item.cpu_voltage_type === "desktop_performance"
          ? "桌面级 CPU · 形态已核验"
          : "H 系",
        "performance",
      ],
      [item.dedicated_gpu ? "独显" : "集显", item.dedicated_gpu ? "dedicated" : ""],
      ["数字键盘", ""],
      ["背光", ""],
    ];
    return `<div class="tag-row">${values.map(([text, kind]) =>
      `<span class="tag ${kind}">${text}</span>`).join("")}</div>`;
  }

  function rowTemplate(item) {
    const multi = Number(item.source_count) >= 2;
    return `<tr data-sku="${state.skuIds.get(item)}" class="${multi ? "multi-source" : ""}">
      <td>${skuButton(item, "table")}
        <span class="subtle">${escapeHtml(item.brand || "品牌待确认")}</span>${tags(item)}</td>
      <td>${display(item.cpu)}</td>
      <td>${display(item.gpu)}</td>
      <td>${display(item.screen_size, "″")}<span class="subtle">${display(item.screen_type)} · ${display(item.refresh_rate, "Hz")}</span></td>
      <td>${display(item.resolution)}<span class="subtle">${display(item.color_gamut)}</span></td>
      <td>${display(item.brightness, "nits")}</td>
      <td>${display(item.memory_gb, "GB")}</td>
      <td>${display(item.storage_gb, "GB")}<span class="subtle">${display(item.storage_protocol)}</span></td>
      <td>${display(item.battery_wh, "Wh")}</td>
      <td><div class="ports">${Array.isArray(item.ports) && item.ports.length ? `<details><summary>${item.ports.length} 组接口</summary>${escapeHtml(item.ports.join(" · "))}</details>` : "—"}</div></td>
      <td><span class="price">${money(quote(item))}</span><span class="subtle">${priceLabel(item)}</span></td>
      <td>${sourceBadges(item)}<span class="subtle">榜单 #${display(item.source_rank)}</span></td>
    </tr>${skuSources(item, "table")}`;
  }

  // SPU 级系列识别：型号剥离括号配置后缀（联想拯救者Y7000 2025(i7.../16GB...) -> 联想拯救者Y7000 2025）
  function spuIdentity(item) {
    const model = String(item.model || item.title || "");
    let base = model.split(/[（(]/)[0].trim();
    // JD 长标题无括号：截断到"品牌+型号"（取前 18 字符内最后一个空格/分隔）
    if (base === model && base.length > 18) {
      const cut = base.slice(0, 18);
      const sp = Math.max(cut.lastIndexOf(" "), cut.lastIndexOf("·"), cut.lastIndexOf("-"), cut.lastIndexOf("【"));
      if (sp > 4) base = cut.slice(0, sp).trim();
      else base = cut.trim();
    }
    const brand = String(item.brand || "").trim();
    return {
      key: "spu|" + brand + "|" + base.replace(/\s+/g, ""),
      name: base || model,
      brand: brand,
    };
  }

  function groupRowsBySpu(rows) {
    const groups = [];
    const map = new Map();
    rows.forEach((row) => {
      const id = spuIdentity(row);
      let g = map.get(id.key);
      if (!g) {
        g = { key: id.key, name: id.name, brand: id.brand, rows: [] };
        map.set(id.key, g);
        groups.push(g);
      }
      g.rows.push(row);
    });
    return groups;
  }


  function skuList(item) {
    const skus = Array.isArray(item.sku_configs) ? item.sku_configs : [];
    if (!skus.length) return "";
    const rows = skus.slice(0, 8).map((s) =>
      `<li>${escapeHtml(s.gpu || "—")} · ${escapeHtml(s.memory || "—")}</li>`
    ).join("");
    return `<details class="sku-details"><summary>${skus.length} 个 SKU 配置</summary><ul class="sku-list">${rows}${skus.length > 8 ? `<li class="subtle">…共 ${skus.length} 个</li>` : ""}</ul></details>`;
  }

  function cardTemplate(item) {
    const multi = Number(item.source_count) >= 2;
    return `<article data-sku="${state.skuIds.get(item)}" class="laptop-card ${multi ? "multi-source" : ""}">
      <div class="card-top"><div>${skuButton(item, "card")}
      <span class="subtle">${escapeHtml(item.brand || "")} · 综合榜 #${display(item.source_rank)}</span></div>
      <div class="card-quote"><span class="price">${money(quote(item))}</span><small class="subtle">${priceLabel(item)}</small></div></div>
      ${tags(item)}
      <div class="card-specs">
        <div><span>处理器</span><strong>${display(item.cpu)}</strong></div>
        <div><span>显卡</span><strong>${display(item.gpu)}</strong></div>
        <div><span>屏幕</span><strong>${display(item.screen_size, "″")} · ${display(item.refresh_rate, "Hz")}</strong></div>
        <div><span>内存 / 存储</span><strong>${display(item.memory_gb, "GB")} / ${display(item.storage_gb, "GB")}</strong></div>
      </div>
      ${skuList(item)}
      <div class="card-footer">${sourceBadges(item)}</div>
      ${skuSources(item, "card")}
    </article>`;
  }

  // Canonical choices are display-only. Keep the original strings for evidence and search.
  function cpuChoices(item) {
    const raw = String(item.cpu || "").trim();
    const name = raw.replace(/Intel|AMD|酷睿|Core|Processor|锐龙/gi, "").trim();
    const series = name.match(/^(ultra\s*x?[3579]|i[3579]|r(?:yzen)?\s*[3579]|[3579](?=\s+\d))/i);
    const code = (series?.[1] || item.cpu_family || "").replace(/\s+/g, "").toUpperCase();
    const suffix = name.slice(series?.[0].length || 0).replace(/^[\s-]+/, "").toUpperCase();
    let family = item.cpu_family || "";
    if (/^ULTRAX?[3579]$/.test(code)) family = "Ultra " + code.slice(5);
    else if (/^I[3579]$/.test(code)) family = code.toLowerCase();
    else if (/^R(YZEN)?[3579]$/.test(code)) family = "Ryzen " + code.slice(-1);
    else if (/^[3579]$/.test(code)) family = "Core " + code;
    // Product names can contain "Ultra" even on a Ryzen SKU. Prefer an explicit CPU series.
    const brand = /^Ryzen /.test(family) ? "AMD" : /^(i\d|Ultra |Core )/.test(family) ? "Intel" : item.cpu_brand;
    const separator = /^i\d$/.test(family) ? "-" : " ";
    const model = family && suffix && (series || /^\d/.test(name)) ? family + separator + suffix : raw;
    return { cpuBrand: brand, cpuFamily: family, cpuModel: model };
  }

  function gpuName(value) {
    return value.trim().replace(/^(?:NVIDIA\s+)?(?:GeForce\s+)?(?=RTX|GTX)/i, "")
      .replace(/^(RTX|GTX)\s*/i, (_, prefix) => prefix.toUpperCase() + " ")
      .replace(/^AMD Radeon?\s+RX\s*/i, "AMD Radeon RX ")
      .replace(/(\d)\s*Ti$/i, "$1 Ti").replace(/(\d)\s*Ada$/i, "$1 Ada");
  }

  function hardwareChoices(item) {
    const gpuType = item.dedicated_gpu === true ? "dedicated" :
      item.dedicated_gpu === false ? "integrated" : item.gpu_type;
    // Dual-GPU rows can name a secondary iGPU. They still have a dedicated GPU.
    const models = String(item.gpu || "").split("+").map(gpuName).filter(Boolean);
    const discrete = models.filter(name => /^(?:RTX |GTX |AMD Radeon RX )/i.test(name));
    const gpuModel = gpuType === "dedicated" && discrete.length ? discrete : models;
    return { ...cpuChoices(item), gpuType, gpuModel: gpuModel.length ? gpuModel : ["型号未标明"] };
  }

  function hardwareMatches(hw, f) {
    return (!f.cpuBrand || hw.cpuBrand === f.cpuBrand) &&
      (!f.cpuFamily || hw.cpuFamily === f.cpuFamily) &&
      (!f.cpuModel || hw.cpuModel === f.cpuModel) &&
      (!f.gpuType || hw.gpuType === f.gpuType) &&
      (!f.gpuModel || hw.gpuModel.includes(f.gpuModel));
  }

  function fillSelect(key, values) {
    const input = filterInput(key);
    const choices = [...new Set(values.filter(Boolean))].sort(hardwareOrder.compare);
    input.replaceChildren(new Option("全部", ""), ...choices.map(v => new Option(v, v)));
  }

  const hardwareOrder = new Intl.Collator("zh-CN", { numeric: true });
  function syncHardware(next) {
    function update(key, values) {
      fillSelect(key, values);
      const input = filterInput(key);
      input.value = next[key];
      if (input.selectedIndex < 0) input.selectedIndex = 0;
      next[key] = input.value;
    }
    const cpus = state.hardware.filter(hw => !next.cpuBrand || hw.cpuBrand === next.cpuBrand);
    update("cpuFamily", cpus.map(hw => hw.cpuFamily));
    update("cpuModel", cpus.filter(hw => !next.cpuFamily || hw.cpuFamily === next.cpuFamily)
      .map(hw => hw.cpuModel));
    update("gpuModel", state.hardware.filter(hw => !next.gpuType || hw.gpuType === next.gpuType)
      .flatMap(hw => hw.gpuModel));
  }

  function renderFilterGroups() {
    const groups = [...document.querySelectorAll("th[data-fields]")].map((th, index) => {
      const button = th.querySelector("button");
      button.dataset.column = String(index);
      button.setAttribute("aria-label", "筛选" + button.textContent);
      return { label: button.textContent, fields: th.dataset.fields.split(" ") };
    });
    $("#filter-groups").innerHTML = groups.map((group, index) => {
      const content = group.fields.map((field) => fieldTemplates[field]?.() || "").join("");
      if (!content) throw new Error("表头缺少筛选项");
      return `<details class="filter-group" data-group="${index}" open>
        <summary>${escapeHtml(group.label)}</summary><div class="group-body">${content}</div>
      </details>`;
    }).join("");

    fillSelect("brand", state.items.map(item => item.brand));
    fillSelect("cpuBrand", state.hardware.map(hw => hw.cpuBrand));
    fillSelect("resolution", state.items.map(item => item.resolution));
    fillSelect("protocol", state.items.map(item => item.storage_protocol));
    document.querySelectorAll("[data-filter]").forEach((input) => {
      input.addEventListener("input", onFilterChange);
    });
  }

  function renderForcedFilters() {
    const forced = state.config?.forced || {};
    $("#forced-filters").innerHTML = Object.values(forced).map((rule) => {
      const value = rule.value === true
        ? "是"
        : (rule.allowed_values
          ? "H / HX / HS / HK；桌面级 CPU 仅限形态证据例外"
          : rule.value);
      return `<div class="forced-pill">${escapeHtml(rule.label)} · ${escapeHtml(value)}</div>`;
    }).join("");
  }

  function onFilterChange(event) {
    const next = { search: $("#search").value };
    let invalid = null;
    for (const input of document.querySelectorAll("[data-filter]")) {
      next[input.dataset.filter] = input.type === "checkbox" ? input.checked :
        input.type === "number" ? (input.value === "" ? null : input.valueAsNumber) : input.value;
    }
    for (const pair of document.querySelectorAll(".range-row")) {
      const [lo, hi] = pair.querySelectorAll("input");
      const min = next[lo.dataset.filter], max = next[hi.dataset.filter];
      lo.max = max ?? "";
      hi.min = Math.max(0, min ?? 0);
      const error = min !== null && max !== null && min > max ? "下限不能大于上限" :
        (!lo.validity.valid || !hi.validity.valid) ? "请输入有效的非负数" : "";
      pair.nextElementSibling.textContent = error;
      for (const input of [lo, hi]) input.setAttribute("aria-invalid", String(Boolean(error)));
      if (error && !invalid) invalid = lo;
    }
    if (invalid) {
      if (event?.target.id === "apply-filters") {
        invalid.closest("details").open = true;
        invalid.focus();
      }
      return false;
    }
    if (["cpuBrand", "cpuFamily", "gpuType"].some(key => state.filters[key] !== next[key])) {
      syncHardware(next);
    }
    state.filters = next;
    applyFilters();
    return true;
  }

  const fieldNames = {
    model: "机型", brand: "品牌", title: "商品标题", product_form: "产品类型",
    cpu_brand: "CPU 品牌", cpu_family: "CPU 系列", cpu: "CPU 型号", cpu_voltage_type: "CPU 电压类型",
    dedicated_gpu: "带独立显卡", gpu_type: "显卡类型", gpu: "显卡型号",
    memory_gb: "内存 (GB)", storage_gb: "硬盘 (GB)", storage_protocol: "硬盘协议", storage_slots: "硬盘插槽",
    screen_size: "屏幕尺寸 (英寸)", brightness: "亮度 (nit)", refresh_rate: "刷新率 (Hz)",
    resolution: "分辨率", screen_type: "屏幕类型", color_gamut: "色域",
    weight_kg: "重量 (kg)", battery_wh: "电池容量 (Wh)", ports: "接口",
    numeric_keypad: "数字小键盘", keyboard_backlight: "键盘背光",
    price: "当前报价 (元)", historical_price: "历史报价 (元)", currency: "货币",
    price_checked_at: "核价时间", price_url: "报价链接", source: "来源", source_count: "来源数",
    atomic_source_names: "各来源名称", source_url: "商品链接", source_urls: "各来源链接",
    spec_url: "参数链接", source_rank: "榜单排名", source_ranks: "各来源排名",
    source_product_id: "来源商品编号", source_category: "来源分类", fetched_at: "采集时间",
    evidence: "参数依据", listing_evidence: "商品页依据", keyboard_fact_sources: "键盘核验来源",
    keyboard_unverified_sources: "未核验键盘的来源", publish_eligible: "符合发布条件",
    discovery_rank: "发现顺序", identity_key: "配置标识", checkpoint: "采集检查点", crawl_warning: "采集提示",
    checked_at: "核验时间", url: "链接", detail_url: "详情链接", detail_sha256: "详情摘要",
    keyboard_backlight_fact: "背光依据", numeric_keypad_fact: "小键盘依据",
    keyboard_backlight_fact_url: "背光依据链接", numeric_keypad_fact_url: "小键盘依据链接",
  };

  function fieldLabel(path) {
    return path.split(".").map(key => Object.hasOwn(fieldNames, key) ? fieldNames[key] : key).join(" / ");
  }

  // Walk every SKU, including sparse source-specific evidence. Array indices are not field names.
  function attributePaths(items) {
    const paths = new Set();
    function visit(value, prefix) {
      if (Array.isArray(value)) value.forEach(entry => visit(entry, prefix));
      else if (value && typeof value === "object") {
        for (const [key, entry] of Object.entries(value)) {
          const path = prefix + key;
          paths.add(path);
          visit(entry, path + ".");
        }
      }
    }
    visit(items, "");
    const known = Object.keys(fieldNames).filter(key => paths.has(key));
    return known.concat([...paths].filter(key => !Object.hasOwn(fieldNames, key)).sort());
  }

  function attributeValues(value, path) {
    if (value == null) return [];
    if (Array.isArray(value)) return value.flatMap(entry => attributeValues(entry, path));
    if (path.length) {
      const [key, ...rest] = path;
      return Object.hasOwn(value, key) ? attributeValues(value[key], rest) : [];
    }
    if (typeof value === "object") return Object.values(value).flatMap(entry => attributeValues(entry, []));
    return String(value).trim() ? [value] : [];
  }

  function asNumber(value) {
    if (typeof value === "number") return Number.isFinite(value) ? value : null;
    if (typeof value !== "string" || !/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(value.trim())) return null;
    return Number.isFinite(Number(value)) ? Number(value) : null;
  }

  const operators = {
    contains: "包含", not_contains: "不包含", equals: "等于 =", not_equals: "不等于 ≠",
    gt: "大于 >", gte: "大于等于 ≥", lt: "小于 <", lte: "小于等于 ≤",
    present: "有值", missing: "缺失",
  };
  const comparisons = {
    gt: (a, b) => a > b, gte: (a, b) => a >= b, lt: (a, b) => a < b, lte: (a, b) => a <= b,
  };
  const normalize = value => String(value).normalize("NFKC").trim().toLowerCase();

  function matchesRule(item, rule) {
    const values = attributeValues(item, rule.field.split("."));
    const { op, value } = rule;
    if (op === "missing") return !values.length;
    if (op === "present") return Boolean(values.length);
    if (!values.length) return false;
    const target = asNumber(value);
    if (comparisons[op]) {
      return target != null && values.some(raw => {
        const n = asNumber(raw);
        return n != null && comparisons[op](n, target);
      });
    }
    const text = normalize(value);
    const found = values.some(raw => {
      if (["equals", "not_equals"].includes(op) && target != null && asNumber(raw) != null) {
        return asNumber(raw) === target;
      }
      const labels = [normalize(raw)];
      if (typeof raw === "boolean") labels.push(raw ? "是" : "否");
      if (rule.field === "gpu_type" && raw === "dedicated") labels.push("独显", "独立显卡");
      if (rule.field === "gpu_type" && raw === "integrated") labels.push("集显", "集成显卡", "核芯显卡");
      return labels.some(label => ["contains", "not_contains"].includes(op) ? label.includes(text) : label === text);
    });
    return ["not_contains", "not_equals"].includes(op) ? !found : found;
  }

  function bindAttributes() {
    const box = $("#attribute-filters");
    const fields = attributePaths(state.items);
    let sequence = 0;
    function suggestValues(field, list) {
      const path = field.split(".");
      const values = new Set(state.items.flatMap(item => attributeValues(item, path)));
      const options = [...values].map(String).filter(v => v.length <= 60).sort(hardwareOrder.compare);
      list.replaceChildren(...options.map(v => new Option(v, v)));
    }
    function updateRules() {
      state.rules = [];
      for (const row of box.querySelectorAll(".attribute-rule")) {
        const field = row.querySelector(".attribute-name").value;
        const op = row.querySelector(".attribute-op").value;
        const input = row.querySelector("input");
        input.disabled = op === "present" || op === "missing";
        const value = input.disabled ? "" : input.value.trim();
        input.placeholder = input.disabled ? "无需输入" : comparisons[op] ? "数值" : "输入筛选值";
        const invalid = Boolean(value && comparisons[op] && asNumber(value) == null);
        row.querySelector("small").textContent = invalid ? "请输入数值，此条件尚未生效" : "";
        input.setAttribute("aria-invalid", String(invalid));
        if (!invalid && (input.disabled || value)) state.rules.push({ field, op, value, row });
      }
      applyFilters();
    }
    $("#add-filter").addEventListener("click", () => {
      const row = document.createElement("div");
      row.className = "attribute-rule";
      row.innerHTML = '<span>且</span><select class="attribute-name" aria-label="属性名"></select>' +
        '<select class="attribute-op" aria-label="筛选条件"></select>' +
        '<input type="search" aria-label="筛选值" placeholder="输入筛选值">' +
        '<button type="button" aria-label="移除筛选字段">×</button><small role="alert"></small><datalist></datalist>';
      const field = row.querySelector(".attribute-name");
      for (const key of fields) field.add(new Option(fieldLabel(key) + " · " + key, key));
      const operator = row.querySelector(".attribute-op");
      for (const [key, label] of Object.entries(operators)) operator.add(new Option(label, key));
      const input = row.querySelector("input");
      const list = row.querySelector("datalist");
      list.id = "suggestions-" + ++sequence;
      input.setAttribute("list", list.id);
      suggestValues(field.value, list);
      field.addEventListener("change", () => {
        input.value = "";
        suggestValues(field.value, list);
        updateRules();
      });
      operator.addEventListener("change", updateRules);
      input.addEventListener("input", updateRules);
      row.querySelector("button").addEventListener("click", () => {
        row.remove();
        updateRules();
      });
      box.append(row);
      field.focus();
    });
  }

  function inRange(value, min, max, keepUnknown = false) {
    if (min == null && max == null) return true;
    const number = asNumber(value);
    if (number == null) return keepUnknown;
    return (min == null || number >= min) && (max == null || number <= max);
  }

  function brightnessValue(value) {
    return typeof value === "string" ? value.trim().replace(/\s*(?:nits?|尼特|cd\/m[²2])$/i, "") : value;
  }

  function applyFilters() {
    const f = state.filters;
    const query = f.search.trim().toLocaleLowerCase("zh-CN");
    state.filtered = state.items.filter((item, index) => {
      if (query && ![item.title, item.model, item.cpu, item.gpu, item.brand].join(" ").toLocaleLowerCase("zh-CN").includes(query)) return false;
      if (!hardwareMatches(state.hardware[index], f)) return false;
      if (f.brand && item.brand !== f.brand) return false;
      if (f.resolution && item.resolution !== f.resolution) return false;
      if (f.protocol && item.storage_protocol !== f.protocol) return false;
      if (f.portText?.trim()) {
        const ports = String(item.ports || "").trim().toLowerCase();
        if (!ports || ports.includes(f.portText.trim().toLowerCase()) === (f.portMode === "exclude")) return false;
      }
      for (const [key, [field]] of Object.entries(ranges)) {
        const value = field === "price" ? quote(item) : field === "brightness" ? brightnessValue(item[field]) : item[field];
        if (!inRange(value, f[key + "Min"], f[key + "Max"], key === "brightness")) return false;
      }
      if (f.multiOnly && !(Number(item.source_count) >= 2)) return false;
      return state.rules.every(rule => matchesRule(item, rule));
    });
    sortItems();
    renderResults();
    updateActiveFilterCount();
  }

  // Excel 式多级排序：规则列表（字段 + 升/降），依次比较（第一关键字优先）
  const SORT_FIELDS = [
    ["source_rank", "综合榜单"],
    ["price", "价格"],
    ["screen_size", "屏幕尺寸"],
    ["refresh_rate", "刷新率"],
    ["memory_gb", "内存"],
    ["storage_gb", "存储"],
    ["numeric_keypad", "数字键盘"],
    ["keyboard_backlight", "键盘背光"],
    ["source_count", "多源数"],
    ["brand", "品牌"],
    ["cpu", "处理器"],
  ];

  function sortFieldValue(item, field) {
    const large = Number.MAX_SAFE_INTEGER;
    switch (field) {
      case "source_rank":
        return -(item.source_count || 0) * 1e9 + (item.source_rank ?? large);
      case "price":
        return quote(item) ?? large;
      case "screen_size":
        return parseFloat(item.screen_size) || 0;
      case "refresh_rate":
        return parseFloat(item.refresh_rate) || 0;
      case "memory_gb":
        return Number(item.memory_gb) || 0;
      case "storage_gb":
        return Number(item.storage_gb) || 0;
      case "numeric_keypad":
        return Number(item.numeric_keypad) || 0;
      case "keyboard_backlight":
        return Number(item.keyboard_backlight) || 0;
      case "source_count":
        return Number(item.source_count) || 0;
      case "brand":
        return String(item.brand || "").toLocaleLowerCase("zh-CN");
      case "cpu":
        return String(item.cpu || "").toLocaleLowerCase("zh-CN");
      default:
        return item[field] ?? large;
    }
  }

  function compareField(a, b, field, dir) {
    if (field === "price" && (!quote(a) || !quote(b))) return Number(!quote(a)) - Number(!quote(b));
    const va = sortFieldValue(a, field);
    const vb = sortFieldValue(b, field);
    if (typeof va === "string" || typeof vb === "string") {
      const cmp = String(va).localeCompare(String(vb), "zh-CN");
      return dir === "asc" ? cmp : -cmp;
    }
    const n = (Number(va) || 0) - (Number(vb) || 0);
    return dir === "asc" ? n : -n;
  }

  function sortItems() {
    const rules = state.sortRules || [{ field: "source_rank", dir: "asc" }];
    state.filtered.sort((a, b) => {
      for (const rule of rules) {
        const cmp = compareField(a, b, rule.field, rule.dir);
        if (cmp !== 0) return cmp;
      }
      return 0;
    });
  }

  function renderSortRules() {
    const box = $("#sort-rules");
    if (!box) return;
    const rules = state.sortRules || [{ field: "source_rank", dir: "asc" }];
    box.innerHTML = rules.map((rule, i) => {
      const fieldOptions = SORT_FIELDS.map(([val, label]) =>
        `<option value="${val}" ${rule.field === val ? "selected" : ""}>${label}</option>`).join("");
      return `<div class="sort-rule" data-idx="${i}">
        <span class="sort-idx">${i + 1}.</span>
        <select data-sort-field="${i}">${fieldOptions}</select>
        <button type="button" class="sort-dir ${rule.dir}" data-sort-dir="${i}" title="切换升/降序">${rule.dir === "asc" ? "↑ 升序" : "↓ 降序"}</button>
        <button type="button" class="sort-remove" data-sort-remove="${i}" title="删除该关键字">×</button>
      </div>`;
    }).join("");
  }

  function renderResults() {
    $("#visible-count").textContent = state.filtered.length;
    $("#laptop-rows").innerHTML = state.filtered.map(rowTemplate).join("");
    // 卡片视图 = SPU 级：按系列分组折叠，组内展开各 SKU 卡片
    const groups = groupRowsBySpu(state.filtered);
    $("#card-view").innerHTML = groups.map((g, gi) => {
      const expanded = state.expandedSeries.has(g.key);
      const detailId = "spu-models-" + gi;
      const cards = g.rows.map(cardTemplate).join("");
      return `<section class="spu-group" data-spu="${escapeHtml(g.key)}">
        <button type="button" class="spu-toggle" data-spu-key="${escapeHtml(g.key)}" aria-expanded="${expanded}" aria-controls="${detailId}">
          <span class="spu-name">${escapeHtml(g.name)}</span>
          <small class="spu-count">${g.rows.length} 个配置</small>
          <span class="spu-arrow">${expanded ? "▾" : "▸"}</span>
        </button>
        <div id="${detailId}" class="spu-models" ${expanded ? "" : "hidden"}>${cards}</div>
      </section>`;
    }).join("");
    $("#empty-state").hidden = state.filtered.length !== 0;
    $("#table-view").hidden = state.view !== "table";
    $("#card-view").hidden = state.filtered.length === 0 || state.view !== "cards";
  }

  function updateActiveFilterCount() {
    syncCoreFilters();
    const f = state.filters;
    const chips = [];
    for (const [key, [, label, unit]] of Object.entries(ranges)) {
      const min = f[key + "Min"], max = f[key + "Max"];
      if (min == null && max == null) continue;
      const name = label + " (" + unit + (key === "brightness" ? "，含未知" : "") + ")";
      chips.push([key, min == null ? name + " ≤ " + max : max == null ? name + " ≥ " + min :
        min + " ≤ " + name + " ≤ " + max]);
    }
    for (const key of ["brand", "cpuBrand", "cpuFamily", "cpuModel", "gpuModel", "gpuType", "resolution", "protocol"]) {
      if (f[key]) chips.push([key, $(`[data-filter="${key}"]`).selectedOptions[0].textContent]);
    }
    if (f.search.trim()) chips.push(["search", f.search.trim()]);
    if (f.multiOnly) chips.push(["multiOnly", "仅多源"]);
    if (f.portText?.trim()) chips.push(["portText", (f.portMode === "exclude" ? "接口不含 " : "接口含 ") + f.portText.trim()]);
    for (const button of document.querySelectorAll("[data-column]")) {
      const group = $(`[data-group="${button.dataset.column}"]`);
      const active = [...group.querySelectorAll("[data-filter]")].some(input => {
        const key = input.dataset.filter;
        return key !== "portMode" && (input.type === "checkbox" ? f[key] : f[key] != null && f[key] !== "");
      });
      button.classList.toggle("filtered", active);
    }
    state.rules.forEach(({ field, op, value }, index) => {
      chips.push(["rule-" + index, [fieldLabel(field), operators[op], value].join(" ").trim()]);
    });
    $("#active-filter-count").textContent = chips.length;
    $("#active-filters").innerHTML = chips.map(([key, label]) =>
      `<button type="button" data-remove="${key}" title="移除此条件">${escapeHtml(label)} ×</button>`).join("");
  }

  document.addEventListener("click", (e) => {
    const sku = e.target.closest("[data-sku]");
    if (sku) {
      if (e.target.closest("a, details, .sku-sources, input, select, button:not(.sku-toggle)")) return;
      if (!e.target.closest(".sku-toggle") && !window.getSelection()?.isCollapsed) return;
      const id = Number(sku.dataset.sku);
      const item = state.items[id];
      const open = !state.expandedSkus.has(id);
      if (open) state.expandedSkus.add(id);
      else state.expandedSkus.delete(id);
      // Toggle in place so keyboard focus and the table scroll position survive.
      for (const node of document.querySelectorAll(`[data-sku="${id}"]`)) {
        const toggle = node.querySelector(".sku-toggle");
        const panel = document.getElementById(toggle.getAttribute("aria-controls"));
        toggle.setAttribute("aria-expanded", String(open));
        panel.hidden = !open;
        if (open) (panel.cells?.[0] || panel).innerHTML = sourceList(item);
      }
      return;
    }
    const btn = e.target.closest(".spu-toggle");
    if (!btn) return;
    const key = btn.dataset.spuKey;
    if (state.expandedSeries.has(key)) state.expandedSeries.delete(key);
    else state.expandedSeries.add(key);
    renderResults();
  });

  function setView(view) {
    state.view = view;
    try { localStorage.setItem("nb-view", view); } catch (e) { /* private mode */ }
    document.querySelectorAll("[data-view]").forEach((button) =>
      button.classList.toggle("is-active", button.dataset.view === view));
    renderResults();
  }

  function defaultFilters(config) {
    const d = config?.defaults || {};
    return {
      gpuType: d.hide_dedicated_gpu === false ? "" : "integrated",
      memoryMin: d.memory_min_gb ?? 24,
      storageMin: d.storage_min_gb ?? 1024,
      brightnessMin: d.brightness_min_nits ?? 350,
    };
  }

  function resetFilters(defaults) {
    $("#search").value = "";
    $("#attribute-filters").replaceChildren();
    state.rules = [];
    const values = defaults ? defaultFilters(state.config) : {};
    document.querySelectorAll("[data-filter]").forEach((input) => {
      const value = values[input.dataset.filter];
      if (input.type === "checkbox") input.checked = false;
      else if (input.tagName === "SELECT" && !value) input.selectedIndex = 0;
      else input.value = value ?? "";
    });
    onFilterChange();
  }

  function bindColumnFilters() {
    const panel = $("#filter-panel");
    let anchor;
    function position() {
      if (!anchor || !panel.matches(":popover-open")) return;
      const rect = anchor.getBoundingClientRect();
      if (rect.bottom < 0 || rect.top > innerHeight || rect.right < 0 || rect.left > innerWidth) {
        panel.hidePopover();
        return;
      }
      const gutter = 10;
      const left = Math.min(rect.left, document.documentElement.clientWidth - panel.offsetWidth - gutter);
      const below = rect.bottom + 6;
      const top = below + panel.offsetHeight <= innerHeight - gutter ? below :
        Math.min(rect.top - panel.offsetHeight - 6, innerHeight - panel.offsetHeight - gutter);
      panel.style.left = Math.max(gutter, left) + "px";
      panel.style.top = Math.max(gutter, top) + "px";
    }
    function openFilters(button) {
      if (panel.matches(":popover-open")) panel.hidePopover();
      anchor = button;
      const column = button.dataset.column;
      panel.classList.toggle("all-columns", column == null);
      $("#filter-title").textContent = column == null ? "全部筛选" : button.textContent + "筛选";
      $("#clear-column").textContent = column == null ? "清空筛选" : "清除此列";
      for (const group of panel.querySelectorAll("[data-group]")) {
        group.hidden = column != null && column !== group.dataset.group;
        group.open = true;
      }
      button.setAttribute("aria-expanded", "true");
      panel.showPopover();
      panel.scrollTop = 0;
      position();
      if (column != null) panel.querySelector("[data-group]:not([hidden]) [data-filter]")?.focus({ preventScroll: true });
    }
    panel.addEventListener("beforetoggle", (event) => {
      if (event.newState !== "closed") return;
      anchor?.setAttribute("aria-expanded", "false");
      // Invalid drafts have not been applied. Never leave one blocking another column.
      for (const input of panel.querySelectorAll('[aria-invalid="true"]')) {
        input.value = state.filters[input.dataset.filter] ?? "";
      }
      if (panel.querySelector('[aria-invalid="true"]')) onFilterChange();
      anchor = null;
    });
    $("#filter-toggle").addEventListener("click", event => openFilters(event.currentTarget));
    $("thead").addEventListener("click", event => {
      const button = event.target.closest("[data-column]");
      if (button) openFilters(button);
    });
    $("#clear-column").addEventListener("click", () => {
      const column = anchor?.dataset.column;
      if (column == null) resetFilters(false);
      else {
        for (const input of panel.querySelectorAll("[data-group]:not([hidden]) [data-filter]")) {
          if (input.type === "checkbox") input.checked = false;
          else if (input.tagName === "SELECT") input.selectedIndex = 0;
          else input.value = "";
        }
        onFilterChange();
      }
    });
    $("#apply-filters").addEventListener("click", event => {
      if (onFilterChange(event)) panel.hidePopover();
    });
    panel.addEventListener("keydown", event => {
      if (event.key === "Enter" && event.target.matches("input")) $("#apply-filters").click();
    });
    new ResizeObserver(position).observe(panel);
    window.addEventListener("resize", position);
    window.addEventListener("scroll", position, { passive: true });
    $("#table-view").addEventListener("scroll", position, { passive: true });
  }

  // Header, full-panel and compact controls use one set of applied filter values.
  const presets = {
    screen: [15.6, 16, 17, 18],
    brightness: [250, 300, 350, 400, 500, 600, 1000],
    memory: [16, 24, 32, 48, 64],
    storage: [512, 1024, 2048, 4096],
    price: [4000, 5000, 6000, 8000, 10000, 15000],
  };

  const filterInput = key => $(`[data-filter="${key}"]`);

  function bindCoreFilters() {
    for (const input of document.querySelectorAll("[data-core]")) {
      const key = input.dataset.core;
      if (presets[key]) {
        input.add(new Option("不限", ""));
        const unit = ranges[key][2];
        for (const number of presets[key]) {
          const label = key === "price" ? "≤ ¥" + number : "≥ " + number + " " + unit;
          input.add(new Option(label, String(number)));
        }
      }
      input.addEventListener("change", () => {
        if (presets[key]) {
          filterInput(key + "Min").value = key === "price" ? "" : input.value;
          filterInput(key + "Max").value = key === "price" ? input.value : "";
        } else if (input.type === "checkbox") {
          filterInput(key).checked = input.checked;
        } else {
          filterInput(key).value = input.value;
        }
        onFilterChange();
      });
    }
  }

  function syncCoreFilters() {
    const f = state.filters;
    for (const input of document.querySelectorAll("[data-core]")) {
      const key = input.dataset.core;
      if (input.type === "checkbox") {
        input.checked = Boolean(f[key]);
      } else if (presets[key]) {
        input.querySelector("[data-custom]")?.remove();
        const lo = f[key + "Min"], hi = f[key + "Max"];
        const value = key === "price" ? hi : lo;
        const opposite = key === "price" ? lo : hi;
        if (opposite != null || (value != null && !presets[key].includes(value))) {
          const text = lo == null ? "≤ " + hi : hi == null ? "≥ " + lo : lo + "–" + hi;
          const option = new Option(text + " " + ranges[key][2], "custom");
          option.dataset.custom = "";
          option.disabled = true;
          input.add(option);
          input.value = "custom";
        } else input.value = value ?? "";
      } else {
        const source = filterInput(key);
        if (input.innerHTML !== source.innerHTML) input.innerHTML = source.innerHTML;
        input.value = f[key] || "";
      }
    }
  }

  function bindControls() {
    $("#search").addEventListener("input", onFilterChange);
    $("#clear-filters").addEventListener("click", () => resetFilters(false));
    bindColumnFilters();
    bindCoreFilters();
    bindAttributes();
    $("#active-filters").addEventListener("click", (event) => {
      const key = event.target.closest("[data-remove]")?.dataset.remove;
      if (!key) return;
      if (key.startsWith("rule-")) {
        state.rules[Number(key.slice(5))].row.querySelector("button").click();
        return;
      }
      if (key === "search") $("#search").value = "";
      else for (const field of ranges[key] ? [key + "Min", key + "Max"] : [key]) {
        const input = $(`[data-filter="${field}"]`);
        if (input.type === "checkbox") input.checked = false;
        else input.value = "";
      }
      onFilterChange();
    });
    // Excel 式多级排序：添加关键字 / 切换方向 / 删除 / 改字段
    const sortBox = $("#sort-rules");
    if (sortBox) {
      $("#add-sort")?.addEventListener("click", () => {
        const rules = state.sortRules || [{ field: "source_rank", dir: "asc" }];
        if (rules.length < 6) {
          rules.push({ field: "price", dir: "asc" });
          state.sortRules = rules;
          renderSortRules();
          sortItems();
          renderResults();
        }
      });
      sortBox.addEventListener("change", (e) => {
        const fieldEl = e.target.closest("[data-sort-field]");
        if (fieldEl) {
          const i = Number(fieldEl.dataset.sortField);
          state.sortRules[i].field = fieldEl.value;
          sortItems();
          renderResults();
          return;
        }
      });
      sortBox.addEventListener("click", (e) => {
        const dirBtn = e.target.closest("[data-sort-dir]");
        if (dirBtn) {
          const i = Number(dirBtn.dataset.sortDir);
          state.sortRules[i].dir = state.sortRules[i].dir === "asc" ? "desc" : "asc";
          renderSortRules();
          sortItems();
          renderResults();
          return;
        }
        const rmBtn = e.target.closest("[data-sort-remove]");
        if (rmBtn) {
          const i = Number(rmBtn.dataset.sortRemove);
          state.sortRules.splice(i, 1);
          if (!state.sortRules.length) state.sortRules = [{ field: "source_rank", dir: "asc" }];
          renderSortRules();
          sortItems();
          renderResults();
        }
      });
    }
    $("#reset-filters").addEventListener("click", () => resetFilters(true));
    document.querySelectorAll("[data-view]").forEach((button) =>
      button.addEventListener("click", () => setView(button.dataset.view)));
  }

  async function load() {
    try {
      const [dataResponse, configResponse] = await Promise.all([
        fetch("data/latest.json", { cache: "no-cache" }),
        fetch("data/filter_conditions.json", { cache: "no-cache" }),
      ]);
      if (!dataResponse.ok || !configResponse.ok) throw new Error("发布数据文件不存在");
      const payload = await dataResponse.json();
      state.config = await configResponse.json();
      state.items = Array.isArray(payload.items) ? payload.items : [];
      state.items.forEach((item, index) => state.skuIds.set(item, index));
      state.hardware = state.items.map(hardwareChoices);
      renderFilterGroups();
      $("#total-count").textContent = state.items.length;
      $("#multi-count").textContent = state.items.filter((item) => Number(item.source_count) >= 2).length;
      $("#source-count").textContent = Array.isArray(payload.sources) ? payload.sources.length : 0;
      $("#freshness").innerHTML = [
        ["数据爬取时间", payload.crawledAt],
        ["数据处理时间", payload.generated_at],
        ["前端格式变化时间", payload.frontendUpdatedAt],
      ].map(([label, value]) => `<span>${label} <strong>${stamp(value)}</strong></span>`).join("");
      renderForcedFilters();
      bindControls();
      renderSortRules();
      $("#status").hidden = true;
      resetFilters(true);
      setView(state.view);
    } catch (error) {
      $("#status").textContent = `数据加载失败：${error.message}`;
      $("#status").classList.add("error");
    }
  }

  load();
})();
