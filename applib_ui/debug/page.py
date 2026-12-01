"""调试台页面：单文件 HTML，无 CDN、无前端构建

交互只有三件事：先选设备 → 点画面拾取元素 → 复制右边生成的 Elem。
"""

PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>applib-ui debug</title>
<style>
:root{
  --bg:#0f1319; --panel:#151b24; --panel2:#1b2230; --line:#252e3c;
  --fg:#e6edf6; --dim:#8b9bb0; --accent:#4ea1ff; --ok:#3ddc97; --warn:#ffcc66; --bad:#ff6b6b;
}
*{box-sizing:border-box}
/* 作者样式里的 display 会盖掉 [hidden] 的 UA 规则，必须显式声明 */
[hidden]{display:none !important}
html,body{height:100%;margin:0}
body{background:var(--bg);color:var(--fg);font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
button{font:inherit;color:var(--fg);background:var(--panel2);border:1px solid var(--line);
  border-radius:8px;padding:6px 12px;cursor:pointer;transition:.15s}
button:hover{border-color:#3a4759;background:#212a38}
button:disabled{opacity:.45;cursor:default}
button.primary{background:rgba(78,161,255,.16);border-color:#2f5f96;color:#bcdcff}
button.danger{background:rgba(255,107,107,.12);border-color:#6b3440;color:#ffb3b3}
code,pre,.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}

header{display:flex;align-items:center;gap:14px;padding:12px 20px;border-bottom:1px solid var(--line);
  background:var(--panel);position:sticky;top:0;z-index:20}
header h1{font-size:15px;margin:0;font-weight:600;letter-spacing:.3px}
header h1 b{color:var(--accent)}
#hud{display:flex;align-items:center;gap:10px;margin-left:auto;color:var(--dim);font-size:12.5px}
#hud .tag{background:var(--panel2);border:1px solid var(--line);border-radius:999px;padding:3px 10px}
#hud .tag b{color:var(--fg);font-weight:600}

main{display:grid;grid-template-columns:auto minmax(340px,560px);gap:16px;padding:16px 20px;
  align-items:start;justify-content:center;max-width:1020px;margin:0 auto}
#stage{position:relative;background:var(--panel);border:1px solid var(--line);border-radius:14px;
  padding:10px;display:flex;justify-content:center;overflow:hidden;align-self:start}
#shot{max-height:calc(100vh - 140px);max-width:min(46vw,420px);display:block;border-radius:8px;cursor:crosshair}
#overlay{position:absolute;pointer-events:none;border-radius:8px}
#box{position:absolute;border:2px solid var(--accent);background:rgba(78,161,255,.14);border-radius:4px;
  display:none;box-shadow:0 0 0 9999px rgba(0,0,0,.18)}
#stage.busy::after{content:"读取中…";position:absolute;right:18px;bottom:18px;background:rgba(0,0,0,.6);
  border:1px solid var(--line);border-radius:8px;padding:4px 10px;font-size:12px;color:var(--warn)}

aside{display:flex;flex-direction:column;gap:12px;min-width:0}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;overflow:hidden}
.card h2{margin:0;font-size:12px;font-weight:600;color:var(--dim);letter-spacing:.6px;text-transform:uppercase;
  padding:10px 14px;border-bottom:1px solid var(--line);display:flex;align-items:center;gap:8px}
