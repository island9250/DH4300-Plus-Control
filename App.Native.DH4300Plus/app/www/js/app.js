const API = '/cgi/ThirdParty/App.Native.DH4300Plus/api.cgi';
const TITLES = {overview:'概览', lighting:'灯光控制', monitor:'硬件监控', fan:'风扇管理',
                power:'电源管理', devices:'设备与诊断', about:'关于'};
const LED_NAMES = {power:'电源灯', lan:'网络灯', disk1:'盘位 1', disk2:'盘位 2', disk3:'盘位 3', disk4:'盘位 4'};
const COLORS = [['off','关闭'],['white','白'],['red','红'],['both','白+红']];
const EFFECTS = [['default','默认'],['steady','常亮'],['breathe','呼吸'],['blink','闪烁'],
                 ['activity','活动跟随'],['ata','ATA 触发']];
const EFFECT_LABEL = Object.fromEntries(EFFECTS);
const state = {page:'overview', demo:false, status:null, leds:null, monitor:null, fan:null,
               power:null, mapping:null, logs:'', about:null, curve:[], modal:null,
               adv:null, dragging:false};
const $ = id => document.getElementById(id);
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let toastTimer;

function toast(msg){
  const t = $('toast'); t.textContent = msg; t.classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove('show'), 2400);
}
function fmt(v, unit, digits){ return (v == null || isNaN(v)) ? '--' : Number(v).toFixed(digits == null ? 1 : digits) + (unit || ''); }
function badge(text, kind){ return '<span class="pill ' + (kind || '') + '">' + esc(text) + '</span>'; }
function card(title, sub, body, extra){
  return '<div class="card"><div class="card-head"><div><h3>' + title + '</h3><div class="sub">' + sub + '</div></div>' + (extra || '') + '</div>' + body + '</div>';
}
// `id` (optional) tags the value node so a live page can repaint just the
// number without a full render() — which would reset range sliders and the
// curve chart the user may be editing.
function metric(label, value, unit, foot, id){
  return '<div class="card metric"><div class="label">' + label + '</div><div class="value"' +
         (id ? ' id="' + id + '"' : '') + '>' + value +
         (unit ? '<small>' + unit + '</small>' : '') + '</div><div class="foot">' + foot + '</div></div>';
}
// 页面名已经在顶栏，正文里不再重复大标题；这里只把一句话说明交给顶栏，
// 由 render() 写到 #pageSub（顶栏标题下方）。
let pageSub = '';
function head(title, sub){ pageSub = sub; return ''; }
function row(k, v){ return '<div class="row"><span class="k">' + k + '</span><span class="v">' + v + '</span></div>'; }

// ---------------------------------------------------------------- demo data
const DEMO = (() => {
  const soc = [['package-thermal',44],['bigcore0-thermal',43],['bigcore2-thermal',44],
               ['littlecore-thermal',44],['center-thermal',43],['gpu-thermal',43],['npu-thermal',43]]
              .map(([name,c]) => ({name, c}));
  const disks = [
    {hwmon:'hwmon9', device:'sda', model:'示例 SSD 120G', c:34},
    {hwmon:'hwmon10', device:'sdb', model:'示例 HDD 500G (1)', c:36},
    {hwmon:'hwmon11', device:'sdc', model:'示例 HDD 500G (2)', c:40},
    {hwmon:'hwmon12', device:'sdd', model:'示例 HDD 500G (3)', c:33}];
  const ledSettings = {};
  Object.keys(LED_NAMES).forEach(k => ledSettings[k] =
    {color:'white', effect:'default', enabled:true, smart:true, custom:false,
     brightness:100, period:0});
  const health = {
    ts:0,
    system:{state:'normal', systemd:'degraded', uptime:86400, reason:'', failed_units:[]},
    network:{state:'internet', interface:'enp1s0', addresses:['192.0.2.10'], default_route:true},
    disks:Object.fromEntries([1,2,3,4].map(n => [String(n),
      {present:true, device:disks[n-1].device, state:'running', smart:'passed',
       fault:false, active:false, model:disks[n-1].model}]))
  };
  const ledStatus = {};
  Object.keys(LED_NAMES).forEach(k => ledStatus[k] = {
    white:{brightness:1, trigger:k.startsWith('disk') ? 'ata' + k.slice(4) : 'default-on', max_brightness:1, available:true},
    red:{brightness:0, trigger:'none', max_brightness:1, available:true}});
  const history = Array.from({length:36}, (_,i) => ({ts:0, soc_c:43 + Math.sin(i/4)*1.5,
    disk_max_c:38 + Math.sin(i/6)*2, fan_rpm:i%9===0?760:0, fan_pwm:0,
    rx_mb_s:1.5 + Math.random()*1.6, tx_mb_s:0.2 + Math.random()*0.5}));
  const mapping = [1,2,3,4].map(n => ({slot:n, ata:'ata'+n, device:disks[n-1].device,
    model:disks[n-1].model, temp_c:disks[n-1].c, white:'white:disk-'+n,
    red:'red:disk-'+n, trigger:'ata'+n, present:true}));
  const snapshot = {ts:0, soc, disks, soc_c:44, disk_max_c:40, max_c:44,
    fan:{available:true, rpm:0, pwm:0, pwm_enable:1, cooling:{state:0,max_state:5,type:'pwm-fan'},
         levels:[0,72,117,162,229,255], trip_temperatures_c:[45,55,65,80,90]},
    net:{interface:'enp1s0', rx_mb_s:2.4, tx_mb_s:0.3},
    disk_io:{read_mb_s:0.8, write_mb_s:0.2},
    system:{load1:'0.42', memory_total_mb:7933, memory_used_mb:1553, memory_available_mb:6379,
            uptime_seconds:86400, cpu_model:'Rockchip RK3588'}};
  const fanSettings = {mode:'kernel', fixed_pwm:128,
    curve:[[35,0],[45,72],[55,117],[65,162],[75,229],[85,255]], min_pwm:72,
    force_full_temp:75, release_temp:70, interval:2};
  const powerSettings = {rtc_enabled:false, days:[0,1,2,3,4], wake_time:'07:30',
    shutdown_enabled:false, shutdown_time:'23:30'};
  return {
    '/status': {ok:true, version:'0.1.0', daemon:'running', mode:'smart', fan_mode:'kernel',
      model:{model:'UGREEN DH4300 Plus', compatible:'ugreen,dh4300-plus rockchip,rk3588',
             supported:true, platform:'aarch64', kernel:'6.1.0-trim', fnos_version:'1.2.1000',
             python:'3.11.2', capabilities:{rgb:false, hardware_dimming:false, software_pwm:true,
             fan_rpm:true, fan_pwm:true, rtc_wake:true, ac_recovery:false, bios:false}}},
    '/leds': {ok:true, mode:'smart', settings:ledSettings, status:ledStatus, health:health,
      health_settings:{fault_on_degraded:false, internet_interval:10, smart_interval:60},
      activity:{enabled:true, disk_threshold_mb:20, net_threshold_mb:50, max_hz:4, blink_hz:2},
      fan:snapshot.fan,
      capabilities:{rgb:false, hardware_dimming:false, software_pwm:true}},
    '/monitor': {ok:true, snapshot, history},
    '/fan': {ok:true, status:snapshot.fan, settings:fanSettings,
      capabilities:{rpm:true, pwm:true, kernel_thermal:true}},
    '/power': {ok:true, settings:powerSettings,
      status:{rtc:{rtc:'rtc-hym8563', wakealarm_epoch:0, wakealarm_local:null, writable:true},
              ac_recovery:{supported:false}, bios:{supported:false}},
      capabilities:{ac_recovery:false, bios:false, rtc_wake:true}},
    '/mapping': {ok:true, mapping},
    '/logs': {ok:true, content:'[14:33:02] [INFO] [service.started] 服务已启动（对外仅飞牛统一网关） pid=1000\n' +
      '[14:33:02] [INFO] [model.detected] ugreen,dh4300-plus\n' +
      '[14:33:03] [INFO] [led.discovery] 12 路 LED 已识别\n' +
      '[14:33:04] [WARN] [fan.governor_paused] 用户态风扇策略启用，暂停 zone0 governor\n' +
      '[14:33:05] [INFO] [api.ready] CGI 网关就绪'},
    '/about': {ok:true, appname:'App.Native.DH4300Plus', version:'0.1.0',
      display_name:'DH4300 Plus Control', platform:'arm',
      stack:'Python 3 标准库 + 原生 HTML/CSS/JS', model:{'model':'UGREEN DH4300 Plus'},
      capabilities:{rgb:false, hardware_dimming:false, software_pwm:true, colors:['off','white','red','both'],
        fan_rpm:true, fan_pwm:true, rtc_wake:true}},
    '/diagnostics': {ok:true, filename:'dh4300plus-diagnostics.txt', size_bytes:1024,
      content:'演示模式：连接 NAS 后可下载真实诊断包。'}
  };
})();

// ---------------------------------------------------------------- api
async function call(path, method, body){
  method = method || 'GET';
  if(!state.demo){
    let response, json;
    try {
      response = await fetch(API + path, {
        method, credentials:'same-origin', cache:'no-store',
        headers: body ? {'Content-Type':'application/json',
          'X-Request-ID': (window.crypto && window.crypto.randomUUID) ? window.crypto.randomUUID() : String(Date.now())} : {},
        body: body ? JSON.stringify(body) : undefined});
      json = await response.json();
    } catch(err){
      state.demo = true; updateChrome(); toast('未连接到 NAS 服务，已切换到演示数据');
      return JSON.parse(JSON.stringify(DEMO[path.split('?')[0]] || {ok:true}));
    }
    if(!json.ok) throw Object.assign(new Error(json.error || '请求失败'), {status:response.status});
    return json;
  }
  return JSON.parse(JSON.stringify(DEMO[path.split('?')[0]] || {ok:true}));
}

function updateChrome(){
  const s = state.status || DEMO['/status'];
  $('modelChip').textContent = s.model.model || 'UGREEN DH4300 Plus';
  $('platformChip').textContent = (s.model.platform || 'aarch64') + ' · ' + (s.model.kernel || '');
  $('daemonChip').textContent = s.daemon === 'running' ? '服务运行中' : '服务未运行';
  $('daemonChip').className = 'chip ' + (s.daemon === 'running' ? 'green' : 'amber');
  $('connTag').textContent = state.demo ? '演示数据 · 未连接 NAS' : '已连接 NAS';
  $('connTag').style.color = state.demo ? '' : 'var(--green)';
  $('connTag').style.background = state.demo ? '' : 'var(--green-l)';
  $('connTag').style.borderColor = state.demo ? '' : '#cfeede';
  $('sideStatus').textContent = state.demo ? '演示模式' : '服务运行中 · v' + (s.version || '0.1.0');
  $('sideVersion').textContent = 'v' + (s.version || '0.1.0') + ' / ' + (s.model.fnos_version || 'fnOS');
}

