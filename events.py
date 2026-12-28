"""TOB・買収・上方修正など、株価が大きく動きやすい発表を集める。

日本株は会社の公式発表(適時開示)の一覧、アメリカ株は Google ニュースの見出しから拾う。
"""
import io
import json
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import collect

JST = timezone(timedelta(hours=9))
LIST_URL = "https://webapi.yanoshin.jp/webapi/tdnet/list/{}-{}.json?limit=10000"
KEEP_DAYS = 30
FIRST_DAYS = 14  # はじめの1回だけさかのぼる日数
LOOK_DAYS = 4    # ふだん見なおす日数(動かなかった日があっても拾えるように)

OFFER = re.compile(r"公開買付|MBO|TOB")
# もう終わった話、書類の直し、買い手や親会社の会計の話など、新しい材料ではないもの
OFFER_SKIP = re.compile(r"結果|終了|完了|決済|訂正|準ずる行為|特別利益|応募契約|係る契約|経過|状況|届出書|補足|"
                        r"届出")
FOLLOW_UP = re.compile(r"訂正|経過|補足|数値データ|完了|終了|結果|状況|中止")


def norm(text):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text or "")).strip()


def classify(title):
    """見出しから (種類, 段階) を返す。関係なければ None。"""
    if OFFER.search(title) and not re.search(r"自己株式|持分法", title):
        if re.search(r"中止|撤回|不成立", title):
            return "tob", "中止・撤回"
        if re.search(r"条件等?の変更", title):
            return "tob", "条件の変更"
        if OFFER_SKIP.search(title):
            return None
        if re.search(r"一部変更|の変更|\(変更\)", title):
            return "tob", "変更"
        if "検討" in title or "提案" in title:
            return "tob", "検討中"
        return "tob", "開始の予定" if "予定" in title else "発表"
    if FOLLOW_UP.search(title):
        return None
    if re.search(r"経営統合|完全子会社化の提案", title):
        return "merge", "発表"
    if re.search(r"上方修正|増配|復配|特別配当|記念配当|初配当", title) and "下方修正" not in title:
        return "up", "上方修正" if "上方修正" in title else "増配など"
    if re.search(r"自己株式の?(公開買付|取得|市場買付|立会外)", title) and "処分" not in title:
        return "buyback", "発表"
    if re.search(r"株式分割", title) and "分割後" not in title and "に係る" not in title:
        return "split", "発表"
    return None


def bare(name):
    return re.sub(r"株式会社|\(株\)|^[GRPE]-|\s", "", name)


def title_target(title):
    """「AによるB株式会社株式(証券コード:1234)に対する公開買付け」の B。"""
    text = re.split(r"に対する|に関する", title)[0].split("による")[-1]
    text = re.sub(r"\(証券コード.*$|^\(.*?\)|[「」]", "", text)
    text = bare(re.sub(r"(の?(普通)?株(式|券等?)|投資口)(\(証券.*)?$", "", text.strip()))
    return "" if "当社" in text else text


def target_code(title, own_code, own_name, codes):
    """買われる側の証券コード。買い手の会社が出した発表では、見出しの中にある。"""
    m = re.search(r"証券コード[::\s]*([0-9][0-9A-Z]{3})", title)
    if m:
        return m.group(1)
    if re.search(r"当社(の)?(株|普通株|投資口|に対する)|MBO|賛同|意見表明", title):
        return own_code
    target = title_target(title)
    # 投資法人(REIT)は、買われる側が自分の正式名で出すことがある
    if target and (bare(own_name) in target or own_name.startswith("R-") and target.endswith("投資法人")):
        return own_code
    return codes.get(target)


YEN = r"([\d,]{2,12})円"
UNIT = r"1(?:株|口)(?:につき|当たり|あたり)[、,:]?(?:金)?"