.card .body{padding:12px 14px}
.kv{display:grid;grid-template-columns:76px 1fr;gap:4px 10px;font-size:12.5px}
.kv dt{color:var(--dim)}
.kv dd{margin:0;word-break:break-all}
.empty{color:var(--dim);font-size:12.5px;padding:6px 0}
pre.snippet{margin:0;background:#0c1016;border:1px solid var(--line);border-radius:10px;padding:10px 12px;
  font-size:12px;line-height:1.65;overflow:auto;white-space:pre;color:#cfe3ff}
.loc-list{display:flex;flex-direction:column;gap:6px;margin-top:10px}
.loc{display:flex;align-items:center;gap:8px;font-size:12px;background:var(--panel2);border:1px solid var(--line);
  border-radius:8px;padding:6px 8px}
.loc .k{color:var(--dim);min-width:74px}
.loc .v{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.loc .bad{color:var(--warn)}
.loc .dup{color:var(--dim);font-size:11px}
.loc button{padding:2px 8px;font-size:11px}
#tree{max-height:46vh;overflow:auto;font-size:12px;padding:6px 8px}
#tree .row{padding:2px 6px;border-radius:5px;cursor:pointer;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis;color:#c6d4e4}
#tree .row:hover{background:var(--panel2)}
#tree .row.on{background:rgba(78,161,255,.18);color:#dcecff}
#tree .row .c{color:#7fb3ff}
#tree .row .t{color:var(--dim)}
.toolbar{display:flex;flex-wrap:wrap;gap:8px}

/* 设备选择 */
#pick{max-width:900px;margin:34px auto;padding:0 20px 40px}
#pick h2{font-size:14px;color:var(--dim);font-weight:500;margin:22px 0 10px;letter-spacing:.4px}
#pick .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}
.dev{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 14px;cursor:pointer;
  transition:.15s;text-align:left}
.dev:hover{border-color:#3a5f8c;transform:translateY(-1px)}
.dev .top{display:flex;align-items:center;gap:8px;margin-bottom:6px}
.dev .pf{font-size:11px;border-radius:6px;padding:1px 7px;border:1px solid var(--line);color:var(--dim)}
.dev .pf.ios{color:#a9d5ff;border-color:#2f5f96;background:rgba(78,161,255,.1)}
.dev .pf.android{color:#a8f0c6;border-color:#2f6b4f;background:rgba(61,220,151,.1)}
.dev .nm{font-weight:600}
.dev .id{font-size:11.5px;color:var(--dim);word-break:break-all}
.dev .st{font-size:11.5px;color:var(--warn);margin-top:4px}
.tip{color:var(--dim);font-size:12.5px;background:var(--panel);border:1px dashed var(--line);
  border-radius:10px;padding:10px 14px;margin-top:18px}
#toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#221a1a;border:1px solid #6b3440;
  color:#ffc9c9;padding:8px 16px;border-radius:10px;font-size:13px;display:none;max-width:80vw;z-index:50}
</style>
</head>
<body>
<header>
  <h1>applib-ui <b>debug</b></h1>
  <div id="hud"></div>
</header>

<div id="pick">
  <div class="toolbar">
    <button id="reload">刷新设备列表</button>
  </div>
  <div id="devs"></div>
  <div class="tip">iOS 选中后会自动起隧道 + WDA + 端口转发（首次约 8~12 秒），不需要再单独执行命令；安卓直接连 uiautomator2。</div>
</div>

<main id="main" hidden>
  <section id="stage">
    <img id="shot" alt="device screen">
    <div id="overlay"><div id="box"></div></div>
  </section>
  <aside>
    <div class="card">
      <h2>当前元素</h2>
      <div class="body" id="nodeinfo"><div class="empty">在左侧画面上点一下，选中要定位的元素</div></div>
    </div>
    <div class="card">
      <h2>Elem 代码
        <button id="copy" style="margin-left:auto">复制</button>
      </h2>
      <div class="body">
        <pre class="snippet" id="snippet">—</pre>
        <div class="loc-list" id="locs"></div>
      </div>
    </div>
    <div class="card">
      <h2>控件树 <span id="treehint" style="font-weight:400;text-transform:none;letter-spacing:0"></span>
        <button id="retree" style="margin-left:auto">重新dump</button>
      </h2>
      <div id="tree"></div>
    </div>
  </aside>
</main>

<div id="toast"></div>

<script>
let S = {conn:false, mode:'pick', info:null, nodes:[], sel:-1, drag:null, home:false, homeHinted:false};

const $ = id => document.getElementById(id);
const hud = $('hud'), pick = $('pick'), main = $('main'), shot = $('shot');
const box = $('box'), stage = $('stage'), toastEl = $('toast');

function toast(msg){
  toastEl.textContent = msg;
  toastEl.style.display = 'block';
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { toastEl.style.display = 'none'; }, 4000);
}

async function api(path, body){
  const opt = body === undefined ? {} : {
    method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)
  };
  const r = await fetch(path, opt);
  const t = await r.text();
  let d;
  try { d = JSON.parse(t); } catch(_) { d = {ok:false, error:t.slice(0,300)}; }
  if (!r.ok && d.ok === undefined) d.ok = false;
  return d;
}

function esc(s){
  return String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
}

/* ---------- 设备选择 ---------- */
async function loadDevices(){
  $('devs').innerHTML = '<div class="empty">读取中…</div>';
  const d = await api('/api/devices');
  const groups = [['ios','iOS'], ['android','安卓']];
  let html = '';
  for (const [pf, label] of groups){
    const list = (d[pf] || []);
    html += '<h2>' + label + ' · ' + list.length + ' 台</h2>';
    if (!list.length){ html += '<div class="empty">没有发现设备（检查 USB 连接 / 是否已信任）</div>'; continue; }
    html += '<div class="grid">';
    for (const dev of list){
      html += '<button class="dev" data-pf="' + pf + '" data-id="' + esc(dev.id) + '">' +
              '<div class="top"><span class="pf ' + pf + '">' + label + '</span>' +
              '<span class="nm">' + esc(dev.name) + '</span></div>' +
              '<div class="id mono">' + esc(dev.id) + '</div>' +
              (dev.detail ? '<div class="id">' + esc(dev.detail) + '</div>' : '') +
              (dev.state && dev.state !== 'device' ? '<div class="st">状态：' + esc(dev.state) + '</div>' : '') +
              '</button>';
    }
    html += '</div>';
  }
  $('devs').innerHTML = html;
  for (const b of document.querySelectorAll('.dev')){
    b.onclick = () => connect(b.dataset.pf, b.dataset.id, b);
  }
}

async function connect(pf, id, btn){
  if (btn){ btn.disabled = true; btn.querySelector('.nm').textContent += ' · 连接中…'; }
  const d = await api('/api/connect', {platform: pf, id: id});
  if (!d.ok){ toast('连接失败：' + (d.error || '未知错误')); if (btn) btn.disabled = false; await loadDevices(); return; }
  S.conn = true; S.info = d.info;
  pick.hidden = true; main.hidden = false;
  renderHud(); refreshAll();
}

function isSpringboard(id){
  return !id || id === 'com.apple.springboard';
}

function renderHud(){
  if (!S.conn){ hud.innerHTML = ''; return; }
  const i = S.info;
  const cur = (i.app && (i.app.bundleId || i.app.package)) || '';
  const app = (S.home || isSpringboard(cur)) ? '系统桌面（切到 App 后点刷新）' : cur;
  hud.innerHTML =
    '<span class="tag">' + (i.platform === 'ios' ? 'iOS' : '安卓') + ' · <b>' + esc(i.id) + '</b></span>' +
    '<span class="tag">' + esc(app || '未获取') + '</span>' +
    '<span class="tag">' + i.win[0] + '×' + i.win[1] + ' 点 · 图 ' + i.img[0] + '×' + i.img[1] + ' · ×' + i.scale + '</span>' +
    '<button data-act="refresh">刷新</button>' +
    '<button data-act="home">Home</button>' +
    (i.platform === 'android' ? '<button data-act="back">返回</button>' : '') +
    '<button data-act="mode" class="' + (S.mode === 'pick' ? 'primary' : '') + '">' + modeText() + '</button>' +
    '<button data-act="drop" class="danger">断开</button>';
  for (const b of hud.querySelectorAll('button')){
    b.onclick = () => hudAct(b.dataset.act);
  }
}

/* 刷新 = 重新 dump 控件树 + 重新截图
   只换截图不换树的话，点选还在用上一屏的坐标，就会出现"点 App 却选中桌面图标"。
   iOS 复杂页面 dump 要几秒，所以整段挂 busy 提示，别让人以为卡死。 */
async function refreshAll(){
  stage.classList.add('busy');
  try { await loadTree(true); }
  catch(_){}
  finally { stage.classList.remove('busy'); }
  loadShot();
}

function modeText(){
  return {pick:'模式：拾取', tap:'模式：点按', swipe:'模式：滑动'}[S.mode];
}

async function hudAct(act){
  if (act === 'refresh'){ refreshAll(); return; }
  if (act === 'home'){ await api('/api/press', {name:'home'}); setTimeout(refreshAll, 700); return; }
  if (act === 'back'){ await api('/api/press', {name:'back'}); setTimeout(refreshAll, 700); return; }
  if (act === 'mode'){
    S.mode = {pick:'tap', tap:'swipe', swipe:'pick'}[S.mode];
    shot.style.cursor = S.mode === 'pick' ? 'crosshair' : 'pointer';
    renderHud(); return;
  }
  if (act === 'drop'){
    await api('/api/disconnect', {});
    S = {conn:false, mode:'pick', info:null, nodes:[], sel:-1, drag:null, home:false, homeHinted:false};
    main.hidden = true; pick.hidden = false;
    box.style.display = 'none';
    await loadDevices(); return;
  }
}

/* ---------- 画面 ---------- */
function loadShot(){
  stage.classList.add('busy');
  shot.src = '/api/shot?t=' + Date.now();
}

shot.onload = () => {
  stage.classList.remove('busy');
  const r = shot.getBoundingClientRect(), s = stage.getBoundingClientRect();
  const ov = $('overlay');
  ov.style.left = (r.left - s.left) + 'px';
  ov.style.top = (r.top - s.top) + 'px';
  ov.style.width = r.width + 'px';
  ov.style.height = r.height + 'px';
  if (S.sel >= 0) drawBox();
};

function drawBox(){
  const b = S.box;
  if (!b){ box.style.display = 'none'; return; }
  box.style.display = 'block';
  box.style.left = (b[0] * 100) + '%';
  box.style.top = (b[1] * 100) + '%';
  box.style.width = (b[2] * 100) + '%';
  box.style.height = (b[3] * 100) + '%';
}

function point(e){
  const r = shot.getBoundingClientRect();
  return {
    x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)),
    y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))
  };
}