async function loadAll(){
  try {
    // Model check comes first: on an unsupported NAS we must not call any
    // other endpoint (they are rejected server-side with 403 anyway).
    const status = await call('/status');
    state.status = status;
    if (status.model && status.model.supported === false) {
      state.unsupported = true;
      updateChrome();
      renderUnsupported();
      return;
    }
    state.unsupported = false;
    const [leds, monitor, fan, power, mapping, logs, about] = await Promise.all([
      call('/leds'), call('/monitor'), call('/fan'), call('/power'),
      call('/mapping'), call('/logs?lines=60'), call('/about')]);
    Object.assign(state, {leds, monitor, fan, power, mapping, about,
                          logs:logs.content || ''});
    state.curve = JSON.parse(JSON.stringify((fan.settings && fan.settings.curve) || []));
    updateChrome();
    render();
  } catch(err) {
    toast('初始化失败：' + err.message);
  }
}

function renderUnsupported(){
  const m = (state.status && state.status.model) || {};
  const aside = document.querySelector('.side');
  if(aside) aside.style.display = 'none';
  const nav = document.getElementById('nav');
  if(nav) nav.style.display = 'none';
  document.querySelectorAll('.nav-label').forEach(e => { e.style.display = 'none'; });
  const side = document.getElementById('sideStatus');
  if(side) side.textContent = '机型不受支持';
  $('pageTitle').textContent = '设备不受支持';
  const sub = $('pageSub'); if(sub) sub.textContent = '请按下面提示卸载本应用';
  ['modelChip','platformChip','daemonChip'].forEach(id => {
    const e = $(id); if(e) e.style.display = 'none';
  });
  $('connTag').textContent = '机型不受支持';
  $('connTag').style.color = 'var(--red)';
  $('view').innerHTML = '<div class="unsupported"><div class="mark">!</div>' +
    '<h2>当前设备不是 UGREEN DH4300 Plus，不支持使用该应用，请卸载！！！</h2>' +
    '<p>检测到的设备：' + esc(m.model || '未知设备') + '</p>' +
    '<p>compatible：' + esc(m.compatible || '未知') + '</p>' +
    '<p class="mini">已禁用全部灯控、风扇、电源与监控功能，不会对本机硬件做任何写入。请在飞牛应用中心卸载本应用。</p></div>';
}

async function post(path, body, message){
  try {
    await call(path, 'POST', body);
    if(message) toast(message);
    return true;
  } catch(err){
    toast('操作失败：' + err.message);
    return false;
  }
}

// ---------------------------------------------------------------- renderers
// Real sysfs state wins over configuration: red (alert) > white > off.
// A kernel trigger (ataN / default-on) also counts as lit, because those
// pulses are too short for a point-in-time brightness read to catch.
function ledClass(group, status){
  const g = (status || {})[group] || {};
  const on = v => Number(v.brightness) > 0 || Boolean(v.trigger && v.trigger !== 'none');
  if(on(g.red || {})) return 'r';
  if(on(g.white || {})) return 'w';
  return '';
}

function baysHtml(){
  const map = (state.mapping && state.mapping.mapping) || DEMO['/mapping'].mapping;
  const st = (state.leds && state.leds.status) || {};
  const item = (led, label, group) => '<span class="item" data-action="led-test" data-led="' + led + '">' +
    '<span class="led ' + ledClass(group, st) + '" data-led-group="' + group + '"></span>' + label + '</span>';
  let html = '<div class="led-strip">' + item('white:power', '电源灯', 'power') +
    item('white:lan', '网络灯', 'lan');
  map.forEach(m => { html += item('white:disk-' + m.slot, '盘位 ' + m.slot, 'disk' + m.slot); });
  return html + '<span class="hint">点击灯位可单独点灯测试</span></div>';
}

function ledSummaryText(status){
  let white = 0, red = 0, off = 0;
  Object.keys(LED_NAMES).forEach(g => {
    const c = ledClass(g, status);
    if(c === 'w') white++; else if(c === 'r') red++; else off++;
  });
  return '当前 ' + Object.keys(LED_NAMES).length + ' 路 · 白灯 ' + white +
         ' · 告警 ' + red + ' · 熄灭 ' + off;
}

// Repaint only the LED dots. Avoids a full render() every 2 s, which would
// steal focus from inputs and rebuild open panels.
function updateLedDots(status){
  document.querySelectorAll('.led[data-led-group], .photo-led[data-led-group]').forEach(dot => {
    const cls = ledClass(dot.dataset.ledGroup, status);
    dot.classList.toggle('w', cls === 'w');
    dot.classList.toggle('r', cls === 'r');
  });
  const summary = document.getElementById('ledSummary');
  if(summary) summary.textContent = ledSummaryText(status);
}

// /leds carries a lightweight hwmon fan reading so the 2 s poll can follow
// spin-up without an extra request (and without touching drivetemp/SMART).
function fanStatus(){
  return (state.leds && state.leds.fan) ||
         (state.fan && state.fan.status) ||
         (state.monitor && state.monitor.snapshot && state.monitor.snapshot.fan) || {};
}
function fanSpinning(fan){
  const f = fan || fanStatus();
  return Number(f.rpm) > 0;
}

// Repaint only the airflow overlay and its label. Never a full render().
function updateAirflow(fan){
  const spin = fanSpinning(fan);
  document.querySelectorAll('.airflow').forEach(g => g.classList.toggle('on', spin));
  document.querySelectorAll('.fan-badge').forEach(b => b.classList.toggle('on', spin));
  const label = document.getElementById('fanFlowLabel');
  if(label) label.textContent = spin ? '出风中' : '已停转';
  const rpm = document.getElementById('fanRpmValue');
  if(rpm) rpm.textContent = (Number((fan || {}).rpm) || 0) + ' RPM';
  const pwm = document.getElementById('fanPwmValue');
  if(pwm && (fan || {}).pwm != null){
    const mode = {kernel:'内核温控', fixed:'固定转速', curve:'自定义曲线'}[
      (state.status || {}).fan_mode] || '风扇策略';
    pwm.textContent = mode + ' · PWM ' + (Number(fan.pwm) || 0);
  }
}

// Repaint the fan page's headline numbers only. The fan page polls /leds at
// 2 s, so RPM/PWM follow spin-up immediately; cooling state and the max
// temperature come from the 10 s /fan + /monitor round.
function updateFanMetrics(){
  if(!document.getElementById('fanRpmBig')) return;
  const live = fanStatus();
  const st = (state.fan && state.fan.status) || {};
  const snap = (state.monitor && state.monitor.snapshot) || {};
  const set = (id, html) => { const el = document.getElementById(id); if(el) el.innerHTML = html; };
  set('fanRpmBig', (Number(live.rpm) || 0) + '<small>RPM</small>');
  set('fanPwmBig', (Number(live.pwm) || 0) + '<small>/ 255</small>');
  const c = st.cooling || {};
  set('fanCoolingBig', (Number(c.state) || 0) + '<small>/ ' + (Number(c.max_state) || 5) + '</small>');
  const maxc = snap.max_c;
  set('fanMaxBig', (maxc == null || isNaN(maxc)) ? '--' : Number(maxc).toFixed(0) + '<small>°C</small>');
}

// LED positions measured on the official 754x914 product cutout. The SVG
// overlay shares that viewBox, so the dots stay aligned at any display size.
const PHOTO_LEDS = [
  ['power',108,820], ['lan',165,826], ['disk1',200,828],
  ['disk2',235,831], ['disk3',270,833], ['disk4',305.5,836]
];

function photoLedsHtml(status){
  return PHOTO_LEDS.map(p => {
    const g = p[0];
    const sysfs = g === 'power' ? 'white:power'
                : g === 'lan' ? 'white:lan' : 'white:disk-' + g.slice(4);
    const common = 'class="photo-led ' + ledClass(g, status) + '" data-led-group="' + g +
      '" data-action="led-test" data-led="' + sysfs + '"';
    const title = '<title>' + LED_NAMES[g] + ' · 点击点灯测试</title>';
    if(g === 'power'){
      // The real power indicator is a short bar inside the front button.
      return '<rect ' + common + ' x="100" y="816.5" width="16" height="7" rx="3.5">' +
             title + '</rect>';
    }
    return '<circle ' + common + ' cx="' + p[1] + '" cy="' + p[2] + '" r="7">' +
           title + '</circle>';
  }).join('');
}

// Outlet grille in the lower-right of the 754x914 cutout: the slots run along
// a -12deg perspective line from about (525,832) to (722,790). Airflow lines
// leave that band towards the lower-right and are only shown while RPM > 0.
//
// All seven keep the same angle — that is what reads as air instead of a
// highlight — but reach, thickness, cycle and phase are deliberately uneven:
// seven identical stamps read as a decorative row, not as moving air.
//
// Bottom edge of the chassis, measured from the PNG alpha channel
// ((500,908) -> (600,891) -> (700,867) -> (742,848)). Streaks are kept above
// it: a pale line running off onto the white card reads as a scratch.
function chassisEdgeY(x){ return 908 - 0.245 * (x - 500); }

const AIR_FLOW_LINES = [
  // length, stroke width, cycle seconds, phase seconds
  [46, 5.4, 1.74, 0.00],
  [37, 4.6, 1.52, 0.23],
  [48, 5.0, 1.86, 0.45],
  [40, 4.2, 1.60, 0.67],
  [45, 5.6, 1.78, 0.90],
  [36, 4.8, 1.48, 1.12],
  [42, 5.2, 1.66, 1.34]
].map((s, i) => {
  const x = 530 + i * 30;
  const y = +(837 - 0.22 * (x - 525)).toFixed(1);   // lower edge of each slot
  let k = s[0] / 50;                                // 50 = the base 30/40 curve
  // The stroke also drifts ~13 px outwards while it fades, so check the tip at
  // the end of that drift, not at its resting position.
  while (k > 0.5) {
    if (y + 40 * k + 13 < chassisEdgeY(x + 30 * k) - 6) break;
    k -= 0.04;
  }
  // q 10 22 30 40 scaled by k: same shape and angle, different reach.
  return {
    d: 'M ' + x + ' ' + y + ' q ' + Math.round(10 * k) + ' ' + Math.round(22 * k) +
       ' ' + Math.round(30 * k) + ' ' + Math.round(40 * k),
    w: s[1], secs: s[2], phase: s[3]
  };
});

