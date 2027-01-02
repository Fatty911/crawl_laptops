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
    pages: {table:1,cards:1}, pageSize:50, pageCount:1, visibleGroups:new Map(),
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

  const priceKinds = { retail: "商城价", reference: "参考价", historical: "历史价" };
  const offerTime = offer => /^\d{4}-\d\d-\d\d(?:T|$)/.test(offer.checked_at) ? Date.parse(offer.checked_at) : NaN;
  function recent(offer, now = Date.now()) {
    const age = now - offerTime(offer);
    return (offer.kind === "retail" || offer.kind === "reference") && age >= 0 && age <= 30 * 86400000;
  }

  // The same observation drives the displayed amount, the budget and both sort directions.
  function offersFor(item) {
    const rows = item.offers?.length ? item.offers : [
      { price: item.price, kind: "reference", url: item.price_url, checked_at: item.price_checked_at },
      { price: item.historical_price, kind: "historical", source: "ZOL", checked_at: "2026-08" },
    ];
    return rows.filter(row => Number.isFinite(row?.price) && row.price > 0)
      .sort((a, b) => Number(recent(b)) - Number(recent(a)) ||
        (offerTime(b) || 0) - (offerTime(a) || 0) || Number(b.kind === "retail") - Number(a.kind === "retail"));
  }
  function selectedOffer(item, mode = state.filters.priceMode) {
    return offersFor(item).find(row => mode !== "recent" || recent(row));
  }
  const quote = item => selectedOffer(item)?.price;
  // Mirror audit_catalog_coverage.public_url. Parse the raw string before a
  // browser can normalize paths, remove controls or decode a query.
  const publicPath = /^https:\/\/([a-z0-9.-]+)(?:\/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*)+\/?$/;
  const acerPage = /^https:\/\/(www\.acer\.com\.cn)\/[a-z_]+\.html\?(?:parentid=[0-9]+|productid=[0-9a-f]{6})$/;
  const privatePath = /(?:^|[/_.-])(?:home|root|users|password|secret|auth|api[_-]?key|signature|cookie|session(?:[_-]?id)?|sid|token|bearer)(?:[/_.-]|$)|gh[pousr]_|github_pat_|glpat-|xox[baprs]-|AIza|[rs]k_live_|(?:AKIA|ASIA)[A-Z0-9]{16}|(?:^|[/_.-])sk-[a-z0-9_-]{20}/i;
  function publicHost(url) {
    if (typeof url !== "string" || url.length > 1000 || privatePath.test(url)) return "";
    return (publicPath.exec(url) || acerPage.exec(url))?.[1] || "";
  }
  const evidenceHosts = new Set(["product.pconline.com.cn","detail.zol.com.cn","item.jd.com",
    "www.machenike.com","www.hpstore.cn","www.mechrevo.com"]);
  function evidenceLink(url, label) {
    const safe = evidenceHosts.has(publicHost(url));
    return safe ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)} ↗</a>` : escapeHtml(label);
  }
  function observationDate(value) {
    return /^\d{4}-\d\d$/.test(value) ? value : stamp(value).slice(0, 10);
  }
  function priceLabel(item) {
    const row = selectedOffer(item);
    if (!row) return "";
    const label = recent(row) ? priceKinds[row.kind] : "历史价";
    return evidenceLink(row.url, [label, row.source, row.checked_at ? observationDate(row.checked_at) : "核价日期未知"].filter(Boolean).join(" · "));
  }
  const dateFormatter = new Intl.DateTimeFormat("sv-SE", {
    timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23"
  });
  const stamp = iso => iso && Number.isFinite(Date.parse(iso)) ? dateFormatter.format(new Date(iso)) : "待更新";
  const amountFormatter = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 });
  const money = (value) => {
    const number = Number(value);
    return Number.isFinite(number) && number > 0
      ? `¥${amountFormatter.format(number)}`
      : "暂无报价";
  };

  const fieldTemplates = {
    cpu_brand: () => selectField("cpuBrand", "CPU 品牌", [["", "全部"]]),
    cpu_family: () => selectField("cpuFamily", "CPU 系列", [["", "全部"]]) +
      selectField("cpuModel", "CPU 型号", [["", "全部"]]),
    gpu_type: () => selectField("gpuType", "显卡类型", [
      ["", "全部"], ["dedicated", "带独立显卡"], ["integrated", "不带独立显卡"],
      ["optional", "独显选配"], ["conflict", "显卡信息冲突"]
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
    multi_source: () => selectField("multiOnly", "商品链接", [
      ["", "不限"], ["single", "仅单源链接"], ["multi", "仅多源链接"],
    ]),
  };

  function selectField(key, label, options) {
    return `<label class="select-field"><span>${label}</span><select data-filter="${key}">${
      options.map(([value, text]) => `<option value="${escapeHtml(value)}">${escapeHtml(text)}</option>`).join("")
    }</select></label>`;
  }

  const ranges = {
    screen: ["screen_size", "屏幕尺寸", "英寸"], refresh: ["refresh_rate", "刷新率", "Hz"],
    memory: ["memory_gb", "内存", "GB"], storage: ["storage_gb", "存储", "GB"],
    battery: ["battery_wh", "电池容量", "Wh"], brightness: ["brightness", "常规亮度", "nits"],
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

  const listingPatterns = {
    ZOL: /^https?:\/\/detail\.zol\.com\.cn\/notebook\/index\d+\.shtml$/i,
    PConline: /^https?:\/\/product\.pconline\.com\.cn\/notebook\/[\w-]+\/\d+\.html$/i,
    JD: /^https?:\/\/item\.jd\.com\/\d+\.html$/i,
    Machinike: /^https?:\/\/www\.machenike\.com\/product\/\d+\.html$/i,
  };

  function listingUrl(item, source) {
    const pattern = Object.hasOwn(listingPatterns, source) && listingPatterns[source];
    const url = item.source_urls?.[source] || item.source_url;
    return pattern && publicHost(url) && pattern.test(url) ? url : "";
  }

  const linkCount = item => new Set((item.atomic_source_names || []).map(s => listingUrl(item, s)).filter(Boolean)).size;
  const multiLinked = item => linkCount(item) >= 2;
  const official = item => item.official_verified === true || (item.keyboard_fact_sources || []).some(s => typeof s === "string" && s.trim());
  const gpuConflict = item => item.gpu_conflict === true || item.dedicated_gpu_state === "conflict" ||
    Boolean(item.conflicts?.gpu || item.conflicts?.dedicated_gpu) ||
    ["gpu", "dedicated_gpu"].some(key => makerStatus(item.manufacturer_evidence?.[key], item) === "disagrees");
  const disputed = item => pendingFields(item).length > 0;

  const disputeLabels = {
    cross_source: "跨平台分歧", within_source: "同一平台矛盾", historical: "涉及历史记录", uncertain: "口径待确认",
  };
  function pendingFields(item) {
    const keys = new Set(Object.keys(item.conflicts || {}).filter(key => item.conflicts[key]));
    for (const [key, fact] of Object.entries(item.manufacturer_evidence || {})) {
      if (makerStatus(fact, item) === "disagrees") keys.add(key);
    }
    if (!keys.has("gpu") && !keys.has("dedicated_gpu") && gpuConflict(item)) keys.add("gpu");
    return [...keys];
  }
  function issueGroups(item) {
    // Report the GPU model and independent/discrete flag as one issue, as in the audit.
    const keys = pendingFields(item);
    const paired = keys.includes("gpu") && keys.includes("dedicated_gpu");
    return keys.filter(key => !paired || key !== "dedicated_gpu")
      .map(key => paired && key === "gpu" ? ["gpu", "dedicated_gpu"] : [key]);
  }
  function disputeKind(item, key) {
    const kind = item.conflict_kinds?.[key];
    return Object.hasOwn(disputeLabels, kind) ? kind : "uncertain";
  }
  function observationTime(value) {
    if (typeof value !== "string" ||
        !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)) return NaN;
    const time = Date.parse(value);
    const date = value.slice(0, 10);
    return Number.isFinite(time) && new Date(date).toISOString().startsWith(date) ? time : NaN;
  }
  function boundReadings(item, rows) {
    return (Array.isArray(rows) ? rows : []).filter(o => o && item.atomic_source_names?.includes(o.source) &&
      observationTime(o.checked_at) <= Date.now() && typeof o.url === "string" &&
      item.source_urls?.[o.source] === o.url && listingUrl(item, o.source) === o.url && Boolean(o.url));
  }
  function traceCount(item, rows) {
    return new Set(boundReadings(item, rows).map(o=>o.source)).size;
  }

  const lenovoHosts = ["psref.lenovo.com", "think.lenovo.com.cn", "www.lenovo.com.cn",
    "s.lenovo.com.cn", "mactivity.lenovo.com.cn", "mitem.lenovo.com.cn"];
  const makerHosts = new Map([
    ["华硕", ["www.asus.com.cn"]], ["ROG", ["www.asus.com.cn"]],
    ["惠普", ["www.hpstore.cn"]], ["荣耀", ["www.honor.com"]], ["神舟", ["www.hasee.com", "www.hasee.net"]],
    ["宏碁", ["www.acer.com.cn", "www.acer.com"]],
    ["机械革命", ["www.mechrevo.com", "mall.mechrevo.com"]],
    ["联想",lenovoHosts], ["ThinkPad",lenovoHosts], ["ThinkBook",lenovoHosts],
  ]);
  const identityFields = ["brand","title","source_url","cpu","gpu","dedicated_gpu",
    "memory_gb","storage_gb","screen_size","resolution","refresh_rate"];
  const verifiedBindings = new WeakMap();
  const identityParts = item => identityFields.map(key => item[key] ?? null);
  async function bindManufacturerEvidence(items) {
    // json.dumps represents an integral float as 18.0. JSON.parse has
    // already lost that distinction, so try both spellings for four numbers.
    if (!globalThis.crypto?.subtle) return;
    const numbers = new Set(["memory_gb","storage_gb","screen_size","refresh_rate"]);
    await Promise.all(items.filter(i => i.manufacturer_evidence).map(async item => {
      const fields = identityParts(item);
      if (!fields.every(v => v === null || ["string","number","boolean"].includes(typeof v))) return;
      let candidates = [""];
      for (const [i,v] of fields.entries()) {
        const forms = [JSON.stringify(v)];
        if (numbers.has(identityFields[i]) && Number.isSafeInteger(v)) forms.push(String(v) + ".0");
        candidates = candidates.flatMap(prefix => forms.map(f => prefix + (i ? ", " : "") + f));
      }
      const hashes = await Promise.all(candidates.map(async s => {
        const bytes = new TextEncoder().encode("[" + s + "]");
        const hash = new Uint8Array(await globalThis.crypto.subtle.digest("SHA-256",bytes));
        return Array.from(hash,b => b.toString(16).padStart(2,"0")).join("");
      }));
      verifiedBindings.set(item, {fields:JSON.stringify(fields), hashes:new Set(hashes)});
    }));
  }

  const makerLabels = {
    confirmed: "官网核对一致", disagrees: "与官网有分歧", family_only: "仅有系列资料",
    ambiguous: "官网配置待确认", expired: "官网资料已过期",
  };
  function makerStatus(fact, item) {
    const proof = verifiedBindings.get(item);
    if (!proof || !proof.hashes.has(fact?.binding) || proof.fields !== JSON.stringify(identityParts(item))) return "";
    if (!makerHosts.get(item.brand)?.includes(publicHost(fact.url)) ||
        typeof fact.sha256 !== "string" || !/^[0-9a-f]{64}$/i.test(fact.sha256) ||
        !["sku", "series"].includes(fact.scope) || !["confirmed", "disagrees", "family_only", "ambiguous"].includes(fact.status) ||
        ![fact.model, fact.raw].every(v => typeof v === "string" && v.trim())) return "";
    const age = Date.now() - observationTime(fact.checked_at);
    if (!Number.isFinite(age) || age < 0) return "";
    if (age > 90 * 86400000) return "expired";
    if (fact.status === "ambiguous") return "ambiguous";
    if (fact.scope === "series" || fact.status === "family_only") return "family_only";
    return Number.isFinite(fact.value) || (typeof fact.value === "string" && fact.value.trim()) ? fact.status : "";
  }
  const makerStates = item => new Set(Object.values(item.manufacturer_evidence || {}).map(fact => makerStatus(fact,item)).filter(Boolean));
  const exactCheck = states => states.has("confirmed") || states.has("disagrees");

  const yesNo = [["", "不限"], ["yes", "支持"], ["no", "不支持"], ["unknown", "未标明"]];
  const common = {
    priceMode: ["报价时效", [["", "包含历史价"], ["recent", "仅近 30 天"], ["missing", "仅无报价"]]],
    proof: ["来源核验", [["", "不限"], ["verified", "多源参数互证"], ["official", "官网键盘核验"], ["conflict", "参数待核"]]],
    conflictKind: ["待核类型", [["", "不限"], ...Object.entries(disputeLabels)]],
    maker: ["厂商参数", [["", "不限"], ["exact", "已核对具体配置"], ...Object.entries(makerLabels)]],
    hdr_brightness: ["HDR 峰值", [["", "不限"], ["400", "≥ 400 nit"], ["600", "≥ 600 nit"], ["1000", "≥ 1000 nit"]]],
    thunderbolt_version: ["雷电版本", [["", "不限"], ["4", "雷电 4"], ["5", "雷电 5"]]],
    usb4: ["USB4", yesNo], usb_pd: ["USB PD 供电", yesNo], video_output: ["视频输出", yesNo],
    port_bandwidth_gbps: ["接口带宽", [["", "不限"], ["10", "≥ 10 Gbps"], ["20", "≥ 20 Gbps"], ["40", "≥ 40 Gbps"], ["80", "≥ 80 Gbps"]]],
    memory_expandable: ["内存可扩展", yesNo],
    storage_slots: ["硬盘插槽", [["", "不限"], ["1", "≥ 1 个"], ["2", "≥ 2 个"], ["3", "≥ 3 个"]]],
  };

  function commonMatches(item, f) {
    if ((f.priceMode === "recent" && !selectedOffer(item, "recent")) ||
        (f.priceMode === "missing" && offersFor(item).length)) return false;
    if ((f.proof === "verified" && item.multi_verified !== true) || (f.proof === "official" && !official(item)) ||
        (f.proof === "conflict" && !disputed(item))) return false;
    if (f.conflictKind && !pendingFields(item).some(key => disputeKind(item, key) === f.conflictKind)) return false;
    if (f.maker) {
      const states = makerStates(item);
      if (f.maker === "exact" ? !exactCheck(states) : !states.has(f.maker)) return false;
    }
    if (f.thunderbolt_version && String(item.thunderbolt_version) !== f.thunderbolt_version) return false;
    for (const key of ["usb4", "usb_pd", "video_output", "memory_expandable"]) {
      const value = item[key] === true ? "yes" : item[key] === false ? "no" : "unknown";
      if (f[key] && f[key] !== value) return false;
    }
    return ["hdr_brightness", "port_bandwidth_gbps", "storage_slots"].every(key =>
      !f[key] || inRange(item[key], Number(f[key]), null));
  }

  function sourceBadges(item) {
    const sources = item.atomic_source_names || [];
    return `<div class="source-badges ${multiLinked(item) ? "multi" : ""}">${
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
    // As in the car catalogue, keep primary references available even without conflicts.
    const documents = new Set();
    for (const fact of Object.values(item.manufacturer_evidence || {})) {
      const status = makerStatus(fact, item);
      if (status && status !== "expired" && status !== "disagrees") documents.add(fact.url);
    }
    const refs = [...documents].map(url =>
      `<li><a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">厂商规格 ↗</a></li>`).join("");
    return fieldDetails(item) +
      `<div class="source-list"><strong>来源</strong><ul>${links || "<li>暂无可确认的商品链接</li>"}${refs}</ul></div>`;
  }

  function offerDetails(item, rows = visibleOffers(item)) {
    if (!rows.length) return "";
    return `<section class="offer-details" aria-label="分来源报价">${rows.map(row => {
      const kind = Object.hasOwn(priceKinds, row.kind) ? priceKinds[row.kind] : "报价";
      const label = !recent(row) && row.kind !== "historical" ? kind + " · 历史" : kind;
      const source = evidenceLink(row.url, row.source || "查看来源");
      return `<div><span>${label}</span><strong>${money(row.price)}</strong><small>${source} · ${escapeHtml(row.checked_at ? observationDate(row.checked_at) : "核价日期未知")}</small></div>`;
    }).join("")}</section>`;
  }

  function visibleOffers(item) {
    return offersFor(item).filter(row => state.filters.priceMode !== "recent" || recent(row));
  }

  function priceCell(item) {
    const rows = visibleOffers(item);
    const more = rows.length > 1
      ? `<details class="sku-quotes"><summary>查看 ${rows.length} 条报价</summary>${offerDetails(item, rows)}</details>` : "";
    return `<span class="price">${money(quote(item))}</span><span class="subtle">${priceLabel(item)}</span>${more}`;
  }

  function factText(value) {
    if (value === true || value === false) return value ? "是" : "否";
    if (Array.isArray(value)) return value.map(factText).join(" · ");
    return String(value ?? "").trim() || "未确认";
  }

  function makerDetail(fact, item) {
    const status = makerStatus(fact,item);
    if (!status) return "";
    const source = `<a href="${escapeHtml(fact.url)}" target="_blank" rel="noopener noreferrer">厂商官网 ↗</a>`;
    const model = `${escapeHtml(fact.model)} · ${observationDate(fact.checked_at)}`;
    const reading = fact.value == null ? "" : " · " + escapeHtml(factText(fact.value));
    return `<li class="maker-reading ${status}"><strong>${makerLabels[status]}${reading}</strong>
      <span>${source} · ${model}</span><span>原文　${escapeHtml(fact.raw)}</span>
      ${fact.note ? `<span>${escapeHtml(fact.note)}</span>` : ""}</li>`;
  }

  function fieldDetails(item) {
    const groups = issueGroups(item);
    if (!groups.length) return "";
    const rows = groups.map(keys => {
      const fields = keys.map(key => {
        const entries = item.field_evidence?.[key];
        const readings = Array.isArray(entries) ? entries.filter(Boolean) : [];
        const notes = new Set(readings.map(o => {
          const date = o.checked_at ? " · " + observationDate(o.checked_at) : "";
          const reading = o.raw && o.raw !== o.value ? factText(o.value) + " · " + factText(o.raw) : factText(o.value ?? o.raw);
          return `<li>${evidenceLink(o.url, (o.source || "来源") + date)}　${escapeHtml(reading)}</li>`;
        }));
        if (!notes.size && item.evidence?.[key]) notes.add(`<li>原文　${escapeHtml(factText(item.evidence[key]))}</li>`);
        const original = item.evidence?.[key + "_fact"];
        if (original && !readings.some(o => o.source === "品牌官网")) {
          notes.add(`<li>${evidenceLink(item.evidence[key + "_fact_url"], "官网")}　${escapeHtml(factText(original))}</li>`);
        }
        const fact = item.manufacturer_evidence?.[key];
        const mismatch = makerStatus(fact, item) === "disagrees";
        const reason = item.conflicts?.[key] || (mismatch ? "商品参数与厂商的具体配置不一致" : "显卡信息不一致");
        const comparison = item.comparison_notes?.[key];
        const value = item[key] == null ? "未确认" : "采用 " + escapeHtml(factText(item[key]));
        const details = (mismatch ? makerDetail(fact, item) : "") + [...notes].join("");
        return `<dd data-issue-field="${escapeHtml(key)}">
          ${keys.length > 1 ? `<strong>${escapeHtml(fieldLabel(key))} · </strong>` : ""}${value}
          <span class="proof-note">${escapeHtml(reason)}</span>
          ${comparison ? `<span class="proof-note">${escapeHtml(comparison)}</span>` : ""}
          <small>${traceCount(item, readings)} 个可追溯平台</small>
          ${details ? `<ul>${details}</ul>` : ""}</dd>`;
      }).join("");
      const kinds = new Set(keys.map(key => disputeLabels[disputeKind(item, key)]));
      return `<div><dt>${keys.length > 1 ? "显卡" : escapeHtml(fieldLabel(keys[0]))}
        <span class="conflict">${[...kinds].join("、")} · 待核</span></dt>${fields}</div>`;
    });
    return `<dl class="field-proof" aria-label="待核参数">${rows.join("")}</dl>`;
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
      gpuConflict(item) ? ["显卡待核", "conflict"] : item.dedicated_gpu_state === "optional" ? ["独显选配", ""] :
        [item.dedicated_gpu === true ? "独显" : item.dedicated_gpu === false ? "集显" : "显卡未知", item.dedicated_gpu ? "dedicated" : ""],
      ["数字键盘", ""],
      ["背光", ""],
    ];
    if (item.multi_verified === true) values.push(["参数互证", "verified"]);
    if (official(item)) values.push(["官网键盘核验", "verified"]);
    const states = makerStates(item);
    if (states.has("disagrees")) values.push(["官网有分歧", "conflict"]);
    else if (states.has("confirmed")) values.push(["官网参数吻合", "verified"]);
    else if (states.size) values.push([makerLabels[states.values().next().value], ""]);
    const count = issueGroups(item).length;
    if (count) values.push([count + " 项待核", "conflict"]);
    return `<div class="tag-row">${values.map(([text, kind]) =>
      `<span class="tag ${kind}">${text}</span>`).join("")}</div>`;
  }

  function rowTemplate(item) {
    const multi = multiLinked(item);
    return `<tr data-sku="${state.skuIds.get(item)}" class="${multi ? "multi-source" : ""}">
      <td>${skuButton(item, "table")}
        <span class="subtle">${escapeHtml(item.brand || "品牌待确认")}</span>${tags(item)}</td>
      <td>${display(item.cpu)}</td>
      <td>${display(item.gpu)}</td>
      <td>${display(item.screen_size, "″")}<span class="subtle">${display(item.screen_type)} · ${display(item.refresh_rate, "Hz")}</span></td>
      <td>${display(item.resolution)}<span class="subtle">${display(item.color_gamut)}</span></td>
      <td>${display(item.brightness, " nit")}${item.hdr_brightness ? `<span class="subtle">HDR ${display(item.hdr_brightness, " nit")}</span>` : ""}</td>
      <td>${display(item.memory_gb, "GB")}${typeof item.memory_expandable === "boolean" ? `<span class="subtle">${item.memory_expandable ? "可扩展" : "不可扩展"}</span>` : ""}</td>
      <td>${display(item.storage_gb, "GB")}<span class="subtle">${display(item.storage_protocol)}${item.storage_slots ? " · " + display(item.storage_slots, " 插槽") : ""}</span></td>
      <td>${display(item.battery_wh, "Wh")}</td>
      <td>${portSummary(item)}</td>
      <td>${priceCell(item)}</td>
      <td>${sourceBadges(item)}<span class="subtle">榜单 #${display(item.source_rank)}</span></td>
    </tr>${skuSources(item, "table")}`;
  }

  function portSummary(item) {
    const facts = ["thunderbolt_version", "usb4", "usb_pd", "video_output", "port_bandwidth_gbps"]
      .filter(key => item[key] != null).map(key => common[key][0] + " " + factText(item[key]) + (key === "port_bandwidth_gbps" ? " Gbps" : ""));
    const ports = Array.isArray(item.ports) ? item.ports : [];
    if (!ports.length && !facts.length) return "—";
    return `<details class="ports"><summary>${ports.length ? ports.length + " 组接口" : "接口能力"}</summary>${escapeHtml([...facts, ...ports].join(" · "))}</details>`;
  }

  // Use the published series identity, with a fallback for old verified releases.
  function spuIdentity(item) {
    const model = String(item.model || item.title || "");
    if (item.series_key) return { key: item.series_key, name: item.series_name || model, brand: item.brand };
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
    const multi = multiLinked(item);
    return `<article data-sku="${state.skuIds.get(item)}" class="laptop-card ${multi ? "multi-source" : ""}">
      <div class="card-top"><div>${skuButton(item, "card")}
      <span class="subtle">${escapeHtml(item.brand || "")} · 综合榜 #${display(item.source_rank)}</span></div>
      <div class="card-quote">${priceCell(item)}</div></div>
      ${tags(item)}
      <div class="card-specs">
        <div><span>处理器</span><strong>${display(item.cpu)}</strong></div>
        <div><span>显卡</span><strong>${display(item.gpu)}</strong></div>
        <div><span>屏幕</span><strong>${display(item.screen_size, "″")} · ${display(item.refresh_rate, "Hz")}</strong></div>
        <div><span>内存 / 存储</span><strong>${display(item.memory_gb, "GB")} / ${display(item.storage_gb, "GB")}</strong></div>
        <div><span>常规 / HDR 峰值</span><strong>${display(item.brightness, " nit")} / ${display(item.hdr_brightness, " nit")}</strong></div>
        <div><span>接口</span>${portSummary(item)}</div>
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
    const gpuType = gpuConflict(item) ? "conflict" : item.dedicated_gpu_state === "optional" ? "optional" : item.dedicated_gpu === true ? "dedicated" :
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

    for (const [key, [label, options]] of Object.entries(common)) {
      const target = ["priceMode", "proof", "conflictKind", "maker", "hdr_brightness"].includes(key) ? "#common-fields" : "#expansion-fields";
      $(target).insertAdjacentHTML("beforeend", selectField(key, label, options));
    }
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

  function hardwareBlocklistHtml(blocklist) {
    const entries = Array.isArray(blocklist?.entries) ? blocklist.entries : [];
    if (!entries.length) {
      return '<p class="policy-empty">当前暂无启用的通病硬件屏蔽项。</p>';
    }
    const componentLabels = { cpu: "CPU", gpu: "显卡" };
    return entries.map((entry) => {
      const tag = componentLabels[entry.component] || String(entry.component || "").toUpperCase();
      const arch = entry.architecture ? `<p class="policy-arch">架构：${escapeHtml(entry.architecture)}</p>` : "";
      const models = Array.isArray(entry.models) && entry.models.length
        ? `<p class="policy-models">涉及型号：${escapeHtml(entry.models.join("、"))}</p>`
        : "";
      const reason = entry.reason ? `<p class="policy-reason">原因：${escapeHtml(entry.reason)}</p>` : "";
      return `<article class="policy-entry">
        <h3>${escapeHtml(entry.label || entry.id)}${tag ? `<span class="policy-tag">${escapeHtml(tag)}</span>` : ""}</h3>
        ${arch}${models}${reason}
      </article>`;
    }).join("");
  }

  function renderHardwareBlocklist() {
    const list = $("#defect-policy-list");
    if (!list || !state.config?.hardware_blocklist) return;
    list.innerHTML = hardwareBlocklistHtml(state.config.hardware_blocklist);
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
    price: "来源报价 (元)", historical_price: "历史报价 (元)", currency: "货币",
    ...Object.fromEntries(Object.entries(common).map(([key, [label]]) => [key, label])),
    series_key: "系列标识", series_name: "系列名称", offers: "分来源报价", kind: "报价类型",
    conflict_kinds: "待核类型", comparison_notes: "对照说明", manufacturer_evidence: "厂商参数",
    scope: "适用范围", status: "核验状态", note: "说明", sha256: "内容摘要",
    field_history: "历史参数读数", archive_evidence: "历史复核", core_sources: "核心参数来源",
    field_evidence: "分来源参数", conflicts: "待核原因", multi_verified: "多源参数互证",
    gpu_conflict: "显卡冲突", official_verified: "官网核验", value: "参数值", raw: "来源原文",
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

  // Search aliases are deliberately separate from publication identity.
  const brandTerms = {
    "华硕":"ASUS", "宏碁":"Acer 宏基", "微星":"MSI", "惠普":"HP", "联想":"Lenovo",
    ThinkBook:"联想 ThinkBook", ThinkPad:"联想 ThinkPad", ROG:"华硕 ASUS 玩家国度",
    "机械革命":"MECHREVO", "雷神":"ThundeRobot", "神舟":"Hasee", "荣耀":"HONOR",
    "戴尔":"Dell", Alienware:"戴尔 Dell 外星人", "七彩虹":"Colorful",
    "机械师":"Machenike", Redmi:"红米 小米", "未来人类":"Terrans Force",
  };
  function searchText(value) {
    return String(value ?? "").normalize("NFKC").toLowerCase()
      .replace(/(^|[^a-z0-9.])(?:20)?([12]\d)(?:年款|款)/g,(_,prefix,year)=>prefix+"20"+year)
      .replace(/[\s·_-]/g,"");
  }
  const searchIndex = new WeakMap();
  function matchesSearch(item, value) {
    const query = searchText(value);
    if (!query) return true;
    if (!searchIndex.has(item)) {
      const text = [item.title,item.model,item.series_name,item.cpu,item.gpu,item.brand,item.source_product_id,
        ...Object.values(item.listing_evidence || {}).map(x=>x?.source_product_id)];
      const aliases = Object.hasOwn(brandTerms,item.brand) ? brandTerms[item.brand].split(" ") : [];
      const brands=[item.brand,...aliases].filter(Boolean).map(searchText);
      let body=searchText(item.title);
      // Handle both Acer宏碁 and HP(惠普), without changing the stored model.
      for (let i=0;i<2;i++) {
        const prefix=brands.find(term=>body.startsWith(term) || body.startsWith("("+term+")"));
        if (!prefix) break;
        body=body.slice(prefix.length+(body.startsWith("(")?2:0));
      }
      for (const term of brands) text.push(term, term+body);
      searchIndex.set(item,text.map(searchText).filter(Boolean));
    }
    const index = searchIndex.get(item);
    return index.some(t=>t.includes(query)) || value.trim().split(/\s+/).every(part=>{
      const token=searchText(part);
      return token && index.some(t=>t.includes(token));
    });
  }

  function bindSearch(input, apply) {
    let composing=false, last=input.value;
    const commit=()=>{
      if (input.value !== last || input.value !== state.filters.search) {
        last=input.value;
        apply();
      }
    };
    input.addEventListener("compositionstart",()=>{composing=true;});
    input.addEventListener("compositionend",()=>{composing=false;commit();});
    input.addEventListener("input",e=>{if(!composing && !e.isComposing) commit();});
  }

  function applyFilters() {
    const f = state.filters;
    const query = f.search.trim();
    state.filtered = state.items.filter((item, index) => {
      if (query && !matchesSearch(item,query)) return false;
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
      if (f.multiOnly && (f.multiOnly === "single" ? linkCount(item) !== 1 : !multiLinked(item))) return false;
      if (!commonMatches(item, f)) return false;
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
    state.pages = {table:1,cards:1};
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
    const active=document.activeElement;
    const control=box.contains(active) && ["data-sort-dir","data-sort-field","data-sort-remove"]
      .find(attr=>active.hasAttribute(attr));
    const position=control ? Math.min(Number(active.getAttribute(control)),rules.length-1) : -1;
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
    if (control) box.querySelector(`[${control}="${position}"]`)?.focus({preventScroll:true});
  }

  const columns = [
    ["title", "model"], ["cpu"], ["gpu"], ["screen_size", "screen_type", "refresh_rate"],
    ["resolution", "color_gamut"], ["brightness", "hdr_brightness"], ["memory_gb", "memory_expandable"],
    ["storage_gb", "storage_protocol", "storage_slots"], ["battery_wh"],
    ["ports", "thunderbolt_version", "usb4", "usb_pd", "video_output", "port_bandwidth_gbps"],
    ["price", "historical_price", "offers"], ["source_rank", "atomic_source_names"],
  ];

  function emptyColumns(rows, rules) {
    if (!rows.length) return [];
    return columns.flatMap((keys, index) => {
      if (!index || keys.some(key => state.filters[key] || rules.some(rule => rule.field.split(".")[0] === key))) return [];
      if (keys.includes("offers") && state.filters.priceMode === "missing") return [];
      const present = rows.some(item => keys.includes("offers") ? Boolean(quote(item)) :
        keys.some(key => attributeValues(item[key], []).length));
      return present ? [] : [index];
    });
  }

  function syncColumns() {
    const table = state.view === "table";
    const empty = table ? emptyColumns(state.filtered, state.rules) : [];
    $("#empty-columns").hidden = !empty.length;
    $("#empty-count").textContent = "（" + empty.length + "）";
    const hidden = $("#show-empty").checked ? [] : empty;
    document.querySelectorAll("#table-view thead th").forEach((th, index) => { th.hidden = hidden.includes(index); });
    if (hidden.length) {
      for (const row of document.querySelectorAll("#laptop-rows tr[data-sku]")) {
        for (const index of hidden) row.cells[index].hidden = true;
      }
      for (const cell of document.querySelectorAll("#laptop-rows .sku-sources td")) cell.colSpan = columns.length - hidden.length;
    }
  }

  const auditFields = [
    "cpu","gpu","dedicated_gpu","memory_gb","storage_gb","screen_size","resolution","refresh_rate",
    "numeric_keypad","keyboard_backlight","brightness","hdr_brightness","storage_protocol","storage_slots",
    "screen_type","color_gamut","ports","battery_wh","weight_kg","usb4","usb_pd","video_output",
    "port_bandwidth_gbps","thunderbolt_version","memory_expandable",
  ];
  const absent = v => v == null || v === "" || (Array.isArray(v) && !v.length);
  const pct = (n,total) => total ? (100*n/total).toFixed(1) + "%" : "—";

  function readingKey(key,v) {
    if (Array.isArray(v)) return JSON.stringify(v.map(value=>readingKey(key,value)).sort());
    let value = String(v ?? "").normalize("NFKC").toLowerCase().trim().replace(/\s+/g," ");
    if (key==="cpu" || key==="gpu") value=value.replace(/^(?:(?:intel|amd|nvidia|geforce|英特尔|酷睿)\s*)+/,"")
      .replace(/^(ryzen|锐龙)(?=\s*[3579])/,"r").replace(/[\s-]+/g,"");
    if (key==="resolution") value=value.replace(/(\d)\s*[x*×]\s*(\d)/,"$1×$2");
    return value;
  }
  function auditField(item,key,pending) {
    const direct = boundReadings(item,item.field_evidence?.[key] || []).filter(e=>!absent(e.value));
    const archive = item.archive_evidence;
    const saved = archive?.readings?.[key];
    const restored = saved?.source==="ZOL" && saved.url===item.source_url && saved.checked_at===item.fetched_at &&
      saved.checked_at===archive.checked_at && !absent(saved.value) && !direct.some(e=>e.source==="ZOL") &&
      boundReadings(item,[saved]).length===1;
    if (restored) direct.push(saved);
    const platforms = new Set(direct.map(e=>e.source));
    const dates=direct.map(e=>observationTime(e.checked_at));
    const missing = absent(item[key]), conflict=pending.has(key);
    const agreed = !missing && !conflict && platforms.size>=2 &&
      direct.every(e=>readingKey(key,e.value)===readingKey(key,item[key]));
    const maker = item.manufacturer_evidence?.[key];
    const status = makerStatus(maker,item);
    const exact = status==="confirmed" || status==="disagrees";
    return {direct,platforms,missing,conflict,agreed,exact,restored:restored ? saved : null,latest:dates.length?Math.max(...dates):0,
      maker:status ? makerLabels[status] : "", checked:status ? observationDate(maker.checked_at) : ""};
  }

  function coverage(rows) {
    const stats = auditFields.map(key=>({key,restored:0,missing:0,single:0,multiple:0,agreed:0,exact:0,conflict:0,latest:0}));
    for (const item of rows) {
      const pending = new Set(pendingFields(item));
      for (const s of stats) {
        const v = auditField(item,s.key,pending);
        s.restored+=Number(Boolean(v.restored));
        s.single+=Number(v.platforms.size===1);
        s.multiple+=Number(v.platforms.size>1);
        for (const key of ["agreed","exact","missing","conflict"]) s[key]+=Number(v[key]);
        s.latest=Math.max(s.latest,v.latest);
      }
    }
    return stats;
  }

  const auditHead = ["字段","缺失","单平台","多平台","同值互证","厂商核对","待核","档案补证","最近平台观测"];
  function coverageLine(s,total) {
    const rate=n=>n+" · "+pct(n,total);
    return [fieldLabel(s.key),rate(s.missing),s.single,s.multiple,rate(s.agreed),s.exact,
      rate(s.conflict),s.restored,s.latest ? observationDate(new Date(s.latest).toISOString()) : "—"];
  }

  function renderAudit() {
    if (!$("#audit-panel").open) return;
    const items=state.filtered, key=$("#audit-sort").value;
    const stats=coverage(items);
    if (key) stats.sort((a,b)=>b[key]-a[key]);
    const rows=stats.map(s=>coverageLine(s,items.length));
    const n=items.filter(i=>i.core_sources?.length>=2 && disputed(i)).length;
    $("#audit-count").textContent = "全部命中 "+items.length+" 款 · "+stats.length+" 个字段 · 核心读数齐全但有待核项 "+n+" 款";
    $("#audit-grid").innerHTML = `<table aria-label="各字段来源覆盖"><thead><tr>${auditHead.map(h=>`<th scope="col">${h}</th>`).join("")}</tr></thead>
      <tbody>${rows.map(row=>`<tr>${row.map((v,i)=>i ? `<td>${escapeHtml(v)}</td>` : `<th scope="row">${escapeHtml(v)}</th>`).join("")}</tr>`).join("")}</tbody></table>`;
    for(const button of document.querySelectorAll("[data-export-audit]")) button.disabled=!items.length;
  }

  function csvCell(value) {
    let v=String(value ?? "");
    const start=v.normalize("NFKC").replace(/^[\s\x00-\x1f\u200b-\u200f\ufeff]+/,"");
    if (/^[=+@-]/.test(start) || /^[\t\r\n]/.test(v)) v="'"+v;
    return '"'+v.replaceAll('"','""')+'"';
  }

  function auditCSV(rows,detail) {
    let data;
    if (detail) {
      data=[["品牌","型号","主商品","字段","当前值","缺失","可追溯平台数","同值互证","待核","厂商状态","官网核对日期","平台、日期、读数和商品页","较早平台读数","档案补证原文"]];
      for (const item of rows) {
        const pending = new Set(pendingFields(item));
        const primary=(item.atomic_source_names||[]).map(k=>listingUrl(item,k)).find(url=>url && url===item.source_url);
        const line=o=>[o.source,observationDate(o.checked_at),factText(o.value),o.url].join(" · ");
        for (const key of auditFields) {
          const v=auditField(item,key,pending);
          const history=boundReadings(item,item.field_history?.[key] || []);
          data.push([item.brand,item.title,primary,fieldLabel(key),v.missing?"":factText(item[key]),Number(v.missing),
            v.platforms.size,Number(v.agreed),Number(v.conflict),v.maker,v.checked,
            v.direct.map(line).join("\n"),history.map(line).join("\n"),v.restored?.raw || ""]);
        }
      }
    } else {
      data=[["字段","配置数","缺失","缺失率","单平台","多平台","同值互证","互证率","厂商核对","待核","待核率","档案补证","最近平台观测"],
        ...coverage(rows).map(s=>[fieldLabel(s.key),rows.length,s.missing,pct(s.missing,rows.length),s.single,
          s.multiple,s.agreed,pct(s.agreed,rows.length),s.exact,s.conflict,pct(s.conflict,rows.length),s.restored,
          s.latest?observationDate(new Date(s.latest).toISOString()):""])];
    }
    return "\ufeff"+data.map(row=>row.map(csvCell).join(",")).join("\r\n")+"\r\n";
  }

  function downloadAudit(detail) {
    if (!state.filtered.length) return;
    const blob = new Blob([auditCSV(state.filtered,detail)],{type:"text/csv;charset=utf-8"});
    const link=document.createElement("a");
    link.href=URL.createObjectURL(blob);
    link.download=detail?"笔记本字段明细.csv":"笔记本字段覆盖.csv";
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),1000);
  }

  function pageWindow(total,requested,size) {
    const width = size===0 ? Math.max(1,total) : size;
    const count = Math.max(1,Math.ceil(total/width));
    const page = Math.max(1,Math.min(count,requested));
    return {page,count,first:(page-1)*width,end:Math.min(total,page*width)};
  }

  function changePage(delta) {
    const current = state.pages[state.view];
    const next = Math.max(1,Math.min(state.pageCount,current+delta));
    if (next===current) return;
    state.pages[state.view]=next;
    renderResults();
    $("#pager").scrollIntoView({block:"nearest"});
  }

  function syncPager(total) {
    const view=state.view;
    const win=pageWindow(total,state.pages[view],state.pageSize);
    state.pages[view]=win.page;
    state.pageCount=win.count;
    $("#pager").hidden=!total;
    const unit=view==="table"?"款":"个系列";
    $("#page-range").textContent = total ? (win.first+1)+"–"+win.end+" / "+total+" "+unit : "";
    $("#page-number").replaceChildren(...Array.from({length:win.count},(_,i)=>new Option("第 "+(i+1)+" 页",String(i+1))));
    $("#page-number").value=String(win.page);
    $("#page-prev").setAttribute("aria-disabled",String(win.page===1));
    $("#page-next").setAttribute("aria-disabled",String(win.page===win.count));
    return win;
  }

  function bindResultTools() {
    $("#audit-panel").addEventListener("toggle",renderAudit);
    $("#audit-sort").addEventListener("change",renderAudit);
    for(const button of document.querySelectorAll("[data-export-audit]")){
      button.addEventListener("click",()=>downloadAudit(button.dataset.exportAudit==="detail"));
    }
    $("#page-size").value=String(state.pageSize);
    $("#page-size").addEventListener("change",e=>{
      state.pageSize=Number(e.target.value);
      state.pages={table:1,cards:1};
      renderResults();
    });
    $("#page-prev").addEventListener("click",()=>changePage(-1));
    $("#page-next").addEventListener("click",()=>changePage(1));
    $("#page-number").addEventListener("change",e=>changePage(Number(e.target.value)-state.pages[state.view]));
  }

  function renderResults() {
    $("#visible-count").textContent = state.filtered.length;
    const groups = groupRowsBySpu(state.filtered);
    const table=state.view==="table";
    const windowRows=syncPager(table ? state.filtered.length : groups.length);
    $("#laptop-rows").innerHTML = table ? state.filtered.slice(windowRows.first,windowRows.end).map(rowTemplate).join("") : "";
    const pageGroups=table ? [] : groups.slice(windowRows.first,windowRows.end);
    state.visibleGroups = new Map(pageGroups.map(g=>[g.key,g.rows]));
    $("#series-count").textContent = groups.length;
    const prices = state.filtered.map(item => selectedOffer(item)).filter(Boolean);
    const fresh = prices.filter(row => recent(row)).length;
    $("#quote-coverage").textContent = `近 30 天 ${fresh} · 历史报价 ${prices.length - fresh} · 暂无报价 ${state.filtered.length - prices.length}`;
    const selected = state.filtered;
    $("#evidence-coverage").textContent = `单源 ${selected.filter(i => linkCount(i) === 1).length} · 待核 ${selected.filter(disputed).length} · 厂商核对 ${selected.filter(i => exactCheck(makerStates(i))).length}`;
    const kinds = selected.map(i => new Set(pendingFields(i).map(key => disputeKind(i, key))));
    $("#conflict-coverage").textContent = Object.entries(disputeLabels)
      .map(([key, name]) => name + " " + kinds.filter(set => set.has(key)).length).join(" · ");
    syncColumns();
    renderAudit();
    $("#card-view").innerHTML = pageGroups.map((g, gi) => {
      const expanded = state.expandedSeries.has(g.key);
      const detailId = "spu-models-" + gi;
      const cards = expanded ? g.rows.map(cardTemplate).join("") : "";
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
    if (f.multiOnly) chips.push(["multiOnly", f.multiOnly === "single" ? "仅单源链接" : "仅多源链接"]);
    for (const [key, [name]] of Object.entries(common)) {
      if (f[key]) chips.push([key, name + " · " + filterInput(key).selectedOptions[0].textContent]);
    }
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
    const panel=document.getElementById(btn.getAttribute("aria-controls"));
    const open=!state.expandedSeries.has(key);
    if (open) {
      state.expandedSeries.add(key);
      if (!panel.childElementCount) panel.innerHTML = state.visibleGroups.get(key).map(cardTemplate).join("");
    } else state.expandedSeries.delete(key);
    btn.setAttribute("aria-expanded",String(open));
    btn.querySelector(".spu-arrow").textContent=open?"▾":"▸";
    panel.hidden=!open;
  });

  function setView(view) {
    state.view = view === "cards" ? "cards" : "table";
    view = state.view;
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

  function coreKey(key) {
    return ["brand", "cpuBrand", "cpuFamily", "cpuModel", "gpuType", "gpuModel", "multiOnly"].includes(key) ||
      /^(screen|memory|storage|brightness|price)(Min|Max)$/.test(key);
  }

  function resetFilters(defaults, commonOnly = false) {
    if (!commonOnly) {
      $("#search").value = "";
      $("#attribute-filters").replaceChildren();
      state.rules = [];
    }
    const values = defaults ? defaultFilters(state.config) : {};
    document.querySelectorAll("[data-filter]").forEach((input) => {
      const key = input.dataset.filter;
      if (commonOnly && coreKey(key)) return;
      const value = defaults && !coreKey(key) ? state.config?.defaults?.common?.[key] : values[key];
      if (input.type === "checkbox") input.checked = value === true;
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
    for (const toggle of document.querySelectorAll(".core-heading h2 button")) {
      const fields = document.getElementById(toggle.getAttribute("aria-controls"));
      const expand = open => {
        toggle.setAttribute("aria-expanded", String(open));
        fields.hidden = !open;
      };
      expand(!window.matchMedia("(max-width: 780px)").matches);
      toggle.addEventListener("click", () => expand(fields.hidden));
    }
    bindSearch($("#search"),onFilterChange);
    bindResultTools();
    $("#clear-filters").addEventListener("click", () => resetFilters(false));
    $("#clear-common").addEventListener("click", () => resetFilters(false, true));
    $("#reset-common").addEventListener("click", () => resetFilters(true, true));
    $("#show-empty").addEventListener("change", renderResults);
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
    const policyPanel = $("#defect-policy-panel");
    const policyToggle = $("#defect-policy-toggle");
    if (policyPanel && policyToggle) {
      policyPanel.addEventListener("toggle", (event) => {
        policyToggle.setAttribute("aria-expanded", String(event.newState === "open"));
      });
    }
  }

  async function readRelease(fetcher = fetch, subtle = globalThis.crypto?.subtle) {
    if (!subtle) throw new Error("请使用支持安全校验的 HTTPS 浏览器");
    const dataPath = "data/latest.json", configPath = "data/filter_conditions.json";
    const get = async (name, suffix) => {
      const res = await fetcher(name + suffix, {cache:"no-store", redirect:"error"});
      if (!res.ok) throw new Error("发布文件暂时不可用");
      return res.arrayBuffer();
    };
    const parse = bytes => JSON.parse(new TextDecoder("utf-8", {fatal:true}).decode(bytes));
    const check = async (bytes, hash) => {
      if (typeof hash !== "string" || !/^[a-f0-9]{64}$/.test(hash)) throw new Error("缺少发布摘要");
      const digest = new Uint8Array(await subtle.digest("SHA-256",bytes));
      if (Array.from(digest,b=>b.toString(16).padStart(2,"0")).join("") !== hash)
        throw new Error("数据和筛选配置版本不一致");
      return parse(bytes);
    };
    for (let attempt=0; attempt<2; attempt++) {
      const suffix = attempt ? "?verify=" + Date.now() : "";
      try {
        const [manifest, data, filters] = await Promise.all(
          ["data/manifest.json", dataPath, configPath].map(name=>get(name,suffix)));
        const info = parse(manifest);
        if (info.files?.latestJson !== dataPath || info.files?.filterConditions !== configPath ||
            (info.assetHashes && (info.assetHashes[dataPath] !== info.latestSha256 ||
              (info.filterSha256 !== undefined && info.assetHashes[configPath] !== info.filterSha256))))
          throw new Error("发布清单不一致");
        const [payload,config] = await Promise.all([check(data,info.latestSha256),
          check(filters,info.filterSha256 ?? info.assetHashes?.[configPath])]);
        if (!Array.isArray(payload.items) || !payload.items.length || payload.items.length !== info.rowCount ||
            payload.count !== info.rowCount || !config?.defaults || !config?.forced)
          throw new Error("发布内容与清单不符");
        return {payload,config};
      } catch (e) {
        if (attempt) throw new Error("发布校验未通过，请稍后刷新（" + e.message + "）");
      }
    }
  }

  async function load() {
    try {
      const {payload,config} = await readRelease();
      state.config = config;
      state.items = payload.items;
      // Suppress failed official checks without blocking the catalogue.
      await bindManufacturerEvidence(state.items).catch(() => {});
      state.items.forEach((item, index) => state.skuIds.set(item, index));
      state.hardware = state.items.map(hardwareChoices);
      renderFilterGroups();
      $("#total-count").textContent = state.items.length;
      $("#single-count").textContent = state.items.filter(item => linkCount(item) === 1).length;
      $("#conflict-count").textContent = state.items.filter(disputed).length;
      $("#maker-count").textContent = state.items.filter(item => exactCheck(makerStates(item))).length;
      $("#multi-count").textContent = state.items.filter(multiLinked).length;
      $("#verified-count").textContent = state.items.filter(item => item.multi_verified === true).length;
      $("#official-count").textContent = state.items.filter(official).length;
      $("#source-count").textContent = Array.isArray(payload.sources) ? payload.sources.length : 0;
      $("#freshness").innerHTML = [
        ["数据爬取时间", payload.crawledAt],
        ["数据处理时间", payload.generated_at],
        ["前端格式变化时间", payload.frontendUpdatedAt],
      ].map(([label, value]) => `<span>${label} <strong>${stamp(value)}</strong></span>`).join("");
      renderForcedFilters();
      renderHardwareBlocklist();
      bindControls();
      renderSortRules();
      $("#status").hidden = true;
      state.view=state.view === "cards" ? "cards" : "table";
      document.querySelectorAll("[data-view]").forEach(button=>
        button.classList.toggle("is-active",button.dataset.view===state.view));
      resetFilters(true);
    } catch (error) {
      $("#status").textContent = `数据加载失败：${error.message}`;
      $("#status").classList.add("error");
    }
  }

  load();
})();
