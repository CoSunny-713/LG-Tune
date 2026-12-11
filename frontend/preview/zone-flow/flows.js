// 확인 화면(index.html)의 '동작' 묶음 (12/10 밤, 피그마 새 화면) — 모양(그리기)은 index.html, 동작·데이터는 이 파일.
//
// 맡은 것
//   드로어   피그마 04      홈 '전체보기' · "나의 ZONE 보여줘" → 나의 ZONE 목록 · 편집 · 삭제 · 새 ZONE 만들기 · 추천 ZONE
//   만들기   피그마 04.1~4  말(또는 예시 문장) → POST /api/zones/{id}/tv/make → 편성 미리보기 → 지금 시청하기 → 생성 완료
//   찾기     피그마 상단바  홈 마이크 · "가요무대 찾아 줘" → POST /api/zones/{id}/tv/search → 오늘 편성표에서 찾은 방송
//   AI 맞춤  피그마 07 → 11 → 07.1(12) → 13  My Point 'AI 맞춤 서비스' → 제안 → 이용권 → (광고) → 결과 → 내 폰에 저장
//            결과는 지어내지 않음: 여행 = 담아 둔 곳을 가까운 순서로(…/features/outing), 음식 = 일반 요리법(…/features/recipe)
//   가수     "나훈아 좋아해" → 좋아하는 가수(…/features/prefs artists) → 공연 일정이 그 이름으로 찾음
//   기억     주소에 ?remember=1 이 있으면 처음 설정을 이 브라우저에 기억 → 다시 열면 설정 없이 바로 (ZF.user · ZF.resume · ZF.forget)
//
// index.html 과의 약속
//   1) 메인 스크립트는 { } 블록 안이라 바깥에서 st·act 를 못 본다 → 블록 맨 끝의 한 줄이 문을 열어 줌:
//        if (window.ZF) window.ZF.install((__code, __v) => eval(__code));
//      이 파일은 메인 스크립트보다 먼저 실려야 하고, 아래 '감싸는 함수'는 function 선언이어야 함:
//        GRID · render · key · act · home · voiceText · ready · engApply · setupDone · mpLoad · mpAnswer · fxFood · fxRecipe · fxPlaces · fxHobby
//   2) 상태는 st.zf 아래에만 둠. 판(드로어·만들기·찾기)이 열려 있으면 GRID() 가 판의 포커스 줄을 돌려주고(foc() 그대로 씀),
//      방향키·확인·뒤로는 이 파일이 받음. 판 밖 칸은 눌러도 안 먹음.
//   3) 그리기: window.ZF_SKIN.{drawer, make, search}(vm) 이 HTML 글자를 돌려주면 화면 위에 덧붙임 (없으면 이 파일의 수수한 그림).
//      11·13 화면은 ZF_SKIN.s11(vm) · s13(vm) 이 있으면 그걸로 화면 전체를 바꿈 (없으면 수수한 그림). 12 는 index.html 그림 그대로.
//      누를 수 있는 칸 = vm 에 적힌 id 를 data-id 로 그대로. 지금 포커스 = foc().
//
// vm (그림용 값) — ZF.vm("drawer") 처럼 읽음. 판이 닫혀 있으면 null. img = P 의 그림 이름
//   drawer {zones: [{id, name, tags: [..], img, edit, del, badge?}], add, suggest: {id, name, tags: [..], desc, img} | false, toast, top}
//           badge = 삭제를 한 번 누른 카드의 "확인을 한 번 더 누르면 빼요"
//           id 들: 카드 zf:z<번호> · 편집 zf:e<번호> · 삭제 zf:d<번호> · 새 ZONE zf:new · 추천 zf:sug   (<번호> = ZONES 번호 또는 new)
//   make   {step: 1, mic: "zf:mic", examples: [{id: "zf:x0", text}], note}   ·   {step: 2, heard}
//           {step: 3, name, intro, items: [{title, genre, min, img}], edit: "zf:edit", watch: "zf:start"}
//           (다시 만들기면 remake: 그 ZONE 이름)
//   search {q, mic: "zf:mic", results: [{id, title, sub, img}], loading}      id 들: 방송 zf:s<n> · ZONE zf:t<n> · 예시 문장 zf:q<n>
//   s11    {head, title, lines: [2], card: {title, sub}, make: {id: "make", label}, skip: {id: "skip", label}, img, foot}
//   s13    {head, title, sub, name, note, loading, error, days: [{label, items: []}],
//           side: {title, lines: [3], save: {id: "thinq", label}, back: {id: "tv", label}, status, note}, foot}
(function () {
  "use strict";
  let X = null;   // 블록 안을 들여다보는 문 (install 때 받음)
  const ZF = window.ZF = {ready: false, version: 3};
  const h = new Proxy({}, {get: (_, n) => X(String(n))});   // h.st · h.ZONES · h.say("…") = 블록 안 이름
  const wrap = (name, make) => { const base = X(name); X(name + " = __v", make(base)); };
  const S = () => { const st = h.st; return st.zf || (st.zf = {panel: null, pass: {free: 0, sub: false}, prem: null}); };
  const draw = () => h.render();
  const enc = encodeURIComponent;
  const eul = w => { const c = String(w).replace(/[^가-힣]+$/, "").slice(-1).charCodeAt(0); return (c - 0xAC00) % 28 ? "을" : "를"; };
  const eun = w => eul(w) === "을" ? "은" : "는";
  const hm = t => String(t).slice(11, 16);
  const mins = x => Math.max(1, Math.round((new Date(x.end) - new Date(x.start)) / 60000));
  const clean = t => String(t).replace(/^(\[[^\]]*\]\s*)+/, "").trim() || String(t);
  const zoneApi = () => `/api/zones/${enc(h.ZAPI)}`;
  const tagsOf = t => String(t || "").split(/\s*[·+]\s*/).filter(Boolean).slice(0, 3);
  const KO = {food: "음식", travel: "여행", memory: "추억", culture: "교양", drama: "드라마", variety: "예능", animal: "동물", love: "연애", sports: "스포츠", exercise: "운동", news: "뉴스"};
  const REMEMBER = new URLSearchParams(location.search).get("remember") === "1";
  let timer = 0, tok = 0;

  // ── 판 공통 ────────────────────────────────────────────────────────────
  function openPanel(p) { const z = S(), st = h.st; clearTimeout(timer); tok++;
    z.panel = {...p, at: st.s, backF: z.panel ? z.panel.backF : st.f}; return true; }
  function closePanel() { const z = S(), p = z.panel, st = h.st; clearTimeout(timer); tok++; if (!p) return;
    z.panel = null; st.f = st.s === "s03" && !st.info ? -1 : p.backF; }
  function panelGrid(p) {
    if (p.kind === "drawer") return [...drawerRows().map(r => r.flatMap(slotIds)), ...(hasSuggest() ? [["zf:sug"]] : [])];
    if (p.kind === "make") return p.step === 1 ? [["zf:mic"], ["zf:x0", "zf:x1"], ["zf:x2", "zf:x3"]] : p.step === 3 ? [["zf:edit", "zf:start"]] : [["zf:wait"]];
    return [["zf:mic"], ...searchRows(p).map(r => [r.id])];
  }
  function moveIn(g, f, k) {
    let r = g.findIndex(row => row.includes(f)); if (r < 0) return g[0][0];
    let c = g[r].indexOf(f);
    if (k === "ArrowLeft") c = Math.max(0, c - 1);
    if (k === "ArrowRight") c = Math.min(g[r].length - 1, c + 1);
    if (k === "ArrowUp" && r > 0) { r--; c = Math.min(c, g[r].length - 1); }
    if (k === "ArrowDown" && r < g.length - 1) { r++; c = Math.min(c, g[r].length - 1); }
    return g[r][c];
  }
  const HEARD = (heard, say) => ({heard, status: "do", actions: [], say, via: "screen"});   // 판이 직접 받은 말 (서버 음성 분류를 거치지 않음)
  const speak = t => { try { h.speakOut(t); } catch { /* 말소리 없음 */ } };   // 화면이 이미 보여 주는 내용은 글 띠 없이 말로만
  const tell = (heard, status, say) => { try { X("voiceReply")({heard, status, say: say || ""}); } catch { /* 중계 없음 */ } };

  // ── 나의 ZONE 목록: 추천으로 더한 ZONE · 말로 올리거나 만든 ZONE · 기본 ZONE (홈 앞줄과 같은 순서, 홈은 앞 6칸만 보임) ──
  const zoneAt = k => k === "new" ? h.NEWZONE : h.ZONES[k];
  const mine = () => { const st = h.st, Z = h.ZONES, base = (h.ENG.order || h.HOME_DEF).filter(i => !Z[i].hidden && !st.pinned.includes(i) && !st.dropped.includes(i));
    return [...(st.added ? ["new"] : []), ...st.pinned, ...base].map(k => ({k, z: zoneAt(k)})).filter(x => x.z); };

  // ── 드로어 (피그마 04 · 04.4) ──────────────────────────────────────────
  function openDrawer(badge, focus) {
    if (h.SETUP()) return false;
    const list = mine();
    openPanel({kind: "drawer", f: focus || (list.length ? "zf:z" + list[0].k : "zf:new"), badge: badge || "", confirm: null, top: 0});
    h.api("ZONE 사이드 드로어 = 나의 ZONE(홈 앞줄 · 말로 만든 ZONE) + 새 ZONE 만들기 + 추천 ZONE (목록 = GET /api/zones/{senior_id})");
    return true;
  }
  const drawerRows = () => { const slots = [...mine().map(x => String(x.k)), "+"], rows = [];
    for (let i = 0; i < slots.length; i += 2) rows.push(slots.slice(i, i + 2)); return rows; };
  const slotIds = s => s === "+" ? ["zf:new"] : ["zf:z" + s, "zf:e" + s, "zf:d" + s];
  const hasSuggest = () => !h.st.added && !!h.NEWZONE;
  function drawerKey(k) {
    const p = S().panel, rows = drawerRows(); p.confirm = null;
    if (p.f === "zf:sug") { if (k === "ArrowUp") p.f = slotIds(rows[rows.length - 1][0])[0]; return; }
    const r = rows.findIndex(row => row.some(s => slotIds(s).includes(p.f))); if (r < 0) { p.f = slotIds(rows[0][0])[0]; return; }
    const line = rows[r].flatMap(slotIds), i = line.indexOf(p.f), col = rows[r].findIndex(s => slotIds(s).includes(p.f));
    if (k === "ArrowLeft") p.f = line[Math.max(0, i - 1)];
    if (k === "ArrowRight") p.f = line[Math.min(line.length - 1, i + 1)];
    if (k === "ArrowUp" && r > 0) p.f = slotIds(rows[r - 1][Math.min(col, rows[r - 1].length - 1)])[0];
    if (k === "ArrowDown") { if (r < rows.length - 1) p.f = slotIds(rows[r + 1][Math.min(col, rows[r + 1].length - 1)])[0]; else if (hasSuggest()) p.f = "zf:sug"; }
  }
  function drawerAct(id) {
    const p = S().panel, st = h.st, kind = id.slice(3, 4), raw = id.slice(4), k = raw === "new" ? "new" : +raw;
    if (id === "zf:new") return openMake(null, true);
    if (id === "zf:sug") { closePanel(); h.go("s09"); h.api("GET /api/zones/{senior_id} → mix_suggestion (추천 조합 ZONE)"); return; }
    const z = zoneAt(k); if (!z) return;
    const enter = s => { closePanel(); if (k === "new") st.zone = "new"; else { st.zone = null; st.zi = k; } h.go(s); };
    if (kind === "z") {   // 카드 = 그 ZONE 열기 (홈 칸과 같은 길)
      enter("s06"); h.api("GET /api/zones/{senior_id}/{ref}?at=… → ZONE 편성 (드로어에서 들어옴)");
    } else if (kind === "e") {   // 편집: 말로 만든 ZONE = 말로 다시 만들기, 나머지 = 취향 더하기·넓히기
      if (z.made) return openMake(k, true);
      enter("s07"); st.fromZone = false; st.auto = false; st.s07p = null; st.f = Math.max(0, h.GRID().flat().indexOf("deeper"));
      h.api("GET /api/zones/{senior_id}/{ref}/taste → 고를 수 있는 세부 주제 (드로어 '편집')");
    } else if (kind === "d") {   // 삭제: 한 번 더 눌러야 뺌 (잘못 누름 막기). 되돌리는 법을 같이 알림
      const nm = h.zname(z);
      if (p.confirm !== id) { p.confirm = id; return; }   // 카드에 빨간 태그로 물음 (글 띠는 카드를 가려서 안 씀)
      p.confirm = null;
      if (mine().length < 2) { h.say("나의 ZONE이 하나는 있어야 해서 그대로 둘게요."); return; }
      if (k === "new") { st.added = false; h.say(`‘${nm}’${eul(nm)} 나의 ZONE에서 뺐어요. 아래 추천 ZONE에서 다시 더할 수 있어요.`); h.api("DELETE /api/zones/{senior_id}/zone:{id} → 204 (추천으로 더한 조합 ZONE 빼기)"); }
      else if (z.made) { z.gone = true; st.pinned = st.pinned.filter(i => i !== k); h.say(`‘${nm}’${eul(nm)} 나의 ZONE에서 뺐어요. ‘새 ZONE 만들기’로 다시 만들 수 있어요.`); h.api("말로 만든 ZONE 빼기 · 실제 앱은 DELETE /api/zones/{senior_id}/zone:{id}"); }
      else if (z.hidden) { st.pinned = st.pinned.filter(i => i !== k); h.say(`‘${nm}’${eul(nm)} 나의 ZONE에서 뺐어요. “${KO[z.key] || nm} 좋아해”라고 말씀하시면 다시 넣어 드려요.`); h.api(`DELETE /api/zones/{senior_id}/theme:${z.key}/show → 숨김 ZONE 을 앞줄에서 내림`); }
      else { st.dropped.push(k); h.say(`‘${nm}’${eul(nm)} 나의 ZONE에서 뺐어요. “${KO[z.key] || nm} 좋아해”라고 말씀하시면 다시 넣어 드려요.`); h.api(`기본 ZONE ‘${nm}’ 을 홈 앞줄에서 내림 (말로 되돌림)`); }
      const now = mine(); p.f = now.length ? "zf:z" + now[0].k : "zf:new";
    }
  }
  function drawerVm() {
    const p = S().panel, list = mine(), rows = drawerRows(), sug = hasSuggest() ? h.NEWZONE : null;
    const fr = rows.findIndex(row => row.some(s => slotIds(s).includes(p.f)));
    if (fr >= 0) { if (fr < p.top) p.top = fr; if (fr > p.top + 1) p.top = fr - 1; }
    p.top = Math.max(0, Math.min(p.top, rows.length - 2));
    return {kind: "drawer", top: p.top, toast: p.badge || "", add: "zf:new",
      zones: list.map(({k, z}) => { const ids = slotIds(String(k)); return {id: ids[0], name: h.zname(z), tags: tagsOf(z.theme || z.tile), img: z.img, made: !!z.made, edit: ids[1], del: ids[2], ...(p.confirm === ids[2] ? {badge: "확인을 한 번 더 누르면 빼요"} : {})}; }),
      suggest: !!sug && {id: "zf:sug", name: h.zname(sug), tags: tagsOf(sug.theme || sug.tile), desc: sug.line || "", img: sug.img}};
  }

  // ── 말로 새 ZONE 만들기 (피그마 04.1 → 04.2 → 04.3 → 04.4) ─────────────
  const EXAMPLES = ["80년대 그 시절 노래와 추억의\n드라마를 보고 싶어.", "해외의 맛있는 음식 구경하면서\nTV 여행 떠나고 싶어.",
    "오늘은 지치는 날이라서 잔잔하거나\n조용한 프로그램 보며 쉬고 싶어.", "신나는 공연이나 예능 같이\n기분 좋아지는 방송 보고 싶어."];
  function openMake(replace, fromDrawer) {
    if (h.SETUP()) return false;
    return openPanel({kind: "make", step: 1, f: "zf:mic", replace: replace == null ? null : replace, fromDrawer: !!fromDrawer, heard: "", r: null});
  }
  // 서버 없이 연 화면(Vercel 등): 화면에 든 이름표(COPY)와 고정 예시 방송으로 같은 흐름을 보여 줌 (낱말 규칙은 서버 wish.py 의 줄임판)
  const LOCAL_WORDS = {memory: /추억|옛날|그\s*시절|[6-9]0년대|노래|가요|트로트|음악|공연|콘서트/, drama: /드라마|연속극|사극/, variety: /예능|웃|코미디|개그/,
    travel: /여행|풍경|해외|세계|떠나|동네|시장/, food: /음식|요리|맛집|먹|밥상|맛있/, culture: /교양|다큐|역사|취미|배우|배워/, animal: /동물|강아지|고양이/};
  const LOCAL_MOODS = [[/잔잔|조용|차분|쉬고|쉬면서|힐링/, ["travel", "animal"]], [/신나|흥겨|기분\s*좋|즐거운/, ["memory", "variety"]]];
  function localMake(text) {
    const at = {}; Object.entries(LOCAL_WORDS).forEach(([k, re]) => { const m = re.exec(text); if (m) at[k] = m.index; });
    LOCAL_MOODS.forEach(([re, ks]) => { const m = re.exec(text); if (m) ks.forEach((k, i) => { at[k] = Math.min(at[k] ?? 1e9, m.index + 0.1 * (i + 1)); }); });
    const keys = Object.keys(at).sort((a, b) => at[a] - at[b]).slice(0, 3), C = h.COPY;
    if (!keys.length) return {heard: text, ok: false, say: "어떤 방송이 보고 싶으신지 잘 못 알아들었어요. “옛날 노래랑 드라마 보고 싶어”처럼 한 번 더 말씀해 주세요."};
    const main = keys[0], parts = [...keys].sort(), key = parts.join("+");
    const row = keys.length === 1 ? C.themes[main] : (C.ordered[main + ">" + parts.filter(k => k !== main).join("+")] || C.mixes[key] || {name: keys.map(k => C.themes[k].short).join(" · "), intro: "말씀하신 방송을 한데 모았어요."});
    const titles = keys.flatMap(k => (h.PART_ITEMS[k] || []).slice(0, 1).map(x => [x[0], k])).concat((h.PART_ITEMS[main] || []).slice(1).map(x => [x[0], main])).slice(0, 3);   // [제목, 주제]
    return {heard: text, ok: true, local: true, kind: keys.length === 1 ? "theme" : "mix", key: keys.length === 1 ? main : key, main, parts, part_names: keys.map(k => C.themes[k].short),
      name: row.name, intro: row.intro, items: [], titles, say: `‘${String(row.name).replace(/\s*ZONE$/, "")}’ ZONE으로 모아 봤어요. 지금 시청하시겠어요?`};
  }
  function makeHear(text, spoken) {
    const p = S().panel; if (!p || p.kind !== "make") return;
    text = String(text).replace(/\s*\n\s*/g, " ").trim();
    const my = ++tok, t0 = Date.now(); p.step = 2; p.f = "zf:wait"; p.heard = text; p.r = null; h.st.toast = ""; draw();
    const done = r => { const wait = Math.max(0, 900 - (Date.now() - t0));   // 살펴보는 화면이 너무 빨리 지나가지 않게
      setTimeout(() => { if (my !== tok || S().panel !== p) return;
        if (!r.ok) { p.step = 1; p.f = "zf:mic"; }
        else { (r.items || []).forEach(x => h.engLearn(x)); p.r = r; p.step = 3; p.f = "zf:start"; }
        if (r.ok) { h.st.toast = ""; if (spoken) speak(r.say); } else if (spoken) h.asVoice(null, r.say); else h.st.toast = r.say;
        tell(text, r.ok ? "confirm" : "guide", r.say); draw(); }, wait); };
    if (!h.ZAPI) { h.api("서버 없이 연 화면: 이름표(COPY)와 고정 예시 방송으로 미리보기"); return done(localMake(text)); }
    h.api(`POST /api/zones/${h.ZAPI}/tv/make {text:'${text}'} → 주제 고르기 · 그날 편성에서 방송 고르는 중…`);
    h.jfetch(`${zoneApi()}/tv/make`, {method: "POST", body: {...h.engReq(), text}}).then(r => {
      h.api(`POST /api/zones/${h.ZAPI}/tv/make {text:'${text}'} → ${r.ok ? `${r.kind} ${r.key} (주 ${r.main}) · ‘${r.name}’ · 방송 ${r.items.length}칸 · ${r.via}` : "못 알아들음 → 다시 묻기"}`);
      done(r); }).catch(e => { h.api(`POST …/tv/make 실패: ${e.message}`); done({heard: text, ok: false, say: "지금은 ZONE을 만들지 못했어요. 잠시 뒤에 다시 말씀해 주세요."}); });
  }
  const previewItems = r => r.local ? r.titles.map(([t, k]) => ({title: t, genre: KO[k] || "", min: 0, img: (h.PG[t] || {}).img || "village"}))
    : r.items.filter(x => x.source !== "ad").slice(0, 3).map(x => { const n = h.engShort(x.title);
      return {title: clean(x.title), genre: (x.genres || [])[0] || KO[(x.themes || [])[0]] || "", min: mins(x), img: (h.PG[n] || {}).img || "village"}; });
  function addMade(r) {   // 미리보기에서 '지금 시청하기' → 나의 ZONE 맨 앞에 넣음. 돌려주는 값 = ZONES 번호
    const st = h.st, Z = h.ZONES, PI = h.PART_IMG;
    if (r.kind === "theme") {   // 주제 하나 = 그 주제 ZONE 을 앞줄 맨 앞으로 (숨김 ZONE 이면 꺼냄)
      const zi = Z.findIndex(z => z.key === r.key && !z.made); if (zi < 0) return -1;
      st.dropped = st.dropped.filter(i => i !== zi); st.pinned = [zi, ...st.pinned.filter(i => i !== zi)];
      if (r.items.length) { Z[zi].items = h.engItems(r.items); if (!Z[zi].eng) Z[zi].eng = {key: r.key, items: r.items, deeper: null, wider: null}; delete Z[zi].sample; }
      if (Z[zi].hidden && !st.called.includes(zi)) { st.called.push(zi); h.engStart(false); }
      return zi;
    }
    const order = [r.main, ...r.parts.filter(k => k !== r.main)], eng = r.local ? null : {key: r.key, items: r.items, deeper: null, wider: null};
    const items = r.local ? r.titles.map(([t], i) => [t, ["지금 방송 · 10:00", "다음 방송 · 11:00", "이어서 · 12:00"][i] || "이어서"]) : h.engItems(r.items);
    Z.push({name: r.name, tile: r.part_names.join(" + "), img: PI[order[0]] || "village", hero: PI[order[1] || order[0]] || "village", theme: r.part_names.join(" · "),
      personal: "말씀하신 취향으로 만든 ZONE", key: r.key, line: r.intro, items, eng, madeEng: eng, made: true, hidden: true, heard: r.heard, ...(r.local ? {sample: 1} : {})});
    const zi = Z.length - 1; st.pinned = [zi, ...st.pinned.filter(i => i !== zi)];
    return zi;
  }
  function makeStart() {
    const p = S().panel, r = p && p.r; if (!r) return;
    const st = h.st, old = p.replace;
    if (old != null && h.ZONES[old] && h.ZONES[old].made) { h.ZONES[old].gone = true; st.pinned = st.pinned.filter(i => i !== old); }
    const zi = addMade(r); if (zi < 0) { h.say("지금은 그 ZONE을 열지 못했어요."); return; }
    const nm = h.zname(h.ZONES[zi]);
    openDrawer("새 ZONE을 만들었어요!", "zf:z" + zi);
    h.say(`‘${nm}’${eul(nm)} 나의 ZONE에 넣었어요. 곧 방송을 틀어 드려요.`);
    h.api(r.kind === "mix" ? `새 ZONE ‘${r.name}’ (${r.key}, 주 ${r.main}) → 나의 ZONE 맨 앞 · 실제 앱은 POST /api/zones/{senior_id}/mix {key:'${r.main}>${r.parts.filter(k => k !== r.main).join("+")}'}`
      : `주제 하나 → ‘${nm}’ ZONE 을 나의 ZONE 맨 앞으로 · POST /api/zones/{senior_id}/theme:${r.key}/show`);
    const panel = S().panel;   // '지금 시청하기' = 완료 화면(04.4)을 잠깐 보여 주고 바로 방송. 그 사이 리모컨을 누르면 드로어에 머묾
    timer = setTimeout(() => { if (S().panel !== panel || panel.touched) return; closePanel(); h.zonePlay(zi); draw(); }, 4000);
  }
  function makeAct(id) {
    const p = S().panel;
    if (id === "zf:mic") { h.say("리모컨의 마이크 버튼을 누르고 말씀해 주세요. 아래 문장을 골라도 돼요."); return; }
    if (/^zf:x\d$/.test(id)) return makeHear(EXAMPLES[+id.slice(4)], false);
    if (id === "zf:edit") { p.step = 1; p.f = "zf:mic"; h.say("어떻게 바꿀지 다시 말씀해 주세요."); return; }
    if (id === "zf:start") return makeStart();
  }
  function makeBack() {
    const p = S().panel; tok++;
    if (p.step !== 1) { p.step = 1; p.f = "zf:mic"; return; }
    if (p.fromDrawer) openDrawer("", "zf:new"); else closePanel();
  }
  function makeVoice(text) {   // 만들기 판이 열려 있을 때 들은 말 = 만들 말 (서버 음성 분류를 거치지 않음)
    const p = S().panel, c = text.replace(/[\s.?!~]/g, "");
    X("sheet").classList.remove("open");
    if (/^(취소|닫아|그만|됐어|안할래|안해|나가)/.test(c)) { h.asVoice(() => { if (p.fromDrawer) openDrawer("", "zf:new"); else closePanel(); }, "알겠어요. 그만둘게요."); tell(text, "cancel", "알겠어요. 그만둘게요."); return draw(); }
    if (p.step === 3 && /^(응|어|예|네|그래|좋아|맞아|시작|틀어|지금시청|이걸로|볼래|보자)/.test(c)) { h.asVoice(() => makeStart(), ""); tell(text, "do", h.st.toast); return draw(); }
    if (p.step === 3 && /^(수정|다시|바꿔|아니|말고)/.test(c) && c.length <= 6) { h.asVoice(() => makeAct("zf:edit"), ""); tell(text, "confirm", h.st.toast); return draw(); }
    makeHear(text, true);
  }
  function makeVm() {
    const p = S().panel, old = p.replace != null ? h.ZONES[p.replace] : null, remake = old ? h.zname(old) : "";
    if (p.step === 1) return {kind: "make", step: 1, remake, mic: "zf:mic", examples: EXAMPLES.map((t, i) => ({id: "zf:x" + i, text: t})), note: h.st.toast || ""};
    if (p.step === 2) return {kind: "make", step: 2, remake, heard: p.heard};
    return {kind: "make", step: 3, remake, name: String(p.r.name).replace(/\s*ZONE$/, ""), intro: p.r.intro, items: previewItems(p.r), edit: "zf:edit", watch: "zf:start"};
  }

  // ── 홈 말로 찾기 (피그마 '상단바 → 검색(음성을 활용한)') ────────────────
  function openSearch(q, spoken) {
    if (h.SETUP()) return false;
    openPanel({kind: "search", f: "zf:mic", q: "", items: [], zones: [], loading: false});
    if (q) searchRun(q, spoken);
    return true;
  }
  const searchHints = () => { const E = h.ENG, now = E.plan ? E.plan.channels.filter(c => c.now).map(c => clean(c.now.title)) : [];
    return [...new Set([...now.filter(t => t.length <= 12).slice(0, 1), "가요무대", "동물"])].slice(0, 3); };
  const isNow = x => !x.start || !h.ENG.plan || !h.ENG.plan.at || x.start <= h.ENG.plan.at;
  function searchRows(p) {   // 방송 → 그 주제 ZONE → (아무것도 없으면) 이렇게 말해 보세요. 한 판에 네 줄
    if (p.loading) return [];
    const E = h.ENG, rows = p.items.slice(0, p.zones.length ? 3 : 4).map((x, i) => { const n = x.local ? x.title : h.engShort(x.title), now = isNow(x), stn = (E.station || {})[x.channel_id] || "";
      return {id: "zf:s" + i, title: clean(x.title), img: (h.PG[n] || {}).img || "village",
        sub: x.local ? (h.PG[n] || {}).sub || "" : [now ? "지금 방송" : `오늘 ${hm(x.start)}`, [x.channel_number ? x.channel_number + "번" : "", stn].filter(Boolean).join(" "), (x.genres || [])[0]].filter(Boolean).join(" · ")}; });
    p.zones.slice(0, 4 - rows.length).forEach((k, i) => { const z = h.ZONES.find(y => y.key === k && !y.made); rows.push({id: "zf:t" + i, title: `${h.zname(z)} ZONE`, sub: `${KO[k] || ""} 방송을 모아 둔 ZONE 열기`, img: z.img}); });
    if (!rows.length) searchHints().forEach((t, i) => rows.push({id: "zf:q" + i, title: `“${t} 찾아 줘”`, sub: "이렇게 말씀해 보세요 · 확인을 누르면 이 말로 찾아요", img: (h.PG[t] || {}).img || "vinyl"}));
    return rows;
  }
  function searchRun(q, spoken) {
    const p = S().panel; if (!p || p.kind !== "search") return;
    const my = ++tok; p.loading = true; p.q = q; p.items = []; p.zones = []; p.f = "zf:mic"; h.st.toast = ""; draw();
    const done = r => { if (my !== tok || S().panel !== p) return;
      (r.items || []).forEach(x => { if (!x.local) h.engLearn(x); }); p.items = r.items || []; p.zones = (r.zones || []).filter(k => h.ZONES.some(z => z.key === k && !z.made)); p.loading = false;
      const rows = searchRows(p); p.f = rows.length && !rows[0].id.startsWith("zf:q") ? rows[0].id : "zf:mic";
      h.st.toast = ""; if (spoken) speak(r.say);   // 찾은 결과·못 찾음은 판이 보여 줌
      tell(q, "do", r.say); draw(); };
    if (!h.ZAPI) {   // 서버 없이: 화면이 아는 방송 이름에서만
      const c = q.replace(/\s/g, ""), hit = Object.keys(h.PG).filter(t => t.replace(/\s/g, "").includes(c)).slice(0, 4);
      return done({items: hit.map(t => ({title: t, local: true})), zones: [], say: hit.length ? `‘${q}’ 방송 ${hit.length}개를 찾았어요.` : `‘${q}’ 방송을 찾지 못했어요.`});
    }
    h.jfetch(`${zoneApi()}/tv/search`, {method: "POST", body: {...h.engReq(), q}}).then(r => {
      h.api(`POST /api/zones/${h.ZAPI}/tv/search {q:'${q}'} → 방송 ${r.items.length}개${r.zones.length ? " · ZONE " + r.zones.join(",") : ""} (오늘 편성표 제목·출연자에서만)`); done(r); })
      .catch(() => done({items: [], zones: [], say: "지금은 찾아 드리지 못했어요. 잠시 뒤에 다시 말씀해 주세요."}));
  }
  function searchAct(id) {
    const p = S().panel, i = +id.slice(4);
    if (id === "zf:mic") { h.say("리모컨의 마이크 버튼을 누르고 찾으실 방송을 말씀해 주세요."); return; }
    if (id.startsWith("zf:q")) return searchRun(searchHints()[i], false);
    if (id.startsWith("zf:t")) { const k = p.zones[i]; closePanel(); h.openZone(k); return; }
    if (id.startsWith("zf:s")) { const x = p.items[i]; if (!x) return; const n = x.local ? x.title : h.engShort(x.title), t = clean(x.title);
      if (!isNow(x)) { h.say(`‘${t}’${eun(t)} 오늘 ${hm(x.start)}에 ${x.channel_number ? x.channel_number + "번에서 " : ""}해요. 그때 다시 찾아 주세요.`); return; }
      closePanel(); h.play(n, false); h.say(`‘${t}’${eul(t)} 틀어 드릴게요.`);
      h.api(`찾은 방송 재생 → ${x.channel_number ? x.channel_number + "번 " : ""}${t}`); }
  }
  const searchVm = () => { const p = S().panel; return {kind: "search", q: p.q, mic: "zf:mic", loading: p.loading, results: searchRows(p)}; };

  // ── AI 맞춤 서비스 (피그마 07 → 11 → 07.1 → 13) ─────────────────────────
  // 결과는 지어내지 않음. 여행 = 이 방송 속 곳을 담고(…/places) 담아 둔 곳을 가까운 순서로 이음(…/outing). 음식 = 일반 요리법(…/recipe).
  function premOpen() {
    const st = h.st, place = h.mpPlace(), dish = h.mpDish(), z = S(); z.prem = null;
    if (!h.ZAPI || !(place || dish)) return false;
    z.prem = {kind: place ? "travel" : "food", place, dish, ep: st.mp.ep, result: null, loading: false, sent: null};
    h.go("s11"); h.api("My Point ‘AI 맞춤 서비스’ → 고급 AI 기능 제안 (11)"); return true;
  }
  function premRun() {   // 13 에 들어오면 한 번만
    const m = S().prem; if (!m || m.result || m.loading) return;
    m.loading = true;
    const fail = e => { if (S().prem !== m) return; m.loading = false; m.result = {error: "지금은 만들지 못했어요. 잠시 뒤에 다시 해 주세요."}; h.api(`AI 맞춤 서비스 실패: ${e.message}`); draw(); };
    if (m.kind === "travel") {
      const places = (m.ep.places || []).slice(0, 3);
      Promise.all(places.map(pl => h.zf("places", {method: "POST", body: {name: pl.name, program_id: m.ep.program_id}}).catch(() => null)))
        .then(() => h.zf(`outing${m.place.region ? "?region=" + enc(m.place.region) : ""}`)).then(r => { if (S().prem !== m) return;
          m.loading = false;
          const stops = (r.days && r.days.length ? r.days : [r.stops]).filter(d => d.length), two = stops.length > 1;
          // 근처 밥집 = 서버가 TourAPI(국내, 실시간 또는 받아 둔 자료)에서 받은 실제 가게만. 해외는 '프리미엄 준비 중' 한 줄. AI 가 만든 이름 아님
          const line = s => s.name + (s.from_prev_km != null ? ` (앞 곳에서 약 ${s.from_prev_km}km)` : "") + ((s.eats || []).length ? ` · 근처 밥집 ${s.eats.map(e => e.name).join(", ")}` : s.eats_note ? ` · ${s.eats_note}` : "");
          if (!stops.length) { m.result = {error: r.say || "담아 둔 곳이 없어 계획을 만들지 못했어요."}; return draw(); }
          // 둘러볼 곳 = 그 곳의 널리 알려진 볼거리 (서버 사전 sights, 방송에 나온 일정 아님). 없으면 예전처럼 날짜별 칸
          const sights = (m.place.sights || []).slice(0, 5), smp = r.sample || (m.place.sources || []).some(x => /샘플/.test(x.title || ""));
          const days = sights.length ? [{label: stops.flat().length > 1 ? "가는 순서" : "담아 둔 곳", items: stops.flatMap((d, i) => d.map(x => (two ? `${i + 1}일째 · ` : "") + line(x))).slice(0, 7)}, {label: `‘${m.place.name}’ 둘러볼 곳`, items: sights}]
            : stops.map((d, i) => ({label: `DAY ${i + 1}`, items: d.map(line)}));
          m.result = {title: "나들이 계획이 준비됐어요.", sub: (sights.length ? "담아 두신 곳을 가까운 순서로 잇고, 그 곳의 널리 알려진 볼거리를 붙였어요." : "방송 속 장소와 담아 두신 곳을 가까운 순서로 이었어요.") + (smp ? " (시연 샘플 장소 · 방송 내용 아님)" : ""),
            name: `${r.region || m.place.name} 나들이 ${two ? "이틀" : "하루"} 계획`, note: (r.tips || [])[0] || "여는 날과 시간은 가기 전에 확인해 주세요.", days, shareTitle: "나들이 계획",
            share: [r.share_text, ...(sights.length ? [`■ ‘${m.place.name}’ 둘러볼 곳 (널리 알려진 곳 · 방송 일정 아님)`, ...sights.map(x => "· " + x)] : [])].filter(Boolean).join("\n")};
          h.api(`POST …/features/places ×${places.length} → GET …/features/outing${r.region ? "?region=" + r.region : ""} → ${r.stops.length}곳${r.days && r.days[1] ? " + 둘째 날 " + r.days[1].length + "곳" : ""} (가까운 순서, AI 안 씀)${r.sample ? " · sample=true" : ""}`); draw(); }).catch(fail);
    } else {
      h.zf("recipe", {method: "POST", body: {dish: m.dish.name, ...(m.ep.program_id ? {program_id: m.ep.program_id} : {})}}).then(r => { if (S().prem !== m) return;
        m.loading = false;
        if (!r.steps.length) { m.result = {error: r.label}; h.api(`POST …/features/recipe {dish: ${r.dish}} → 요리법 없음 (지어내지 않음)`); return draw(); }
        // 재료가 7줄을 넘으면 뒤에서부터 두 개씩 한 줄에 (빠지는 재료가 없게)
        const pack = (a, n) => { const out = a.slice(); for (let i = out.length - 2; out.length > n && i >= 0; i -= 2) out.splice(i, 2, out[i] + " · " + out[i + 1]); return out.slice(0, n); };
        const NUM = "①②③④⑤⑥⑦", ing = r.ingredients.map(i => `${i.name} ${i.amount}`.trim()), cook = r.appliance || [];
        // 내 폰으로 가는 글: 재료·순서 전부 + LG 가전이 있으면 쓸 불 세기·시간 (가전을 직접 움직이지 않음 → ThinQ 연동 자리)
        const share = [`[요리 준비] ${r.dish} ${r.servings}인분`, "■ 재료", ...ing.map(x => "· " + x), "■ 만드는 순서", ...r.steps.map((x, i) => `${i + 1}. ${x}`),
          ...(cook.length ? ["■ LG 스마트 가전이 있으면 (ThinQ 연동 자리)", ...cook.map(x => "· " + x)] : []), `(${r.label})`].join("\n");
        m.result = {title: "요리 준비가 정리됐어요.", sub: r.label, name: `${r.dish} ${r.servings}인분`, note: "재료와 분량, 만드는 순서를 한 장에 정리했어요.",
          days: [{label: `재료 (${r.servings}인분)`, items: pack(ing, 7)}, {label: "만드는 순서", items: r.steps.slice(0, 5).map((x, i) => `${NUM[i]} ${x}`)}],
          cook, shareTitle: `${r.dish} 요리 준비`, share};
        h.api(`POST …/features/recipe {dish: ${r.dish}} → 재료 ${r.ingredients.length} · 순서 ${r.steps.length} · 가전 설정 제안 ${cook.length} (${r.label})`); draw(); }).catch(fail);
    }
  }
  function premAct(s, id) {   // true = 여기서 끝, false = 원래 길로
    const st = h.st, z = S(), m = z.prem;
    if (s === "s11") {
      if (id === "make") { if (z.pass.sub || z.pass.free > 0) { if (!z.pass.sub) z.pass.free--; h.go("s13"); h.say(z.pass.sub ? "ZONE+ 구독 중이라 바로 만들어 드려요." : "받아 두신 무료 이용권을 썼어요."); }
        else { h.go("s12"); h.api("이용권 0장 → 이용 방법 선택 (피그마 07.1). 실제 앱은 이용권 장부 API 가 필요 (지금은 이 화면 안 상태, 결제 없음)"); } }
      else { st.s = "s10"; st.toast = ""; st.f = Math.max(0, h.GRID().flat().indexOf("adv")); }
      return true;
    }
    if (s === "s12") {
      if (id === "o2") z.pass.sub = true;   // 구독 = 이 화면을 새로 열 때까지 다음부터 바로 (결제 없음)
      return false;   // 광고 3초 · 결제 없이 넘어가기는 원래 길 그대로 → 13
    }
    if (s === "s13") {
      if (id === "thinq") { const r = m && m.result; if (!r || r.error || !r.share) { h.say("아직 보낼 내용이 없어요."); return true; }
        m.sent = r.shareTitle; h.buddySend(r.shareTitle, r.share);
        h.api(m.kind === "food" ? "ThinQ로 레시피 보내기 = LG 가전 연동 자리 (가전을 직접 움직이지 않음) → 지금은 LG 버디로 내 폰에 재료·순서·불 세기를 보냄" : "ThinQ에 저장 = 연동 자리 → 지금은 LG 버디로 내 폰에 보냄 (중계 buddy.note)"); return true; }
      z.prem = null; return false;   // 방송으로 돌아가기 = 원래 길
    }
    return false;
  }
  function premVm(s) {
    const m = S().prem; if (!m) return null;
    const t = m.kind === "travel", nm = t ? m.place.name : m.dish.name;
    // 그림: 그 곳 실제 사진이 있으면 그것, 없으면 보던 방송 그림 (다른 곳 사진이 그 장소처럼 보이지 않게)
    if (s === "s11") return {head: "My Point", img: (t && photoOf(m.place)) || (h.PG[h.st.prog] || {}).img || (t ? "village" : "food2"),
      title: t ? "방송 속 장소로 나들이 계획을 짜 볼까요?" : "방송 속 음식으로 요리 준비를 해볼까요?",
      lines: t ? [`‘${nm}’${eul(nm)} 포함해 담아 두신 곳을`, "가까운 순서로 묶어 계획표로 정리해 드려요."] : [`‘${nm}’ 재료와 만드는 순서를 식구 수에 맞춰 정리해 드려요.`, "LG 스마트 가전이 있으면 조리할 때도 도와드려요."],
      card: t ? {title: "AI 나들이 플래너", sub: "갈 곳 · 도는 순서 · 가기 전에 확인할 것"} : {title: "AI 요리 도우미", sub: "재료와 분량 · 만드는 순서 · LG 스마트 가전 연결"},
      make: {id: "make", label: t ? "나들이 계획 만들기" : "요리 준비 정리하기"}, skip: {id: "skip", label: "다음에 할게요"},
      foot: "기본 장소·음식 안내는 무료입니다. 계획표·정리 만들기는 선택형 고급 기능이에요."};
    if (s !== "s13") return null;
    const r = m.result || {}, sent = m.sent ? h.buddyLine(m.sent) : "", arrived = /^✓/.test(sent);
    // 음식: 가전이 없으면 이 화면이 설명, LG 스마트 가전이 있으면 ThinQ 로 보내 조리 때 도움 (12/11 사용자: LG 생태계로 이끄는 느낌. 직접 제어 아님 → 연동 자리 표시)
    const side = t ? {title: "저장해서 이어보기", lines: ["TV에서 찾은 내용을", "내 폰에서도", "확인할 수 있어요."], save: {id: "thinq", label: arrived ? "내 폰에 도착했어요" : m.sent ? "다시 보내기" : "ThinQ에 저장"},
        back: {id: "tv", label: "방송으로 돌아가기"}, status: sent, note: "※ ThinQ 직접 저장은 LG 연동 자리 · 지금은 LG 버디로 내 폰에 보내요"}
      : {title: "LG 스마트 가전이 있으면", lines: ["ThinQ로 레시피를 보내 두면", "불 세기와 시간을 가전이 맞춰 줘요.", "없으면 이 순서대로 따라 하세요."],
        save: {id: "thinq", label: arrived ? "내 폰에 도착했어요" : m.sent ? "다시 보내기" : "ThinQ로 레시피 보내기"}, back: {id: "tv", label: "방송으로 돌아가기"},
        status: sent || (r.cook || [])[0] || "", note: "※ 가전 연동은 LG ThinQ 연결 제안 자리 · 지금은 LG 버디로 내 폰에 보내요"};
    return {head: t ? "AI 나들이 플래너" : "AI 요리 도우미", loading: !m.result, error: r.error || "",
      title: !m.result ? "만들고 있어요…" : r.error ? "만들지 못했어요." : r.title, sub: !m.result ? "잠시만 기다려 주세요." : r.error || r.sub,
      name: r.name || "", note: r.note || "", days: r.days || [], side,
      foot: t ? "여는 날·시간·값은 자료가 없어 넣지 않았어요. 가기 전에 꼭 확인해 주세요." : "일반 요리법이에요. 방송에 나온 레시피와 다를 수 있어요."};
  }

  // ── My Point: 제목에 나온 곳·음식 (12/11 사용자: 여행 ZONE My Point 는 곳 이름·설명·그 곳 사진이 나와야) ──────────
  // 유튜브·LG 채널 칸은 원래 서버에 안 묻고 '지금 보시는 건 …'만 답했음. 이제 …/features/point 에 제목을 보내
  // 회차 정보 → 제목에 나온 곳·음식 → 표시 붙은 시연 샘플 순으로 받음. 방송 장면을 알아보는 게 아니라 제목이 말한 것만.
  const POINT_THEMES = ["travel", "food", "culture"];
  const photoOf = p => p && /^(\/api\/|https?:)/.test(p.image || "") ? p.image : "";
  function pointLoad(mp) {
    const st = h.st, t = st.prog, th = h.curTheme();
    if (!h.ZAPI || !mp || mp.ask || !POINT_THEMES.includes(th)) return;
    const it = h.mpItem(t), live = it && h.engSrc(it) === "live" && it.program_id, video = h.mpVideo(), full = (it && it.title) || t;
    // 답이 둘(원래 길 · 이 길)이라 mp.ep 를 한 곳에서 고름: 이 길이 끝날 때까지는 '찾는 중', 찾았으면 이 답, 못 찾았으면 원래 답
    let mine = null, pending = true, base = mp.ep;
    Object.defineProperty(mp, "ep", {configurable: true, enumerable: true, get: () => mine || (pending ? null : base), set: v => { base = v; }});
    const done = () => { pending = false; if (h.st.mp !== mp) return; draw(); h.mpSpeak(mp); if (mine) mp.voice = false; };   // 말 대답은 한 번만
    h.zf(`point?theme=${th}${live ? "&program_id=" + enc(it.program_id) : ""}&title=${enc(full)}${video ? "&video=" + enc(video) : ""}`).then(e => {
      if (e.status === "found" && ((e.places || []).length || (e.dishes || []).length)) {
        mine = {...e, point: true}; const p = e.places[0];
        if (p && !mp.q && !/마을/.test(p.kind || "")) mp.q = "저기는 어디예요?";
        h.api(`GET …/features/point → ${p ? p.name : e.dishes.map(d => d.name).join("·")} (${((p || e.dishes[0]).sources[0] || {}).title || ""})${p && p.image ? " · 실제 사진" : ""}${e.sample ? " · sample=true" : ""}`);
      }
      done(); }).catch(done);
  }
  function pointAnswer(e) {   // 피그마 07 자리 그대로: 굵은 답 두 줄 + 설명 세 줄
    const A = (hd, dt) => h.FW(1036, 513, 684, 32, hd, "#fff", 600, 2, 42) + (dt ? h.FW(1036, 610, 684, 26, dt, "#C8C8C8", 400, 3, 39) : "");
    const p = e.places[0];
    if (p) return A(p.lead || `‘${p.name}’${/[가-힣]$/.test(p.name) && (p.name.slice(-1).charCodeAt(0) - 0xAC00) % 28 ? "이에요" : "예요"}.`, [p.note, e.places.length > 1 ? `제목에 나온 곳이 ${e.places.length - 1}곳 더 있어요.` : ""].filter(Boolean).join(" "));
    const t = String(e.say || ""), k = t.search(/[.?!요]\s/); return k > 0 ? A(t.slice(0, k + 1), t.slice(k + 2)) : A(t);
  }
  // ── 좋아하는 가수 (음성 singer_like) ────────────────────────────────────
  function singer(name, off) {
    if (!name || !h.ZAPI) return;
    h.zf("prefs").then(p => { const list = (p.artists || []).filter(a => a !== name);
      return h.zf("prefs", {method: "PUT", body: {...p, artists: off ? list : [name, ...list].slice(0, 5)}}); })
      .then(p => { h.api(`PUT …/features/prefs {artists: [${p.artists.join(", ")}]} → 공연 일정(…/features/concerts)이 이 이름으로 찾음`); })
      .catch(e => { h.st.toast = "좋아하는 가수에 넣지 못했어요. 잠시 뒤에 다시 말씀해 주세요."; h.api(`PUT …/features/prefs 실패: ${e.message}`); draw(); });
  }

  // ── 다시 켠 사용자 (피그마 '기존 사용자 테레비존 켰을 때') ──────────────
  // 같은 화면 안에서는 index.html 이 이미 구분함(처음 설정을 마쳤으면 바로 방송). 여기는 '새로 열어도 기억'하는 길: 주소에 ?remember=1
  const USER_KEY = "tz_user";
  ZF.user = () => { try { const u = JSON.parse(localStorage.getItem(USER_KEY) || "null"); return u && Array.isArray(u.genres) && u.genres.length ? u : null; } catch { return null; } };
  ZF.forget = () => { try { localStorage.removeItem(USER_KEY); } catch { /* 저장소가 막혀 있으면 그대로 */ } };
  ZF.resume = () => {   // 기억한 취향으로 설정 없이 바로 자동 편성 재생. 기억이 없으면 false (처음 설정으로)
    const u = ZF.user(), st = h.st; if (!u) return false;
    const genres = u.genres.filter(i => h.GEN[i]); if (!genres.length) return false;
    st.genres = genres; st.picked = (u.picked || []).slice();
    h.ENG.last = "s02"; h.ENG.wasSetup = true;   // 처음 설정을 막 마친 것과 같은 길 (엔진 하루표의 지금 칸부터 재생)
    h.setupDone(); draw(); return true;
  };

  function onIntent(a) {   // 서버 음성 응답의 새 뜻 (flowtalk.py)
    if (h.SETUP()) return;
    if (a.intent === "zone_list") openDrawer();
    else if (a.intent === "zone_make") { openMake(null, false); if (a.query) return makeHear(a.query, true); }
    else if (a.intent === "search") openSearch(a.query, true);
    else if (a.intent === "singer_like") return singer(a.query, a.value === "off");
    else return;
    draw();
  }

  // ── 지금 시각 · 칸 제목과 같은 영상 · 채널 번호 순서 (12/11 사용자) ─────────────────────
  // 시각: 폰 리모컨 그림의 고정 시각(9:41)을 실제 시각(한국 시각)으로. 주소에 ?clock=HH:MM 이 있으면 그 시각 (확인용).
  //       편성은 지금 칸이 끝났거나 받은 지 30분이 지나면 서버에 다시 물어 지금 시각 칸부터 다시 맞춤 (보던 방송은 그대로 둠).
  // 영상: 서버(tv/plan)가 칸마다 정해 준 영상(item.video)만 틂. 방송·LG 채널 칸에 맞는 영상이 없으면 서버가 그 칸을 유튜브 영상 칸으로
  //       바꿔 보내므로 편성표 제목과 화면이 같음. 채널을 직접 틀었는데 그 방송 영상이 없으면 다른 영상을 틀지 않고 그림으로 둠.
  // 채널: "다음 영상으로 넘겨 줘" = 채널 ▲ (서버 음성 규칙). 채널 ▲▼ 는 셋톱(U+) 채널 번호 순서대로, 지금 틀 영상이 있는 채널만 돎
  //       (SURF_ALL = true 면 모든 채널을 차례로 — 영상 없는 채널은 그림). 번호로 틀기는 어느 채널이든 그대로.
  const SURF_MAIN = 999;  // 12/11 사용자: 전체 편성표가 뒤에 있으니 채널 ▲▼ 는 셋톱의 모든 채널을 번호순으로 (영상이 아직 없으면 그 방송 이름·그림만)
  const SURF_ALL = false, REFRESH_MS = 30 * 60e3, CLOCK_Q = new URLSearchParams(location.search).get("clock");
  const CLOCK_FIXED = /^\d{2}:\d{2}$/.test(CLOCK_Q || "");
  const kst = () => { const p = Object.fromEntries(new Intl.DateTimeFormat("en-GB", {timeZone: "Asia/Seoul", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false}).formatToParts(new Date()).map(x => [x.type, x.value]));
    return {hm: CLOCK_FIXED ? CLOCK_Q : `${p.hour === "24" ? "00" : p.hour}:${p.minute}`, month: +p.month, day: +p.day}; };
  const BAND = {on: false}, PRE = {k: "", t: 0}, CAP = {t: 0};
  const VID = {has: new Set(), none: new Set(), up: new Set(), at: 0, full: {}, ch: {}, asked: new Set()};
  // 12/11 사용자 "맞는 영상이 없으면 찾아내": 영상이 없는 칸을 틀면 서버에 한 번 물어 그 프로그램 영상을 유튜브 공식 채널에서 찾음
  // (GET …/tv/find, 서버에 ZONE_YOUTUBE=api + 키가 있을 때만 실제로 찾음). 못 찾으면 그대로 이름·그림만
  function findVideo() {
    const n = h.st.prog, api = h.ZAPI; if (!n || !api || !(VID.none.has(n) || VID.up.has(n)) || VID.asked.has(n)) return;
    VID.asked.add(n);
    fetch(`/api/zones/${encodeURIComponent(api)}/tv/find?title=${encodeURIComponent(VID.full[n] || n)}&channel=${encodeURIComponent(VID.ch[n] || "")}`).then(r => r.ok ? r.json() : null).then(d => {
      if (!d || !d.video) return;
      const v = d.video, dvBy = h.dvBy; VID.none.delete(n); VID.up.delete(n); VID.has.add(n);
      Object.keys(h.ZN).forEach(k => { dvBy[n + "|" + k] = {id: v.id, start: v.start || 0, title: v.title, channel: v.channel, program: "", zone: k, checked: 1, how: v.how}; });
      if (h.st.prog === n) h.ytSync();
    }).catch(() => {});
  }
  function clockPaint() { const el = document.querySelector(".phone .sb span"), t = kst().hm; if (el) el.textContent = `${+t.slice(0, 2)}:${t.slice(3)}`; }
  // 12/11 사용자: 띠에 같은 그림(도시 항공 사진)이 두 칸 연달아 → 방송 고유 그림(썸네일·제목 낱말)이 아닌 장르 공용 그림은
  //   바로 앞 3칸과 겹치지 않게 같은 장르의 다른 그림으로 (하루표·ZONE 편성 순서대로 봄)
  function spreadPics(p) {
    const PG = h.PG, P = h.P, IMG = h.ENG_IMG, rows = [p.day, ...p.zones.map(z => z.items.filter(x => x.source !== "ad"))];
    rows.forEach(xs => { const last = [];
      xs.forEach(x => { const n = h.engShort(x.title), g = PG[n]; if (!g) return;
        const pool = (IMG[h.engKey(x)] || IMG.culture || []).filter(k => P[k]);
        if (!g.yt && pool.includes(g.img) && last.includes(g.img)) { const free = pool.filter(k => !last.includes(k)); if (free.length) g.img = free[h.engHash(x.title) % free.length]; }
        if (last[last.length - 1] !== g.img) last.push(g.img); if (last.length > 3) last.shift(); }); });
  }
  function planVideos(p) {   // 서버가 정한 영상을 재생 목록에 (같은 이름은 먼저 나온 칸 것)
    const kinds = Object.keys(h.ZN), dvBy = h.dvBy; VID.has.clear(); VID.none.clear(); VID.up.clear(); VID.at = Date.now();
    const each = x => { if (!x) return; const n = h.engShort(x.title);
      if (x.video && !VID.has.has(n)) { VID.has.add(n); if (x.video.how === "like") { VID.up.add(n); VID.full[n] = x.title; if (x.channel_id) VID.ch[n] = String(x.channel_id).slice(0, 40); } kinds.forEach(k => { dvBy[n + "|" + k] = {id: x.video.id, start: x.video.start || 0, title: x.video.title, channel: x.video.channel, program: "", zone: k, checked: 1, how: x.video.how}; }); }
      else if (!x.video && !x.embed_url) { VID.none.add(n); VID.full[n] = x.title; if (x.channel_id) VID.ch[n] = String(x.channel_id).slice(0, 40); } };
    [...p.day, ...p.zones.flatMap(z => [...z.items, ...(z.deeper ? z.deeper.items : []), ...(z.wider ? z.wider.items : [])]), ...p.mixes.flatMap(m => m.items),
      ...p.channels.flatMap(c => [c.now, c.next])].forEach(each);
    VID.none.forEach(n => { if (VID.has.has(n)) VID.none.delete(n); else kinds.forEach(k => { delete dvBy[n + "|" + k]; }); });
    const d = kst(), swapped = p.day.filter(x => x.swapped).length;
    h.ENG.today = `오늘 · ${d.month}월 ${d.day}일 · 지금 ${d.hm}`;
    if (swapped) console.info(`[tv/plan] 하루표 ${p.day.length}칸 중 ${swapped}칸은 맞는 영상이 없어 같은 주제 유튜브 영상 칸으로 바꿈 (편성표 원본 ${p.date})`);
  }
  function planTick() {   // 지금 칸이 끝났거나 오래됐으면 다시 받음
    clockPaint(); const E = h.ENG; if (!ZF.ready || !E.plan || E.waiting || CLOCK_FIXED || h.SETUP() || E.ffView) return;
    const cur = (E.day || [])[E.now], now = `${E.plan.date}T${kst().hm}:00`;
    if ((cur && String(cur.end).slice(0, 19) <= now) || Date.now() - VID.at > REFRESH_MS) { const c = h.engCache; Object.keys(c).forEach(k => { delete c[k]; }); VID.at = Date.now(); h.engStart(false); }
  }
  function surf(b, base) {   // 채널 ▲▼: 번호 순서대로 (앞 번호대 + 영상이 있는 채널)
    const E = h.ENG, st = h.st, all = E.plan ? E.plan.channels.filter(c => c.now) : [], chs = SURF_ALL ? all : all.filter(c => c.now.video || c.number <= SURF_MAIN);
    if (!chs.length || h.SETUP() || st.s === "ad") return base(b);
    const d = b === "chUp" ? 1 : -1, n = chs.length, cur = E.chProg === st.prog ? E.ch : E.chOf[st.prog];
    let i = chs.findIndex(c => c.number === cur);
    i = i >= 0 ? (i + d + n) % n : d > 0 ? Math.max(0, chs.findIndex(c => c.number > (cur || 0))) : (chs.findLastIndex(c => c.number < (cur || 1e9)) + n) % n;
    h.engTune(chs[i], `채널 ${d > 0 ? "▲" : "▼"} · 셋톱 번호순${SURF_ALL ? "" : ` (${n}개 채널)`}`);
  }
  function nextProgram(base) {   // "다음 방송 틀어줘": 보던 편성표의 다음 칸 (ZONE 에서 보던 중이면 그 ZONE 편성, 아니면 하루표)
    const st = h.st, E = h.ENG; if (h.SETUP()) return;
    if (st.fromZone) { const z = h.zoneOf(), all = z.eng ? z.eng.items.filter(x => x.source !== "ad").map(x => h.engShort(x.title)) : z.items.map(x => x[0]);
      if (!all.length) return base(); h.play(all[(all.indexOf(st.prog) + 1) % all.length], true); return h.render(); }
    if (!E.plan || !E.day || !E.day.length) return base();
    const d = E.day.map(x => h.engShort(x.title)); let i = d.findIndex((t, k) => t === st.prog && k >= E.now); if (i < 0) i = d.indexOf(st.prog);
    h.play(d[i < 0 ? E.now : (i + 1) % d.length], false); h.render();
  }

  // ── 수수한 그림 (ZF_SKIN 이 없을 때의 동작 확인용 — 피그마 모양은 index.html 의 ZF_SKIN 이 그림) ──────────────
  const PX = 1100, PW = 820, IX = PX + 60, IW = PW - 120;
  const el = (id, style, inner = "", cls = "btn") => `<div class="${cls} f${h.foc() === id ? " on" : ""}" data-id="${id}" style="${style};cursor:pointer">${inner}</div>`;
  const cover = (id, x, y, w, ht) => el(id, `left:${x}px;top:${y}px;width:${w}px;height:${ht}px;background:transparent;border-radius:20px`);
  const tx = (x, y, w, px, t, cls = "", lines = 0) => h.TX(x, y, w, px, t, cls, lines);
  const pic = (x, y, w, ht, name, ov = false, r = 20) => h.PH(x, y, w, ht, {src: h.P[name] || name || h.P.village}, ov, r);
  const shell = title => `<div class="shade" style="background:linear-gradient(90deg,rgba(0,0,0,.25) 30%,rgba(0,0,0,.7))"></div><div class="el sidebar" style="left:${PX}px;top:0;width:${PW}px;height:1080px"></div>` + h.T(IX, 64, 40, title, "b");
  const spinner = y => `<div class="el" style="left:${IX + IW / 2 - 60}px;top:${y}px;width:120px;height:120px;border-radius:50%;border:10px solid #4a4e58;border-top-color:#f4f5f7;box-sizing:border-box"></div>`;
  const PLAIN = {
    drawer(v) {
      const esc = h.esc, f = h.foc(); let o = shell("나의 ZONE") + h.T(IX, 126, 28, "취향에 맞춰 만든 나만의 방송국", "d");
      if (v.toast) o += `<div class="pill" style="left:${IX + 250}px;top:68px;height:44px;padding:0 20px;font-size:24px;background:#3a3f4a">✦ ${esc(v.toast)}</div>`;
      const cells = [...v.zones, {add: v.add}], W = (IW - 24) / 2, H = 220;
      cells.slice(v.top * 2, v.top * 2 + 4).forEach((c, i) => { const x = IX + (i % 2) * (W + 24), y = 190 + Math.floor(i / 2) * (H + 24);
        if (c.add) { o += h.BOX(x, y, W, H, "dash") + `<div class="el t b c" style="left:${x}px;top:${y + 40}px;width:${W}px;font-size:52px">＋</div>` +
          `<div class="el t b c" style="left:${x}px;top:${y + 118}px;width:${W}px;font-size:28px">새 ZONE 만들기</div><div class="el t d c" style="left:${x}px;top:${y + 162}px;width:${W}px;font-size:24px">원하는 취향을 말해보세요.</div>` + cover(c.add, x, y, W, H); return; }
        o += pic(x, y, W, H, c.img, true) + tx(x + 22, y + H - 92, W - 44, 28, c.name, "b", 1) + tx(x + 22, y + H - 50, W - 44, 24, c.tags.join(" · "), "d", 1) + cover(c.id, x, y, W, H) +
          (c.badge ? `<div class="pill" style="left:${x + 14}px;top:${y + 76}px;height:44px;padding:0 16px;font-size:22px;background:#c0392b">${esc(c.badge)}</div>` : "");
        if ([c.id, c.edit, c.del].includes(f)) o += el(c.edit, `left:${x + W - 250}px;top:${y + 14}px;width:112px;height:52px;font-size:24px;background:#000a`, "편집") + el(c.del, `left:${x + W - 128}px;top:${y + 14}px;width:112px;height:52px;font-size:24px;background:#000a`, "삭제"); });
      if (cells.length > (v.top + 2) * 2) o += `<div class="el t d c" style="left:${IX}px;top:668px;width:${IW}px;font-size:24px">▼ 아래로 더 있어요</div>`;
      const s = v.suggest, sy = 700;
      if (s) o += h.T(IX, sy + 10, 36, "이런 ZONE도 좋아하실 것 같아요", "b") + h.T(IX, sy + 62, 26, "즐겨 보시는 방송을 바탕으로 골랐어요", "d") + h.BOX(IX, sy + 116, IW, 200) + pic(IX + 24, sy + 140, 200, 152, s.img) +
        tx(IX + 250, sy + 142, IW - 330, 30, s.name, "b", 1) + tx(IX + 250, sy + 188, IW - 330, 24, s.tags.join(" · "), "", 1) + tx(IX + 250, sy + 226, IW - 330, 24, s.desc, "d", 2) +
        `<div class="el t b" style="left:${IX + IW - 56}px;top:${sy + 190}px;font-size:40px">›</div>` + cover(s.id, IX, sy + 116, IW, 200);
      return o;
    },
    make(v) {
      const esc = h.esc; let o = shell(v.step === 3 ? "ZONE 편성 미리보기" : v.remake ? "ZONE 다시 만들기" : "새 ZONE 만들기");
      if (v.step === 1) {
        o += h.BOX(IX, 150, IW, 390, "", ";background:#3a3d45") + `<div class="el t b c" style="left:${IX}px;top:196px;width:${IW}px;font-size:64px">🎤</div>` +
          `<div class="el t b c" style="left:${IX}px;top:310px;width:${IW}px;font-size:38px">${esc(v.remake ? `‘${v.remake}’${eul(v.remake)} 어떻게 바꿀까요?` : "어떤 방송을 보고 싶으세요?")}</div>` +
          ["리모컨의 마이크를 누르고", "원하는 분위기나 주제를 말씀해주세요."].map((t, i) => `<div class="el t d c" style="left:${IX}px;top:${380 + i * 40}px;width:${IW}px;font-size:28px">${t}</div>`).join("") +
          cover(v.mic, IX, 150, IW, 390) + `<div class="el" style="left:${IX}px;top:590px;width:${IW}px;height:1px;background:#5a5e68"></div>` + h.T(IX, 630, 32, "이렇게 말씀해보세요.", "b") +
          v.examples.map((x, i) => { const W = (IW - 16) / 2, bx = IX + (i % 2) * (W + 16), by = 700 + Math.floor(i / 2) * 150;
            return el(x.id, `left:${bx}px;top:${by}px;width:${W}px;height:134px;border-radius:16px;background:#3a3d45;padding:0 26px;box-sizing:border-box;justify-content:flex-start;font-size:24px;line-height:1.4;white-space:pre-line;text-align:left;font-weight:500`, esc(x.text)); }).join("");
      } else if (v.step === 2) {
        o += h.BOX(IX, 170, IW, 190, "", ";background:#3a3d45") + h.T(IX + 50, 204, 30, "인식한 요청", "d") + tx(IX + 50, 262, IW - 100, 28, v.heard, "", 2) + spinner(500) +
          `<div class="el t b c" style="left:${IX}px;top:680px;width:${IW}px;font-size:36px">프로그램을 살펴보고 있어요.</div>` +
          ["말씀하신 내용을 기준으로 ZONE을 만들고 있어요.", "편성이 완료되면 자동으로 보여드려요."].map((t, i) => `<div class="el t d c" style="left:${IX}px;top:${748 + i * 40}px;width:${IW}px;font-size:26px">${t}</div>`).join("");
      } else {
        o += tx(IX, 160, IW, 38, v.name, "b", 1) + tx(IX, 226, IW, 26, v.intro, "d", 2) + `<div class="el" style="left:${IX}px;top:316px;width:${IW}px;height:1px;background:#5a5e68"></div>` + h.T(IX, 352, 30, "이런 방송이 들어 있어요", "b") +
          el(v.edit, `left:${IX + IW - 380}px;top:340px;width:150px;height:60px;font-size:24px;background:transparent;box-shadow:inset 0 0 0 2px #f4f5f7`, "수정하기") +
          el(v.watch, `left:${IX + IW - 210}px;top:340px;width:210px;height:60px;font-size:24px;background:#f4f5f7;color:#111`, "▶ 지금 시청하기") +
          v.items.map((x, i) => { const y = 430 + i * 208; return h.BOX(IX, y, IW, 188, "", ";background:#3a3d45") + tx(IX + 50, y + 44, IW - 320, 32, x.title, "b", 1) +
            tx(IX + 50, y + 104, IW - 320, 26, [x.genre, x.min ? `약 ${x.min}분` : ""].filter(Boolean).join(" · "), "d", 1) + pic(IX + IW - 240, y + 26, 190, 136, x.img); }).join("");
      }
      return o;
    },
    search(v) {
      let o = shell("말로 찾기") + h.BOX(IX, 150, IW, 120, "", ";background:#3a3d45") + h.T(IX + 40, 172, 24, v.q ? "말씀하신 내용" : "리모컨의 마이크를 누르고 말씀해주세요.", "d") +
        tx(IX + 40, 212, IW - 80, 30, v.q || "예) 가요무대 찾아 줘", v.q ? "b" : "d", 1) + cover(v.mic, IX, 150, IW, 120);
      if (v.loading) return o + spinner(420);
      if (v.q) o += h.T(IX, 310, 32, v.results.some(r => !r.id.startsWith("zf:q")) ? "이런 방송을 찾았어요" : "찾는 방송이 없어요", "b");
      v.results.forEach((r, i) => { const y = 370 + i * 168;
        o += h.BOX(IX, y, IW, 152, "", ";background:#3a3d45") + pic(IX + 22, y + 22, 172, 108, r.img, false, 14) + tx(IX + 220, y + 30, IW - 250, 30, r.title, "b", 1) + tx(IX + 220, y + 82, IW - 250, 24, r.sub, "d", 1) + cover(r.id, IX, y, IW, 152); });
      return o;
    },
    s11(v) {
      const B = (b, x, w, pri) => el(b.id, `left:${x}px;top:726px;width:${w}px;height:80px${pri ? ";background:#f4f5f7;color:#111" : ""}`, h.esc(b.label));
      return h.head(v.head) + pic(980, 155, 868, 776, v.img) + tx(118, 222, 820, 42, v.title, "b", 2) +
        v.lines.map((t, i) => h.T(118, 340 + i * 44, 28, t, "d")).join("") + h.BOX(110, 480, 800, 150) + h.T(148, 514, 30, v.card.title, "b") + h.T(148, 566, 24, v.card.sub, "d") +
        B(v.make, 110, 420, true) + B(v.skip, 556, 260, false) + h.foot(v.foot);
    },
    s13(v) {
      let o = h.head(v.head) + h.T(72, 140, 44, v.title, "b") + tx(73, 206, 1700, 24, v.sub, "d", 1) + h.BOX(72, 280, 1120, 620) + h.BOX(1260, 280, 588, 620);
      if (v.loading) o += spinner(520).replace(`left:${IX + IW / 2 - 60}px`, "left:572px");
      else if (!v.error) o += tx(116, 312, 1030, 38, v.name, "b", 1) + tx(117, 372, 1030, 24, v.note, "d", 1) +
        v.days.slice(0, 2).map((d, j) => { const x = 116 + j * 552; return h.BOX(x, 440, 520, 420, "", ";background:#2b2f37") + h.T(x + 29, 466, 30, d.label, "b") +
          d.items.slice(0, 6).map((t, i) => `<div class="el" style="left:${x + 31}px;top:${537 + i * 52}px;width:12px;height:12px;border-radius:50%;background:var(--acc)"></div>` + tx(x + 55, 524 + i * 52, 440, 24, t, "", 1)).join(""); }).join("");
      const s = v.side;
      return o + h.T(1302, 316, 35, s.title, "b") + s.lines.map((t, i) => h.T(1302, 389 + i * 40, 25, t, "d")).join("") + (s.status ? tx(1302, 540, 504, 24, s.status, "m", 2) : "") +
        el(s.save.id, "left:1302px;top:624px;width:504px;height:76px;background:#f4f5f7;color:#111", h.esc(s.save.label)) + el(s.back.id, "left:1302px;top:712px;width:504px;height:76px", h.esc(s.back.label)) +
        tx(1304, 820, 504, 20, s.note, "d", 2) + h.foot(v.foot);
    },
  };
  const skinOf = k => { const s = window.ZF_SKIN; return s && typeof s[k] === "function" ? s[k] : null; };
  const paint = (k, vm) => { const s = skinOf(k); if (s) { try { return String(s(vm)); } catch (e) { console.error("ZF_SKIN." + k, e); } } return PLAIN[k](vm); };
  // ── 유료 기능 문 (12/11 사용자: 보내기는 무료, '스마트 가전으로 요리하기'·'여행 계획 짜기'는 유료) ──────────
  // 이용 규칙 = 사용자 이용 방법 화면(피그마 07.1) 그대로: 광고 1편 = 1번 · 1회 이용권 = 1번 · ZONE+ 구독 = 계속. 결제는 시연용 가짜.
  // 규칙은 나중에 바뀔 수 있어 숫자·문구를 여기 PAY 한 곳에 둠.
  const PAY = {AD_SEC: 3, FREE_START: 0};
  const SEND_PICK = ["list"];   // 보내기 창에서 마지막으로 고른 것 (인분을 바꿔 다시 불러도 유지)
  function pickSend(v, i) { const o = (v.sendOpts || [])[i]; if (!o) return; v.sendPick = i; v.share = o.text; v.shareTitle = o.title; SEND_PICK[0] = o.id; }
  ZF.fxSendPick = i => { const v = h.st.fx && h.st.fx.view; if (!v || !v.sendOpts || !v.sendOpts[i]) return false; pickSend(v, i); draw(); return true; };
  function gate(label, run) {
    const z = S(), st = h.st;
    if (z.pass.sub) { h.api(`유료 기능 ‘${label}’ → ZONE+ 구독 중이라 바로`); return run(); }
    if (z.pass.free > 0) { z.pass.free--; h.api(`유료 기능 ‘${label}’ → 받아 둔 이용권 1장 씀 (남은 ${z.pass.free}장)`); return run(); }
    z.gate = {from: st.s, f: st.f, label, run}; h.go("s12");
    h.api(`유료 기능 ‘${label}’ → 이용 방법 선택 (광고 1편 = 1번 · 1회 이용권 = 1번 · ZONE+ 구독 = 계속, 결제 없음)`);
  }
  function gateDone(msg) { const z = S(), st = h.st, g = z.gate; if (!g) return; z.gate = null; st.s = g.from; st.f = g.f; if (msg) h.say(msg); g.run(); }
  function gateAct(id) {
    const z = S(), st = h.st;
    if (id === "o0") { st.s = "ad"; st.ad = PAY.AD_SEC;
      const t = () => { if (st.s !== "ad" || !z.gate) return; if (st.ad <= 0) { gateDone("광고를 다 보셨어요. 한 번 쓸 수 있어요."); return draw(); } draw(); setTimeout(() => { st.ad--; t(); }, 1000); };
      return t(); }
    if (id === "o2") z.pass.sub = true;
    gateDone(id === "o1" ? "시연: 결제 없이 1회 이용권을 드렸어요." : "시연: ZONE+ 구독으로 계속 쓸 수 있어요.");
  }
  ZF.pay = () => ({...S().pass, gate: S().gate ? S().gate.label : null});
  // 여행 계획 짜기 (유료): 이 화면에 나온 곳·담아 둔 곳으로 13 결과 화면 (premRun 의 travel 길 = 담기 → 가까운 순서 계획)
  function travelPlan(v) {
    const e = v && v.e, pl = e && (e.places || [])[0]; if (!pl) { h.say("계획에 넣을 곳이 아직 없어요."); return; }
    S().prem = {kind: "travel", place: pl, dish: null, ep: e, result: null, loading: false, sent: null}; h.go("s13");
  }

  // 12/11 사용자 ZONE 기능 새 틀(왼쪽 큰 사진 + 오른쪽 버튼 몇 개): '인분 수 바꾸기 (2인분 ◀ ▶ 4인분)' 버튼에서 ◀▶ 를 누르면 부름.
  // d = -1 | +1. 레시피 화면이 아니면 아무것도 안 함. 인분 단계 = SERVINGS
  const SERVINGS = [1, 2, 3, 4, 6];
  ZF.fxServings = d => { const f = h.st.fx, v = f && f.view; if (!v || v.kind !== "recipe" || !v.args) return false;
    const i = SERVINGS.indexOf(v.r.servings), n = SERVINGS[Math.min(SERVINGS.length - 1, Math.max(0, (i < 0 ? 1 : i) + d))];
    if (n === v.r.servings) return false; const a = v.args; h.fxRun(() => h.fxRecipe(a.dish, a.pid, n, a.ctx)); return n; };
  // 같은 화면 오른쪽 버튼에 쓸 값: 이웃 인분(◀ 쪽·▶ 쪽), 스마트 가전(v.lg), 장보기 보내기(v.share), 다른 방송(acts 끝)
  ZF.fxSide = () => { const f = h.st.fx, v = f && f.view; if (!v || v.kind !== "recipe") return null; const i = SERVINGS.indexOf(v.r.servings);
    return {dish: v.r.dish, servings: v.r.servings, less: i > 0 ? SERVINGS[i - 1] : null, more: i >= 0 && i < SERVINGS.length - 1 ? SERVINGS[i + 1] : null,
      lg: !!v.lg, share: !!v.share, other: (v.acts || []).some(a => a[0] === "다른 방송 보기 ›")}; };
  ZF.vm = k => { const p = S().panel;
    if (k === "drawer" || k === "make" || k === "search") return p && p.kind === k ? {drawer: drawerVm, make: makeVm, search: searchVm}[k]() : null;
    return premVm(k); };
  ZF.open = (k, arg) => { const ok = k === "drawer" ? openDrawer() : k === "make" ? openMake(null, false) : k === "search" ? openSearch(arg) : false; draw(); return ok; };
  ZF.close = () => { closePanel(); draw(); };
  ZF.state = () => { const z = S(), p = z.panel; return {panel: p ? p.kind : null, step: p ? p.step || null : null, focus: p ? p.f : null, pass: {...z.pass}, premium: z.prem ? z.prem.kind : null,
    mine: mine().map(x => h.zname(x.z)), made: h.ZONES.filter(x => x.made && !x.gone).map(x => x.name)}; };

  // ── 연결: index.html 의 함수를 바깥에서 감쌈 ────────────────────────────
  ZF.install = function (door) {
    X = door; ZF.X = door; ZF.ready = true;
    const open = () => { const z = h.st.zf; return z && z.panel; };
    wrap("GRID", base => function () { const p = open(); return p ? panelGrid(p) : base.apply(this, arguments); });
    wrap("ready", base => function () { const Z = h.ZONES; for (let i = Z.length - 1; i >= 0; i--) if (Z[i].made) Z.splice(i, 1); clearTimeout(timer); tok++; return base.apply(this, arguments); });
    // 12/11 사용자: 처음 설정을 마치면 예시 편성(걸어서 세계속으로…)이 잠깐 보였다가 고른 장르 편성으로 바뀜
    //   → 고른 취향 편성이 올 때까지 예시 방송·띠를 가리고 '만들고 있어요'만 보임 (못 받으면 예시 편성 그대로 = 원래 동작)
    // 12/11 사용자: 폰 리모컨에만 보이던 '내가 한 말 + 대답'을 TV 화면에도 자막처럼 (8초, My Point 화면은 질문·답이 이미 보여서 뺌)
    wrap("voiceReply", base => function (d) { try { if (d && (d.heard || d.say)) { const st = h.st;
        S().cap = {heard: String(d.heard || ""), say: String(d.say || ""), until: Date.now() + 8000};
        if (st.toast && st.toast === d.say) st.toast = ""; clearTimeout(CAP.t); CAP.t = setTimeout(draw, 8100); draw(); } } catch (e) { console.error("cap", e); }
      return base.apply(this, arguments); });
    wrap("engStart", base => function (fromSetup) { if (fromSetup && h.ZAPI) S().fresh = true; const r = base.apply(this, arguments);
      if (!h.ENG.waiting) S().fresh = false; return r; });
    wrap("engApply", base => function (p) { S().fresh = false; const r = base.apply(this, arguments);
      try { planVideos(p); } catch (e) { console.error("plan videos", e); }
      try { spreadPics(p); } catch (e) { console.error("pics", e); }
      h.ZONES.forEach(z => { if (z.made && z.madeEng) { z.madeEng.items.forEach(x => h.engLearn(x)); z.eng = z.madeEng; z.items = h.engItems(z.madeEng.items); } }); return r; });
    // 12/11 오후 사용자: 셋톱에 없는 번호는 지어내서 틀지 않음 → 없는 채널이라고 말하고 가까운 채널을 알려 줌 (LG 채널 101~ 은 그대로)
    // 12/11 사용자: ZONE 에서 틀면 아래 편성 띠도 그 ZONE 편성 → 지금 방송 다음 칸 3개를 ZONE 편성 순서·시각 그대로 (광고 칸 빼고)
    wrap("zoneOf", base => function () { const z = base.apply(this, arguments), e = BAND.on && h.ZONES[h.st.zi] && h.ZONES[h.st.zi].eng;
      if (!e || h.st.zone === "new" || h.CHANGED()) return z;
      const xs = e.items.filter(x => x.source !== "ad"), names = xs.map(x => h.engShort(x.title)), i = names.indexOf(h.st.prog);
      const at = h.ENG.plan && h.ENG.plan.at || "", from = i >= 0 ? i : Math.max(0, xs.findIndex(x => String(x.end) > at));
      return {...z, items: xs.slice(from, from + 4).map((x, k) => [names[from + k], h.engWhen(x, k), !!x.changed])}; });
    wrap("playPanel", base => function () { BAND.on = h.st.fromZone; try { return base.apply(this, arguments); } finally { BAND.on = false; } });
    { const span = h.ENG.span; h.ENG.span = n => { const z = h.st.fromZone && h.ZONES[h.st.zi] && h.ZONES[h.st.zi].eng;
      const x = z && z.items.find(y => y.source !== "ad" && h.engShort(y.title) === n);
      return x ? `${hm(x.start)} – ${hm(x.end)}` : span ? span(n) : ""; }; }
    wrap("tune", base => function (num) { const E = h.ENG, n = Number(num), chs = E.plan ? E.plan.channels.filter(c => c.now) : [];
      if (!chs.length || h.SETUP() || chs.some(c => c.number === n) || (h.CH.find(c => c[0] === n) || [])[1] === "LG Channels") return base.apply(this, arguments);
      const c = chs.slice().sort((a, b) => Math.abs(a.number - n) - Math.abs(b.number - n) || a.number - b.number)[0];
      h.say(`${n}번은 지금 쓰시는 셋톱에 없는 채널이에요. 가까운 ${c.number}번 ${c.name}${eul(c.name)} 보시려면 “${c.number}번 틀어줘”라고 말씀해 주세요.`);
      h.api(`번호로 틀기 ${n} → 셋톱 채널표에 없음 (지어내서 틀지 않음) · 가까운 ${c.number}번 안내`); draw(); return true; });
    // 07 취향 더하기·넓히기 카드: 서버가 고른 pick(바뀐 실시간 → LG 채널 → 실시간)을 '다음에 볼 프로그램'으로. 유튜브는 이유를 말할 수 없어 안 고름
    wrap("engSync", base => function () { const r = base.apply(this, arguments), z = h.ZONES[h.st.zi], e = z && z.eng, C = h.CHANGE, I = h.ENG.item || {};
      for (const d of ["deeper", "wider"]) { const t = e && e[d], c = C[d]; if (!c) continue;
        if (t && t.pick) { const n = h.engShort(t.pick.title); c.items = [[n, "새롭게 추가", h.engWhen(t.pick, 0)], ...c.items.filter(x => x[0] !== n).map(x => [x[0], "그대로 유지", x[2]])].slice(0, 3); }
        else if (e) { c.items = c.items.map(x => [x[0], "그대로 유지", x[2]]).sort((a, b) => ((I[a[0]] || {}).source === "youtube") - ((I[b[0]] || {}).source === "youtube"));
          if (t) c.why = "오늘은 이 취향으로 더 넣을 방송이 없어 지금 편성 그대로예요."; } }
      const dp = C.deeper && C.deeper.items[0], wd = C.wider && C.wider.items;   // 두 카드가 같은 방송이면 넓히기는 다른 칸을 앞으로 (12/11 사용자)
      if (dp && wd && wd[0] && wd[0][0] === dp[0]) { const k = wd.findIndex(x => x[0] !== dp[0]); if (k > 0) wd.unshift(...wd.splice(k, 1)); }
      return r; });
    wrap("dvNext", base => function (theme, title) { return title && h.ENG.plan && VID.none.has(title) ? null : base.apply(this, arguments); });
    wrap("openFx", base => function (zoneKey, items, then, solo) { const k = String(zoneKey || "").split("+")[0]; return base.call(this, zoneKey, items, then, solo || h.FX.some(t => t.key === k)); });   // 12/11 사용자: ZONE 기능은 그 ZONE 것 하나만 (탭 줄 없음)
    wrap("ytSync", base => function () { const r = base.apply(this, arguments); try { findVideo(); } catch (e) { console.error("find", e); } return r; });
    wrap("side", base => function (b) { return /^ch/.test(b) ? surf(b, x => base.call(this, x)) : base.apply(this, arguments); });
    { const row = h.VOICE.find(v => v[0] === "다음 방송 틀어줘");
      if (row) { const old = row[1]; row[1] = () => nextProgram(old);
        [...X("sheet").querySelectorAll("button")].filter(b => b.textContent === "“다음 방송 틀어줘”").forEach(b => { b.onclick = () => { X("sheet").classList.remove("open"); h.asVoice(row[1]); }; }); } }
    clockPaint(); setInterval(planTick, 20e3);
    wrap("setupDone", base => function () { const st = h.st;
      if (REMEMBER) try { localStorage.setItem(USER_KEY, JSON.stringify({genres: st.genres, picked: st.picked, at: Date.now()})); } catch { /* 기억 못 해도 그대로 진행 */ }
      return base.apply(this, arguments); });
    wrap("home", base => function () { closePanel(); S().prem = null; return base.apply(this, arguments); });
    wrap("mpLoad", base => function () { const r = base.apply(this, arguments); try { pointLoad(h.st.mp); } catch (e) { console.error("point", e); } return r; });
    // ZONE 기능 화면(레시피·여행 지도·취미): 실제 편성 칸은 이름이 잘려 있어('공연 전 필수 코스?!…') 전체 제목으로 물음 → 서버가 제목에 나온 곳·음식·취미로 답함.
    // 없는 요리법·가이드는 빈 틀 대신 그렇다고 알림 (12/11 검수)
    const fullOf = t => { const it = h.mpItem(t); return (it && it.title) || t; };
    const byTitle = e => /^제목에 나온/.test(((((e && (e.places || [])[0]) || (e && (e.dishes || [])[0]) || {}).sources || [])[0] || {}).title || "");
    const none = (name, r, v) => ({kind: "msg", lines: [`‘${name}’`, r.label], acts: [], note: v.note});
    // 12/11 사용자: ZONE 에서 기능을 열면 그 기능 결과(음식 ZONE = 레시피)가 바로 → 첫 칸에 음식·곳이 없으면 다음 칸으로 넘어가 처음 나오는 것을 보여 줌
    const PLAN_LABEL = "여행 계획 짜기 ✦";
    const firstHit = (fn, ok) => async function (t, ...rest) {
      const f = h.st.fx, v = await fn.call(this, t, ...rest);
      if (!f || !f.solo || ok(v)) return v;
      const list = h.fxTitles(h.FX[f.tab]);
      for (let k = 1; k < list.length; k++) { const i = (f.ti + k) % list.length, w = await fn.call(this, list[i], ...rest); if (ok(w)) { f.ti = i; return w; } }
      return v; };
    wrap("fxFood", base => firstHit(function (t) { return base.call(this, fullOf(t)); }, v => v && v.kind !== "msg"));
    wrap("fxRecipe", base => function (dish, pid, n, ctx) { return base.apply(this, arguments).then(v => {
      if (!v.r.steps.length) return none(dish, v.r, v);
      v.args = {dish, pid, ctx};   // 인분 ◀▶ (ZF.fxServings) 가 같은 음식을 다시 부를 때 씀
      // 12/11 사용자: 내 폰으로 보내기(무료) 창에서 장보기 목록·레시피를 고르고 인분을 바꿈 → v.sendOpts · ZF.fxSendPick(i) · ZF.fxServings(±1)
      const rec = v.lg && v.lg[1].send;
      v.sendOpts = [{id: "list", label: "장보기 목록", title: v.shareTitle, text: v.share}, ...(rec ? [{id: "recipe", label: "레시피", title: rec.title, text: rec.text}] : [])];
      const keep = SEND_PICK[0]; v.sendPick = Math.max(0, v.sendOpts.findIndex(o => o.id === keep)); pickSend(v, v.sendPick);
      if (ctx && byTitle(ctx.e)) v.why = `제목에 나온 ‘${dish}’${eul(dish)} ${v.r.servings}인분으로 정리했어요`;
      return v; }); });
    wrap("fxPlaces", base => firstHit(function (t, theme) { return base.call(this, fullOf(t), theme).then(v => {
      if (v.cards && v.cards.length && byTitle(v.e)) v.why = `영상 제목에 나온 곳이에요. 확인을 누르면 ${theme === "culture" ? "탐방 수첩에" : "가고 싶은 곳에"} 담겨요`;
      // 12/11 사용자: 여행 계획 짜기 = 유료 (예전 무료 '나들이 계획 짜 주기 ›' 자리를 바꿈) → 이용 방법(07.1) → 결과(13)
      if (v.cards && v.cards.length && theme === "travel" && !(v.acts || []).some(a => a[0] === PLAN_LABEL))
        v.acts = [[PLAN_LABEL, () => gate("여행 계획 짜기", () => { travelPlan(v); draw(); })], ...(v.acts || []).filter(a => !/^나들이 계획/.test(a[0]))];
      return v; }); }, v => v && v.cards && v.cards.length));
    wrap("fxHobby", base => function (t) { const full = fullOf(t); return base.call(this, full).then(v => {
      if (!v.r.steps.length) return none(t, v.r, v);
      if (v.r.topic !== full) v.why = `이 방송과 이어지는 ‘${v.r.topic}’, 오늘 10분만 따라 해 보세요`;
      return v; }); });
    wrap("mpAnswer", base => function () { const e = h.st.mp && h.st.mp.ep; return e && e.point ? pointAnswer(e) : base.apply(this, arguments); });
    wrap("render", base => function () {
      const st = h.st, z = S(); let p = z.panel;
      if (p && (h.SETUP() || st.s !== p.at)) { clearTimeout(timer); tok++; z.panel = p = null; }   // 다른 화면으로 넘어갔으면 판을 닫음
      if (p) { const flat = panelGrid(p).flat(); if (!flat.includes(p.f)) p.f = flat[0]; st.f = flat.indexOf(p.f); }
      base.apply(this, arguments);
      const tv = X("tv"), toast = st.toast ? `<div class="toast">${h.esc(st.toast)}</div>` : "";
      if (z.prem && (st.s === "s11" || st.s === "s13")) { if (st.s === "s13") premRun(); tv.innerHTML = paint(st.s, premVm(st.s)) + toast; }
      // 12/11 사용자 "만들고 있어요 너무 오래 걸린다": 처음 설정 2단계에서 프로그램을 고르는 대로(1.5초 멈추면) 그 취향 편성을 미리 부탁해 둠
      //   → '다음'을 누를 땐 이미 받았거나 만드는 중 (같은 취향이면 engFetch 가 한 번만 부름)
      if (st.s === "s01b" && h.ZAPI) { const k = JSON.stringify([st.genres, st.picked]);
        if (k !== PRE.k) { PRE.k = k; clearTimeout(PRE.t); PRE.t = setTimeout(() => { if (h.st.s === "s01b") h.engFetch(h.engReq()).catch(() => {}); }, 1500); } }
      const cap = z.cap; if (cap && Date.now() < cap.until && st.s !== "s10") tv.insertAdjacentHTML("beforeend",
        `<div class="el" style="left:210px;top:48px;width:1500px;box-sizing:border-box;white-space:normal;padding:20px 36px;border-radius:24px;background:rgba(11,17,32,.86);color:#fff;text-align:center;z-index:50">` +
        (cap.heard ? `<div style="font-size:28px;color:#C7CBD3">“${h.esc(cap.heard)}”</div>` : "") +
        (cap.say ? `<div style="font-size:34px;font-weight:600;margin-top:8px;line-height:1.35">${h.esc(cap.say)}</div>` : "") + `</div>`);
      if (z.fresh && h.ENG.waiting && st.s === "s03") tv.insertAdjacentHTML("beforeend",
        `<div class="el" style="left:0;top:0;width:1920px;height:1080px;background:#0B1120;display:flex;align-items:center;justify-content:center;color:#fff;font-size:44px;font-weight:600">고르신 취향으로 오늘 편성을 만들고 있어요…</div>`);
      if (p) tv.insertAdjacentHTML("beforeend", paint(p.kind, ZF.vm(p.kind)) + (p.kind === "drawer" && p.badge && !p.touched ? "" : toast));   // 완료 화면(04.4)은 위 배지가 알림
    });
    wrap("key", base => function (k) {
      const p = open();
      if (!p) return base.apply(this, arguments);
      p.touched = true; h.st.toast = "";
      if (k === "Home") { closePanel(); return base.apply(this, arguments); }
      if (k === "Escape") { if (p.kind === "make") makeBack(); else closePanel(); return draw(); }
      if (k === "Enter") return h.act(p.f);
      if (p.kind === "drawer") drawerKey(k); else p.f = moveIn(panelGrid(p), p.f, k);
      draw();
    });
    wrap("act", base => function (id) {
      const st = h.st, z = S(), p = z.panel; id = String(id == null ? "" : id);
      if (p) {
        if (!id.startsWith("zf:")) return;   // 판 뒤쪽 화면은 누르지 못함
        p.touched = true; st.toast = ""; p.f = id;
        if (p.kind === "drawer") drawerAct(id); else if (p.kind === "make") makeAct(id); else searchAct(id);
        return draw();
      }
      if (st.s === "s04" && id === "all") { st.toast = ""; openDrawer(); return draw(); }
      if (st.s === "s04" && id === "nmic") { st.toast = ""; openSearch(); return draw(); }
      if (st.s === "s10" && id === "adv" && premOpen()) return draw();
      if (z.gate && st.s === "s12") { st.toast = ""; gateAct(id); return draw(); }
      if (st.s === "fx" && id === "lg" && st.fx && st.fx.view && st.fx.view.kind === "recipe" && st.fx.view.lg && !st.fx.preview) return gate("스마트 가전으로 요리하기", () => base.call(this, id));
      if (z.prem && ["s11", "s12", "s13"].includes(st.s)) { st.toast = ""; if (premAct(st.s, id)) return draw(); }
      return base.apply(this, arguments);
    });
    wrap("back", base => function () { const z = S(), st = h.st;
      if (z.gate && st.s === "s12") { const g = z.gate; z.gate = null; st.s = g.from; st.f = g.f; return draw(); }
      if (z.gate && st.s === "ad") return;
      return base.apply(this, arguments); });
    wrap("voiceText", base => async function (text, alts) {
      text = String(text || "").trim(); if (!text) return;
      const p = open(), c = text.replace(/[\s.?!~]/g, "");
      if (p && p.kind === "make") { makeVoice(text); return HEARD(text, ""); }
      if (p && p.kind === "search" && !/^(닫아|닫기|취소|그만|뒤로|나가|홈)/.test(c)) { X("sheet").classList.remove("open");
        searchRun(text.replace(/\s*(을|를|좀)?\s*(찾아|검색)\s*(해)?\s*(줘|주세요|봐|줄래|줘요)?[.?!]*\s*$/, "").trim() || text, true); return HEARD(text, ""); }
      if (p && /^(닫아|닫기|취소|그만|뒤로|나가)/.test(c)) { X("sheet").classList.remove("open"); h.asVoice(() => closePanel(), "닫았어요."); tell(text, "do", "닫았어요."); draw(); return HEARD(text, "닫았어요."); }
      if (p) closePanel();
      const r = await base.call(this, text, alts || []);
      const a = r && r.status === "do" && r.actions && r.actions[0];
      if (a) onIntent(a);
      return r;
    });
    X("window.TVRemote.voice = voiceText");
    // 말하기 예시 줄(마이크 목록)에 새 문장 — 서버 없이 열어도 같은 판이 열림
    const more = [["나의 ZONE 보여줘", () => { if (openDrawer()) draw(); }], ["새 ZONE 만들어 줘", () => { if (openMake(null, false)) draw(); }], ["가요무대 찾아 줘", () => { if (openSearch("가요무대", true)) draw(); }]];
    const V = h.VOICE, sheet = X("sheet");
    more.forEach(([t, f]) => { V.push([t, f]); const b = document.createElement("button"); b.textContent = `“${t}”`; b.onclick = () => { sheet.classList.remove("open"); h.voiceText(t); }; sheet.appendChild(b); });
    if (REMEMBER && h.st.s !== "s00" && ZF.user()) ZF.resume();   // 이지 TV 홈(s00)이 있는 판에서는 테레비:ZONE 타일을 눌렀을 때 이어 감 (아래 act)
    if (REMEMBER) wrap("act", base => function (id) { if (h.st.s === "s00" && id === "ez0" && !h.st.genres.length && ZF.resume()) return; return base.apply(this, arguments); });
  };
})();