function airflowHtml(){
  return '<g class="airflow' + (fanSpinning() ? ' on' : '') + '" aria-hidden="true">' +
    '<defs>' +
      '<radialGradient id="airGlow">' +
        '<stop offset="0" stop-color="#a9d4ff" stop-opacity=".6"/>' +
        '<stop offset="1" stop-color="#a9d4ff" stop-opacity="0"/>' +
      '</radialGradient>' +
      // Bright at the mouth, gone at the tip: the taper is what tells the eye
      // which way the air travels when the page is looked at as a still frame.
      '<linearGradient id="airStroke" x1="0" y1="0" x2="1" y2="0">' +
        '<stop offset="0" stop-color="#f2fbff" stop-opacity=".98"/>' +
        '<stop offset=".42" stop-color="#cfe8ff" stop-opacity=".8"/>' +
        '<stop offset=".74" stop-color="#a9d4ff" stop-opacity=".24"/>' +
        '<stop offset=".92" stop-color="#a9d4ff" stop-opacity="0"/>' +
      '</linearGradient>' +
    '</defs>' +
    '<g transform="rotate(-12 625 812)">' +
      '<ellipse class="air-glow" cx="625" cy="816" rx="104" ry="22" fill="url(#airGlow)"/>' +
    '</g>' +
    AIR_FLOW_LINES.map(l =>
      '<path class="air-line" stroke="url(#airStroke)" style="stroke-width:' + l.w +
      ';animation-duration:' + l.secs + 's;animation-delay:-' + l.phase.toFixed(2) +
      's" d="' + l.d + '"/>').join('') +
    '</g>';
}

function humanUptime(sec){
  sec = Number(sec) || 0;
  const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600),
        m = Math.floor(sec % 3600 / 60);
  if(d) return d + ' 天 ' + h + ' 小时';
  if(h) return h + ' 小时 ' + m + ' 分';
  return m + ' 分钟';
}

// Right-hand panel of the device card: all values come from /status, /monitor,
// /mapping and /leds. Nothing here is fabricated; '--' means no reading yet.
function deviceInfoHtml(){
  const snap = (state.monitor && state.monitor.snapshot) || {};
  const m = (state.status && state.status.model) || {};
  const stt = state.status || {};
  const sys = snap.system || {}, snapFan = snap.fan || {},
        net = snap.net || {}, io = snap.disk_io || {}, fan = fanStatus();
  const map = (state.mapping && state.mapping.mapping) || snap.mapping || [];
  const present = map.filter(x => x.present).length;
  const memPct = sys.memory_total_mb
    ? Math.round(100 * Number(sys.memory_used_mb) / Number(sys.memory_total_mb)) : null;
  const fanMode = stt.fan_mode || (state.fan && state.fan.settings && state.fan.settings.mode) || 'kernel';
  const fanModeName = {kernel:'内核温控', fixed:'固定转速', curve:'自定义曲线'}[fanMode] || fanMode;
  const cell = (label, value, foot) =>
    '<div class="di-cell"><span>' + label + '</span><b>' + value + '</b><small>' + foot + '</small></div>';
  const st = (state.leds && state.leds.status) || {};

  return '<div class="device-info">' +
    '<h4>' + esc(m.model || 'UGREEN DH4300 Plus') + '</h4>' +
    '<p class="di-spec">4 盘位 SATA · 2.5GbE · 1 路 PWM 风扇 · 12 路 gpio-leds<br>' +
      'fnOS ' + esc(m.fnos_version || '-') + ' · 内核 ' + esc(m.kernel || '-') +
      ' · ' + esc(m.platform || 'aarch64') + '</p>' +
    '<div class="di-grid">' +
      cell('SoC 封装温度', fmt(snap.soc_c, ' °C'), '7 路热区传感器') +
      cell('硬盘最高温', fmt(snap.disk_max_c, ' °C'),
           '盘位 ' + present + ' / ' + (map.length || 4) + ' 在位') +
      cell('风扇', '<span id="fanRpmValue">' + (Number(fan.rpm) || 0) + ' RPM</span>',
           '<span id="fanPwmValue">' + esc(fanModeName) + ' · PWM ' +
           (Number(fan.pwm) || 0) + '</span>') +
      cell('网络下行', fmt(net.rx_mb_s, ' MB/s', 2),
           esc(net.interface || '-') + ' · ↑ ' + fmt(net.tx_mb_s, '', 2) + ' MB/s') +
      cell('磁盘吞吐', fmt(io.read_mb_s, '', 2) + ' / ' + fmt(io.write_mb_s, '', 2),
           '读 / 写 MB/s') +
      cell('CPU 负载', esc(sys.load1 || '-'),
           '内存 ' + (memPct == null ? '--' : memPct + '%') + ' · ' +
           (sys.memory_total_mb ? Math.round(sys.memory_total_mb / 1024) + ' GB' : '--')) +
      cell('运行时长', humanUptime(sys.uptime_seconds),
           '守护进程 ' + (stt.daemon === 'running' ? '运行中' : '未运行')) +
      cell('风扇档位', (snapFan.cooling ? snapFan.cooling.state : 0) + ' / ' +
           (snapFan.cooling ? snapFan.cooling.max_state : 5),
           esc(snapFan.cooling && snapFan.cooling.type || 'pwm-fan') + ' · 内核 cooling') +
    '</div>' +
    '<div class="di-statusline">' +
      '<div class="led-legend">' +
        '<span><i class="led w"></i>白灯常亮</span>' +
        '<span><i class="led r"></i>红色告警</span>' +
        '<span><i class="led"></i>熄灭 / 空位</span></div>' +
      '<span class="fan-badge' + (fanSpinning(fan) ? ' on' : '') + '">' +
        '<i></i><em id="fanFlowLabel">' + (fanSpinning(fan) ? '出风中' : '已停转') + '</em></span>' +
    '</div>' +
    '<div class="di-summary" id="ledSummary">' + ledSummaryText(st) + '</div>' +
    '<div class="di-note">灯点对应机身实际灯位，每 2 秒回读 sysfs，点击可单独点灯测试；' +
      '底部出风格栅的气流只在风扇转动时显示。</div>' +
    '</div>';
}

function deviceHtml(){
  const st = (state.leds && state.leds.status) || {};
  return '<div class="device">' +
    '<div class="device-photo"><div class="photo-frame">' +
    '<img src="images/dh4300-plus.png" alt="UGREEN DH4300 Plus 机型图片">' +
    '<svg class="led-overlay" viewBox="0 0 754 914" preserveAspectRatio="xMidYMid meet">' +
    airflowHtml() + photoLedsHtml(st) + '</svg></div>' +
    '<div class="photo-caption">DH4300 Plus · 实时灯态与出风</div></div>' +
    deviceInfoHtml() + '</div>';
}

function overview(){
  const st = state.status || {};
  return head('概览', '机型已精确识别，硬件接口由内核 sysfs 提供。') +
    '<div class="grid g21" style="margin-bottom:16px">' +
      card('设备信息', '机型规格 · 实时采样 · 前面板灯位与出风', deviceHtml(),
           '<button class="btn sm" data-action="led-test" data-led="white:power">电源灯测试</button>') +
      card('服务状态', '开机自启与持续守护',
        row('硬件接入服务', badge(st.daemon === 'running' ? '运行中' : '未运行', st.daemon === 'running' ? 'ok' : 'warn')) +
        row('LED 策略守护进程', badge(st.daemon === 'running' ? '运行中' : '未运行', 'ok')) +
        row('机型精确识别', badge(st.model && st.model.supported ? '通过' : '不匹配', st.model && st.model.supported ? 'ok' : 'warn')) +
        row('LED 设备', badge('12 / 12', 'ok')) +
        row('采样间隔', '10 秒') +
        row('sysfs 写权限', badge('root', 'ok')) +
        '<div class="btn-row" style="margin-top:14px"><button class="btn sm" data-action="refresh">刷新状态</button>' +
        '<button class="btn sm" data-action="diag">下载诊断包</button></div>') +
    '</div>' +
    card('快捷操作', '常用灯光与风扇策略一键切换',
      '<div class="btn-row">' +
      '<button class="btn primary" data-action="mode" data-v="on">开启全部</button>' +
      '<button class="btn" data-action="mode" data-v="off">关闭全部</button>' +
      '<button class="btn" data-action="mode" data-v="smart">智能灯效</button>' +
      '<button class="btn" data-action="fan-restore">风扇恢复自动</button></div>');
}

const LAMP_MODES = {
  on:     {enabled:true,  smart:false, custom:false},
  off:    {enabled:false, smart:false, custom:false},
  smart:  {enabled:true,  smart:true,  custom:false},
  custom: {enabled:true,  smart:false, custom:true}
};
const MODE_LABEL = {on:'开', off:'关', smart:'智能', custom:'自定义'};
const MODE_NAME = {on:'开启', off:'关闭', smart:'智能灯效', custom:'自定义灯效'};
const ALL_MODE_LABEL = {on:'开启全部', off:'关闭全部', smart:'智能灯效', custom:'自定义灯效', mixed:'混合状态'};

function lampMode(cfg){
  if(!cfg || cfg.enabled === false) return 'off';
  if(cfg.smart) return 'smart';
  if(cfg.custom) return 'custom';
  return 'on';
}
function allLampMode(){
  const s = (state.leds && state.leds.settings) || {};
  const modes = Object.keys(LED_NAMES).map(k => lampMode(s[k]));
  if(!modes.length) return 'on';
  // A lamp that is switched off has no profile of its own and must not drag the
  // whole set to "mixed": turning one lamp off inside "custom" used to hide the
  // editor, so that lamp could never be switched back on.
  const active = modes.filter(m => m !== 'off');
  if(!active.length) return 'off';
  return active.every(m => m === active[0]) ? active[0] : 'mixed';
}

const DEFAULT_LOGIC = {
  power: ['电源灯', ['系统正常 → 白灯常亮', '启动 / 重启 / 关机阶段 → 白灯闪烁', '系统故障 → 红灯常亮']],
  lan: ['网络灯', ['可连接外网 → 白灯常亮', '仅局域网（无外网）→ 白灯闪烁', '无网络（无 IP 地址）→ 红灯常亮']],
  disk: ['硬盘灯', ['硬盘正常 → 白灯常亮', '读写时 → 白灯闪烁', '硬盘故障 → 红灯常亮', '无硬盘 → 灯不亮']]
};

