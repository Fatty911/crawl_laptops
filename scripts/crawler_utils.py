"""Shared parsing and HTTP helpers for source crawlers."""

from __future__ import annotations

import random
import re
import time
import unicodedata
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Safari/605.1.15",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def make_session(cookie: str | None = None, *, before_request=None) -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": random.choice(USER_AGENTS),
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        }
    )
    class PacedRetry(Retry):
        # urllib3 clones the retry policy on each attempt. The closure keeps
        # every clone on the same clock, after any server-requested backoff.
        def sleep(self, response=None):
            deadline = getattr(before_request, "deadline", None)
            if deadline is not None:
                retry_after = self.get_retry_after(response) if response is not None else None
                if time.monotonic() + (retry_after or self.get_backoff_time()) >= deadline:
                    raise requests.Timeout("retry exceeds source deadline")
            super().sleep(response)
            before_request()

    class PacedAdapter(HTTPAdapter):
        def send(self, request, **kwargs):
            before_request()
            return super().send(request, **kwargs)

    retry_type = PacedRetry if before_request else Retry
    adapter_type = PacedAdapter if before_request else HTTPAdapter
    retry = retry_type(
        total=3,
        connect=3,
        read=3,
        status=3,
        allowed_methods=frozenset({"GET", "HEAD"}),
        status_forcelist=(429, 500, 502, 503, 504),
        backoff_factor=0.5,
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = adapter_type(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    if cookie:
        session.headers["Cookie"] = cookie
    return session


def get_html(
    session: requests.Session,
    url: str,
    *,
    encoding: str | None = None,
    delay: float = 0.0,
    timeout: int = 25,
) -> tuple[BeautifulSoup, str]:
    if delay:
        time.sleep(delay + random.uniform(0, min(0.35, delay)))
    response = session.get(url, timeout=timeout)
    response.raise_for_status()
    if encoding:
        response.encoding = encoding
    elif response.encoding and response.encoding.lower() == "iso-8859-1":
        response.encoding = response.apparent_encoding
    soup = BeautifulSoup(response.text, "html.parser")
    # Keep the exact response bytes available to crawlers that persist raw input.
    # Existing callers still receive the same BeautifulSoup object and URL tuple.
    soup._raw_response_content = response.content
    soup._raw_response_encoding = response.encoding
    return soup, response.url


def detail_warning(error: Exception) -> str:
    status = getattr(getattr(error, "response", None), "status_code", None)
    reason = f"http_{status}" if isinstance(status, int) else type(error).__name__
    return f"detail_failed:{reason}"


def unverified_detail(item: dict, warning: str) -> dict:
    """A listing can be re-queued, but its advertising copy is not keyboard proof."""
    item.update(crawl_warning=warning, numeric_keypad=None, keyboard_backlight=None)
    return item


def detail_delisted(html: BeautifulSoup) -> bool:
    """Ignore notices about neighbouring or recommended products."""
    markers = html.select("title, h1, .sku-name, .off-shelf, .product-status, #summary-stock")
    texts = [tag.get_text(" ", strip=True) for tag in markers]
    body = clean_text(html.get_text(" ", strip=True))
    if len(body) <= 80:
        texts.append(body)
    return any(re.search(r"(?:该|此|本)?(?:商品|产品|机型)(?:已(?:经)?下[架市]|不存在)|已下[架市]$", t)
               for t in texts)


def clean_text(value: Any) -> str:
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value or ""))).strip()
    # ZOL 参数值残留的 ">"（如 "全尺寸键盘> ,背光键盘" / "120Hz>"）
    text = text.replace(">", "").strip()
    return text


def clean_catalog_text(value: Any) -> str:
    text = clean_text(value)
    text = re.sub(r"\s*•\s*[^•,;]*?(?:是什么|查看所有[^•,;]*)", "", text)
    return re.sub(r"\s*点击型号查看完整天梯图", "", text).strip()


def normalize_resolution(value: Any) -> str:
    """Keep alternate native modes; never turn '2.5K' into guessed pixels."""
    text = clean_catalog_text(value)
    modes = re.findall(r"(?<!\d)(\d{3,5})\s*[xX×*]\s*(\d{3,5})(?!\d)", text)
    return " / ".join(dict.fromkeys(f"{w}×{h}" for w, h in modes)) or text


def clean_catalog_fields(item):
    if item.get("resolution"):
        item["resolution"] = normalize_resolution(item["resolution"])
    for key in ("gpu", "screen_type", "color_gamut", "storage_protocol"):
        if item.get(key):
            item[key] = clean_catalog_text(item[key])
    if isinstance(item.get("ports"), list):
        ports = (clean_catalog_text(p) for p in item["ports"])
        item["ports"] = list(dict.fromkeys(v for v in ports if v))
    return item


def parse_price(value: Any) -> float | None:
    match = re.search(r"(\d[\d,]*(?:\.\d+)?)", clean_text(value))
    return float(match.group(1).replace(",", "")) if match else None


def parse_number(value: Any) -> float | None:
    match = re.search(r"(\d+(?:\.\d+)?)", clean_text(value))
    return float(match.group(1)) if match else None


