"""株価とニュースを集めて、1日分のまとめ(dict)を作る。"""
import http.cookiejar
import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0 Safari/537.36")
YAHOO = "https://query1.finance.yahoo.com"

INDICES = [("^N225", "日経平均"), ("1306.T", "TOPIX(ETF)"), ("^GSPC", "S&P500"),
           ("^IXIC", "ナスダック"), ("^DJI", "ダウ"), ("JPY=X", "ドル円"),
           ("^VIX", "VIX(不安の指数)"), ("^TNX", "米10年金利")]

# 小さすぎる会社は少しの売買で大きく動くので、時価総額と出来高で足切りする。
# big: 大型株の時価総額 / turnover: 「話題」に入れる最低の売買代金
MARKETS = {
    "jp": {"cap": 1e10, "vol": 1e5, "big": 1e12, "turnover": 2e9, "exchanges": {"JPX"}},
    "us": {"cap": 2e9, "vol": 5e5, "big": 1e11, "turnover": 1e8,
           "exchanges": {"NMS", "NGM", "NCM", "NYQ", "ASE", "BTS"}},
}

# 東証の値幅制限 (基準値段がこの値未満, 制限値幅)
JP_LIMITS = [(100, 30), (200, 50), (500, 80), (700, 100), (1000, 150), (1500, 300),
             (2000, 400), (3000, 500), (5000, 700), (7000, 1000), (10000, 1500),
             (15000, 3000), (20000, 4000), (30000, 5000), (50000, 7000),
             (70000, 10000), (100000, 15000), (150000, 30000), (200000, 40000),
             (300000, 50000), (500000, 70000), (700000, 100000), (1000000, 150000)]


# names.tsv に古い社名のまま入っているもの
RENAMED = {"4004.T": "レゾナック・ホールディングス", "MSTR": "ストラテジー"}


def load_names():
    names = {}
    for line in (HERE / "names.tsv").read_text(encoding="utf-8-sig").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            name = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", parts[1])).strip()
            names[parts[0]] = (RENAMED.get(parts[0], name), parts[3] if len(parts) > 3 else "")
    return names


NAMES = load_names()