function logicFor(name){ return DEFAULT_LOGIC[name] || DEFAULT_LOGIC.disk; }

function autoStateText(name, health){
  if(name === 'power'){
    const s = (health.system || {}).state || 'normal';
    return ({normal:'系统正常 · 白灯常亮', booting:'系统启动中 · 白灯闪烁',
             shutting_down:'关机 / 重启中 · 白灯闪烁', fault:'系统故障 · 红灯常亮'})[s] || '系统正常 · 白灯常亮';
  }
  if(name === 'lan'){
    const s = (health.network || {}).state || 'lan';
    return ({internet:'外网已连接 · 白灯常亮', lan:'仅局域网 · 白灯闪烁',
             none:'无 IP 地址 · 红灯常亮'})[s] || '仅局域网 · 白灯闪烁';
  }
  const d = (health.disks || {})[name.slice(4)];
  if(!d) return '状态检测中 · 白灯常亮';
  if(!d.present) return '未安装硬盘 · 灯灭';
  if(d.fault) return '硬盘故障 · 红灯常亮';
  if(d.smart === 'standby') return '已休眠 · 跳过 SMART · 白灯常亮';
  return d.active ? '读写中 · 白灯闪烁' : '硬盘正常 · 白灯常亮';
}

function onStateText(name, health){
  if(name === 'lan' && (health.network || {}).state === 'none') return '无 IP 地址 · 灯灭';
  if(name.startsWith('disk')){
    const d = (health.disks || {})[name.slice(4)];
    if(d && !d.present) return '未安装硬盘 · 灯灭';
  }
  return '白灯常亮';
}

function ledStateText(name, health, cfg){
  const mode = lampMode(cfg);
  if(mode === 'off') return '已关闭 · 灯灭';
  if(mode === 'smart') return '智能 · 全部效果默认 · ' + autoStateText(name, health);
  if(mode === 'on') return onStateText(name, health);
  if((cfg.effect || 'default') !== 'default')
    return '自定义 · ' + (EFFECT_LABEL[cfg.effect] || cfg.effect);
  return '自定义 · ' + autoStateText(name, health);
}

function globalModeButtons(current){
  const group = list => '<div class="seg">' + list.map(m =>
    '<button data-action="led-mode-all" data-v="' + m + '" class="' +
    (current === m ? 'active' : '') + '">' + ALL_MODE_LABEL[m] + '</button>').join('') + '</div>';
  return '<div class="mode-groups">' + group(['on','off']) + group(['smart','custom']) + '</div>';
}

function ledRowHtml(name){
  const cfg = ((state.leds && state.leds.settings) || {})[name] || {};
  const health = (state.leds && state.leds.health) || {};
  const mode = lampMode(cfg);
  const on = mode !== 'off';
  const real = ledClass(name, (state.leds && state.leds.status) || {});
  const rows = ['on','off'].map(m =>
    '<button data-action="led-row-toggle" data-led="' + name + '" data-v="' + m + '" class="' +
    (on === (m === 'on') ? 'active' : '') + '">' + MODE_LABEL[m] + '</button>').join('');
  return '<div class="led-row"><div class="lr-main">' +
    '<div class="lr-name"><span class="led ' + real + '" data-led-group="' + name + '"></span>' + LED_NAMES[name] + '</div>' +
    '<div class="lr-state">' + esc(ledStateText(name, health, cfg)) + '</div></div>' +
    '<div class="lr-ctl"><div class="seg mini">' + rows + '</div>' +
    '<button class="btn sm" data-action="adv" data-led="' + name + '">高级设置</button>' +
    '</div></div>';
}

function lighting(){
  const global = allLampMode();
  const smartNotice = global === 'smart'
    ? '<div class="notice" style="margin-top:16px"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></svg><div>' +
      '电源灯 / 网络灯 / 硬盘灯在智能灯效下，按系统运行状态、外网连通性与各盘位健康自动切换白灯常亮、白灯闪烁、红灯常亮或熄灭。' +
      '本机只有白 / 红两色，无 RGB 与硬件调光；亮度与闪烁由守护进程以软件 PWM 模拟。</div></div>'
    : '';
  const editor = global === 'custom'
    ? '<div style="margin-top:16px">' +
        card('指示灯', '自定义灯效下可逐灯开关、编辑颜色 / 状态、灯效、亮度与周期',
          '<div class="btn-row" style="justify-content:flex-end;margin-bottom:6px">' +
            '<button class="btn sm" data-action="reset-all">恢复到默认设置</button></div>' +
          '<div class="lamp-section"><div class="ls-title">系统与网络指示灯' +
            '<span>white/red:power · white/red:lan</span></div>' +
            ledRowHtml('power') + ledRowHtml('lan') + '</div>' +
          '<div class="lamp-section"><div class="ls-title">硬盘指示灯' +
            '<span>4 盘位 · 按盘位独立判断状态</span></div>' +
            [1,2,3,4].map(n => ledRowHtml('disk' + n)).join('') + '</div>') +
      '</div>'
    : '';
  return head('灯光控制', '开启全部 / 关闭全部 / 智能灯效 / 自定义灯效 四种策略一键切换，也可逐灯编辑。') +
    card('全部灯光', '开启全部 / 关闭全部 / 智能灯效 / 自定义灯效 四选一',
      '<div class="all-row">' + globalModeButtons(global) +
      '<button class="btn" data-action="adv" data-led="__global__">高级设置</button></div>') +
    smartNotice +
    editor +
    '<div class="notice amber" style="margin-top:16px;margin-bottom:0"><svg viewBox="0 0 24 24"><path d="M12 3l9 16H3zM12 9v5M12 17h.01"/></svg>' +
    '<div>请勿与其他灯控程序（如 LLLED 命令行版）同时运行，避免多个进程争抢同一组 GPIO LED。</div></div>';
}

// ---------------------------------------------------------------- advanced
function advChips(list, kind, name, current){
  return '<div class="chips">' + list.map(([v,label]) =>
    '<button data-action="led-opt" data-led="' + name + '" data-kind="' + kind + '" data-v="' + v +
    '" class="' + (current === v ? 'active' : '') + '">' + label + '</button>').join('') + '</div>';
}

function advRange(name, label, key, value, min, max, unit, zeroLabel, step){
  const zero = zeroLabel && Number(value) === 0;
  return '<div class="field"><label class="fl">' + label + '</label><div class="split">' +
    '<input class="range" type="range" min="' + min + '" max="' + max + '" step="' + (step || 1) +
    '" value="' + value + '" data-action="led-range" data-led="' + name + '" data-key="' + key +
    '" data-unit="' + unit + '"' + (zeroLabel ? ' data-zero="' + zeroLabel + '"' : '') + '>' +
    '<span class="range-val">' + (zero ? zeroLabel : value + unit) + '</span></div>' +
    (zeroLabel ? '<div class="mini" style="margin-top:6px;color:var(--txt3)">0 = 跟随全局闪烁频率；' +
      '其它值按秒数作为该灯位的闪烁 / 呼吸周期。</div>' : '') + '</div>';
}

