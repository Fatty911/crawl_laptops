"""Private, bounded scheduling hints. A candidate URL never establishes a product or a reading."""
from collections import Counter, defaultdict
from datetime import datetime
import json
import re
import unicodedata
from urllib.parse import urlsplit

from scripts import oem_asus, oem_sitemaps as maps
from scripts.aws_batch import ASSET, BEIJING, MAX_BYTES, digest
from scripts.oem_evidence import SEEDS, adapter

EXTRA = 12
WINDOW = 90
REVISIT = (2, 7, 21, 42)
KINDS = ("catalog", "sitemap", "ranking", "title", "year", "generation", "chassis", "revisit")
RESULTS = ("missing", "unavailable", "denied", "invalid", "page")
MR_NAMES = {"耀世":"yaoshi", "蛟龙":"jiaolong", "苍龙":"canglong", "旷世":"kuangshi",
            "极光":"jiguang", "无界":"wujie", "翼龙":"yilong", "星耀":"xingyao"}


def _read(path, limit):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("not a bounded regular snapshot")
    return path.read_bytes()


def previous(root, day):
    """Look only in dated, sealed capture directories. Ignore partial or altered history."""
    from scripts.oem_documents import BUNDLE_LIMIT
    snapshots = []
    for base in (root/"manufacturer",root/"gaps",root):
        if base.is_symlink() or not base.is_dir():
            continue
        for folder in base.iterdir():
            if (folder.is_symlink() or not folder.is_dir()
                    or not re.fullmatch(r"\d{8}(?:-[a-f0-9]{12}-[a-f0-9]{12})?", folder.name)):
                continue
            try:
                stamp = datetime.strptime(folder.name[:8],"%Y%m%d").toordinal()
                file = folder/"manufacturer.json"
                if 0 <= day-stamp <= WINDOW and file.is_file() and not file.is_symlink():
                    snapshots.append((file.stat().st_mtime_ns,folder))
            except (ValueError, OSError):
                continue
    for _,folder in sorted(snapshots,reverse=True)[:10]:
        try:
            raw = _read(folder/"manufacturer.json", BUNDLE_LIMIT)
            if folder.parent == root/"manufacturer":
                record = json.loads(_read(folder/"exchange.json",4096))
                if digest(raw) != record["AWS_OEM_SHA256"]:
                    continue
            else:
                receipt = json.loads(_read(folder/"receipt.json",256*1024))
                sealed = _read(folder/ASSET,MAX_BYTES)
                if (receipt["phase"]!="accepted" or receipt["delivery"]!="verified"
                        or receipt["period"]!=folder.name or digest(sealed)!=receipt["origin"]["sha256"]
                        or json.loads(sealed)["manufacturer"]!=json.loads(raw)):
                    continue
            value = json.loads(raw)
            if value["period"]==folder.name[:8]:
                return value
        except (KeyError,ValueError,TypeError,OSError,RecursionError):
            continue
    return {}


def live_hints(directory, extra, period):
    """Keep only fresh brand, title and chassis hints, never prices or product IDs."""
    for source in ("ZOL","PConline"):
        try:
            rows = (extra["rows"] if extra is not None and source=="PConline"
                    else json.loads(_read(directory/(source+".json"), 12<<20)))
            if not isinstance(rows,list):
                continue
            for row in rows[:750]:
                if (not isinstance(row,dict) or row.get("source")!=source or row.get("cache_fallback")
                        or row.get("crawl_warning") not in (None,"ranking_only")
                        or not isinstance(row.get("brand"),str) or row["brand"] not in SEEDS
                        or not isinstance(row.get("title"),str) or len(row["title"])>160):
                    continue
                try:
                    moment = datetime.fromisoformat(row.get("fetched_at"))
                except (TypeError, ValueError):
                    continue
                if moment.tzinfo and moment.astimezone(BEIJING).strftime("%Y%m%d")==period:
                    yield {"brand":row["brand"], "title":row["title"],
                           "cpu":str(row.get("cpu") or row["title"])[:160],
                           "screen_size":row.get("screen_size")}
        except (KeyError,TypeError,ValueError,OSError):
            continue


