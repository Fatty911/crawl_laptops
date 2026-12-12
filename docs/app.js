(() => {
  "use strict";

  const state = {
    items: [],
    filtered: [],
    config: null,
    view: window.matchMedia("(max-width: 780px)").matches ? "cards" : (localStorage.getItem("nb-view") || "table"),
    expandedSeries: new Set(),
    // Identity keys can span several RAM/GPU variants. Use the original payload row.
    skuIds: new WeakMap(),
    expandedSkus: new Set(),
    sortRules: [{ field: "source_rank", dir: "asc" }],
    filters: {
      search: "",
      hideDedicated: true,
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
    cpu_brand: () => selectField("cpuBrand", "处理器品牌", [["", "全部"], ["Intel", "Intel"], ["AMD", "AMD"]]),
    cpu_model: () => selectField("cpuModel", "CPU型号", [["", "全部"]]),
    cpu_family: () => fieldTemplates.cpu_model(),
    cpu_voltage_type: () => "",
    gpu_type: () => selectField("gpuType", "显卡类型", [["", "全部"], ["integrated", "集成显卡"], ["dedicated", "独立显卡"]]),
    gpu: () => checkField("hideDedicated", "隐藏独立显卡", true) + fieldTemplates.gpu_model(),
    gpu_model: () => selectField("gpuModel", "显卡型号", [["", "全部"]]),
    screen_size: () => numberField("screenMin"),
    resolution: () => selectField("resolution", "分辨率", [["", "全部"]]),
    brightness: () => numberField("brightnessMin"),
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

    const brands = [...new Set(state.items.map((item) => item.brand).filter(Boolean))]
      .sort((a, b) => String(a).localeCompare(String(b), "zh-CN"));
    const brandSelect = $('[data-filter="brand"]');
    if (brandSelect) {
      brandSelect.innerHTML += brands.map((brand) =>
        `<option value="${escapeHtml(brand)}">${escapeHtml(brand)}</option>`).join("");
    }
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
    if (event?.target.dataset.filter === "gpuModel" && next.gpuModel) {
      const types = new Set(state.items.filter(row => row.gpu === next.gpuModel).map(row => row.gpu_type));
      if (types.size === 1 && next.gpuType && !types.has(next.gpuType)) {
        next.gpuType = $('[data-filter="gpuType"]').value = "";
      }
      if (types.size === 1 && types.has("dedicated")) {
        next.hideDedicated = $('[data-filter="hideDedicated"]').checked = false;
      }
    }
    if (next.gpuType === "dedicated" && next.hideDedicated) {
      if (event?.target.dataset.filter === "hideDedicated") {
        next.gpuType = $('[data-filter="gpuType"]').value = "";
      } else {
        next.hideDedicated = $('[data-filter="hideDedicated"]').checked = false;
      }
    }
    state.filters = next;
    applyFilters();
    return true;
  }

  function inRange(value, min, max) {
    if (min == null && max == null) return true;
    return value != null && value !== "" && Number.isFinite(Number(value)) &&
      (min == null || value >= min) && (max == null || value <= max);
  }

  function applyFilters() {
    const f = state.filters;
    const query = f.search.trim().toLocaleLowerCase("zh-CN");
    state.filtered = state.items.filter((item) => {
      if (query && ![item.title, item.model, item.cpu, item.gpu, item.brand].join(" ").toLocaleLowerCase("zh-CN").includes(query)) return false;
      if (f.hideDedicated && item.dedicated_gpu === true) return false;
      if (f.cpuBrand && item.cpu_brand !== f.cpuBrand) return false;
      if (f.gpuType && item.gpu_type !== f.gpuType) return false;
      if (f.cpuModel && item.cpu !== f.cpuModel) return false;
      if (f.gpuModel && item.gpu !== f.gpuModel) return false;
      if (f.brand && item.brand !== f.brand) return false;
      if (f.resolution && item.resolution !== f.resolution) return false;
      if (f.protocol && item.storage_protocol !== f.protocol) return false;
      if (f.portText?.trim()) {
        const ports = String(item.ports || "").trim().toLowerCase();
        if (!ports || ports.includes(f.portText.trim().toLowerCase()) === (f.portMode === "exclude")) return false;
      }
      for (const [key, [field]] of Object.entries(ranges)) {
        const value = field === "price" ? quote(item) : item[field];
        if (!inRange(value, f[key + "Min"], f[key + "Max"])) return false;
      }
      if (f.multiOnly && !(Number(item.source_count) >= 2)) return false;
      return true;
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
      const name = label + " (" + unit + ")";
      chips.push([key, min == null ? name + " ≤ " + max : max == null ? name + " ≥ " + min :
        min + " ≤ " + name + " ≤ " + max]);
    }
    for (const key of ["brand", "cpuBrand", "cpuModel", "gpuModel", "gpuType", "resolution", "protocol"]) {
      if (f[key]) chips.push([key, $(`[data-filter="${key}"]`).selectedOptions[0].textContent]);
    }
    if (f.search.trim()) chips.push(["search", f.search.trim()]);
    if (f.hideDedicated) chips.push(["hideDedicated", "隐藏独显"]);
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

  function resetFilters(defaults) {
    $("#search").value = "";
    document.querySelectorAll("[data-filter]").forEach((input) => {
      if (input.type === "checkbox") input.checked = defaults && input.dataset.filter === "hideDedicated" &&
        state.config?.defaults?.hide_dedicated_gpu !== false;
      else if (input.tagName === "SELECT") input.selectedIndex = 0;
      else input.value = "";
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
      } else if (key === "brand" || key === "cpuBrand") {
        input.innerHTML = filterInput(key).innerHTML;
      }
      input.addEventListener("change", () => {
        if (presets[key]) {
          filterInput(key + "Min").value = key === "price" ? "" : input.value;
          filterInput(key + "Max").value = key === "price" ? input.value : "";
        } else if (key === "gpuType") {
          filterInput("hideDedicated").checked = input.value === "hide";
          filterInput(key).value = input.value === "hide" ? "" : input.value;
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
        input.value = key === "gpuType" && !f.gpuType && f.hideDedicated ? "hide" : f[key] || "";
      }
    }
  }

  function bindControls() {
    $("#search").addEventListener("input", onFilterChange);
    $("#clear-filters").addEventListener("click", () => resetFilters(false));
    bindColumnFilters();
    bindCoreFilters();
    $("#active-filters").addEventListener("click", (event) => {
      const key = event.target.closest("[data-remove]")?.dataset.remove;
      if (!key) return;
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
      renderFilterGroups();
      // 填充 CPU/显卡型号筛选动态选项（去重排序）
      const cpuModels = [...new Set(state.items.map((i) => i.cpu).filter(Boolean))].sort();
      const gpuModels = [...new Set(state.items.map((i) => i.gpu).filter(Boolean))].sort();
      const fillSelect = (key, values) => {
        const sel = document.querySelector(`select[data-filter="${key}"]`);
        if (!sel) return;
        sel.innerHTML = `<option value="">全部</option>` + values
          .map((v) => `<option value="${escapeHtml(v)}">${escapeHtml(v)}</option>`).join("");
      };
      fillSelect("cpuModel", cpuModels);
      fillSelect("gpuModel", gpuModels);
      fillSelect("resolution", [...new Set(state.items.map(i => i.resolution).filter(Boolean))].sort());
      state.filters.hideDedicated = state.config?.defaults?.hide_dedicated_gpu !== false;
      $("#total-count").textContent = state.items.length;
      $("#multi-count").textContent = state.items.filter((item) => Number(item.source_count) >= 2).length;
      $("#source-count").textContent = Array.isArray(payload.sources) ? payload.sources.length : 0;
      $("#freshness").innerHTML = [
        ["数据爬取时间", payload.crawledAt],
        ["数据处理时间", payload.generated_at],
        ["前端格式变化时间", payload.frontendUpdatedAt],
      ].map(([label, value]) => `<span>${label} <strong>${stamp(value)}</strong></span>`).join("");
      fillSelect("protocol", [...new Set(state.items.map(i => i.storage_protocol).filter(Boolean))].sort());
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