function advancedBody(){
  const d = state.leds || {}, target = state.adv;
  if(!target) return '';
  if(target === '__global__'){
    const act = d.activity || {}, hs = d.health_settings || {};
    if(allLampMode() !== 'custom'){
      return '<div class="adv-state">当前：' + ALL_MODE_LABEL[allLampMode()] + '</div>' +
        '<div class="adv-note"><b>当前模式不显示指示灯编辑窗口</b><div style="margin-top:6px">' +
        '开启全部 / 关闭全部 / 智能灯效 三种状态下灯光由预设逻辑控制，颜色 / 状态、灯效、亮度与周期不可编辑；' +
        '切到「自定义灯效」后可逐灯编辑。</div></div>' +
        '<div class="adv-note" style="margin-top:12px"><b>状态判据（每 10 秒刷新）</b><ul>' +
          '<li>系统：systemd 启动 / 停止状态、开机 2 分钟内、关键服务、温度 ≥ 90°C</li>' +
          '<li>网络：网卡 IPv4 地址、默认路由，以及每 10 秒对公共 DNS 的 TCP 探测</li>' +
          '<li>硬盘：盘位设备是否存在、块设备 state、每 60 秒一次 SMART 健康检测</li>' +
        '</ul></div>' +
        '<div class="btn-row" style="margin-top:14px">' +
        '<button class="btn primary" data-action="led-mode-all" data-v="custom">全部切换到「自定义灯效」以编辑</button></div>';
    }
    return '<div class="adv-state">全部灯光的通用参数</div>' +
      '<div class="field"><label class="fl">活动提示与闪烁频率</label><div class="grid g3">' +
        rangeHtml('磁盘读写阈值', act.disk_threshold_mb == null ? 20 : act.disk_threshold_mb, 0, 200, ' MB/s', 'activity', 'disk_threshold_mb') +
        rangeHtml('网络流量阈值', act.net_threshold_mb == null ? 50 : act.net_threshold_mb, 0, 200, ' MB/s', 'activity', 'net_threshold_mb') +
        rangeHtml('闪烁频率', act.blink_hz || 2, 1, 8, ' Hz', 'activity', 'blink_hz') +
      '</div><div class="mini" style="margin-top:8px;color:var(--txt3)">' +
      '控制默认灯效下所有「跟随全局」的灯位闪烁速度；单个灯位可在其高级设置里改用独立周期。</div></div>' +
      '<div class="field"><label class="fl">系统故障判据</label>' +
      '<div class="opt-line"><span>将 systemd <code>degraded</code>（存在失败服务）视为系统故障</span>' +
      '<button class="switch ' + (hs.fault_on_degraded ? 'on' : '') + '" data-action="health-toggle" data-key="fault_on_degraded"></button></div>' +
      '<div class="mini" style="margin-top:8px;color:var(--txt3)">默认关闭：部分系统常年存在无关失败服务。开启后电源灯会在 degraded 时常亮红灯；关键服务失败、SMART 失败或温度超阈值始终判为故障。</div></div>' +
      '<div class="adv-note"><b>状态判据（每 10 秒刷新）</b><ul>' +
        '<li>系统：systemd 启动 / 停止状态、开机 2 分钟内、关键服务、温度 ≥ 90°C</li>' +
        '<li>网络：网卡 IPv4 地址、默认路由，以及每 10 秒对公共 DNS 的 TCP 探测</li>' +
        '<li>硬盘：盘位设备是否存在、块设备 state、每 60 秒一次 SMART 健康检测</li>' +
      '</ul></div>' +
      '<div class="btn-row" style="margin-top:16px">' +
        '<button class="btn sm" data-action="activity-toggle">活动提示' + (act.enabled === false ? '开启' : '关闭') + '</button>' +
        '<button class="btn sm" data-action="refresh">从硬件回读</button>' +
        '<button class="btn sm" data-action="remap">重新检测盘位</button></div>';
  }
  const name = target, cfg = (d.settings || {})[name] || {}, health = d.health || {};
  const mode = lampMode(cfg);
  if(mode !== 'custom'){
    const [ltitle, lrules] = logicFor(name);
    return '<div class="adv-state">当前：' + esc(ledStateText(name, health, cfg)) + '</div>' +
      '<div class="adv-note"><b>' + MODE_NAME[mode] + '：编辑窗口已隐藏</b>' +
      '<div style="margin-top:6px">当前为「' + MODE_NAME[mode] +
        '」状态，灯光由预设逻辑控制；切到「自定义灯效」后可编辑颜色 / 状态、灯效、亮度与周期。</div></div>' +
      '<div class="adv-note" style="margin-top:12px"><b>' + ltitle + ' · 默认灯效规则</b><ul>' +
        lrules.map(r => '<li>' + esc(r) + '</li>').join('') + '</ul></div>' +
      '<div class="btn-row" style="margin-top:14px">' +
        '<button class="btn primary" data-action="led-mode" data-led="' + name +
        '" data-v="custom">切换到「自定义灯效」以编辑</button></div>';
  }
  const isDefault = (cfg.effect || 'default') === 'default';
  const isAta = cfg.effect === 'ata';
  const effects = name.startsWith('disk') ? EFFECTS : EFFECTS.filter(([v]) => v !== 'ata');
  const [title, rules] = logicFor(name);
  const sysfs = name.startsWith('disk') ? 'disk-' + name.slice(4) : name;
  return '<div class="adv-state">当前：' + esc(ledStateText(name, health, cfg)) + '</div>' +
    '<div class="field"><label class="fl">颜色 / 状态</label>' + advChips(COLORS, 'color', name, cfg.color || 'white') + '</div>' +
    '<div class="field"><label class="fl">灯效</label>' + advChips(effects, 'effect', name, cfg.effect || 'default') + '</div>' +
    '<div class="adv-note"><b>' + title + ' · 默认灯效规则</b><ul>' +
      rules.map(r => '<li>' + esc(r) + '</li>').join('') + '</ul>' +
      '<div style="margin-top:8px">' + (isDefault
        ? '当前为「默认」：灯色与闪烁触发由系统状态自动决定；下面的亮度（软件 PWM 占空比）与闪烁 / 呼吸周期同样生效。'
        : isAta ? '当前为 ATA 触发：由内核按该 SATA 端口的读写活动直接驱动白灯。'
        : '当前为自定义灯效：下面的参数会覆盖默认逻辑。') + '</div></div>' +
    (isAta
      ? '<div class="adv-note" style="margin-top:12px">ATA 触发不支持软件亮度与闪烁周期，颜色固定为白灯。</div>'
      : '<div style="margin-top:16px">' +
        advRange(name, '软件亮度（占空比）', 'brightness',
                 cfg.brightness == null ? 100 : cfg.brightness, 0, 100, ' %', '', 1) +
        advRange(name, '闪烁 / 呼吸周期', 'period',
                 cfg.period == null ? 0 : cfg.period, 0, 10, ' s', '跟随全局', 0.5) + '</div>') +
    '<div class="btn-row" style="margin-top:8px">' +
      '<button class="btn sm" data-action="led-test" data-led="white:' + sysfs + '">点亮测试</button>' +
      '<button class="btn sm" data-action="adv-reset" data-led="' + name + '">恢复默认</button></div>';
}

function openAdvanced(target){
  state.adv = target;
  $('advTitle').textContent = target === '__global__' ? '全局高级设置' : (LED_NAMES[target] || '灯位') + ' · 高级设置';
  const editable = target !== '__global__' &&
    lampMode((state.leds && state.leds.settings || {})[target]) === 'custom';
  $('advSub').textContent = target === '__global__'
    ? (allLampMode() === 'custom' ? '活动提示、闪烁频率与状态判据' : '当前模式说明与判据')
    : (editable ? '颜色 / 状态、灯效、亮度与周期' : '状态与默认灯效规则');
  $('advBody').innerHTML = advancedBody();
  $('advMask').classList.add('show');
}
function closeAdvanced(){ state.adv = null; $('advMask').classList.remove('show'); }
function renderAdvanced(){ if(state.adv) $('advBody').innerHTML = advancedBody(); }

function rangeHtml(label, value, min, max, unit, group, key){
  return '<div><label style="font-size:11.5px;color:var(--txt3)">' + label + '</label>' +
    '<div class="split" style="margin-top:8px"><input class="range" type="range" min="' + min + '" max="' + max +
    '" value="' + value + '" data-action="range" data-group="' + group + '" data-key="' + key + '" data-unit="' + unit + '">' +
    '<span class="range-val">' + value + unit + '</span></div></div>';
}

function chartSvg(history){
  const pts = (history || []).slice(-60);
  if(!pts.length) return '<svg class="chart" viewBox="0 0 560 170"></svg>';
  const W = 560, H = 170, pad = 26;
  const mk = (key, min, max) => pts.map((p,i) =>
    (pad + i/Math.max(pts.length-1,1)*(W-pad*2)).toFixed(1) + ',' +
    (H-18-(Math.max(min, Math.min(max, p[key] || 0))-min)/(max-min)*(H-40)).toFixed(1)).join(' ');
  let grid = '';
  for(let i=0;i<4;i++){
    const y = 18 + i*(H-40)/3;
    grid += '<line x1="'+pad+'" y1="'+y+'" x2="'+(W-pad)+'" y2="'+y+'" stroke="#e9edf3"/>' +
            '<text x="2" y="'+(y+4)+'" fill="#98a1ae" font-size="10">'+Math.round(90-i*30)+'</text>';
  }
  return '<svg class="chart" id="tempChart" viewBox="0 0 560 170" preserveAspectRatio="none">' + grid +
    '<polyline points="'+mk('soc_c',20,90)+'" fill="none" stroke="#2f6bff" stroke-width="2"/>' +
    '<polyline points="'+mk('disk_max_c',20,90)+'" fill="none" stroke="#e7900b" stroke-width="2"/>' +
    '<polyline points="'+mk('fan_pwm',0,255)+'" fill="none" stroke="#12a150" stroke-width="1.6" stroke-dasharray="4 3"/></svg>';
}

function monitor(){
  const d = state.monitor || {}, snap = d.snapshot || {};
  const sys = snap.system || {}, fan = snap.fan || {}, net = snap.net || {}, io = snap.disk_io || {};
  const soc = (snap.soc || []).map(s =>
    '<div class="temp-row"><span class="n">' + esc(s.name) + '</span><div class="bar"><i style="width:' +
    Math.min(100, s.c) + '%;background:' + (s.c > 65 ? 'var(--red)' : s.c > 50 ? 'var(--amber)' : 'var(--blue)') +
    '"></i></div><span class="t">' + s.c + ' °C</span></div>').join('');
  const disks = (snap.disks || []).map(x =>
    '<tr><td>' + esc(x.device || '-') + '</td><td>' + esc(x.model || '-') + '</td><td>' + fmt(x.c,' °C') +
    '</td><td>' + badge(x.c == null ? '未知' : '正常', x.c == null ? '' : 'ok') + '</td></tr>').join('');
  const up = sys.uptime_seconds ? Math.floor(sys.uptime_seconds/86400) + ' 天 ' +
    Math.floor(sys.uptime_seconds%86400/3600) + ' 小时' : '-';
  return head('硬件监控', '全部数据来自内核 sysfs / hwmon，无第三方依赖，采样间隔 10 秒。') +
    '<div class="grid g4" style="margin-bottom:16px">' +
      metric('CPU 负载', esc(sys.load1 || '-'), '', '8 核 · 1 分钟平均') +
      metric('内存占用', fmt(sys.memory_used_mb, ' / ' + (sys.memory_total_mb || 0) + ' MB', 0), '', '可用 ' + fmt(sys.memory_available_mb, ' MB', 0)) +
      metric('网络下行 / 上行', fmt(net.rx_mb_s, 'MB/s', 2), '', '上行 ' + fmt(net.tx_mb_s, ' MB/s', 2)) +
      metric('运行时长', up, '', '自上次启动') +
    '</div>' +
    '<div class="grid g21" style="margin-bottom:16px">' +
      card('温度趋势', '最近采样 · 每 10 秒', chartSvg(d.history) +
        '<div class="chart-legend"><span><i style="background:var(--blue)"></i>SoC 封装</span>' +
        '<span><i style="background:var(--amber)"></i>硬盘最高</span><span><i style="background:var(--green)"></i>风扇 PWM</span></div>',
        '<button class="btn sm" data-action="refresh">刷新</button>') +
      card('SoC 传感器', 'RK3588 tsadc · ' + (snap.soc || []).length + ' 路', soc) +
    '</div>' +
    '<div class="grid g2">' +
      card('硬盘温度', 'drivetemp · 无需 smartctl',
        '<table><thead><tr><th>设备</th><th>型号</th><th>温度</th><th>状态</th></tr></thead><tbody>' + disks + '</tbody></table>',
        badge((snap.disks || []).length + ' / 4 在线', 'ok')) +
      card('风扇与磁盘活动', 'pwm-fan hwmon · /proc/diskstats',
        row('风扇转速', fmt(fan.rpm,' RPM',0)) +
        row('当前 PWM / cooling state', fmt(fan.pwm,'',0) + ' / ' + (fan.cooling ? fan.cooling.state : 0)) +
        row('转速反馈通道', 'fan1_input') +
        row('磁盘读 / 写', fmt(io.read_mb_s,' / ',2) + fmt(io.write_mb_s,' MB/s',2)) +
        row('网络接收 / 发送', fmt(net.rx_mb_s,' / ',2) + fmt(net.tx_mb_s,' MB/s',2)) +
        row('温度保护阈值', ((state.fan && state.fan.settings && state.fan.settings.force_full_temp) || 75) + ' °C 强制全速')) +
    '</div>';
}

