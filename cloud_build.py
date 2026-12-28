"""ネット版を作る: まとめを合言葉で暗号化して docs/ に書き出す(GitHub Actions が毎朝動かす)。

合言葉は環境変数 KABU_PASSPHRASE から読む。ファイルやログには書かない。
"""
import base64
import gzip
import hashlib
import hmac
import json
import os
import shutil
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import collect
import events

HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get("KABU_OUT", HERE / "docs"))
ITERATIONS = 600_000
KEEP_DAYS = 60
MIN_LENGTH = 16  # 暗号文は誰でもダウンロードできるので、短い合言葉は許さない


def b64(raw):
    return base64.b64encode(raw).decode()


def seal(key, data):
    iv = os.urandom(12)
    plain = gzip.compress(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
    return {"iv": b64(iv), "data": b64(AESGCM(key).encrypt(iv, plain, None))}


def unseal(key, box):
    plain = AESGCM(key).decrypt(base64.b64decode(box["iv"]), base64.b64decode(box["data"]), None)
    return json.loads(gzip.decompress(plain))


def write(path, data):
    path.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8", newline="\n")


def derive(phrase, salt):
    return hashlib.pbkdf2_hmac("sha256", phrase.encode(), salt, ITERATIONS)


def build_site():
    shutil.copy(HERE / "static" / "icon.png", OUT)
    shutil.copy(HERE / "static" / "manifest.json", OUT)
    shutil.copy(HERE / "web" / "cloud.js", OUT)
    html = (HERE / "static" / "index.html").read_text(encoding="utf-8")
    head = ('<meta http-equiv="Content-Security-Policy" content="default-src \'self\'; '
            'style-src \'self\' \'unsafe-inline\'; script-src \'self\' \'unsafe-inline\'">\n'
            '<meta name="robots" content="noindex"><meta name="referrer" content="no-referrer">\n'
            '<style>.locked section,.locked footer,.locked select{display:none}</style>\n'
            '<script src="cloud.js"></script>')
    assert "<!--CLOUD-->" in html
    (OUT / "index.html").write_text(html.replace("<!--CLOUD-->", head), encoding="utf-8", newline="\n")


def build_events(data, key):
    """TOBなどの発表。新しく見つけたものは KABU_NEW のファイルに書き、公開したあとに通知する。"""
    path = data / "events.json"
    old = unseal(key, json.loads(path.read_text(encoding="utf-8"))) if path.exists() else None
    result, fresh = events.update(old)
    # 通知の宛先。合言葉を知らない人には当てられない名前にする
    result["topic"] = "kabu-" + hmac.new(key, b"ntfy-topic", "sha256").hexdigest()[:32]
    write(path, seal(key, result))
    if os.environ.get("KABU_NEW"):
        Path(os.environ["KABU_NEW"]).write_text(
            json.dumps({"topic": result["topic"], "events": fresh}), encoding="utf-8")
    print(f"発表: {len(result['items'])}件 新しい通知: {len(fresh)}件 エラー: {result['errors']}")


def main():
    phrase = unicodedata.normalize("NFKC", os.environ.get("KABU_PASSPHRASE", "")).strip()
    if len(phrase) < MIN_LENGTH:
        sys.exit(f"KABU_PASSPHRASE に {MIN_LENGTH} 文字以上の合言葉を設定してね")
    data = OUT / "d"
    data.mkdir(parents=True, exist_ok=True)
    build_site()

    today = f"{datetime.now():%Y-%m-%d}"
    index, key = None, None
    if (data / "index.json").exists():
        index = json.loads((data / "index.json").read_text(encoding="utf-8"))
        key = derive(phrase, base64.b64decode(index["salt"]))
        try:
            unseal(key, index["check"])
        except InvalidTag:
            print("合言葉が変わったので、前のまとめを消して作りなおす")
            for p in data.glob("*.json"):
                p.unlink()
            index = None
    if index is None:
        salt = os.urandom(16)
        key = derive(phrase, salt)
        index = {"salt": b64(salt), "iterations": ITERATIONS, "check": seal(key, "ok"), "dates": []}
    build_events(data, key)
    if os.environ.get("KABU_MODE") == "events" and index["dates"]:
        return
    if os.environ.get("KABU_SKIP_IF_DONE") == "1" and today in index["dates"]:
        print("今日のまとめはもうある")
        return

    everything = {}
    rep = collect.build_report([], everything)
    print("エラー:", rep["errors"])
    if set(rep["markets"]) != {"jp", "us"}:
        sys.exit("株価が取れなかったので、前のまとめを残す")
    quotes = {}
    for sym, q in everything.items():
        it = collect.item(q)
        del it["news"]
        it["alias"] = " ".join(filter(None, (q.get("shortName"), collect.NAMES.get(sym, ("", ""))[1])))
        quotes[sym] = {k: v for k, v in it.items() if v not in (None, False, "")}
    write(data / f"{today}.json", seal(key, rep))
    write(data / "all.json", seal(key, quotes))
    dates = sorted({today, *index["dates"]}, reverse=True)
    for old in dates[KEEP_DAYS:]:
        (data / f"{old}.json").unlink(missing_ok=True)
    index.update(dates=dates[:KEEP_DAYS], updated=rep["created"])
    write(data / "index.json", index)
    print(f"{today}: {len(quotes)}銘柄")


if __name__ == "__main__":
    if sys.argv[1:] == ["notify"]:
        new = json.loads(Path(os.environ["KABU_NEW"]).read_text(encoding="utf-8"))
        events.notify(new["topic"], new["events"])
    else:
        main()