_RANGE_SEPARATOR = r"(?:[-‐‑‒–—―−~/∼〜至到或、]+|to|or)"
_CAPACITY_ALTERNATIVES = re.compile(
    rf"(?<![a-z0-9.])(\d+(?:\.\d+)?)\s*([gt]b?)?\s*({_RANGE_SEPARATOR})\s*"
    r"(\d+(?:\.\d+)?)\s*([gt]b?)(?![a-z0-9])", re.I)


_CAP_TOKEN = re.compile(r"(?<![a-z0-9.])(\d{1,5})\s*(TB|GB|T|G)(?![a-z0-9])", re.I)
_VRAM = re.compile(
    r"(?:RTX|GTX|MX|RX)\s*(?:A|Pro\s*)?\d{3,4}(?:\s*(?:Ti|Super|Ada|M|XT))*"
    r"(?:[\s‐‑‒–—―−(-]+)\d+\s*GB?(?![a-z0-9])|"
    r"(?:显存|VRAM)\s*:?\s*\d+\s*GB?(?![a-z0-9])|\d+\s*GB?\s*(?:显存|VRAM|GDDR\d)", re.I)


def _breakdowns(text):
    """Accept an installed total only when its module count/sum agrees."""
    def collapse(match):
        total, unit = int(match[1]), match[2]
        parts = match[3].replace(" ", "")
        times = re.fullmatch(rf"(\d+){unit}[x×*](\d+)|(\d+)[x×*](\d+){unit}", parts, re.I)
        if times:
            numbers = [int(v) for v in times.groups() if v]
            installed = numbers[0]*numbers[1]
        elif re.fullmatch(rf"\d+{unit}(?:\+\d+{unit})+", parts, re.I):
            installed = sum(map(int, re.findall(r"\d+", parts)))
        else:
            return match[0]
        return str(total)+unit if total==installed else match[0]
    return re.sub(r"(\d{1,5})\s*(TB|GB|T|G)\s*\(([\d.TBGbgtxX×*+ ]{1,70})\)",
                  collapse, text, flags=re.I)


def _capacity_text(title):
    # Chinese suffixes such as 独显 and 版 are not Unicode word boundaries.
    return _breakdowns(_VRAM.sub(" ", clean_text(title)))


def capacity_options(value, *, title=False):
    text = _capacity_text(value) if title else _breakdowns(clean_text(value))
    if re.search(r"(?:可选|选配|可达|最高|最大支持|至多|up to).{0,16}\d+\s*[gt]b?(?![a-z0-9])", text, re.I):
        return True
    for match in _CAPACITY_ALTERNATIVES.finditer(text):
        left, unit, sep, right, other = match.groups()
        # Allow exactly one leading RAM/disk pair. A preceding capacity means
        # a later pair such as 256GB/512GB describes storage alternatives.
        if (title and sep == "/" and unit and unit.lower().startswith("g") and float(left) <= 256
                and not _CAP_TOKEN.search(text[:match.start()])
                and (other.lower().startswith("t") or float(right) >= max(128, 2*float(left)))
                and not re.match(rf"\s*{_RANGE_SEPARATOR}\s*\d+(?:\.\d+)?\s*[gt]b?(?![a-z0-9])",
                                 text[match.end():], re.I)):
            continue
        return True
    return False


def title_capacities(title):
    """Only one unambiguous pair is a usable RAM + drive observation."""
    text = _capacity_text(title)
    pairs = _CAP_TOKEN.findall(text)
    if len(pairs) != 2 or capacity_options(text,title=True):
        return None
    (ram,unit),(disk,disk_unit) = pairs
    memory = int(ram)
    storage = int(disk) * (1024 if disk_unit.upper().startswith("T") else 1)
    if (not unit.upper().startswith("G") or not 0 < memory <= 256
            or storage < 128 or storage <= memory):
        return None
    return memory,storage


def parse_capacity_gb(value: Any) -> int | None:
    text = _breakdowns(clean_text(value).upper())
    if capacity_options(text):
        return None
    tokens = list(re.finditer(r"(?<![\d.])(\d{1,5}(?:\.\d+)?)\s*(TB|GB|T|G)(?![A-Z0-9])",text))
    if len(tokens)!=1:
        return None
    tok=tokens[0]
    # A part without a checked total is not a single installed capacity.
    if (re.search(r"\d\s*[+*×X]\s*$",text[:tok.start()])
            or re.match(r"\s*[+*×X]\s*\d",text[tok.end():])):
        return None
    amount = float(tok[1]) * (1024 if tok[2].startswith("T") else 1)
    return int(amount) if amount > 0 and amount.is_integer() else None


def ambiguous_capacity(value):
    return bool(value and (capacity_options(value) or
                _CAP_TOKEN.search(clean_text(value)) and parse_capacity_gb(value) is None))


def measurement_range(value):
    """Avoid lifting the endpoint of a range or alternative to a point value."""
    return bool(re.search(
        r"\d\s*(?:(?:m?W[·⋅]?h|kg|Gbps|Gbit/s|Gb/s|千克|公斤|克|毫瓦时|瓦时|尼特|nits?|cd/m2|%|Hz|英寸)\s*)?"
        rf"{_RANGE_SEPARATOR}\s*\d", clean_text(value), re.I))