def from_title(brand, title, year):
    """Closed vendor grammars only. Never carry arbitrary title text into a URL."""
    if brand not in ("荣耀","机械革命") or not isinstance(title,str) or len(title)>160:
        return
    name = re.split("[（(]",unicodedata.normalize("NFKC",title))[0]
    name = re.sub(r"\s+", "", name).lower().removeprefix(brand)
    if brand=="荣耀":
        base = SEEDS[brand][0]+"honor-"
        win = re.fullmatch(r"win(?:游戏本)?(h\d{1,2})(?:20[2-3]\d)?",name)
        if win:
            yield base+"win-"+win[1]+"/spec/"
        z = re.fullmatch(r"magicbook(z\d{1,2})(1[3-8])?",name)
        if z:
            yield base+"magicbook-"+z[1]+("-"+z[2] if z[2] else "")+"/spec/"
        book = re.fullmatch(r"(?:magicbook|笔记本)?(pro|art|x)?(1[3-8])(plus|pro)?(20[2-3]\d)",name)
        if book and year-4<=int(book[4])<=year+1:
            prefix = {"pro":"pro-", "art":"art-", "x":"x", None:""}[book[1]]
            suffix = "-"+book[3] if book[3] else ""
            yield base+f"magicbook-{prefix}{book[2]}{suffix}-{book[4]}/spec/"
    elif brand=="机械革命":
        model = re.fullmatch(r"([\u4e00-\u9fff]{2})(1[3-8])(pro|ultra|air|max|super)?(20[2-3]\d)?",name)
        if model and model[1] in MR_NAMES:
            prefix = MR_NAMES[model[1]]+model[2]+(model[3] or "")
            base = SEEDS[brand][0]+"products/"+prefix
            if model[4]:
                if year-4<=int(model[4])<=year+1:
                    yield base+model[4]
            else:
                yield base
                yield base+str(year)


def learned(links, year):
    """Infer only one next step from consecutive versions of the identical path template."""
    groups = defaultdict(set)
    for url,brand in links.items():
        if brand not in {"华硕","荣耀","机械革命"} or maps.product(brand,url)!=url:
            continue
        # Year is a terminal field, never part of an alphanumeric machine code.
        match = re.fullmatch(r"(.+[-a-z])(20[1-3]\d)((?:-amd|-intel)?(?:/techspec/|/spec/)?)",url)
        if match and (match[1].endswith("-") or brand=="机械革命"):
            groups[brand,"year",match[1],match[3]].add(int(match[2]))
        gen = re.fullmatch(r"(.+-gen-?)([1-9]\d?)((?:/spec/|/techspec/)?)",url)
        if gen:
            groups[brand,"generation",gen[1],gen[3]].add(int(gen[2]))
    for (brand,kind,prefix,suffix),numbers in sorted(groups.items()):
        top = max(numbers)
        if top-1 not in numbers or (kind=="year" and not year-1<=top<=year) or (kind=="generation" and top>=99):
            continue
        candidate = prefix+str(top+1)+suffix
        if candidate not in links and maps.product(brand,candidate)==candidate:
            yield kind, brand, candidate


def _rotate(group, slot):
    if not group:
        return []
    pos = slot % len(group)
    return group[pos:]+group[:pos]