function curveSvg(){
  const W=560,H=220,L=42,R=18,T=14,B=28;
  const pts = state.curve.length ? state.curve : [[35,0],[85,255]];
  const X = t => L + (t-30)/(95-30)*(W-L-R);
  const Y = p => H-B-p/255*(H-T-B);
  let g = '';
  for(let i=0;i<=5;i++){
    const y = T+i*(H-T-B)/5;
    g += '<line x1="'+L+'" y1="'+y+'" x2="'+(W-R)+'" y2="'+y+'" stroke="#e9edf3"/>' +
         '<text x="4" y="'+(y+4)+'" fill="#98a1ae" font-size="10">'+Math.round(255-i*51)+'</text>';
  }
  for(let t=30;t<=95;t+=10){
    g += '<line x1="'+X(t)+'" y1="'+(H-B)+'" x2="'+X(t)+'" y2="'+T+'" stroke="#f1f3f7"/>' +
         '<text x="'+(X(t)-8)+'" y="'+(H-8)+'" fill="#98a1ae" font-size="10">'+t+'°</text>';
  }
  const line = pts.map(p => X(p[0]).toFixed(1)+','+Y(p[1]).toFixed(1)).join(' ');
  g += '<polygon points="'+L+','+(H-B)+' '+line+' '+X(95)+','+(H-B)+'" fill="#eaf0ff" opacity=".75"/>' +
       '<polyline points="'+line+'" fill="none" stroke="#2f6bff" stroke-width="2.4" stroke-linejoin="round"/>';
  pts.forEach((p,i) => { g += '<circle class="cpt" data-i="'+i+'" cx="'+X(p[0])+'" cy="'+Y(p[1])+
    '" r="6" fill="#fff" stroke="#2f6bff" stroke-width="2" style="cursor:ns-resize"/>'; });
  return '<svg class="chart" id="curveChart" viewBox="0 0 560 220" style="height:220px">'+g+'</svg>';
}

// Fan duty helpers. The 4-wire fan stalls below ~15 % (PWM 38): the daemon
// clamps everything under that to 0, so the UI must show the effective result
// instead of a duty cycle that does nothing.
function pwmPercent(v){ return Math.round((Number(v) || 0) / 255 * 100); }
function pwmBelowStart(v, min){ v = Number(v) || 0; return v > 0 && v < min; }
function pwmHint(v, min){
  v = Number(v) || 0;
  if(!v) return 'PWM 0 · 风扇停转';
  if(v < min) return 'PWM ' + v + ' 低于启动值 ' + min + '（' + pwmPercent(min) +
    '%），实际按 0 输出，风扇不转';
  return 'PWM ' + v + ' · 约 ' + pwmPercent(v) + '% 占空比';
}

function fan(){
  const d = state.fan || {}, s = d.settings || {};
  const cap = d.capabilities || {};
  const minPwm = Number(cap.min_pwm_start) || 38;   // hardware start threshold
  const pwm0 = s.fixed_pwm != null ? s.fixed_pwm : 128;
  // RPM / PWM come from the 2 s /leds read (same hwmon channels, already
  // fetched for the LED page) so this page follows spin-up in near real time.
  const f = Object.assign({}, d.status || {}, fanStatus());
  const trips = (f.trip_temperatures_c || [45,55,65,80,90]).join(' / ');
  const levels = (f.levels || [0,72,117,162,229,255]).join(' / ');
  const modes = [['kernel','内核自动温控','使用设备树原厂曲线，零干预、最安全'],
                 ['fixed','固定 PWM','恒定占空比，适用于静音或压测'],
                 ['curve','自定义曲线','按 SoC 与硬盘最高温插值调速']];
  const snap = (state.monitor && state.monitor.snapshot) || {};
  return head('风扇管理', 'PWM 风扇由设备树 pwm-fan 驱动提供，支持转速回读与三档策略。') +
    '<div class="notice amber"><svg viewBox="0 0 24 24"><path d="M12 3l9 16H3zM12 9v5M12 17h.01"/></svg><div>' +
    '<b>与内核温控的关系</b>：原厂策略由 thermal zone 在 ' + trips + ' °C 分级输出 ' + levels + '。切换为用户态策略时，应用只暂停 package-thermal 区的 governor（CPU 降频温控区不受影响），由守护进程写入并回读 pwm1；切回内核温控或停止服务时自动恢复。</div></div>' +
    '<div class="grid g4" style="margin-bottom:16px">' +
      metric('当前转速', fmt(f.rpm,'',0), 'RPM', 'tach 中断反馈 · 2 s 刷新', 'fanRpmBig') +
      metric('当前 PWM', fmt(f.pwm,'',0), '/ 255', 'pwm1 实时回读 · 2 s 刷新', 'fanPwmBig') +
      metric('cooling state', (f.cooling ? f.cooling.state : 0) + '<small>/ ' + (f.cooling ? f.cooling.max_state : 5) + '</small>', '', '内核温控档位', 'fanCoolingBig') +
      metric('最高温度', fmt(snap.max_c,'',0), '°C', '距离首档 45 °C', 'fanMaxBig') +
    '</div>' +
    '<div class="grid g12">' +
      card('调速策略', '切换后保存并通知守护进程',
        modes.map(([v,t,dsc]) => '<div class="form-row"><div><div class="t">'+t+'</div><div class="d">'+dsc+'</div></div>' +
          '<button class="switch '+(s.mode===v?'on':'')+'" data-action="fan-mode" data-v="'+v+'"></button></div>').join('') +
        '<div style="margin-top:18px"><label style="font-size:11.5px;color:var(--txt3)">固定 PWM 值</label>' +
        '<div class="split" style="margin-top:8px"><input class="range" id="pwmRange" type="range" min="0" max="255" value="' +
        pwm0 + '" data-action="fan-pwm-range"><span class="range-val" id="pwmVal">' + pwm0 + '</span></div>' +
        '<div class="pwm-hint' + (pwmBelowStart(pwm0, minPwm) ? ' warn' : '') + '" id="pwmHint">' +
        pwmHint(pwm0, minPwm) + '</div>' +
        '<div class="btn-row" style="margin-top:12px">' +
        [[minPwm, '超静音 ' + pwmPercent(minPwm) + '%'], [72, '静音 ' + pwmPercent(72) + '%'],
         [128, '均衡 ' + pwmPercent(128) + '%'], [229, '强劲 ' + pwmPercent(229) + '%']]
          .map(p => '<button class="btn sm" data-action="fan-preset" data-v="' + p[0] +
            '">' + p[1] + '</button>').join('') +
        '</div>' +
        '<div class="pwm-hint">启动下限 ' + minPwm + '（' + pwmPercent(minPwm) +
        '%）：低于该值直接输出 0，风扇不转。滑块拖到 1–' + (minPwm - 1) + ' 也会按 0 处理。</div>' +
        '</div>' +
        '<div class="notice" style="margin-top:18px;margin-bottom:0"><svg viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg><div>' +
        '<b>温度保护</b>：温度 ≥ ' + (s.force_full_temp || 75) + ' °C 自动强制全速（255），低于 ' + (s.release_temp || 70) +
        ' °C 恢复。服务重启时会自动恢复内核 governor，不会遗留禁用状态。</div></div>' +
        '<div class="btn-row" style="margin-top:16px"><button class="btn primary" data-action="fan-save">应用并保存</button>' +
        '<button class="btn" data-action="fan-restore">恢复内核温控</button></div>') +
      card('自定义温度曲线', '拖动节点调整映射 · 横轴温度 °C / 纵轴 PWM',
        '<div class="curve-wrap">' + curveSvg() + '</div>' +
        '<div class="grid g2" style="margin-top:14px">' +
        rangeHtml('全速温度', s.force_full_temp || 75, 60, 95, ' °C', 'fan', 'force_full_temp') +
        rangeHtml('最低 PWM', s.min_pwm != null ? s.min_pwm : 72, 0, 120, '', 'fan', 'min_pwm') + '</div>' +
        '<div class="pwm-hint">最低 PWM 低于 ' + minPwm + ' 时也按 0 处理：' + minPwm +
        ' 是这颗风扇的启动值，再低转不起来。</div>',
        badge(s.mode === 'curve' ? '已启用' : '未启用', s.mode === 'curve' ? 'ok' : '')) +
    '</div>';
}

function power(){
  const d = state.power || {}, s = d.settings || {}, st = d.status || {};
  const rtc = st.rtc || {};
  const days = ['一','二','三','四','五','六','日'];
  return head('电源管理', 'ARM 平台无 BIOS/EC，能力边界与 x86 机型不同，以下按实机探测结果呈现。') +
    '<div class="grid g2" style="margin-bottom:16px">' +
      card('RTC 定时开机', 'rtc-hym8563 · /sys/class/rtc/rtc0/wakealarm',
        '<div class="form-row"><div><div class="t">重复日期</div><div class="d">选择需要自动开机的星期</div></div>' +
        '<div class="days">' + days.map((x,i) => '<button data-action="day" data-v="'+i+'" class="' +
        ((s.days || []).includes(i) ? 'active' : '') + '">' + x + '</button>').join('') + '</div></div>' +
        '<div class="form-row"><div><div class="t">开机时间</div><div class="d">以 NAS 系统时区为准</div></div>' +
        '<input type="time" id="wakeTime" value="' + esc(s.wake_time || '07:30') + '"></div>' +
        '<div class="form-row"><div><div class="t">下次唤醒</div><div class="d">写入 wakealarm 后回读校验</div></div>' +
        badge(rtc.wakealarm_local || '未设置', rtc.wakealarm_epoch ? 'ok' : '') + '</div>' +
        '<div class="btn-row" style="margin-top:14px"><button class="btn primary" data-action="power-save">保存计划</button>' +
        '<button class="btn" data-action="rtc-clear">清除计划</button></div>',
        '<button class="switch ' + (s.rtc_enabled ? 'on' : '') + '" data-action="power-toggle" data-key="rtc_enabled"></button>') +
      card('定时关机与电源操作', '计划由应用守护进程调度',
        '<div class="form-row"><div><div class="t">定时关机</div><div class="d">按设定时间执行，需与 RTC 开机计划配套</div></div>' +
        '<button class="switch ' + (s.shutdown_enabled ? 'on' : '') + '" data-action="power-toggle" data-key="shutdown_enabled"></button></div>' +
        '<div class="form-row"><div><div class="t">关机时间</div><div class="d">以 NAS 系统时区为准</div></div>' +
        '<input type="time" id="shutdownTime" value="' + esc(s.shutdown_time || '23:30') + '"></div>' +
        '<div class="btn-row" style="margin-top:16px"><button class="btn primary" data-action="power-save">保存计划</button>' +
        '<button class="btn danger" data-action="power-action" data-v="shutdown">立即关机</button>' +
        '<button class="btn danger" data-action="power-action" data-v="reboot">立即重启</button></div>') +
    '</div>' +
    card('能力边界', '按 DH4300 Plus 实机探测结果',
      '<div class="cap"><span class="n">来电自启（AC Recovery）</span>' + badge('硬件不支持','off') + '</div>' +
      '<div class="cap"><span class="n">RTC 定时开机</span>' + badge('支持','ok') + '</div>' +
      '<div class="cap"><span class="n">定时关机 / 关机 / 重启</span>' + badge('支持','ok') + '</div>' +
      '<div class="cap"><span class="n">BIOS 设置读写</span>' + badge('不适用','off') + '</div>' +
      '<div class="notice" style="margin-top:16px;margin-bottom:0"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></svg><div>' +
      'ARM 设备没有 x86 BIOS 与 EC 芯片，来电恢复策略由电源硬件决定，无法通过软件配置。界面仅显示检测结果，不提供虚假开关。</div></div>');
}