def _measured(value, units: str, divisors: dict) -> float | None:
    """Require one unambiguous, explicitly labelled, positive measurement."""
    text = clean_text(value)
    if measurement_range(text) or re.search(r"选配|可选|可达|起售|不支持", text):
        return None
    readings = set()
    for match in re.finditer(rf"(?<![\d.-])(?<!\d,)(\d+(?:\.\d+)?)\s*({units})(?![a-z])", text, re.I):
        amount = float(match[1]) / divisors.get(match[2].lower(), 1)
        if amount > 0:
            readings.add(amount)
    return next(iter(readings)) if len(readings) == 1 else None


def parse_weight_kg(value: Any) -> float | None:
    return _measured(value, "kg|公斤|千克|g|克", {"g": 1000, "克": 1000})


def parse_battery_wh(value: Any) -> float | None:
    return _measured(value, r"mWh|W[·⋅]?h|毫瓦时|瓦时", {"mwh": 1000, "毫瓦时": 1000})


def parse_cpu_fields(cpu: str) -> tuple[str, str]:
    text = clean_text(cpu)
    lowered = text.lower()
    if any(value in lowered for value in ("intel", "酷睿", "ultra")):
        brand = "Intel"
    elif any(value in lowered for value in ("amd", "ryzen", "锐龙")):
        brand = "AMD"
    else:
        brand = ""
    family_match = re.search(r"(Ultra\s*[3579]|i[3579]|Ryzen\s*[3579]|锐龙\s*[3579])", text, re.I)
    return brand, clean_text(family_match.group(1)) if family_match else ""


def infer_brand(title: str) -> str:
    aliases = (
        ("ThinkPad", "ThinkPad"),
        ("联想", "联想"),
        ("Lenovo", "联想"),
        ("华硕", "华硕"),
        ("ASUS", "华硕"),
        ("惠普", "惠普"),
        ("HP", "惠普"),
        ("戴尔", "戴尔"),
        ("DELL", "戴尔"),
        ("宏碁", "宏碁"),
        ("Acer", "宏碁"),
        ("华为", "华为"),
        ("HUAWEI", "华为"),
        ("荣耀", "荣耀"),
        ("HONOR", "荣耀"),
        ("小米", "小米"),
        ("机械革命", "机械革命"),
        ("微星", "微星"),
        ("MSI", "微星"),
        ("微软", "微软"),
        ("Microsoft", "微软"),
    )
    for needle, brand in aliases:
        if needle.lower() in title.lower():
            return brand
    return clean_text(title).split(" ", 1)[0][:24]


_NEGATIVE = (
    r"不支持|不具备|不提供|不配备|不包含|未配备|未配置|未搭载|未配|不配|不含|不带|取消|没有|无|非|否|"
    r"不可以|不可(?:用|选配|选装|选|提供)?|不能|不具有|不适用|未支持|不含有|无法|缺少|缺失|不带有|不兼容|"
    r"(?<!\d)×(?!\s*\d)|✗|×{2,}|\bwithout|\bno\b|\bnon[- ]?|\bnot\s+(?:available|supported|included|provided|equipped|present)|"
    r"\bunavailable\b|\bunsupported\b|\babsent\b|false"
)
_OPTIONAL = r"可选配?|选配|选装|非标配|未标配|需另购|部分(?:型号|机型|版本|配置)(?:支持|配备|提供)?|○|optional|另购|需加购|需选购|可加装|按需定制"
_UNKNOWN = r"未知|不详|未标明|未说明|未注明|暂无|未提供|待定|未披露|未公布|未确定|未标注|未确认|待核|不确定|未提及|待确认|按配置|看(?:具体)?(?:配置|机型|型号)|视(?:具体)?(?:配置|机型|型号)而定|unknown|not specified|n/?a"
_STATUS = rf"(?P<unknown>{_UNKNOWN})|(?P<optional>{_OPTIONAL})|(?P<no>{_NEGATIVE})"
_PREFIX = re.compile(
    rf"(?:{_STATUS})\s*[:(]?\s*(?:(?:支持|配备|带有|带|的|内置|标配|独立显卡|独显)\s*)?$", re.I
)
_SUFFIX = re.compile(
    rf"^\s*(?:充电|供电|接口|功能|视频输出)?\s*[:(]?\s*"
    rf"(?:(?:均|全部|皆|都|两者|为|是|属于|支持|提供|配备|可用|标配|有|仅|需|is|are|both|available|supported)\s*[:(]?\s*){{0,5}}"
    rf"(?:{_STATUS}|(?P<blank>[-—－]))(?=$|[\s),;。/、|.!]|项|件|配置|功能|版本|的|该|此)", re.I
)
_PORT_RATING = r"\d+(?:\.\d+)?\s*(?:[MGT](?:bit/s|b/s|bps)|[mk]?W(?:att)?s?|Hz)"
_PORT_END = (rf"(?:\s*(?:接口|端口|功能|协议|输出|插槽|充电|供电|"
             rf"{_PORT_RATING}|\(\s*{_PORT_RATING}\s*\))){{0,4}}")
