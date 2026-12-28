# 株価まとめ

毎朝7時に、日本株とアメリカ株の急騰・急落・売買の急増・大型株の動き・話題のニュースをまとめるアプリ。

- PC: http://localhost:8767
- スマホ・Mac: Tailscale をオンにして `http://PCのTailscaleアドレス:8767`(このPCと Tailscale 以外からは開けない)

## 使う

- `start.ps1` で起動、`stop.ps1` で停止、`autostart.ps1` で自動起動の登録(`-Remove` で解除)
- PC が7時に寝ていたら、次に起きたときに作る
- 時刻を変えるときは `config.json` に `{"time": "07:00", "port": 8767}` と書いて、stop → start

## しくみ

- `collect.py`: Yahoo Finance(非公式の口)と Google ニュース RSS から集める。日本株は時価総額100億円以上、
  アメリカ株は20億ドル以上が対象(`MARKETS` で変えられる)
- `kabu.py`: 画面と毎朝の自動更新。Python は親フォルダの `.venv` を使う
- `data/`: お気に入り(`watch.json`)、日ごとのまとめ(`reports/`)、ログ(`app.log`)
- `names.tsv`: 日本語の会社名(株価ウィジェットからコピー)

無料のデータなので、遅れや間違いがあったり、急に取れなくなったりすることがある。

## ネット版(PC がオフでも見れる)

GitHub Actions が毎朝 6:37 ごろ(日本時間)に `cloud_build.py` を動かして、GitHub Pages に置く。

- まとめは合言葉で暗号化して `docs/d/` に置く。合言葉はリポジトリの Secret `KABU_PASSPHRASE`(16文字以上)にだけ入れる
- お気に入りはネットに上げず、見ている端末の中にだけ保存する(PC版や、ほかの端末とは共有しない)
- 画面は PC 版と同じ `static/index.html` に `web/cloud.js` を足したもの
- 手で更新するとき: GitHub の Actions →「毎朝のまとめ」→ Run workflow
- 合言葉を変えると、前の日のまとめは消えて作りなおしになる

## TOB・買収などの発表

`events.py` が、会社の公式発表(適時開示)の一覧とアメリカの買収ニュースから、TOB・経営統合・上方修正・増配・自社株買い・株式分割を拾う。
TOBは発表のPDFから買付価格を読んで、今の株価とくらべる。読みまちがいもあるので、必ず元の発表を確認すること。

- 平日の 8:07〜20:07 に、1時間ごとに確認する(GitHubの混みぐあいで遅れることがある)
- 新しいTOB・経営統合は [ntfy](https://ntfy.sh/) に通知を送る。宛先の名前は合言葉から作り、ページの「スマホに通知する」に出る
- 適時開示の一覧は [TDnet非公式API](https://webapi.yanoshin.jp/tdnet/) を使う