def offer_price(text, changed=False):
    """PDFの文章から、1株(口)あたりの買付価格を読む。読めなければ None。"""
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
    main = r"買付け?等の価格[^円]{0,20}?" + UNIT + YEN
    # 大株主からの自己株式の取得には、別の(安い)価格がついているので除く
    tries = [main, UNIT + YEN + r"(?!。以下「本自己株式)"]
    if changed:
        # 値上げの「提案」もよく書いてあるので、決まった変更だけを見る。
        # 前の値上げの話も出てくる。TOBの変更は値上げなので、いちばん高いものが今の価格。
        tries = [r"価格(?:を|は)[^。\d]{0,12}(?:1(?:株|口)(?:につき|当たり|あたり)、?)?(?:金)?[\d,]+円から(?:金)?" + YEN + "に変更",
                 r"買付価格の引き?上げ\([\d,]+円[→➡⇒]" + YEN,
                 main]
    for pattern in tries:
        found = re.findall(pattern, text)
        if found:
            values = [float(v.replace(",", "")) for v in found]
            return max(values) if changed else values[0]
    return None


def read_pdf(url):
    from pypdf import PdfReader
    if not url.startswith("https://www.release.tdnet.info/"):
        return ""
    req = urllib.request.Request(url, headers={"User-Agent": collect.UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read(15_000_000)
    pages = PdfReader(io.BytesIO(raw)).pages
    return "".join(pages[i].extract_text() or "" for i in range(min(6, len(pages))))


def disclosures(days):
    now = datetime.now(JST)
    url = LIST_URL.format(f"{now - timedelta(days=days):%Y%m%d}", f"{now:%Y%m%d}")
    req = urllib.request.Request(url, headers={"User-Agent": "kabu-matome"})
    with urllib.request.urlopen(req, timeout=60) as r:
        items = json.load(r)["items"]
    return [i.get("Tdnet", i) for i in items]


def japan(rows, old, get_pdf=read_pdf):
    """新しい発表だけを返す。old は前に見つけた発表。"""
    codes, listed = {}, {}
    for row in rows:
        listed[row["company_code"][:4]] = re.sub(r"^[GRPE]-", "", norm(row["company_name"]))
    listed.update({sym[:-2]: name for sym, (name, _) in collect.NAMES.items() if sym.endswith(".T")})
    for code, name in listed.items():
        codes.setdefault(bare(name), code)
    known = {e["key"] for e in old}
    prices = {e["sym"]: e["offer"] for e in sorted(old, key=lambda e: e["time"]) if e.get("offer")}
    out = {}
    for row in sorted(rows, key=lambda r: (r["pubdate"], r["id"])):
        title = norm(row["title"])
        found = classify(title)
        if not found:
            continue
        kind, stage = found
        own = row["company_code"][:4]
        code = own if kind != "tob" else target_code(title, own, norm(row["company_name"]), codes)
        when = datetime.strptime(row["pubdate"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=JST)
        sym = f"{code}.T" if code else ""
        # 買い手と買われる側が同じ日に出すので、1つにまとめる
        key = f"{kind}:{title if kind == 'merge' else code or title[:40]}:{stage}:{when:%Y-%m-%d}"
        if key in known or key in out:
            continue
        name = listed.get(code) or title_target(title) or code or listed[own]
        ev = {"key": key, "kind": kind, "stage": stage, "sym": sym, "name": name, "title": title,
              "url": re.sub(r"^https://webapi\.yanoshin\.jp/rd\.php\?", "", row["document_url"]),
              "time": when.isoformat(), "region": "jp"}
        if kind == "tob" and stage != "中止・撤回":
            changed = "変更" in stage
            try:
                ev["offer"] = offer_price(get_pdf(ev["url"]), changed)
            except Exception as e:  # 価格が読めなくても、発表そのものは知らせる
                print("PDFが読めなかった:", type(e).__name__)
                ev["offer"] = None
            if changed and ev["offer"]:  # 前より安く読めたら、古い価格の話を拾っている
                ev["offer"] = max(ev["offer"], prices.get(sym, 0))
            if stage == "変更" and (not ev["offer"] or ev["offer"] == prices.get(sym)):
                ev["hidden"] = True  # 日付や書類だけの変更。見せないけど、もう一度は読まない
            if ev["offer"]:
                prices[sym] = ev["offer"]
        out[key] = ev
    return list(out.values())


US_QUERY = ('"to be acquired" OR "agrees to acquire" OR "to acquire" OR "tender offer" OR "take private" '
            '"per share" when:2d')
US_DEAL = re.compile(r"acquir|buyout|take[- ]private|tender offer|go private|merger", re.I)
US_SKIP = re.compile(r"result|extend|expir|complet|investigat|\bLLP\b|law firm|its (own )?shares|of its|buyback|"
                     r"repurchase|\bclass action|shareholder alert|downgrad|upgrad|rating|reject|terminat|"
                     r"vote|convertible|warrants?\b", re.I)


def usa(old, items=None):
    known = {e["key"] for e in old}
    out = {}
    for n in items if items is not None else collect.fetch_news(US_QUERY, "en", 100):
        title = norm(n["title"])
        price = re.search(r"\$\s?(\d{1,4}(?:\.\d+)?)\s*(?:in cash )?(?:per|a|/)[ -]?share", title, re.I)
        if not price or not US_DEAL.search(title) or US_SKIP.search(title):
            continue
        value = float(price.group(1))
        # 同じ買収を何社も記事にするので、1株の値段が同じなら同じ話とみなす
        key = f"tob:us:{value:g}"
        if key in known or key in out:
            continue
        out[key] = {"key": key, "kind": "tob", "stage": "報道", "sym": "", "name": "", "title": title,
                    "url": n["url"], "time": n["time"] or datetime.now(JST).isoformat(),
                    "source": n["source"], "region": "us", "offer": value}
    return list(out.values())


def add_prices(items):
    """買付価格と今の株価をくらべる。"""
    syms = sorted({e["sym"] for e in items if e["kind"] == "tob" and e["sym"]})
    quotes = collect.yahoo.quotes(syms) if syms else {}
    for e in items:
        q = quotes.get(e["sym"])
        if not q or not q.get("regularMarketPrice"):
            continue
        e["price"], e["pricedate"] = q["regularMarketPrice"], collect.trade_date(q)
        e.pop("gap", None)
        if e.get("offer"):
            gap = (e["offer"] / e["price"] - 1) * 100
            if -60 < gap < 200:
                e["gap"] = round(gap, 1)
            else:  # 分割や読みまちがいで、くらべられない数字
                e["offer"] = None


def update(old):
    """前の結果に新しい発表を足す。(結果, 新しく見つけた発表) を返す。"""
    items = list(old["items"]) if old else []
    ready = set(old.get("ready", [])) if old else set()  # 1回は取れたことがある地域
    errors, fresh = [], []
    days = LOOK_DAYS if "jp" in ready else FIRST_DAYS
    for region, label, fn in (("jp", "会社の発表", lambda: japan(disclosures(days), items)),
                              ("us", "アメリカの買収ニュース", lambda: usa(items))):
        try:
            found = fn()
            items += found
            if region in ready:  # はじめて取れたときは古いものばかりなので、知らせない
                fresh += found
            ready.add(region)
        except Exception as e:
            errors.append(f"{label}が取れなかった ({type(e).__name__})")
    limit = datetime.now(JST) - timedelta(days=KEEP_DAYS)
    items = [e for e in items if datetime.fromisoformat(e["time"]) > limit]
    items.sort(key=lambda e: datetime.fromisoformat(e["time"]), reverse=True)
    try:
        add_prices(items)
    except Exception as e:
        errors.append(f"買付価格とくらべる株価が取れなかった ({type(e).__name__})")
    result = {"updated": datetime.now(JST).isoformat(timespec="seconds"), "items": items,
              "errors": errors, "ready": sorted(ready)}
    return result, [e for e in fresh if e["kind"] in ("tob", "merge") and not e.get("hidden")]


def message(e):
    """通知の (題名, 本文)。"""
    label = {"tob": "TOB・買収", "merge": "経営統合"}[e["kind"]]
    lines = [e["title"][:160]]
    if e.get("offer"):
        yen = e["region"] == "jp"
        price = f"{e['offer']:,.0f}円" if yen else f"${e['offer']:,.2f}"
        lines.append(f"買付価格 {price}" + (f" / 株価 {e['price']:,.0f}円 (差 {e['gap']:+.1f}%)"
                                         if yen and e.get("gap") is not None else ""))
    return f"{label} {e['stage']}: {e['name'] or 'アメリカ株'}", "\n".join(lines)


def notify(topic, fresh):
    for e in fresh[:10]:
        title, body = message(e)
        data = {"topic": topic, "title": title, "message": body, "click": e["url"]}
        req = urllib.request.Request("https://ntfy.sh/", data=json.dumps(data).encode(),
                                     headers={"Content-Type": "application/json"})
        for attempt in range(3):
            try:
                urllib.request.urlopen(req, timeout=20).close()
                break
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(5)