class Discovery:
    """Lifetime of one isolated run. Only the private sealed packet carries its scheduling memory."""

    def __init__(self, period, items, old=None, fresh=()):
        self.date = datetime.strptime(period,"%Y%m%d")
        self.day = self.date.toordinal()
        self.items, self.fresh = items, list(fresh)
        self.brands = {r["brand"] for r in (*items,*self.fresh) if r.get("brand") in SEEDS}
        self.known, self.history, self.selected, self.trials = {}, {}, {}, {}
        self.maps = {}
        self.catalog = set()
        self.metrics = Counter()
        self.started = False
        self._restore(old or {})
        if old and "discovery" not in old:
            self._bootstrap(old)

    def _bootstrap(self, old):
        """First run after upgrade: read directories only, never copy any old measurement."""
        from scripts.oem_documents import page, unpack
        try:
            stamp = datetime.strptime(old["period"],"%Y%m%d").toordinal()
            if not 0 <= self.day-stamp <= WINDOW:
                return
            documents = list(unpack(old,old["period"],old["producer"]))
        except (ValueError,KeyError,TypeError,OSError,EOFError):
            return
        for record,raw in documents:
            url = record["url"]
            for brand in sorted(self.brands):
                if url not in SEEDS[brand]:
                    continue
                for link,_ in adapter(brand).discover(brand,url,page(url,raw)):
                    target = maps.product(brand,link)
                    if target:
                        self.known[target] = (brand,stamp)

    def _restore(self, old):
        state = old.get("discovery",{})
        if not isinstance(state,dict):
            return
        for key in ("known","history"):
            records = state.get(key,[])
            if not isinstance(records,list):
                continue
            for r in records[:512]:
                if not isinstance(r,list) or len(r)!=(3 if key=="known" else 6):
                    continue
                brand,url,stamp = r[:3]
                if (not isinstance(brand,str) or brand not in self.brands or not url
                        or maps.product(brand,url)!=url or type(stamp) is not int or not 0<=self.day-stamp<=WINDOW):
                    continue
                if key=="known":
                    self.known[url] = (brand,stamp)
                elif (r[3] in KINDS and r[4] in RESULTS and type(r[5]) is int and 1<=r[5]<=5):
                    self.history[url] = (brand,stamp,*r[3:])

    def observe(self, brand, link):
        url = maps.product(brand,link)
        if url:
            self.known[url] = (brand,self.day)
            self.catalog.add(url)

    def cooling(self, url):
        prev = self.history.get(url)
        if not prev:
            return False
        _,stamp,_,result,n = prev
        if result == "page":
            return self.day-stamp<30
        if result == "denied":
            return True
        return n>len(REVISIT) or self.day-stamp<REVISIT[n-1]

    def plan(self, session, deadline, check_live, refused, seen):
        self.started = True
        self.maps, metrics = maps.discover(self.brands,session,deadline,check_live,refused,self.day)
        self.metrics.update(metrics)
        for url,brand in self.maps.items():
            self.known[url] = (brand,self.day)
        # Templates only learn from observed directory/map links. Neither generated
        # URLs nor bare HTTP successes get to train the next round of predictions.
        known = {url:b for url,(b,_) in self.known.items()}
        queues = defaultdict(lambda: defaultdict(list))

        def add(kind,brand,url):
            if (brand not in self.brands or not url or maps.product(brand,url)!=url
                    or url in seen or urlsplit(url).netloc in refused or self.cooling(url)):
                return
            if url in self.history and self.history[url][3] not in ("page","denied"):
                kind = "revisit"
            elif kind in ("title","year","generation","chassis") and url in known:
                kind = "sitemap" if url in self.maps and url not in self.catalog else "catalog"
            queues[kind][brand].append(url)

        for url,(b,stamp,kind,status,_) in self.history.items():
            if status not in ("page","denied"):
                add("revisit",b,url)
        for kind,b,url in learned(known,self.date.year):
            add(kind,b,url)
        for group,kind in ((self.fresh,"ranking"),(self.items,"title")):
            for row in group:
                for u in from_title(row.get("brand"),row.get("title"),self.date.year):
                    add(kind,row["brand"],u)
        if "华硕" in self.brands:
            # Keep the normal chassis rotation. Give the approaching model
            # year its own small share in the fourth quarter.
            year = self.date.year + int(self.date.month>=10)
            for u in oem_asus.family_pages(self.fresh,self.date.year,self.day):
                if f"-{self.date.year}/techspec/" in u:
                    add("ranking","华硕",u)
            for u in oem_asus.family_pages(self.items,year,self.day):
                if f"-{year}/techspec/" in u:
                    add("chassis","华硕",u)
        for u,b in known.items():
            if u in self.maps and u not in self.catalog:
                add("sitemap",b,u)
            else:
                add("catalog",b,u)
        # Rotate within a kind and brand. Explicitly advertised next-year pages
        # take precedence over other previously unseen pages in their group.
        buckets = []
        for kind in ("revisit","ranking","year","generation","chassis","sitemap","catalog","title"):
            by_brand = queues[kind]
            order = _rotate(sorted(by_brand),self.day)
            if kind in ("sitemap","catalog"):
                order.sort(key=lambda b: not any(str(self.date.year+1) in url for url in by_brand[b]))
            for turn,brand in enumerate(order):
                urls = _rotate(sorted(set(by_brand[brand])),self.day)
                if kind in ("sitemap","catalog"):
                    urls.sort(key=lambda u: (str(self.date.year+1) not in u, str(self.date.year) not in u))
                if kind == "revisit":
                    urls.sort(key=lambda u: self.history[u][1])
                buckets.append((turn,kind,brand,urls))
        buckets.sort(key=lambda entry:entry[0])
        while len(self.selected)<EXTRA and any(pool for _,_,_,pool in buckets):
            for _,kind,brand,pool in buckets:
                while pool:
                    url = pool.pop(0)
                    if url not in self.selected:
                        self.selected[url] = (brand,kind)
                        break
                if len(self.selected)>=EXTRA:
                    break
        return self.selected

    def record(self, url, status):
        if url not in self.selected:
            return
        brand,kind = self.selected[url]
        self.trials[url] = [brand,kind,url,status]

    def finish(self):
        for url,(brand,kind,_,status) in self.trials.items():
            prev = self.history.get(url)
            n = prev[4]+1 if prev and prev[3]!="page" else 1
            self.history[url] = (brand,self.day,kind,status,min(n,5))
        def snapshot(entries):
            ordered = sorted(entries, key=lambda u:(-entries[u][1],u))
            return [[entries[u][0],u,*entries[u][1:]] for u in ordered[:512]]
        return dict(known=snapshot(self.known), history=snapshot(self.history),
                    trials=list(self.trials.values()), **self.metrics)