_PORT_VERSION = rf"(?:\s*(?!{_PORT_RATING})(?:v\s*)?\d(?:\.\d+)?[a-z]?(?![\da-z]))?"
_USB4 = r"USB\s*4(?:\.0)?(?!\d)" + _PORT_END
_CONNECTOR = (r"(?:(?:通过|基于|全功能)?\s*(?:USB(?:\s*[- ]?\s*(?:Type[- ]?)?C)?|Type\s*[- ]?\s*C)"
              r"(?:接口|端口)?\s*(?:[-:的]\s*)?)?")
_PD = _CONNECTOR + r"(?:(?<![a-z])PD(?![a-z])|Power\s+Delivery)" + _PORT_VERSION + _PORT_END
_VIDEO = (_CONNECTOR + r"(?:视频输出|外接显示器|(?:HDMI|(?:mini\s*)?DisplayPort|(?<![a-z])DP(?![a-z]))"
          + rf"(?!{_PORT_VERSION}\s*(?:接口\s*)?(?:输入|in(?:put)?\b))" + _PORT_VERSION + ")" + _PORT_END)
_CAPABILITY = (
    rf"(?:{_USB4}|{_PD}|{_VIDEO}|"
    r"(?:独立)?数字小?键盘|小键盘|数字键区|键盘背光|背光键盘|背光|"
    r"(?:全功能\s*)?(?:USB\s*[- ]?\s*)?Type\s*[- ]?\s*[AC]|USB\s*[- ]?\s*[AC]|"
    r"USB(?:\s*[234](?:\.\d)?)?|VGA|DVI|RJ[- ]?45|以太网|网口|读卡器|"
    r"(?:Thunderbolt|雷电|TB)(?:\s*[345](?:\.0)?)?|numeric\s+keypad|numpad|backlit\s+keyboard|"
    r"keyboard\s+backlight)" + _PORT_END
)
_JOIN = r"\s*(?:和|及|与|或|以及|、|/|&|\+|and|or)\s*"
_LEFT_MEMBER = re.compile(_CAPABILITY + _JOIN + "$", re.I)
_RIGHT_MEMBER = re.compile(_JOIN + _CAPABILITY, re.I)
_BOOL = {"yes": True, "no": False}
_KEYBOARD = {
    "numeric_keypad": re.compile(
        r"(?:独立)?(?:数字小?键盘|数字键区|小键盘|数字区键盘)|独立数字键|"
        r"num[\s-]?pad|(?:numeric|number)\s+(?:key)?pad", re.I
    ),
    "keyboard_backlight": re.compile(
        r"键盘背光|(?:RGB\s*|LED\s*|单区|多区|白色|彩色|单色|全尺寸)?背光(?:式?键盘)?|"
        r"RGB\s*键盘|backlit(?:\s+keyboard)?|(?:keyboard\s+)?backlight(?:ing)?|"
        r"individually adjustable RGB lighting|keyboard\s+light\b", re.I
    ),
}
# Intel's A-series and B570/B580 boards are separate from processor
# graphics such as Arc 140V, B370 and B390. Do not infer from "Arc" alone.
ARC_BOARD = r"(?<![a-z])arc(?:\(tm\)|tm|™)?\s*(?:a\d{3}m?|b5[78]0)(?![a-z0-9])"
ARC_PROCESSOR = r"(?<![a-z])arc(?:\(tm\)|tm|™)?\s*(?:\d{3}[tv]|b3[79]0|graphics)(?![a-z0-9])"
_DEDICATED = re.compile(
    rf"(?:Intel(?:\(R\))?\s*)?{ARC_BOARD}|"
    r"独立显卡|独显(?!直连|切换)|独立(?=\s*[+/]\s*(?:集成|核芯|核心|集显|核显))|"
    r"(?<=[+/])\s*独立(?=[),;\s]|$)|"
    r"(?:NVIDIA\s+)?(?:GeForce\s*)?(?:RTX|GTX|MX)\s*(?:Pro\s*|A)?\d{3,4}(?:\s*Ti)?|"
    r"(?:AMD\s+)?(?:Radeon\s*)?RX\s*\d{3,4}\w*|(?:dedicated|discrete)\s+(?:GPU|graphics)", re.I
)
_INTEGRATED = re.compile(
    rf"核芯显卡|核心显卡|集成显卡|集显|核显|Iris\s+Xe|{ARC_PROCESSOR}|"
    r"(?<![a-z])(?:Intel(?:\(R\))?\s*)?(?:U?HD|Iris(?:\s+Pro|\s+Plus)?)\s*Graphics|"
    r"Intel(?:\(R\))?\s+(?:U?HD\b|Graphics)|(?:AMD\s*)?Radeon(?:\(TM\))?\s*"
    r"(?:\d{3,4}M\b|Graphics|Vega\s*\d+)|integrated\s+(?:GPU|graphics)", re.I
)


def _state(states: set[str]) -> str:
    known = states - {"unknown"}
    if not known:
        return "unknown"
    return next(iter(known)) if len(known) == 1 else "conflict"


_ASK = re.compile(r"是否|有无|能否|有没有|可否|是不是|支持与否|配备与否|会不会|能不能|带不带|支持不支持|"
                  r"(?<![a-z])(?:does|do|is there|can it|are there|has it)\b", re.I)