shot.addEventListener('mousedown', e => {
  if (!S.conn) return;
  if (S.mode !== 'swipe') return;
  S.drag = point(e);
});

shot.addEventListener('mouseup', async e => {
  if (!S.conn) return;
  const p = point(e);
  if (S.mode === 'swipe'){
    if (!S.drag) return;
    const a = S.drag; S.drag = null;
    if (Math.abs(a.x - p.x) < 0.02 && Math.abs(a.y - p.y) < 0.02) return;
    await api('/api/swipe', {x1: a.x, y1: a.y, x2: p.x, y2: p.y});
    setTimeout(refreshAll, 800);
    return;
  }
  if (S.mode === 'tap'){
    await api('/api/tap', {x: p.x, y: p.y});
    setTimeout(refreshAll, 800);
    return;
  }
  await doPick(p.x, p.y);
});

async function doPick(fx, fy){
  const d = await api('/api/pick', {x: fx, y: fy});
  if (!d.ok){ toast(d.msg || d.error || '没找到元素'); return; }
  showNode(d);
}

function showNode(d){
  const n = d.node;
  S.sel = n.i;
  S.box = d.box;
  drawBox();
  const rows = [
    ['类名', n.cls], ['文案', n.text], ['resource-id', n.rid],
    ['content-desc', n.desc], ['label', n.label], ['name', n.name], ['value', n.value],
    ['坐标', n.rect[0] + ', ' + n.rect[1] + ' · ' + n.rect[2] + '×' + n.rect[3]]
  ].filter(r => r[1]);
  $('nodeinfo').innerHTML = '<dl class="kv">' +
    rows.map(r => '<dt>' + r[0] + '</dt><dd class="mono">' + esc(r[1]) + '</dd>').join('') + '</dl>';

  $('snippet').textContent = d.snippet;
  $('locs').innerHTML = d.candidates.map(c =>
    '<div class="loc"><span class="k">' + c.key + '</span>' +
    '<span class="v mono">' + esc(c.value) + '</span>' +
    (c.unique ? '' : '<span class="dup">不唯一</span>') +
    '<button data-v="' + esc(c.value) + '">复制</button></div>').join('');
  for (const b of $('locs').querySelectorAll('button')){
    b.onclick = () => copy(b.dataset.v);
  }
  highlightTree(n.i);
}

