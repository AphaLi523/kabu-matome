// ネット版: 暗号化されたまとめを、合言葉でこの端末の中だけで開く。お気に入りも端末の中にだけ保存する。
(() => {
  const KEY = 'kabu.key', WATCH = 'kabu.watch';
  const SYMBOL = /^[A-Z0-9^][A-Z0-9.\-=^]{0,14}$/;
  const b64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
  const get = async path => {
    let r;
    try { r = await fetch(`${path}?t=${Math.floor(Date.now() / 60000)}`); }
    catch { throw Error('ネットにつながらなかったよ。電波を確認してね。'); }
    if (!r.ok) throw Error('まとめがまだないか、読みこめなかったよ。');
    return r.json();
  };
  const importKey = raw => crypto.subtle.importKey('raw', raw, 'AES-GCM', false, ['decrypt']);
  async function open(key, box) {
    const plain = await crypto.subtle.decrypt({name: 'AES-GCM', iv: b64(box.iv)}, key, b64(box.data));
    const stream = new Blob([plain]).stream().pipeThrough(new DecompressionStream('gzip'));
    return new Response(stream).json();
  }
  async function derive(phrase, index) {
    const base = await crypto.subtle.importKey('raw', new TextEncoder().encode(phrase.normalize('NFKC').trim()),
      'PBKDF2', false, ['deriveBits']);
    return new Uint8Array(await crypto.subtle.deriveBits(
      {name: 'PBKDF2', hash: 'SHA-256', salt: b64(index.salt), iterations: index.iterations}, base, 256));
  }
  function ask(index) {
    return new Promise(done => {
      const form = document.createElement('form');
      form.className = 'card';
      const label = document.createElement('label');
      label.textContent = '合言葉を入れてね(この端末では1回だけ)';
      const input = document.createElement('input');
      Object.assign(input, {type: 'password', autocomplete: 'current-password', required: true});
      input.style.cssText = 'display:block;width:100%;margin:8px 0';
      const button = document.createElement('button');
      button.textContent = '開く';
      const note = document.createElement('p');
      note.className = 'msg'; note.setAttribute('role', 'alert'); note.style.margin = '8px 0 0';
      label.append(input); form.append(label, button, note);
      document.querySelector('header').after(form);
      document.body.classList.add('locked');
      form.onsubmit = async e => {
        e.preventDefault();
        button.disabled = true; note.textContent = '';
        try {
          const raw = await derive(input.value, index);
          const key = await importKey(raw);
          await open(key, index.check);
          localStorage.setItem(KEY, JSON.stringify({salt: index.salt, key: btoa(String.fromCharCode(...raw))}));
          form.remove(); document.body.classList.remove('locked');
          done(key);
        } catch { note.textContent = '合言葉がちがうみたい。もう一回入れてね。'; button.disabled = false; }
      };
    });
  }
  let index, indexAt = 0, unlocking, all, allFor;
  async function ready() {
    if (!index || Date.now() - indexAt > 60000) { index = await get('d/index.json'); indexAt = Date.now(); }
    unlocking ??= (async () => {
      try {
        const saved = JSON.parse(localStorage.getItem(KEY));
        if (saved?.salt === index.salt) {
          const key = await importKey(b64(saved.key));
          await open(key, index.check);
          return key;
        }
      } catch { /* 合言葉が変わったときは入れなおし */ }
      return ask(index);
    })();
    return unlocking;
  }
  async function quotes() {
    const key = await ready();
    if (allFor !== index.updated) { all = await open(key, await get('d/all.json')); allFor = index.updated; }
    return all;
  }
  const watch = () => { try { return JSON.parse(localStorage.getItem(WATCH)) || []; } catch { return []; } };
  const watchItems = async () => {
    const q = await quotes();
    return watch().map(w => ({...(q[w.sym] || {price: null, pct: null}), ...w}));
  };
  window.cloudApi = async (url, body) => {
    const u = new URL(url, 'https://x.invalid');
    if (u.pathname === '/api/report') {
      const key = await ready();
      const dates = index.dates, date = u.searchParams.get('date') || dates[0];
      const report = await open(key, await get(`d/${date}.json`));
      if (date === dates[0]) {
        const mine = (await watchItems()).filter(w => Math.abs(w.pct) >= 3)
          .map(w => `お気に入りの${w.name}が${Math.abs(w.pct).toFixed(1)}%${w.pct > 0 ? '上がった' : '下がった'}`);
        report.points = mine.concat(report.points);
        if (Date.now() - new Date(report.created) > 30 * 3600e3) report.errors.push('毎朝の更新が止まってるかも');
      }
      return {date, dates, report, time: '7:00ごろ', building: false, error: null};
    }
    if (u.pathname === '/api/events') {
      const key = await ready();
      return open(key, await get('d/events.json'));
    }
    if (u.pathname === '/api/watch') {
      if (body) {
        const list = watch().filter(w => w.sym !== body.sym);
        if (body.action === 'add' && SYMBOL.test(body.sym)) {
          if (list.length >= 50) throw Error('お気に入りは50個まで');
          list.push({sym: body.sym, name: body.name});
        }
        localStorage.setItem(WATCH, JSON.stringify(list));
        return {ok: true};
      }
      return {items: await watchItems()};
    }
    if (u.pathname === '/api/search') {
      const norm = s => s.normalize('NFKC').toLowerCase();
      const t = norm(u.searchParams.get('q')), hits = [];
      for (const i of Object.values(await quotes())) {
        const name = norm(i.name), sym = i.sym.toLowerCase();
        const rank = sym === t || sym === t + '.t' ? 0 : name.startsWith(t) ? 1 : sym.startsWith(t) ? 2
          : name.includes(t) ? 3 : norm(i.alias || '').includes(t) ? 4 : 9;
        if (rank < 9) hits.push([rank, name.length, i]);
      }
      hits.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
      return {items: hits.slice(0, 12).map(([, , i]) => ({sym: i.sym, name: i.name}))};
    }
    throw Error('使えない機能だよ');
  };
})();