_ANSWER = re.compile(r"^\s*(?:[?]\s*)?[:=]\s*(是|有|支持|配备|具备|带有|标配|yes|true|1|否|无|没有|不支持|不具备|不配备|no|false|0)\s*$", re.I)


def _unresolved_mention(left, right, feature):
    """Do not convert a question or an unfamiliar restriction into a positive."""
    prior = re.split(r"[,;。!?、|]", left)[-1]
    following = re.split(r"[,;。!、|]", right, maxsplit=1)[0]
    if re.search(r"是否|有无|有待|不一定|未必|能否|有没有|可否", prior[-12:] + following[:12]) or "?" in following:
        return True
    if re.match(r"^\s*[:(]?\s*(?:均|都|为|是|仅|暂|尚|目前|可能|并|is\s+|are\s+)*"
                r"(?:不|未|无法|无此|非|缺|不可|待|另|需|或|视|因|仅限|根据|取决|not\b|without\b|unavailable)", following, re.I):
        return True
    if re.search(r"(?:未|不|不能|缺少|不含|无(?!冲)|选配|可选|需另购|仅部分|not\s+|without\s+)"
                 r"(?:配有|具有|具备|配备|支持|提供|包含|带有|内置|独立|全尺寸|键盘|可用|的|\s){0,4}$", prior, re.I):
        return True
    if following.lstrip().startswith((":", "=")):
        # A label followed by an arbitrary value is not itself an assertion.
        value = following.lstrip()[1:].strip()
        common = r"(?:是|有|支持|配备|标配|内置|带|可用|yes\b|true\b|1$)"
        if feature in _KEYBOARD.values():
            return not re.match(common + r"|亮|白色|全尺寸|单色|多色|RGB|LED|\d+档", value, re.I)
        return not re.match(common + r"|[1-9]\d*\s*(?:个|组|台)$", value, re.I)
    return False


def _mentions(text: str, feature: re.Pattern) -> set[str]:
    """Bind a qualifier to its own mention, never to the rest of the sentence."""
    text = re.sub(r"(\d)\s+×", r"\1×", text)
    states = set()
    for match in feature.finditer(text):
        before = text[max(0, match.start() - 128):match.start()]
        after = text[match.end():match.end() + 128]
        # Extend across coordinated capabilities only. A new assertion or a
        # clause boundary ends the scope on either side.
        left, right = before, after
        while joined := _LEFT_MEMBER.search(left):
            left = left[:joined.start()]
        while joined := _RIGHT_MEMBER.match(right):
            right = right[joined.end():]
        # Interrogative labels are not assertions. Read an explicit answer
        # after the label before treating 否 / 无 as negative predicates.
        heading = re.split(r"[,;。!?|]", left)[-1]
        answer = re.split(r"[,;。!|]", right, maxsplit=1)[0]
        question = _ASK.search(heading) or _ASK.search(answer) or re.search(r"吗|呢|么[?]?|[?]", answer)
        if question:
            marker = _ANSWER.match(answer)
            if marker:
                states.add("yes" if marker[1].lower() in ("是", "有", "支持", "配备", "具备", "带有", "标配", "yes", "true", "1") else "no")
            elif ":" in answer and (qualifier := _SUFFIX.match(answer)):
                states.add("unknown" if qualifier.lastgroup == "blank" else qualifier.lastgroup)
            else:
                states.add("unknown")
            continue
        prefix = _PREFIX.search(left)
        suffix = _SUFFIX.search(right)
        # The heading in "键盘背光: 无背光" is not a second, positive claim.
        if after.lstrip().startswith(":") and feature.search(re.split(r"[;,。|]", after, maxsplit=1)[0]):
            continue
        if feature is _KEYBOARD["numeric_keypad"] and re.search(r"虚拟|触控板|触摸板|外接", before[-5:]):
            continue
        if feature is _KEYBOARD["keyboard_backlight"] and "键盘" not in match[0]:
            context = re.split(r"[,;。|]", before)[-1]
            if re.search(r"(?:屏幕|显示屏|液晶|面板|屏|显示器|Mini[- ]?|screen|display)"
                         r"(?:采用|使用|支持|为|的|配备|类型|技术|LED|\s|[:(])*$", context, re.I):
                continue
            if match[0].lower().startswith("led") and not re.search(r"键盘|keyboard", context, re.I):
                continue
        if feature is _PORT_CAPABILITIES.get("video_output") and (
                re.match(r"^\s*[\d.]*\s*(?:输入|in(?:put)?\b)", after, re.I)
                or re.search(r"(?:输入|input)(?:接口|端口)?\s*[:(]?\s*$", before, re.I)):
            continue
        if feature is _DEDICATED and re.search(r"(?:外接|外置|扩展坞|显卡坞)\s*$", before):
            continue
        if suffix or prefix:
            for indicator in (prefix, suffix):
                if indicator:
                    states.add("unknown" if indicator.lastgroup == "blank" else indicator.lastgroup)
        elif _unresolved_mention(left, right, feature):
            states.add("unknown")
        else:
            states.add("yes")
    return states