/* ---------- 控件树 ---------- */
async function loadTree(refresh){
  const d = await api('/api/tree', {refresh: !!refresh});
  const wasHome = S.home;
  S.nodes = d.nodes || [];
  S.home = !!d.home;
  if (S.home !== wasHome) renderHud();
  if (S.home && !S.homeHinted){
    S.homeHinted = true;
    toast('屏幕上现在是系统桌面：手机上切到 App，再点右上角「刷新」');
  }
  $('treehint').textContent = '· ' + S.nodes.length + ' 节点';
  const cap = 1500;
  const rows = [];
  for (let k = 0; k < Math.min(S.nodes.length, cap); k++){
    const n = S.nodes[k];
    const label = n.text || n.label || n.name || n.value || n.desc || '';
    rows.push('<div class="row" data-i="' + n.i + '" style="padding-left:' + (6 + n.d * 11) + 'px">' +
      '<span class="c">' + esc(n.cls) + '</span>' +
      (label ? ' <span class="t">' + esc(label.slice(0, 40)) + '</span>' : '') + '</div>');
  }
  $('tree').innerHTML = rows.join('') || '<div class="empty">没有节点</div>';
  for (const r of $('tree').querySelectorAll('.row')){
    r.onclick = async () => {
      const d2 = await api('/api/locate', {i: Number(r.dataset.i)});
      if (d2.ok) showNode(d2);
    };
  }
}

function highlightTree(i){
  const box = $('tree');
  for (const r of box.querySelectorAll('.row')){
    const on = Number(r.dataset.i) === i;
    r.classList.toggle('on', on);
    if (!on) continue;
    // 只滚 #tree 自己：scrollIntoView 会连整页一起滚，点画面时右边就"往上跳"
    const rb = r.getBoundingClientRect(), bb = box.getBoundingClientRect();
    if (rb.top < bb.top || rb.bottom > bb.bottom){
      box.scrollTop += (rb.top - bb.top) - box.clientHeight / 2 + r.offsetHeight / 2;
    }
  }
}

/* ---------- 杂项 ---------- */
async function copy(text){
  try {
    await navigator.clipboard.writeText(text);
    toast('已复制');
  } catch(_) {
    const ta = document.createElement('textarea');
    ta.value = text; document.body.appendChild(ta); ta.select();
    document.execCommand('copy'); ta.remove();
    toast('已复制');
  }
}

$('copy').onclick = () => copy($('snippet').textContent);
$('retree').onclick = () => loadTree(true);
$('reload').onclick = loadDevices;
window.addEventListener('resize', () => { if (S.conn) shot.onload(); });

loadDevices();
</script>
</body>
</html>
"""