class Yahoo:
    def __init__(self):
        self.lock = threading.Lock()
        self.crumb = None
        self._new_session()

    def _new_session(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.opener.addheaders = [("User-Agent", UA)]
        self.crumb = None

    def _login(self):
        try:
            self.opener.open("https://fc.yahoo.com", timeout=15).close()
        except urllib.error.HTTPError:
            pass  # 404 が返るのがふつう。クッキーだけもらう。
        with self.opener.open(YAHOO + "/v1/test/getcrumb", timeout=15) as r:
            self.crumb = r.read().decode().strip()

    def get(self, path, params, body=None):
        with self.lock:
            for attempt in range(3):
                try:
                    if not self.crumb:
                        self._login()
                    query = {**params, "lang": "ja-JP", "region": "JP", "crumb": self.crumb}
                    req = urllib.request.Request(
                        f"{YAHOO}{path}?{urllib.parse.urlencode(query)}",
                        data=json.dumps(body).encode() if body else None,
                        headers={"Content-Type": "application/json"} if body else {})
                    with self.opener.open(req, timeout=25) as r:
                        return json.load(r)
                except (OSError, ValueError):
                    if attempt == 2:
                        raise
                    self._new_session()
                    time.sleep(2 * (attempt + 1))

    def quotes(self, symbols):
        out = {}
        for i in range(0, len(symbols), 50):
            data = self.get("/v7/finance/quote", {"symbols": ",".join(symbols[i:i + 50])})
            for q in data["quoteResponse"]["result"]:
                out[q["symbol"]] = q
        return out

    def universe(self, region, cap=None, vol=None):
        m = MARKETS[region]
        cap = m["cap"] if cap is None else cap
        vol = m["vol"] if vol is None else vol
        rows, offset = {}, 0
        while True:
            body = {"offset": offset, "size": 250, "sortField": "intradaymarketcap",
                    "sortType": "DESC", "quoteType": "EQUITY", "userId": "", "userIdType": "guid",
                    "query": {"operator": "AND", "operands": [
                        {"operator": "eq", "operands": ["region", region]},
                        {"operator": "gt", "operands": ["intradaymarketcap", cap]},
                        {"operator": "gt", "operands": ["dayvolume", vol]}]}}
            res = self.get("/v1/finance/screener", {}, body)["finance"]["result"][0]
            for q in res["quotes"]:
                if q.get("exchange") in m["exchanges"]:
                    rows[q["symbol"]] = q
            offset += 250
            if not res["quotes"] or offset >= min(res["total"], 5000):
                return list(rows.values())
            time.sleep(0.3)

    def trending(self):
        res = self.get("/v1/finance/trending/US", {"count": 25})["finance"]["result"]
        return [q["symbol"] for q in res[0]["quotes"]] if res else []

    def search(self, text):
        res = self.get("/v1/finance/search", {"q": text, "quotesCount": 12, "newsCount": 0})
        return [q for q in res.get("quotes", [])
                if q.get("quoteType") in ("EQUITY", "ETF", "INDEX", "CURRENCY")]


yahoo = Yahoo()


def trade_date(q):
    t = q.get("regularMarketTime")
    if not t:
        return None
    offset = timedelta(milliseconds=q.get("gmtOffSetMilliseconds", 0))
    return (datetime.fromtimestamp(t, timezone.utc) + offset).strftime("%Y-%m-%d")


def over_limit(q):
    """東証で、1日に動ける幅を大きくこえている = 分割などによるデータのずれが疑わしい。
    ストップ高・安が続くと幅は4倍まで広がるので、そこまでは本物の値動きとして扱う。"""
    prev, change = q.get("regularMarketPreviousClose"), q.get("regularMarketChange")
    if not str(q.get("symbol", "")).endswith(".T") or not prev or change is None:
        return False
    width = next((w for top, w in JP_LIMITS if prev < top), None)
    return width is not None and abs(change) > width * 4.001


def display_name(q):
    sym = q["symbol"]
    if sym in NAMES:
        return NAMES[sym][0]
    name = q.get("longName") or q.get("shortName") or sym
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", name)).strip()


def item(q, name=None):
    price = q.get("regularMarketPrice")
    vol, avg = q.get("regularMarketVolume"), q.get("averageDailyVolume3Month")
    hi, lo = q.get("fiftyTwoWeekHigh"), q.get("fiftyTwoWeekLow")
    high, low = q.get("regularMarketDayHigh"), q.get("regularMarketDayLow")
    return {"sym": q["symbol"], "name": name or display_name(q), "price": price,
            "cur": q.get("currency"), "chg": q.get("regularMarketChange"),
            "pct": q.get("regularMarketChangePercent"),
            "ratio": round(vol / avg, 1) if vol and avg else None,
            "high52": bool(hi and high and high >= hi),
            "low52": bool(lo and low and low <= lo),
            "suspect": over_limit(q), "date": trade_date(q), "news": []}


news_lock, news_at = threading.Lock(), [0.0]


def google_news(url):
    """続けて聞くと断られるので、間をあけて聞き、断られたら待って聞きなおす。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in range(3):
        with news_lock:
            time.sleep(max(0, news_at[0] + 0.4 - time.time()))
            news_at[0] = time.time()
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read()
        except OSError as e:
            print("Googleニュース:", getattr(e, "code", type(e).__name__))
            if attempt == 2:
                raise
            time.sleep(8 * (attempt + 1))


def fetch_news(query, lang="ja", limit=30):
    loc = {"hl": "ja", "gl": "JP", "ceid": "JP:ja"} if lang == "ja" else \
          {"hl": "en-US", "gl": "US", "ceid": "US:en"}
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": query, **loc})
    root = ET.fromstring(google_news(url))
    out = []
    for it in root.iter("item"):
        title, link = it.findtext("title") or "", it.findtext("link") or ""
        source = it.findtext("source") or ""
        if source and title.endswith(" - " + source):
            title = title[:-len(source) - 3]
        if not link.startswith("https://"):
            continue
        try:
            when = parsedate_to_datetime(it.findtext("pubDate")).astimezone().isoformat()
        except (TypeError, ValueError):
            when = ""
        out.append({"title": title.strip(), "url": link, "source": source, "time": when})
    out.sort(key=lambda n: n["time"], reverse=True)
    return out[:limit]


def short_name(name):
    name = re.sub(r"^The ", "", name)
    name = re.sub(r"[,.]?\s+(Inc|Incorporated|Corp|Corporation|Company|Co|Ltd|Limited|PLC|plc|"
                  r"N\.V|S\.A|Holdings?|Group|Class [A-C]|Common Stock)\b.*$", "", name)
    return name.strip(" ,.")


# 記事ではなく、株価ページや掲示板などの見出し
NOT_NEWS = re.compile(r"株価・株式情報|投資信託情報|掲示板|業績・財務|リアルタイム|今の株価の理由は|"
                      r"公式サイト|為替レート|^画像|【アナリスト予想】|株価予想|おすすめ\d*選|指数情報|米国株ランキング|株主優待など|"
                      r"Options? Chain|\b(put|call) \(|Stock Histor|Share Price, News|Stock Price,|Stock forecasts")
STOCK_WORDS = re.compile(
    r"株|決算|増益|減益|最高益|業績|配当|増配|減配|上場|急騰|急落|高値|安値|反発|反落|続伸|続落|"
    r"赤字|黒字|買収|提携|TOB|受注|出資|レーティング|目標|思惑|非公開化|IPO|漏えい|不正|訴訟|"
    r"\b(stocks?|shares?|earnings|revenue|profit|surges?|soars?|jumps?|falls?|drops?|plunges?|"
    r"deal|acqui\w+|upgrade\w*|downgrade\w*|guidance)\b", re.I)
KANA = "ァ-ヶー・"


def title_key(title):
    return re.sub(r"\W", "", title)[:18]


def name_pattern(name, flags=re.I):
    """「ランド」が「ニュージーランド」に当たらないように、前後の文字も見る。"""
    pattern = re.escape(name)
    for edge, look in ((name[0], "(?<!{})"), (name[-1], "(?!{})")):
        cls = "[A-Za-z0-9]" if edge.isascii() else f"[{KANA}]" if re.match(f"[{KANA}]", edge) else None
        if cls:
            pattern = look.format(cls) + pattern if "<" in look else pattern + look.format(cls)
    return re.compile(pattern, flags)


def news_for(it):
    """銘柄の名前と株に関係する言葉が、見出しに入っているニュースだけを返す。"""
    jp = it["sym"].endswith(".T")
    name = it["name"] if jp else short_name(it["name"])
    name = re.sub(r"\s*\(.*?\)", "", name)
    name = re.sub(r"(・)?(ホールディングス|グループ)$", "", name) or name
    if len(name) < 2:
        return []
    tries = [("ja", f'"{name}" 株 when:4d')]
    if not jp:
        tries.append(("en", f'"{name}" stock when:4d' if name.isascii()
                      else f'"{it["sym"]}" stock when:4d'))
    for lang, query in tries:
        target = name if lang == "ja" or name.isascii() else it["sym"]
        if len(target) < 2:
            continue
        pattern, hits, seen = name_pattern(target, re.I if target is name else 0), [], set()
        for n in fetch_news(query, lang):
            title = unicodedata.normalize("NFKC", n["title"])
            rest = pattern.sub("", title)
            if (pattern.search(title) and STOCK_WORDS.search(rest) and not NOT_NEWS.search(title)
                    and title_key(title) not in seen):
                seen.add(title_key(title))
                hits.append(n)
        if hits:
            return hits[:2]
    return []


def market_section(region, rows=None):
    m = MARKETS[region]
    rows = [q for q in (yahoo.universe(region) if rows is None else rows)
            if q.get("regularMarketChangePercent") is not None and trade_date(q)
            and (q.get("marketCap") or 0) > m["cap"] and (q.get("regularMarketVolume") or 0) > m["vol"]]
    if not rows:
        raise RuntimeError("銘柄が1件も取れなかった")
    day = max(trade_date(q) for q in rows)
    rows = [q for q in rows if trade_date(q) == day]
    pct = lambda q: q["regularMarketChangePercent"]
    ranked = sorted(rows, key=pct, reverse=True)

    def surge(q):
        return (q.get("regularMarketVolume") or 0) / (q.get("averageDailyVolume3Month") or 1e18)

    busy = [q for q in rows if surge(q) >= 2.5 and
            q["regularMarketVolume"] * q["regularMarketPrice"] >= m["turnover"]]
    big = [q for q in rows if (q.get("marketCap") or 0) >= m["big"] and abs(pct(q)) >= 2]
    return {"date": day, "total": len(rows),
            "up_count": sum(pct(q) > 0 for q in rows), "down_count": sum(pct(q) < 0 for q in rows),
            "up": [item(q) for q in ranked[:10] if pct(q) > 0],
            "down": [item(q) for q in ranked[::-1][:10] if pct(q) < 0],
            "hot": [item(q) for q in sorted(busy, key=surge, reverse=True)[:10]],
            "big": [item(q) for q in sorted(big, key=lambda q: abs(pct(q)), reverse=True)[:10]]}


def watch_items(watch):
    quotes = yahoo.quotes([w["sym"] for w in watch]) if watch else {}
    out = []
    for w in watch:
        q = quotes.get(w["sym"])
        if not q:
            out.append({"sym": w["sym"], "name": w["name"], "price": None, "pct": None, "news": []})
            continue
        it = item(q, w["name"])
        ts = q.get("earningsTimestampStart") or 0
        days = (datetime.fromtimestamp(ts).date() - datetime.now().date()).days if ts else -1
        if 0 <= days <= 7:
            it["earnings"] = {"date": datetime.fromtimestamp(ts).strftime("%Y-%m-%d"),
                              "estimate": bool(q.get("isEarningsDateEstimate"))}
        out.append(it)
    return out


def points(rep):
    """数字から機械的に拾う「今日の気になること」。"""
    out = []
    def move(p):
        return f"{abs(p):.1f}%{'上がった' if p > 0 else '下がった'}"
    for i in rep["indices"]:
        p = i.get("pct")
        if p is None:
            continue
        if i["sym"] == "^VIX":
            if i["price"] >= 25:
                out.append(f"VIXが{i['price']:.1f}。市場の不安が強め")
        elif abs(p) >= (0.8 if i["sym"] == "JPY=X" else 3 if i["sym"] == "^TNX" else 1.2):
            out.append(f"{i['name']}が{move(p)}")
    for w in rep["watch"]:
        if w.get("pct") is not None and not w["sym"].startswith("^") and w["sym"] != "JPY=X":
            if abs(w["pct"]) >= 3:
                out.append(f"お気に入りの{w['name']}が{move(w['pct'])}")
            if w.get("high52"):
                out.append(f"お気に入りの{w['name']}が1年の高値を更新")
            if w.get("low52"):
                out.append(f"お気に入りの{w['name']}が1年の安値を更新")
        if w.get("earnings"):
            e = w["earnings"]
            d = datetime.strptime(e["date"], "%Y-%m-%d")
            out.append(f"{w['name']}の決算が{d.month}/{d.day}{'ごろ(予想)' if e['estimate'] else ''}")
    for key, label in (("jp", "日本"), ("us", "アメリカ")):
        s = rep["markets"].get(key)
        if not s:
            continue
        for group, word in (("up", "上がった"), ("down", "下がった")):
            top = [i for i in s[group] if not i["suspect"]][:2]
            if top:
                out.append(f"{label}株で大きく{word}のは" +
                           "、".join(f"{i['name']}({i['pct']:+.1f}%)" for i in top))
        share = s["up_count"] / s["total"]
        if share >= 0.7 or share <= 0.3:
            word = "上がった" if share >= 0.7 else "下がった"
            n = s["up_count"] if share >= 0.7 else s["down_count"]
            out.append(f"{label}株は{s['total']}銘柄のうち{n}銘柄が{word}")
        for i in [i for i in s["big"] if abs(i["pct"]) >= 4 and not i["suspect"]][:3]:
            out.append(f"大型株の{i['name']}が{move(i['pct'])}")
    return out[:16]


def build_report(watch, everything=None):
    """everything に dict を渡すと、小さい会社もふくめた全銘柄の株価をそこに入れる。"""
    rep = {"created": datetime.now().astimezone().isoformat(timespec="seconds"),
           "indices": [], "watch": [], "markets": {}, "trending": [], "headlines": [], "errors": []}

    def step(label, fn):
        try:
            fn()
        except Exception as e:  # 1か所だめでも、取れたぶんは出す
            rep["errors"].append(f"{label}が取れなかった ({type(e).__name__})")

    def indices():
        qs = yahoo.quotes([s for s, _ in INDICES])
        rep["indices"] = [item(qs[s], n) for s, n in INDICES if s in qs]

    def trending():
        syms = [s for s in yahoo.trending() if re.fullmatch(r"[A-Z][A-Z.\-]{0,6}", s)]
        qs = yahoo.quotes(syms) if syms else {}
        rep["trending"] = [item(qs[s]) for s in syms
                           if s in qs and qs[s].get("quoteType") == "EQUITY"
                           and qs[s].get("regularMarketChangePercent") is not None][:10]

    def headlines():
        seen = set()
        for query in ("日本株 OR 東証 OR 日経平均 when:1d", "米国株 OR NY株 OR ナスダック when:1d"):
            count = 0
            for n in fetch_news(query, limit=100):
                key = title_key(n["title"])
                if key in seen or count >= 8 or NOT_NEWS.search(n["title"]):
                    continue
                seen.add(key)
                rep["headlines"].append(n)
                count += 1
        rep["headlines"].sort(key=lambda n: n["time"], reverse=True)

    step("指数", indices)
    step("お気に入り", lambda: rep.update(watch=watch_items(watch)))
    for key, label in (("jp", "日本株"), ("us", "アメリカ株")):
        def market(key=key):
            rows = None
            if everything is not None:
                rows = yahoo.universe(key, {"jp": 1e8, "us": 3e8}[key], 0)
                everything.update({q["symbol"]: q for q in rows})
            rep["markets"][key] = market_section(key, rows)
        step(label, market)
    step("アメリカの注目銘柄", trending)
    step("ニュース", headlines)
    rep["points"] = points(rep)

    # 銘柄ごとのニュース。同じ銘柄は1回だけ調べる。
    targets = [w for w in rep["watch"] if not re.search(r"[\^=]", w["sym"])]
    for s in rep["markets"].values():
        targets += s["up"][:6] + s["down"][:6] + s["hot"][:6] + s["big"][:6]
    targets += rep["trending"][:6]
    wanted = {it["sym"]: it for it in targets}
    failed = []

    def lookup(it):
        if len(failed) >= 5:  # 止められているようなら、しつこく聞かない
            return []
        try:
            return news_for(it)
        except Exception:
            failed.append(it["sym"])
            return []

    with ThreadPoolExecutor(4) as pool:
        found = dict(zip(wanted, pool.map(lookup, wanted.values())))
    groups = [rep["watch"], rep["trending"]]
    for s in rep["markets"].values():
        groups += [s["up"], s["down"], s["hot"], s["big"]]
    for it in (it for g in groups for it in g):
        it["news"] = found.get(it["sym"], [])
    if failed:
        rep["errors"].append("銘柄のニュースが一部取れなかった")
    return rep