def keyboard_states(text: str) -> dict[str, str]:
    """Interpret one keyboard description, retaining disagreements and optional equipment."""
    value = clean_text(text)
    return {name: _state(_mentions(value, pattern)) for name, pattern in _KEYBOARD.items()}


def keyboard_flags(description: str) -> tuple[bool | None, bool | None]:
    states = keyboard_states(description)
    return _BOOL.get(states["numeric_keypad"]), _BOOL.get(states["keyboard_backlight"])


def keyboard_description(specs: dict) -> str:
    return "；".join(
        f"{key}: {value}" for key, value in specs.items()
        if re.search(r"键盘|输入设备|数字键区|keyboard|numpad", key, re.I) and value
    )


_GPU_BUNDLE = re.compile(
    r"双显卡\s*\((?=[^()]*?(?:独立|独显|RTX|GTX|Radeon\s*RX|discrete|dedicated))[^()]*\)", re.I
)


def gpu_state(*texts: str) -> str:
    states = set()
    reports = [clean_text(raw) for raw in texts]
    discrete = r"(?:独立(?:显卡)?|独显|discrete|dedicated)"
    integrated = r"(?:集成|核芯|核心|集显|核显|integrated)"
    together = r"\s*(?:[+和与及]|and)\s*"
    combined = any(re.search(
        rf"双显卡\s*\([^)]*{discrete}|{discrete}{together}{integrated}|{integrated}{together}{discrete}",
        report, re.I) for report in reports)
    for report in reports:
        for text in re.split(r"[;|]", report):
            # Evaluate the whole parenthesized package first: a qualifier
            # outside the parentheses applies to both names inside it.
            bundle = _mentions(text, _GPU_BUNDLE)
            if bundle == {"yes"}:
                for match in _GPU_BUNDLE.finditer(text):
                    inner = _mentions(match.group(0), _DEDICATED)
                    if inner and inner != {"yes"}:
                        bundle = inner
                        break
            dedicated = bundle | _mentions(_GPU_BUNDLE.sub(" ", text), _DEDICATED)
            # A plus marks two installed adapters. A slash alone can separate
            # two alternative versions; neither side resolves the other.
            if not combined and "yes" in _mentions(text, _INTEGRATED):
                if not dedicated or ("yes" in dedicated and ("+" not in text or "/" in text)):
                    dedicated.add("no")
            states.update(dedicated)
    return _state(states)


def gpu_fields(gpu_type: str, gpu: str) -> tuple[str, bool | None]:
    state = gpu_state(gpu_type, gpu)
    return {"yes": "dedicated", "no": "integrated"}.get(state, "unknown"), _BOOL.get(state)


def absolute_url(base: str, href: str) -> str:
    if href.startswith("//"):
        return "https:" + href
    return urljoin(base, href)


def text_from_spec(specs: dict[str, str], *names: str) -> str:
    for name in names:
        if specs.get(name):
            return specs[name]
    return ""


_LUMINANCE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:nits?|尼特|cd\s*/\s*m2|坎德拉/平方米)", re.I)
_MODE = re.compile(r"SDR|典型|常规|普通|日常|持续|全屏|HDR|峰值|峰亮度|peak", re.I)


def _brightness_readings(label: str, raw: str):
    text = clean_text(raw)
    if measurement_range(text):
        return
    if "亮度" in label and re.fullmatch(r"\d+(?:\.\d+)?", text):
        text += "nit"
    readings = list(_LUMINANCE.finditer(text))
    prefix, suffix = [""] * len(readings), [""] * len(readings)
    if not readings:
        return
    clauses = re.compile(r"[,;。/、|+\\\n]")
    prefix[0] = clauses.split(text[:readings[0].start()])[-1]
    suffix[-1] = clauses.split(text[readings[-1].end():], maxsplit=1)[0]
    for i, (left, right) in enumerate(zip(readings, readings[1:])):
        gap = text[left.end():right.start()]
        # Keep a suffix on its own side of the delimiter, including when
        # the next measurement has no mode at all. Do not split cd/m².
        sections = clauses.split(gap)
        if len(sections) > 1:
            suffix[i], prefix[i + 1] = sections[0], sections[-1]
        elif closing := re.match(r"\s*\([^)]*\)", gap):
            suffix[i], prefix[i + 1] = closing[0], gap[closing.end():]
        elif (_MODE.fullmatch(gap.strip()) and gap[-1:].isspace()
              and not _MODE.search(prefix[i])):
            suffix[i] = gap
        elif len(labels := list(_MODE.finditer(gap))) >= 2:
            suffix[i], prefix[i + 1] = gap[:labels[1].start()], gap[labels[1].start():]
        else:
            prefix[i + 1] = gap
    for i, match in enumerate(readings):
        modes = _MODE.findall(prefix[i] + " " + suffix[i]) or _MODE.findall(label)
        hdr = any(re.search("HDR|峰|peak", mode, re.I) for mode in modes)
        if float(match[1]) > 0:
            yield ("hdr_brightness" if hdr else "brightness"), float(match[1])


def _unique(values):
    choices = {value for value in values if value is not None}
    return next(iter(choices)) if len(choices) == 1 else None


def extract_brightness(text: str) -> float | None:
    """A peak/HDR reading cannot satisfy an SDR brightness threshold."""
    return _unique(v for key, v in _brightness_readings("", text) if key == "brightness")