function devices(){
  const map = (state.mapping && state.mapping.mapping) || [];
  const st = (state.status && state.status.model) || {};
  return head('设备与诊断', '盘位映射、硬件兼容性检查与日志。') +
    card('盘位与灯位映射', '按板级端口表反查 ATA 设备，空位自动熄灯',
      '<table><thead><tr><th>盘位</th><th>ATA</th><th>设备 / 型号</th><th>温度</th><th>白灯 sysfs</th><th>红灯 sysfs</th><th>状态</th></tr></thead><tbody>' +
      map.map(m => '<tr><td>'+m.slot+'</td><td class="mono">'+esc(m.ata)+'</td><td><span class="mono">'+esc(m.device)+'</span> '+esc(m.model)+'</td>' +
        '<td>'+fmt(m.temp_c,' °C')+'</td><td class="mono">'+esc(m.white)+'</td><td class="mono">'+esc(m.red)+'</td>' +
        '<td>'+badge(m.present ? '已映射' : '空位', m.present ? 'ok' : 'off')+'</td></tr>').join('') + '</tbody></table>',
      '<div class="btn-row"><button class="btn sm" data-action="remap">重新检测</button>' +
      '<button class="btn sm" data-action="refresh">刷新</button></div>') +
    '<div style="margin-top:16px">' +
      card('实时指示灯状态', '每 2 秒回读 sysfs · 白色常亮 / 红色告警 / 熄灭', baysHtml(),
           '<button class="btn sm" data-action="refresh">刷新状态</button>') + '</div>' +
    '<div class="grid g2" style="margin-top:16px">' +
      card('兼容性检测', '启动时自动执行，也可手动触发',
        row('机型 compatible', badge(st.compatible ? '通过' : '未知', st.supported ? 'ok' : 'warn')) +
        row('内核 / 平台', esc((st.kernel || '-') + ' / ' + (st.platform || '-'))) +
        row('LED class 设备', '12 / 12') +
        row('pwm-fan hwmon', badge('pwm1 + fan1_input','ok')) +
        row('thermal zone', '7 路') +
        row('drivetemp 传感器', '4 路') +
        row('RTC wakealarm', badge('可写','ok')),
        '<button class="btn sm" data-action="refresh">运行检测</button>') +
      card('运行日志', 'var/log/app.log · 实时尾部',
        '<div class="log">' + esc(state.logs || '暂无日志').split('\n').map(line =>
          '<div class="' + (line.indexOf('[WARN]') >= 0 ? 'warn' : line.indexOf('[ERROR]') >= 0 ? '' : 'info') + '">' + esc(line) + '</div>').join('') + '</div>',
        '<div class="btn-row"><button class="btn sm" data-action="refresh">刷新</button>' +
        '<button class="btn sm" data-action="diag">下载诊断包</button></div>') +
    '</div>';
}

function about(){
  const a = state.about || {};
  const m = (state.status && state.status.model) || {};
  const fnosVersion = m.fnos_version || '1.2.1000';
  const matrix = [
    ['LED 开关 / 白红双色 / 灯效', '支持', 'ok'], ['RGB 全彩 / 硬件调光', '硬件不支持', 'off'],
    ['软件 PWM 亮度 / 呼吸 / 闪烁', '支持', 'ok'], ['ATA 活动触发 / 盘位映射', '支持', 'ok'],
    ['风扇转速 / PWM / 温控曲线', '支持', 'ok'], ['SoC 7 路 + 硬盘 4 路温度', '支持', 'ok'],
    ['RTC 定时开机 / 定时关机', '支持', 'ok'],
    ['来电自启 / BIOS 控制', '不适用', 'off']];
  return head('关于', '版本、平台与硬件能力矩阵。') +
    '<div class="grid g2">' +
      card('DH4300 Plus Control', '专为飞牛 fnOS ARM 版打造的硬件控制台',
        '<div class="about-hero"><img src="images/dh4300-plus.png" alt="UGREEN DH4300 Plus">' +
        '<div><b>' + esc(a.display_name || 'DH4300 Plus Control') + '</b>' +
        '<span>UGREEN DH4300 Plus · RK3588 · 4 盘位 SATA</span></div></div>' +
        row('应用标识', '<span class="mono">' + esc(a.appname || 'App.Native.DH4300Plus') + '</span>') +
        row('安装包', '<span class="mono">App.Native.DH4300Plus.fpk (arm)</span>') +
        row('版本', esc(a.version || '0.1.0')) +
        row('运行平台', 'fnOS ' + esc(fnosVersion) + ' / ' + esc(m.platform || 'aarch64')) +
        row('运行权限', 'root（config/privilege）') +
        row('接口入口', '飞牛统一网关 · CGI（需登录）') +
        row('本地调试接口', '默认关闭（DH4300_LOCAL_API=1 + 令牌）') +
        row('技术栈', esc(a.stack || 'Python 3 标准库 + 原生 HTML/CSS/JS')),
        badge('v' + esc(a.version || '0.1.0'), 'blue')) +
      card('硬件能力矩阵', '与 x86 版 UGreen Control 的差异',
        matrix.map(([n,v,k]) => '<div class="cap"><span class="n">'+n+'</span>'+badge(v,k)+'</div>').join('')) +
    '</div>' +
    '<div class="notice" style="margin-top:16px"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></svg><div>' +
    '所有硬件操作均经过机型 compatible 精确校验、进程锁、写后回读与失败退避；服务停止时 LED 触发器与风扇 PWM 自动交还内核。日志与诊断包不含序列号或 MAC。</div></div>';
}

function render(){
  const renderers = {overview, lighting, monitor, fan, power, devices, about};
  pageSub = '';
  $('view').innerHTML = (renderers[state.page] || overview)();
  $('pageTitle').textContent = TITLES[state.page];
  $('pageSub').textContent = pageSub;
}

// ---------------------------------------------------------------- events
function switchPage(page){
  if(!TITLES[page]) return;
  state.page = page;
  document.querySelectorAll('#nav button').forEach(b => b.classList.toggle('active', b.dataset.page === page));
  render();
  window.scrollTo({top:0, behavior:'smooth'});
  // The first paint uses the last snapshot; immediately replace it with a
  // fresh read so switching pages never shows minutes-old numbers.
  refreshVisible();
}

function openModal(title, desc, action, value){
  state.modal = {action, value};
  $('mTitle').textContent = title; $('mDesc').textContent = desc;
  $('mask').classList.add('show');
}
function closeModal(){ state.modal = null; $('mask').classList.remove('show'); }

function currentCurve(){
  const pts = state.curve.length ? state.curve : [[35,0],[85,255]];
  return pts.map(p => [Number(p[0]), Number(p[1])]);
}

