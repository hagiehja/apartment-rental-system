// 除受信任的模板与图标外，所有插值（含属性）一律编码。
const escapes = {'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'};
export const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => escapes[ch]);
export const $ = (query, root=document) => root.querySelector(query);
export const pick = (labels, key) => Object.hasOwn(labels, key) ? labels[key] : key;
export const percent = value => value == null ? '—' : +(value * 100).toFixed(1) + '%';
export const elapsed = value => value == null ? '—' : value < 1000 ? value+' ms' : +(value/1000).toFixed(2)+' s';
export const runPath = run => '/api/runs/' + encodeURIComponent(run.id);
export function reviewScope({java_demo,java_available}) {
  const python='检查新增的 Python 代码、删除的测试定义、.env 和 .env.* 中的重复键与端口范围，以及 .gitignore 目录规则重复。';
  if(!java_demo && typeof java_available!=='boolean') return python+'Java 等其他语言需人工复核。';
  const jdk=java_available===false
    ? '本机未检测到完整的 Java 工具，请在执行端安装 JDK 11+，将 java 和 javac 加入 PATH。'
    : 'Java 检查需要执行端安装 JDK 11+。';
  return python+'Java 检查空 catch、中断处理、字符串字面量引用比较和 finally 直接返回，其他逻辑需人工复核。'+jdk;
}
export function stamp(date) {
  const d = new Date(date);
  if (!Number.isFinite(+d)) return '—';
  const pad = n => String(n).padStart(2,'0');
  return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

const paths = {
  panel:'M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2ZM3 9h18M9 9v12',
  history:'M3 4v6h6M3.3 10a9 9 0 1 1 1.5 7M12 7v5l3.5 2',
  branch:'M9 5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0ZM9 19a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0ZM20 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0ZM6.5 7.5v9M17.5 8.5q0 5-6 5-5 0-5 3',
  plus:'M12 4v16M4 12h16', close:'M6 6l12 12M6 18 18 6',
  moon:'M21 13.5A9 9 0 1 1 10.5 3 7.5 7.5 0 0 0 21 13.5Z',
  sun:'M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5 19 19M19 5l-1.5 1.5M6.5 17.5 5 19',
  check:'m4 12 5 5L20 6', ok:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0Zm-13 0 3 3 5-6',
  block:'M8 3h8l5 5v8l-5 5H8l-5-5V8ZM9 9l6 6m0-6-6 6',
  high:'M8 3h8l5 5v8l-5 5H8l-5-5V8ZM12 7v6m0 3v.3',
  medium:'M10.2 4.5a2 2 0 0 1 3.6 0L22 18a2 2 0 0 1-1.8 3H3.8A2 2 0 0 1 2 18ZM12 9v4m0 4v.1',
  low:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 11v6m0-10v.2',
  repo:'M5 19V5q0-2 2-2h12v13H8a3 3 0 0 0 0 6h11v-6M10 3v6l2-1 2 1V3',
  file:'M5 3h9l5 5v13H5ZM14 3v6h5M9 13h6M9 17h4',
  clock:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3.5 2',
  calendar:'M5 5h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V7q0-2 2-2ZM3 10h18M8 3v4M16 3v4',
  download:'M12 3v12M7 10l5 5 5-5M4 15v4q0 2 2 2h12q2 0 2-2v-4',
  upload:'M12 15V3M7 8l5-5 5 5M4 15v4q0 2 2 2h12q2 0 2-2v-4',
  flag:'M5 22V5q4-3 8-1t7 0v10q-3 2-7 0t-8 1',
  list:'M9 6h12M9 12h12M9 18h12M3 6h1M3 12h1M3 18h1',
  code:'m7 6-5 6 5 6m10-12 5 6-5 6m-3-15-4 18',
  patch:'M5 3h9l5 5v13H5ZM14 3v5h5m-10 4h6m-3-3v6m-3 3h6',
  trace:'M2 12h5l3-9 4 18 3-9h5',
  shield:'M12 2 3.5 5v6q0 7 8.5 11 8.5-4 8.5-11V5ZM8 12l3 3 5-6',
  target:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Zm-4 0a5 5 0 1 1-10 0 5 5 0 1 1 10 0Zm-5 0v.1',
  copy:'M9 9h12v12H9ZM5 15H3V3h12v2',
  open:'M14 3h7v7M21 3 10 14M10 4H4v16h16v-6',
  fix:'M13 9l-1-2a6 6 0 0 1 7-4l-4 4 2 2 4-4a6 6 0 0 1-7 7L6 21a2.2 2.2 0 0 1-3-3l9-8Z',
  test:'M8 3h8M10 3v7L4 19q-1 2 1 2h14q2 0 1-2l-6-9V3M8 14h8',
  left:'m15 5-7 7 7 7',right:'m9 5 7 7-7 7',down:'m5 9 7 7 7-7', up:'m5 15 7-7 7 7',
  play:'M6 4v16l14-8Z', pause:'M8 5v14M16 5v14',
  refresh:'M3 4v6h6m12 10v-6h-6M3 10a9 9 0 0 1 17-2M21 14a9 9 0 0 1-17 2',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6',
  layers:'m12 3 10 5-10 5L2 8ZM2 12l10 5 10-5M2 16l10 5 10-5',
  message:'M3 5q0-2 2-2h14q2 0 2 2v11q0 2-2 2H9l-6 4ZM8 9h8M8 13h5',
  chart:'M4 20h16M6 16v-5m6 5V4m6 12V8',
  loader:'M21 12a9 9 0 1 1-9-9',
};
export function icon(name, size=17) {
  return `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" class="ico ${name==='loader'?'spin':''}"><path d="${paths[name]||paths.low}"/></svg>`;
}
export function iconButton(action, glyph, title, disabled=false) {
  return `<button class="icon-button" data-action="${action}" type="button" aria-label="${title}" title="${title}" ${disabled?'disabled':''}>${icon(glyph)}</button>`;
}
export const severity = {high:'高危',medium:'中危',low:'低危'};
export const roles = {security:'安全审查',reliability:'可靠性审查',planner:'任务规划',reviewer:'独立复核',
  verifier:'修复验证', critic:'独立盲审', reflection:'定向反思', repair:'修复验证', system:'系统', runtime:'运行时'};
export function badge(run) {
  const states = {
    block:['block','阻止合并','high'],review:['medium','需复核','medium'],pass:['ok','通过','success'],
    queued:['clock','排队中','low'],running:['loader','审查中','low'],paused:['pause','已暂停','medium'],
    dead:['block','执行失败','high'],pending:['clock','待完成','low'],
  };
  const [glyph,label,color] = states[run.status==='completed'?run.verdict:run.status] || states.pending;
  return `<span class="badge ${color}">${icon(glyph,16)}${label}</span>`;
}
export const delta = file => `<span class="delta"><b class="green">+${esc(file.added)}</b> <b class="red">−${esc(file.removed)}</b></span>`;
export const empty = (title,info='',action='',glyph='panel') =>
  `<section class="empty">${icon(glyph,32)}<h2>${esc(title)}</h2>${info?`<p>${esc(info)}</p>`:''}${action}</section>`;
export const waiting = message => `<div class="waiting" role="status">${icon('loader')}${message}</div>`;