def extract_storage_protocol(text: str) -> str:
    """从硬盘描述提取协议：SSD固态硬盘(PCIe4.0) -> PCIe4.0；NVMe/SATA 识别。"""
    if not text:
        return ""
    value = str(text)
    if re.search(r"NVMe", value, re.I):
        return "NVMe"
    m = re.search(r"PCIe\s?\d(?:\.\d)?", value, re.I)
    if m:
        return m.group(0).replace(" ", "")
    if re.search(r"SATA", value, re.I):
        return "SATA"
    return ""


def storage_counts(text):
    """Return explicitly counted bays, not capacities, PCIe lanes or form factors."""
    value = clean_text(text)
    qualifiers = re.sub(r"(?<=\d)\s*×|×(?=\s*\d)", " ", value)
    if re.search(_STATUS, qualifiers, re.I) or _ASK.search(qualifiers) or "?" in qualifiers:
        return set()
    bay = r"(?:M\.2(?:\s*2280)?(?:插槽|接口|硬盘位)?|硬盘(?:插槽|位)|SSD插槽)"
    counts = {int(m[1]) for m in re.finditer(
        rf"(?<![\d.])([1-9])\s*(?:个|×|x|块)\s*{bay}", value, re.I)}
    counts.update(int(m[1]) for m in re.finditer(
        rf"{bay}\s*[x×*:]\s*([1-9])(?=\s*(?:个|块|[,;、/()。]|$))", value, re.I))
    if re.search(rf"(?:双|两个)\s*{bay}", value, re.I):
        counts.add(2)
    return counts


def extract_storage_slots(text: str) -> int | None:
    return _unique(storage_counts(text))


_PORT = re.compile(
    r"接口|端口|USB|Type[-\s]?C|雷电|Thunderbolt|HDMI|DisplayPort|视频输出|外接显示器|PD(?:供电|充电)?|^ports?$", re.I
)
_TB = re.compile(r"(?:雷电|Thunderbolt|TB)\s*([345])(?:\.0)?(?!\d)", re.I)
_RATE_UNIT = r"[Gg](?:bps|bit/s|b/s)(?![A-Za-z])"
_LINK_RATE = re.compile(rf"(?<![\d.])(\d{{1,3}}(?:\.\d+)?)\s*{_RATE_UNIT}")
_RANGE_NUMBER = r"\d{1,4}(?:\.\d+)?"
_RATE_RANGE = re.compile(
    rf"(?<![\d.]){_RANGE_NUMBER}(?:\s*(?:{_RATE_UNIT})?\s*{_RANGE_SEPARATOR}\s*{_RANGE_NUMBER})+"
    rf"\s*{_RATE_UNIT}", re.I)


def port_clauses(value):
    """Preserve list-wide prohibitions, then isolate individual connector readings."""
    for segment in re.split(r"[;,。|]", clean_text(value)):
        if (_ASK.search(segment) or "?" in segment or re.search(
                _STATUS, re.sub(r"(?<=\d)\s*×|×(?=\s*\d)", " ", segment), re.I)):
            continue
        # Remove only the ambiguous run, never fixed readings of a neighbour.
        # A new connector count (、2×USB-C) is not a second rate.
        cleaned = _RATE_RANGE.sub(";",segment)
        for section in re.split(r"[;、]",cleaned):
            if section:
                yield section


_PORT_CAPABILITIES = {
    "usb4": re.compile(_USB4, re.I),
    "usb_pd": re.compile(_PD, re.I),
    "video_output": re.compile(_VIDEO, re.I),
}


def _spec_groups(specs: dict) -> dict[str, list[tuple[str, str]]]:
    groups = {"display": [], "ports": [], "memory": [], "storage": []}
    for key, raw in specs.items():
        if re.search(r"存储|硬盘|固态|SSD|M\.2", key, re.I):
            group = "storage"
        elif "内存" in key and "显存" not in key:
            group = "memory"
        elif _PORT.search(key):
            group = "ports"
        elif re.search(r"亮度|屏幕|显示屏|面板|^HDR|^SDR", key, re.I) and "键盘" not in key:
            group = "display"
        else:
            continue
        for value in raw if isinstance(raw, list) else [raw]:
            if isinstance(value, (str, float, int)) and clean_text(value):
                groups[group].append((key, clean_catalog_text(value)))
    return groups


def _as_text(entries):
    return "；".join(f"{k}: {v}" if k != "ports" else v for k, v in entries)


def _memory_state(entries) -> bool | None:
    states = set()
    for key, value in entries:
        text = key + ":" + value
        if re.search(r"(?:不可|无法|不支持|不能|不允许)(?:内存)?(?:扩展|扩容|升级|更换)|无内存插槽", text):
            states.add(False)
        elif re.search(r"(?:可|支持)(?:内存)?(?:扩展|扩容|升级|更换)|预留.{0,5}内存插槽", text):
            states.add(True)
        elif re.search(r"扩展|扩容|升级", key):
            if value in {"支持", "是", "可"}:
                states.add(True)
            elif value in {"不支持", "否", "无"}:
                states.add(False)
    return _unique(states)