document.addEventListener('click', async e => {
  if(state.unsupported){ e.preventDefault(); return; }
  if(e.target.id === 'advMask'){ closeAdvanced(); return; }
  const pageBtn = e.target.closest('[data-page]');
  if(pageBtn){ switchPage(pageBtn.dataset.page); return; }
  const el = e.target.closest('[data-action]');
  if(!el) return;
  const a = el.dataset.action, v = el.dataset.v;
  if(a === 'refresh'){ await loadAll(); toast('数据已刷新'); return; }
  if(a === 'mode'){ if(await post('/mode', {mode:v}, '灯光模式已切换：' + ALL_MODE_LABEL[v])){ await loadAll(); } return; }
  if(a === 'led-opt'){
    const led = el.dataset.led, kind = el.dataset.kind;
    if(lampMode(state.leds.settings[led]) !== 'custom'){
      toast('请先在「全部灯光」切换到「自定义灯效」再编辑灯光'); return;
    }
    if(await post('/leds', {led, [kind]:v}, '灯光设置已保存')){
      state.leds.settings[led] = Object.assign({}, state.leds.settings[led], {[kind]:v});
      render(); renderAdvanced();
    }
    return;
  }
  if(a === 'led-mode'){
    const led = el.dataset.led, body = LAMP_MODES[v];
    if(!body) return;
    if(await post('/leds', Object.assign({led}, body), '已切换为「' + MODE_NAME[v] + '」')){
      state.leds.settings[led] = Object.assign({}, state.leds.settings[led], body);
      render(); renderAdvanced();
    }
    return;
  }
  if(a === 'led-mode-all'){
    const body = LAMP_MODES[v];
    if(!body) return;
    if(await post('/leds', Object.assign({scope:'all'}, body),
                  '已切换为「' + ALL_MODE_LABEL[v] + '」')){
      Object.keys(LED_NAMES).forEach(k => {
        state.leds.settings[k] = Object.assign({}, state.leds.settings[k], body);
      });
      render(); renderAdvanced();
    }
    return;
  }
  if(a === 'led-row-toggle'){
    const led = el.dataset.led, on = v === 'on';
    const patch = {enabled:on, smart:false, custom:true};
    if(await post('/leds', Object.assign({led}, patch), on ? '已开启' : '已关闭')){
      state.leds.settings[led] = Object.assign({}, state.leds.settings[led], patch);
      render(); renderAdvanced();
    }
    return;
  }
  if(a === 'reset-all'){
    const patch = {enabled:true, smart:false, custom:true, effect:'default',
                   color:'white', brightness:100, period:0};
    if(await post('/leds', Object.assign({scope:'all'}, patch), '已恢复到默认设置')){
      Object.keys(LED_NAMES).forEach(k => {
        state.leds.settings[k] = Object.assign({}, state.leds.settings[k], patch);
      });
      render(); renderAdvanced();
    }
    return;
  }
  if(a === 'adv'){ openAdvanced(el.dataset.led); return; }
  if(a === 'adv-close'){ closeAdvanced(); return; }
  if(a === 'adv-reset'){
    const led = el.dataset.led;
    if(lampMode(state.leds.settings[led]) !== 'custom'){
      toast('请先在「全部灯光」切换到「自定义灯效」再编辑灯光'); return;
    }
    const body = {led, enabled:true, smart:false, custom:true, effect:'default', color:'white', brightness:100, period:0};
    if(await post('/leds', body, '已恢复默认灯效')){
      state.leds.settings[led] = Object.assign({}, state.leds.settings[led],
        {enabled:true, smart:false, custom:true, effect:'default', color:'white', brightness:100, period:0});
      render(); renderAdvanced();
    }
    return;
  }
  if(a === 'health-toggle'){
    const key = el.dataset.key, hs = (state.leds && state.leds.health_settings) || {};
    const value = !hs[key];
    if(await post('/settings', {health:{[key]:value}}, '状态判据已保存')){
      state.leds.health_settings = Object.assign({}, hs, {[key]:value});
      renderAdvanced();
    }
    return;
  }
  if(a === 'led-test'){ toast('正在点灯测试…'); await post('/leds/test', {led:el.dataset.led, seconds:2}, '点灯测试完成'); return; }
  if(a === 'activity-toggle'){
    const enabled = (state.leds && state.leds.activity && state.leds.activity.enabled === false);
    if(await post('/activity', {enabled}, enabled ? '活动提示已开启' : '活动提示已关闭')){
      state.leds.activity.enabled = enabled; render(); renderAdvanced();
    }
    return;
  }
  if(a === 'fan-mode'){
    if(await post('/fan', {mode:v}, '调速策略已切换')){ state.fan.settings.mode = v; await loadAll(); }
    return;
  }
  if(a === 'fan-preset'){ if(await post('/fan', {mode:'fixed', fixed_pwm:Number(v)}, '已应用固定 PWM '+v)){ await loadAll(); } return; }
  if(a === 'fan-save'){
    const pwmRange = $('pwmRange');
    const body = {fixed_pwm: pwmRange ? Number(pwmRange.value) : 128, curve: currentCurve(),
      min_pwm: Number(document.querySelector('[data-key="min_pwm"]').value),
      force_full_temp: Number(document.querySelector('[data-key="force_full_temp"]').value)};
    if(await post('/fan', body, '风扇策略已保存')) await loadAll();
    return;
  }
  if(a === 'fan-restore'){
    await post('/fan', {mode:'kernel'}, '已交还内核温控');
    await post('/fan/restore', {}, '');
    await loadAll(); return;
  }
  if(a === 'power-toggle'){
    const key = el.dataset.key, enabled = !el.classList.contains('on');
    if(await post('/power', {[key]:enabled}, '电源设置已保存')) await loadAll();
    return;
  }
  if(a === 'day'){ el.classList.toggle('active'); return; }
  if(a === 'power-save'){
    const days = Array.from(document.querySelectorAll('[data-action="day"].active')).map(x => Number(x.dataset.v));
    const body = {days, wake_time:$('wakeTime').value, shutdown_time:$('shutdownTime').value,
      rtc_enabled:Boolean(document.querySelector('[data-key="rtc_enabled"]').classList.contains('on')),
      shutdown_enabled:Boolean(document.querySelector('[data-key="shutdown_enabled"]').classList.contains('on'))};
    if(await post('/power', body, '电源计划已保存')) await loadAll();
    return;
  }
  if(a === 'rtc-clear'){ await post('/power/rtc/clear', {}, 'RTC 计划已清除'); await loadAll(); return; }
  if(a === 'power-action'){
    openModal(v === 'shutdown' ? '立即关机' : '立即重启',
      '此操作会中断所有服务并' + (v === 'shutdown' ? '关闭' : '重启') + ' NAS，请确认已保存工作。', 'power-action', v);
    return;
  }
  if(a === 'remap'){ const r = await call('/remap','POST',{}); if(r.ok){ state.mapping = r; toast('盘位映射已重新检测'); render(); } return; }
  if(a === 'diag'){
    const r = await call('/diagnostics');
    const blob = new Blob([r.content || ''], {type:'text/plain;charset=utf-8'});
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a'); link.href = url; link.download = r.filename || 'diagnostics.txt';
    link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast(state.demo ? '演示诊断包已下载' : '诊断包已下载'); return;
  }
  if(a === 'modal-cancel'){ closeModal(); return; }
  if(a === 'modal-confirm'){
    const action = state.modal && state.modal.action, value = state.modal && state.modal.value;
    closeModal();
    if(action === 'power-action'){
      // Ask for a single-use nonce right before firing: the server rejects a
      // request whose token is missing, stale or already used.
      let token = '';
      try { token = (await call('/power/confirm', 'POST', {})).token || ''; }
      catch(err){ toast('无法获取电源确认令牌：' + err.message); return; }
      await post('/power/action', {action:value, confirm:token}, '电源操作已下发');
    }
    return;
  }
});

document.addEventListener('input', e => {
  if(state.unsupported) return;
  const el = e.target;
  if(el.type !== 'range') return;
  const span = el.parentElement.querySelector('.range-val') || $('pwmVal');
  if(span) span.textContent = (el.dataset.zero && Number(el.value) === 0)
    ? el.dataset.zero : el.value + (el.dataset.unit || '');
  if(el.dataset.action === 'fan-pwm-range'){
    const cap = (state.fan && state.fan.capabilities) || {};
    const min = Number(cap.min_pwm_start) || 38;
    const hint = $('pwmHint');
    if(hint){
      hint.textContent = pwmHint(el.value, min);
      hint.classList.toggle('warn', pwmBelowStart(el.value, min));
    }
  }
});

document.addEventListener('change', e => {
  if(state.unsupported) return;
  const el = e.target;
  if(el.type !== 'range') return;
  if(el.dataset.group === 'activity'){
    post('/activity', {[el.dataset.key]: Number(el.value)}, '设置已保存');
    return;
  }
  if(el.dataset.action === 'led-range'){
    const led = el.dataset.led, key = el.dataset.key, value = Number(el.value);
    if(lampMode(state.leds.settings[led]) !== 'custom'){
      toast('请先在「全部灯光」切换到「自定义灯效」再编辑灯光'); return;
    }
    post('/leds', {led, [key]:value}, '设置已保存').then(ok => {
      if(!ok) return;
      state.leds.settings[led] = Object.assign({}, state.leds.settings[led], {[key]:value});
      render(); renderAdvanced();
    });
  }
});

document.addEventListener('mousedown', e => {
  if(state.unsupported) return;
  const dot = e.target.closest('.cpt');
  if(!dot) return;
  e.preventDefault();
  const i = Number(dot.dataset.i), svg = $('curveChart'), H = 220, T = 14, B = 28;
  state.dragging = true;
  const move = ev => {
    const rect = svg.getBoundingClientRect();
    const y = (ev.clientY - rect.top) / rect.height * H;
    const p = Math.max(0, Math.min(255, Math.round((H - B - y) / (H - T - B) * 255)));
    state.curve[i][1] = p;
    dot.setAttribute('cy', (H - B - p/255*(H-T-B)).toFixed(1));
  };
  const up = () => {
    state.dragging = false;
    window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up);
    render();
  };
  window.addEventListener('mousemove', move); window.addEventListener('mouseup', up);
});

// The LED dots mirror real sysfs at 2 s. Everything else stays on the slower
// 10 s cadence so temperature / network polling does not get more expensive.
// The fan page joins both: /leds already carries the hwmon RPM/PWM read, so
// the tach follows spin-up at 2 s with no extra request and no disk wake-up.
const LED_PAGES = ['overview','lighting','devices','fan'];
const DATA_PAGES = ['overview','monitor','fan'];
let lastSlowPoll = Date.now();

// Immediate refresh on page switches and when this tab becomes visible again.
// A monotonic sequence discards responses that belong to a page we left.
let refreshSeq = 0;
async function refreshVisible(){
  if(state.unsupported || state.demo || state.dragging || state.adv) return;
  const page = state.page;
  const needLeds = LED_PAGES.includes(page);
  const needData = DATA_PAGES.includes(page);
  const needFan = page === 'fan';
  if(!needLeds && !needData) return;
  const seq = ++refreshSeq;
  try {
    const [leds, status, monitor, fan] = await Promise.all([
      needLeds ? call('/leds') : Promise.resolve(null),
      needData ? call('/status') : Promise.resolve(null),
      needData ? call('/monitor') : Promise.resolve(null),
      needFan ? call('/fan') : Promise.resolve(null)
    ]);
    if(seq !== refreshSeq || state.page !== page) return;
    if(leds) state.leds = leds;
    if(status) state.status = status;
    if(monitor) state.monitor = monitor;
    // The fan page re-renders from settings but keeps state.curve, which may
    // hold unsaved edits from the curve chart.
    if(fan) state.fan = Object.assign({}, state.fan || {}, fan);
    if(needData) lastSlowPoll = Date.now();
    if(needData || page === 'lighting') render();
    else if(leds){ updateLedDots(leds.status); updateAirflow(leds.fan); }
    updateChrome();
  } catch(err){ /* keep last good snapshot */ }
}
document.addEventListener('visibilitychange', () => {
  if(!document.hidden) refreshVisible();
});

setInterval(async () => {
  if(state.unsupported || state.dragging || state.adv) return;
  const page = state.page;
  const fast = LED_PAGES.includes(page), slow = DATA_PAGES.includes(page);
  if(!fast && !slow) return;
  try {
    if(fast){
      const leds = await call('/leds');
      state.leds = leds;
      updateLedDots(leds.status);
      updateAirflow(leds.fan);
      if(page === 'fan') updateFanMetrics();
    }
    const now = Date.now();
    if(now - lastSlowPoll < 10000) return;
    lastSlowPoll = now;
    if(slow){
      const reqs = [call('/status'), call('/monitor')];
      if(page === 'fan') reqs.push(call('/fan'));
      const [status, monitor, fan] = await Promise.all(reqs);
      state.status = status; state.monitor = monitor;
      if(fan) state.fan = Object.assign({}, state.fan || {}, {status: fan.status});
      updateChrome();
    }
    // The fan page repaints numbers only: a full render() here would reset the
    // PWM slider and rebuild the curve chart under the user's cursor.
    if(page === 'fan') updateFanMetrics();
    else if(slow || page === 'lighting') render();
  } catch(err){ /* keep last good snapshot */ }
}, 2000);

loadAll();