def _spec_values(groups) -> dict:
    measurements = {"brightness": set(), "hdr_brightness": set()}
    for key, text in groups["display"]:
        for field, value in _brightness_readings(key, text):
            measurements[field].add(value)
    result = {field: _unique(values) for field, values in measurements.items()}
    result["memory_expandable"] = _memory_state(groups["memory"])
    result["storage_slots"] = _unique(n for key, text in groups["storage"] for n in storage_counts(f"{key}: {text}"))
    ports = clean_text(_as_text(groups["ports"]))
    # Parse qualifiers on names without interleaved power/speed or port
    # counts. Read capacity and speed independently from the untouched text.
    claims = re.sub(rf"\(?\s*{_PORT_RATING}\s*\)?", " ", ports, flags=re.I)
    claims = re.sub(r"(?<![A-Za-z\d.])[1-9]\d*\s*(?:个|组|台|×|[xX*])\s*(?=[^\W\d_])", "", claims)
    claims = re.sub(r"(?<=\w)\s*[×xX*]\s*[1-9]\d*(?![\d.])", "", claims)
    for field, pattern in _PORT_CAPABILITIES.items():
        result[field] = _BOOL.get(_state(_mentions(claims, pattern)))
    versions, rates = [], []
    for segment in port_clauses(ports):
        versions.extend(int(m[1]) for m in _TB.finditer(segment))
        rates.extend(float(m[1]) for m in _LINK_RATE.finditer(segment))
    result["thunderbolt_version"] = max(versions, default=None)
    result["port_bandwidth_gbps"] = max(rates, default=None)
    return result


def specification_fields(specs: dict) -> dict:
    """Extract measured display and explicitly stated expansion/port capabilities.

    Also accepts an archived row containing only a list of ports. The fastest
    advertised port is reported without assigning its speed to another port.
    """
    return _spec_values(_spec_groups(specs))


def apply_keyboard_flags(item: dict, specs: dict) -> None:
    keyboard = keyboard_description(specs)
    evidence = item.setdefault("evidence", {})
    evidence["numeric_keypad"] = evidence["keyboard_backlight"] = keyboard
    item["keyboard_states"] = keyboard_states(keyboard)
    item.update({name: _BOOL.get(state) for name, state in item["keyboard_states"].items()})


def apply_specifications(item: dict, specs: dict) -> dict:
    groups = _spec_groups(specs)
    item.update(_spec_values(groups))
    item["ports"] = [clean_text(part) for part in _as_text(groups["ports"]).split("；") if part]
    evidence = item.setdefault("evidence", {})
    # The key often carries a measurement unit or a colour space. Keep it
    # even if the parsed value is numerically identical to the source text.
    for field, labels in (
        ("memory_gb", ("内存容量",)), ("storage_gb", ("硬盘容量", "存储容量")),
        ("weight_kg", ("笔记本重量", "产品重量", "重量")), ("battery_wh", ("电池容量", "电池类型")),
        ("refresh_rate", ("屏幕刷新率", "刷新率")), ("screen_size", ("屏幕尺寸",)),
        ("resolution", ("屏幕分辨率", "分辨率")), ("screen_type", ("屏幕类型", "面板类型")),
        ("color_gamut", ("DCI-P3色域", "色域", "屏幕色域", "sRGB色域", "NTSC色域")),
        ("storage_protocol", ("硬盘描述", "硬盘接口", "硬盘类型", "硬盘接口类型")),
    ):
        snippets = [(k, clean_text(specs[k])) for k in labels if specs.get(k)]
        if snippets and not evidence.get(field):
            evidence[field] = _as_text(snippets)
    # Do not fall back to a title-derived maximum when the source itself
    # describes options. Keep the ambiguous statement in the raw evidence.
    for field in ("memory_gb", "storage_gb"):
        if evidence.get(field):
            # An ambiguous native field takes precedence over title guesses.
            item[field] = parse_capacity_gb(evidence[field])
    for field in ("refresh_rate", "screen_size", "color_gamut"):
        if measurement_range(evidence.get(field)):
            item[field] = None
    for group, field in (("display", "brightness"), ("memory", "memory_expandable"),
                         ("storage", "storage_slots"), ("ports", "ports")):
        if groups[group]:
            evidence[field] = _as_text(groups[group])
    if item["hdr_brightness"] is not None:
        evidence["hdr_brightness"] = evidence["brightness"]
    for key in (*_PORT_CAPABILITIES, "thunderbolt_version", "port_bandwidth_gbps"):
        if item[key] is not None:
            evidence[key] = evidence["ports"]
    gpu = _as_text([(key, value) for key, value in specs.items()
                    if key in {"显卡", "显卡芯片", "显卡类型", "显卡型号", "独立显卡", "显示芯片", "GPU"}])
    evidence["gpu"] = gpu or item.get("title", "")
    evidence["dedicated_gpu"] = evidence["gpu"]
    state = gpu_state(item.get("title"), gpu)
    item["dedicated_gpu_state"] = state
    item["dedicated_gpu"] = _BOOL.get(state)
    item["gpu_type"] = {"yes": "dedicated", "no": "integrated"}.get(state, "unknown")
    return clean_catalog_fields(item)


