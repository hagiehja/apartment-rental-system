import {$,badge,delta,empty,esc,icon,iconButton,reviewScope,runPath,severity,stamp,waiting} from './ui.js';
import {reviewState,filtered,reviewPage,reviewBody,eventDetails} from './review.js';
import {evolutionPage} from './evolution.js';
import {fileChoices,githubPage,validRepository} from './github.js';

const main=$('main'), dialog=$('dialog'), theme=$('#theme'), connection=$('#connection');
const pageNames={review:'审查工作台',github:'GitHub',history:'审查历史',evolution:'策略演进'};
let info,view,policy,historyPage,serial=0,busy=false,poll,timer,toastTimer;
let githubPending;
const pendingReruns=new Set();
const fileLimit=1024*1024;
const pageSize=25;
const newRun=()=>`<button class="primary" data-action="new">${icon('plus')}新建审查</button>`;
function notify(message) {
  const toast=$('#toast');
  toast.textContent=message;
  toast.hidden=false;
  clearTimeout(toastTimer);
  toastTimer=setTimeout(()=>{toast.hidden=true;},3500);
}
function setTheme(mode) {
  document.documentElement.dataset.theme=mode;
  const dark=mode==='dark';
  theme.title=dark?'切换到浅色模式':'切换到深色模式';
  theme.setAttribute('aria-label',theme.title);
  theme.innerHTML=icon(dark?'sun':'moon',19);
}
let initial=matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light';
try {initial=localStorage.getItem('prism-theme')||initial;} catch {}
setTheme(initial);
theme.onclick=()=>{
  setTheme(document.documentElement.dataset.theme==='dark'?'light':'dark');
  try {localStorage.setItem('prism-theme',document.documentElement.dataset.theme);} catch {}
};
document.querySelectorAll('[data-icon]').forEach(tag=>{tag.innerHTML=icon(tag.dataset.icon,18);});
$('.skip').onclick=event=>{
  event.preventDefault();
  main.focus();
};

async function api(path,payload) {
  let response;
  try {
    response=await fetch('/api/'+path,{cache:'no-store',redirect:'error',mode:'same-origin',
      ...(payload ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)} : {})});
  } catch {throw new Error('无法连接 Prism，请检查本地服务。');}
  let result;
  try {result=await response.json();} catch {throw new Error('服务返回了无效的数据。');}
  if(!response.ok) throw new Error(result.error||'请求失败，请重试。');
  return result;
}
function connectionStatus() {
  connection.disabled=false;
  connection.innerHTML=`<i class="online"></i>${info.mode==='model'?'模型模式':'离线模式'}`;
  $('.global [data-action="new"]').disabled=false;
}
function stopPlayback() {
  clearInterval(timer);
  if(view) view.playing=false;
}
function showFailure(message) {
  main.innerHTML=empty('未能加载页面',message,`<button data-action="retry">${icon('refresh')}重试</button>`,'medium');
}
function showReview(run, previous) {
  view=reviewState(run);
  view.rerunning=pendingReruns.has(run.id);
  if(previous) {
    stopPlayback();
    view.tab=previous.tab;
    view.event=Math.max(0,Math.min(previous.event,run.trace.length-1));
  }
  document.title=run.title+' · Prism 棱镜';
  main.innerHTML=reviewPage(view);
  if(['queued','running'].includes(run.status)) {
    const ticket=serial;
    poll=setTimeout(async()=>{
      try {
        const updated=await api('runs/'+encodeURIComponent(run.id));
        if(ticket===serial) showReview(updated,view);
      } catch(error) {if(ticket===serial) showFailure(error.message);}
    },1500);
  }
}
async function route() {
  const ticket=++serial;
  clearTimeout(poll);
  stopPlayback();
  if(dialog.open) dialog.close();
  view=null;
  let [page,slug]=location.hash.slice(1).split('/');
  if(!Object.hasOwn(pageNames,page)) page='review';
  document.title=pageNames[page]+' · Prism 棱镜';
  document.querySelectorAll('nav a').forEach(link=>{
    if(link.hash==='#'+page) link.setAttribute('aria-current','page');
    else link.removeAttribute('aria-current');
  });
  main.innerHTML=waiting('正在加载…');
  window.scrollTo(0,0);
  try {
    const next=await api('state');
    if(ticket!==serial) return;
    info=next;
    connectionStatus();
    if(page==='github') {
      // 离开后立即返回时，先等上一次写入完成，再读本地快照。
      if(githubPending) await githubPending.catch(()=>{});
      if(ticket!==serial) return;
      const {binding}=await api('github');
      if(ticket===serial) showGithub(binding);
    } else if(page==='history') {
      const offset=/^\d{1,8}$/.test(slug)?Number(slug):0;
      const data=await api('runs?limit='+pageSize+'&offset='+offset);
      if(ticket!==serial) return;
      historyPage={...data,offset};
      showHistory();
    } else if(page==='evolution') {
      const data=await api('evolution');
      if(ticket!==serial) return;
      policy=data;
      main.innerHTML=evolutionPage(policy,info.rules);
    } else {
      const runId=slug||info.runs[0]?.id;
      if(!runId) {
        main.innerHTML=empty('暂无审查记录','导入统一格式的 Diff，或从示例开始。',newRun());
        return;
      }
      if(!/^[a-zA-Z0-9_-]+$/.test(runId)) throw new Error('无效的运行编号。');
      const run=await api('runs/'+runId);
      if(ticket===serial) showReview(run);
    }
  } catch(error) {if(ticket===serial) showFailure(error.message);}
}
window.addEventListener('hashchange',route);

function showGithub(binding,kind=binding?.pulls.length && (!binding.commit_branch || binding.commit_branch===binding.branch)?'pull':'commit') {
  info.github=binding;
  main.innerHTML=githubPage(binding,kind,info);
  const form=$('#github-bind');
  if(form) form.onsubmit=event=>{
    event.preventDefault();
    const input=form.elements.repo,repo=input.value.trim();
    if(!validRepository(repo)) {
      githubError('请填写 GitHub 仓库主页网址或 owner/repo，不要包含凭据、参数或子路径。');
      input.focus();
      return;
    }
    githubAction('bind',$('button',form),{repo});
  };
}
function githubError(message) {
  const error=$('.form-error',main);
  error.textContent=message;
  error.hidden=!message;
  if(message) error.scrollIntoView({block:'nearest'});
}
function showGithubBranches() {
  const ticket=serial,{revision,repo,branch,commit_branch}=info.github;
  const current=commit_branch||branch;
  modal('切换分支',`<p>${esc(repo)}</p>
    <input type="hidden" name="revision" value="${esc(revision)}">
    <div id="branch-options"></div>
    <small>只切换最近提交的来源。不会切换本地 Git 分支，也不会修改远端仓库。</small>`,
    'github-branches','载入提交');
  const form=$('form',dialog),options=$('#branch-options',form),submit=$('[type=submit]',form);
  const active=()=>ticket===serial && dialog.open && form.isConnected;
  async function loadBranches() {
    formError('');
    submit.disabled=true;
    options.innerHTML=waiting('正在读取仓库分支…');
    try {
      const {branches}=await api('github/branches',{revision});
      if(!active()) return;
      options.innerHTML=`<label>提交分支<select name="branch" required>
        ${branches.map(name=>`<option value="${esc(name)}" ${name===current?'selected':''}>${esc(name)}${name===branch?'（默认）':''}</option>`).join('')}
        </select></label>${branches.length>=100?'<small>仅列出默认分支及前 100 个分支。</small>':''}`;
      submit.disabled=!branches.length;
      $('select',options).focus();
    } catch(error) {
      if(!active()) return;
      formError(error.message);
      options.innerHTML=`<button type="button">${icon('refresh')}重试</button>`;
      $('button',options).onclick=loadBranches;
      $('button',options).focus();
    }
  }
  loadBranches();
}
function showGithubFiles(id,button) {
  const ticket=serial,kind=button.dataset.kind;
  const selection={revision:info.github.revision,kind,id};
  const label=kind==='pull'?'PR #'+id:'提交 '+id.slice(0,8);
  modal('选择文件',`<p>${esc(info.github.repo)} · ${esc(label)}</p>
    <input type="hidden" name="revision" value="${esc(selection.revision)}">
    <input type="hidden" name="kind" value="${esc(kind)}">
    <input type="hidden" name="id" value="${esc(id)}">
    <div id="github-files"></div>`,'github-files','审查所选文件');
  const form=$('form',dialog),picker=$('#github-files',form);
  $('[type=submit]',form).disabled=true;
  const active=()=>ticket===serial && dialog.open && form.isConnected;
  async function loadFiles() {
    formError('');
    picker.innerHTML=waiting('正在读取变更文件…');
    try {
      const {files}=await api('github/files',selection);
      if(active()) fileChoices(form,files,fileLimit,formError);
    } catch(error) {
      if(!active()) return;
      formError(error.message);
      picker.innerHTML=`<button type="button">${icon('refresh')}重试</button>`;
      $('button',picker).onclick=loadFiles;
      $('button',picker).focus();
    }
  }
  loadFiles();
}
async function postGithub(action,payload) {
  githubPending=api('github/'+action,payload);
  try {
    const result=await githubPending;
    // 等待时用户可能已离开 GitHub 页，手动导入仍需使用最新仓库。
    if(action!=='review') info.github=result.binding;
    return result;
  } finally {githubPending=null;}
}
async function githubAction(action,button,payload) {
  if(githubPending) return;
  const ticket=serial,label=button.innerHTML;
  const targets=main.querySelectorAll('button:enabled,input:enabled');
  targets.forEach(el=>{el.disabled=true;});
  githubError('');
  button.innerHTML=icon('loader')+({bind:'绑定中…',sync:'同步中…',review:'审查中…'})[action];
  try {
    const result=await postGithub(action,payload);
    if(ticket!==serial) return;
    if(action==='review') {
      location.hash='review/'+encodeURIComponent(result.id);
      return;
    }
    showGithub(result.binding);
    $('[data-action="github-sync"]').focus({preventScroll:true});
    notify(action==='bind'?'已绑定 GitHub 仓库':'已同步仓库');
  } catch(error) {
    if(ticket!==serial) return;
    targets.forEach(el=>{el.disabled=false;});
    button.innerHTML=label;
    githubError(error.message);
    (action==='bind'?$('#github-repo'):button).focus({preventScroll:true});
  }
}

function showHistory() {
  const {runs,offset,total}=historyPage;
  const pageLink=(value,title)=>`<a href="#history/${value}" class="button">${title}</a>`;
  main.innerHTML=`<header class="page-title">
    <h1>审查历史 <span class="count">${esc(total)}</span></h1>
    <div class="search">${icon('search')}<input type="search" placeholder="在本页查找标题或仓库" aria-label="在本页查找标题或仓库"></div>
    </header>
    <section class="sheet records" aria-label="审查记录">
      <div id="results"></div>
      <footer class="actions">
        <span>${runs.length?`${offset+1}–${offset+runs.length} / `:''}${esc(total)} 条记录</span>
        ${offset>0?pageLink(Math.max(0,offset-pageSize),'上一页'):''}
        ${offset+runs.length<total?pageLink(offset+pageSize,'下一页'):''}
      </footer>
    </section>`;
  function filterRows() {
    const query=$('input[type=search]').value.toLowerCase().trim();
    const rows=runs.filter(r=>[r.title,r.repo,r.id].some(s=>s.toLowerCase().includes(query)));
    $('#results').innerHTML=rows.length?rows.map(r=>`<a href="#review/${encodeURIComponent(r.id)}" class="record">
      <div><h3>${esc(r.title)}</h3><code>${esc(r.repo)} · #${esc(r.id.slice(0,8))}</code></div>
      <div class="stats">${Object.keys(severity).map(key=>`<span class="${key}">${icon(key,16)}${severity[key]} ${esc(r.counts[key])}</span>`).join('')}</div>
      <div><span>${esc(r.file_count)} 个文件</span> ${delta(r)}</div>
      <div>${stamp(r.created_at)}<br>策略 ${esc(r.version)}</div>${badge(r)}${icon('right')}
      </a>`).join(''):empty(query?'本页没有匹配记录':'暂无审查记录','',query?'':newRun(),'history');
  }
  $('input[type=search]').oninput=filterRows;
  filterRows();
}

function modal(title,body,action='',submit='') {
  dialog.innerHTML=`<form data-submit="${action}">
    <header><h2 id="dialog-title">${title}</h2>${iconButton('close','close','关闭')}</header>
    <div class="form-body">${body}</div>
    <p class="form-error" role="alert" hidden></p>
    ${action?`<footer class="actions"><button type="button" data-action="close">取消</button>
    <button class="primary" type="submit">${submit}</button></footer>`:''}
    </form>`;
  dialog.showModal();
}
function formError(message) {
  const alert=$('.form-error',dialog);
  alert.textContent=message;
  alert.hidden=!message;
}
function showImport() {
  modal('新建审查',`<div class="field-row">
      <label>审查标题<input name="title" maxlength="120" required placeholder="例如，优化订单同步" autofocus></label>
      <label>仓库<input name="repo" maxlength="100" required value="${esc(info.github?.repo)}" placeholder="组织/仓库名"></label>
    </div>
    <div class="file-actions"><label for="diff">代码变更</label>
      <button class="text-button" type="button" data-action="demo">填入示例</button>
      ${info.java_demo?.diff?'<button class="text-button" type="button" data-action="demo" data-value="java" title="填入含 2 个中危问题的 Java 示例">Java 示例</button>':''}
      <button type="button" data-action="upload">${icon('upload',15)}选择文件</button>
      <input type="file" accept=".diff,.patch,.txt,text/plain" hidden>
    </div>
    <textarea required id="diff" name="diff" spellcheck="false" placeholder="在此粘贴 git diff 的输出，或选择 .diff / .patch 文件"></textarea>
    <div class="file-caption"><small>统一 Diff 格式 · UTF-8 · 最大 1 MiB</small><small id="file-size"></small></div>
    <details><summary>${icon('right',14)}运行预算</summary>
      <div class="field-row">
        <label>最多步骤<input name="max_steps" type="number" min="1" max="500" required value="80"></label>
        <label>限时（秒）<input name="timeout" type="number" min="1" max="120" required value="30"></label>
        <label>令牌预算<input name="token_budget" type="number" min="256" max="32768" required value="4096"></label>
      </div>
    </details>
    <small>${info.mode==='model'?'已启用模型模式。请确认待审代码符合模型服务的数据使用要求。':'本地离线分析，不执行导入的代码。'}${reviewScope(info)}</small>`,'create','开始审查');
  const file=$('input[type=file]',dialog),form=$('form',dialog),{diff,title}=form.elements;
  const submit=$('[type=submit]',form);
  let revision=0;
  diff.oninput=()=>{
    revision++;
    const size=new Blob([diff.value]).size;
    submit.disabled=size>fileLimit;
    $('#file-size').textContent=(size/1024).toFixed(1)+' KiB';
    formError(size>fileLimit?'代码变更超过 1 MiB，请缩小范围。':'');
  };
  file.onchange=async()=>{
    const input=file.files[0];
    if(!input) return;
    file.value='';
    const ticket=++revision;
    submit.disabled=true;
    if(input.size>fileLimit) return formError('文件超过 1 MiB，请缩小变更范围。');
    try {
      const value=new TextDecoder('utf-8',{fatal:true}).decode(await input.arrayBuffer());
      if(!form.isConnected || ticket!==revision) return;
      diff.value=value;
      if(!title.value) title.value=input.name.replace(/\.(diff|patch|txt)$/i,'').slice(0,120);
      diff.oninput();
    } catch {
      if(form.isConnected && ticket===revision) formError('请选择有效的 UTF-8 文本文件，或直接编辑代码变更。');
    }
  };
}
function showContext() {
  const {id,source,context_paths:paths}=view.run;
  if(pendingReruns.has(id)) return notify('当前报告正在复审，请稍候。');
  if(!paths?.length || source?.provider!=='github') return;
  modal('补全 Python 上下文',`
    <p>从 GitHub 读取提交 <code>${esc(source.sha.slice(0,8))}</code> 下勾选的公开文件，核对原始差异后生成新报告。只检查本次新增行。</p>
    <div class="github-options context-files" role="group" aria-label="待补全文件">
      ${paths.map((path,i)=>`<label><input type="checkbox" name="files" value="${esc(path)}" ${i<8?'checked':''}>
        <code>${esc(path)}</code></label>`).join('')}
    </div>
    <small>每次最多 8 个文件，每个不超过 256 KiB，每份报告合计不超过 1 MiB。完整源码保存在本地供离线复审，补全的文件不生成自动补丁。</small>
    <input type="hidden" name="id" value="${esc(id)}">`,'context','读取并复审');
}

function showFeedback(kind) {
  const f=view.run.findings[view.selected];
  const options=Object.entries(info.rules).map(([id,title])=>`<option value="${esc(id)}">${esc(title)} · ${esc(id)}</option>`).join('');
  modal(kind==='fp'?'标记误报':'报告漏报',`${kind==='fp'?
    `<p>${esc(f.title)}<br><code>${esc(f.path)}:${esc(f.line)}</code></p>`:
    `<label>遗漏规则<select required name="rule"><option value="">选择应当命中的规则</option>${options}</select></label>`}
    <label>补充说明<textarea name="note" maxlength="500" placeholder="可选，说明判断依据或代码位置"></textarea></label>
    <small>反馈将用于后续策略评测，不会修改本次审查结论。</small>`,kind,'提交反馈');
}
const controls=()=>dialog.querySelectorAll('button,input,select,textarea');

function importPayload(fields) {
  const title=fields.get('title').trim(),repo=fields.get('repo').trim(),diff=fields.get('diff');
  if(!title || !diff.trim()) throw new Error('请填写审查标题和代码变更。');
  if(repo.split('/').some(part=>!/^[-\p{L}\p{N}_.]+$/u.test(part)||part==='.'||part==='..')) {
    throw new Error('仓库名称可包含文字、数字、点、短横线和下划线。请用 / 分隔非空路径段。');
  }
  if(new Blob([diff]).size>fileLimit) throw new Error('代码变更超过 1 MiB，请缩小范围。');
  const data={title,repo,diff};
  for(const key of ['max_steps','timeout','token_budget']) data[key]=Number(fields.get(key));
  return data;
}
async function submitForm(key,fields,ticket) {
  if(key==='context') {
    const files=fields.getAll('files'),id=fields.get('id');
    if(files.length<1 || files.length>8) throw new Error('请选择 1 到 8 个文件。');
    if(id!==view?.run.id || pendingReruns.has(id)) throw new Error('报告已变化或正在复审。');
    return requestRerun(id,ticket,'context',{files});
  }
  if(key==='github-branches') {
    const {binding}=await postGithub('sync',{revision:fields.get('revision'),branch:fields.get('branch')});
    if(ticket!==serial) return;
    dialog.close();
    showGithub(binding,'commit');
    $('[data-action="github-branches"]').focus({preventScroll:true});
    notify('已载入所选分支的最近提交');
    return;
  }
  if(key==='github-unbind') {
    const result=await postGithub('unbind',{revision:info.github.revision});
    if(ticket!==serial) return;
    dialog.close();
    showGithub(result.binding);
    $('#github-repo').focus();
    notify('已解绑，审查历史已保留');
    return;
  }
  if(key==='create' || key==='github-files') {
    const result=key==='create'?await api('runs',importPayload(fields)):await postGithub('review',{
      revision:fields.get('revision'),kind:fields.get('kind'),id:fields.get('id'),files:fields.getAll('files'),
    });
    if(ticket!==serial) return;
    dialog.close();
    location.hash='review/'+encodeURIComponent(result.id);
    return;
  }
  if(key==='fp'||key==='fn') {
    const {run,selected}=view;
    const payload={run_id:run.id,kind:key,note:fields.get('note').trim()};
    if(key==='fp') payload.finding_id=run.findings[selected].id;
    else payload.rule=fields.get('rule');
    const result=await api('feedback',payload);
    if(ticket!==serial) return;
    if(result.created || !run.feedback.some(row=>row.finding_id===payload.finding_id && row.kind===key)) run.feedback.push(payload);
    dialog.close();
    notify(result.created?'反馈已记录':'已记录过相同反馈');
    if(key==='fp') drawWorkspace();
    return;
  }
  const payload=key==='evolve'?{train:fields.has('train')}:{};
  const result=await api(key,payload);
  if(ticket!==serial) return;
  dialog.close();
  showPolicy(result);
}
function showPolicy(result) {
  policy=result;
  info.version=policy.version;
  main.innerHTML=evolutionPage(policy,info.rules);
  if(policy.message) notify(policy.message);
}
dialog.addEventListener('cancel',event=>{if(busy) event.preventDefault();});
dialog.addEventListener('submit',async event=>{
  event.preventDefault();
  if(busy) return;
  const form=event.target,fields=new FormData(form),task=form.dataset.submit;
  if(!task) return;
  const submit=$('[type=submit]',form),label=submit.textContent;
  if(submit.disabled) return;
  const inputs=controls();
  busy=true;
  formError('');
  inputs.forEach(el=>{el.disabled=true;});
  submit.innerHTML=icon('loader')+(task==='evolve'?'评测中…':['create','github-files','context'].includes(task)?'审查中…':'提交中…');
  try {await submitForm(task,fields,serial);}
  catch(error) {if(form.isConnected && dialog.open) formError(error.message);}
  finally {
    busy=false;
    inputs.forEach(el=>{el.disabled=false;});
    submit.textContent=label;
  }
});
dialog.addEventListener('keydown',event=>{
  if(event.key==='Enter' && (event.ctrlKey||event.metaKey) && !busy) {
    event.preventDefault();
    $('[type="submit"]',dialog)?.click();
  }
});
function showPolicyDialog(action) {
  const current=policy.versions.find(v=>v.version===policy.version);
  if(action==='rollback') {
    modal('回滚策略',`<p>将当前策略从 ${esc(policy.version)} 切换到 ${esc(policy.rollback_to??current?.parent)}。回滚对该租户后续审查生效，历史报告保留。</p>`,action,'确认回滚');
  } else {
    modal('演进策略',`<p>基于人工反馈生成候选策略。验证集指标改善且留出集不退化时，自动为当前租户启用新版本。</p>
      <label class="choice"><input type="checkbox" name="train" checked>同时使用 ${esc(policy.dataset.train)} 份受控训练样本</label>
      <small>取消勾选后，仅根据人工反馈提出修改。两种方式都会运行验证集和留出集评测。</small>`,action,'开始演进');
  }
}
const actions = {};

main.addEventListener('input',event=>{
  const filter=event.target.closest('.coverage-filter');
  if(!filter) return;
  const panel=filter.closest('.coverage'),list=$('ul',panel);
  const query=$('input',filter).value.trim().toLowerCase(),status=$('select',filter).value;
  let visible=0;
  for(const row of list.children) {
    row.hidden=Boolean(status && row.dataset.status!==status) || !$('code',row).textContent.toLowerCase().includes(query);
    if(!row.hidden) visible++;
  }
  $('output',filter).textContent=`${visible} / ${list.childElementCount} 个文件`;
  $('.coverage-empty',panel).hidden=visible>0;
  list.scrollTop=0;
});
function drawWorkspace() {
  const active=document.activeElement;
  const list=$('.scroll-list');
  const oldScroll=list?.scrollTop||0;
  $('#workspace').innerHTML=reviewBody(view);
  if(list && $('.scroll-list')) $('.scroll-list').scrollTop=oldScroll;
  if(active?.dataset.action) {
    const target=[...document.querySelectorAll('[data-action]')].find(el=>
      el.dataset.action===active.dataset.action && el.dataset.value===active.dataset.value && el.getClientRects().length);
    target?.focus({preventScroll:true});
  }
  $('.issue[aria-current=true]')?.scrollIntoView({block:'nearest'});
  $('.anchor')?.scrollIntoView({block:'nearest',inline:'nearest'});
}
function tab(key) {
  stopPlayback();
  view.tab=key;
  main.innerHTML=reviewPage(view);
  $('.tabs [aria-pressed=true]').focus({preventScroll:true});
  $('.anchor')?.scrollIntoView({block:'nearest',inline:'nearest'});
}
function moveIssue(by) {
  const items=filtered(view);
  const i=items[items.indexOf(view.selected)+by];
  if(i!=null) {view.selected=i;drawWorkspace();}
}
function moveEvent(index) {
  view.event=index;
  const length=view.run.trace.length;
  if(index===length-1) stopPlayback();
  const toggle=$('[data-action="play"]');
  toggle.innerHTML=view.playing?icon('pause')+'暂停':icon('play')+'播放';
  $('[data-action="prev-event"]').disabled=!index;
  $('[data-action="next-event"]').disabled=index===length-1;
  $('#progress').textContent=(index+1)+' / '+length;
  $('.timeline [aria-current=step]').setAttribute('aria-current','false');
  const active=$('.timeline').children[index];
  active.setAttribute('aria-current','step');
  active.scrollIntoView({block:'nearest'});
  $('#event-data').innerHTML=eventDetails(view.run.trace[index]);
}
function play() {
  if(view.playing) stopPlayback();
  else {
    if(view.event===view.run.trace.length-1) view.event=0;
    view.playing=true;
    timer=setInterval(()=>moveEvent(view.event+1),1200);
  }
  moveEvent(view.event);
}
async function copy(value) {
  try {await navigator.clipboard.writeText(value);notify('已复制到剪贴板');}
  catch {notify('浏览器无法访问剪贴板，请手动复制。');}
}
async function rerun(_,button) {
  const {id}=view.run, ticket=serial;
  if(pendingReruns.has(id)) return;
  view.rerunning=button.disabled=true;
  button.innerHTML=icon('loader')+'复审中…';
  try {
    await requestRerun(id,ticket,'rerun',{});
  } catch(error) {
    if(view?.run.id===id) notify(error.message);
  }
}

async function requestRerun(id,ticket,operation,payload) {
  pendingReruns.add(id);
  try {
    const result=await api('runs/'+encodeURIComponent(id)+'/'+operation,payload);
    if(ticket===serial) {
      if(operation==='context') dialog.close();
      location.hash='review/'+encodeURIComponent(result.id);
    } else if(view?.run.id===id) {
      view.run.latest_rerun_id=result.id;
      main.innerHTML=reviewPage(view);
    }
  } finally {
    pendingReruns.delete(id);
    if(view?.run.id===id) {
      view.rerunning=false;
      // 用户可能已切换标签，恢复当前 DOM 中的新按钮。
      const active=$('[data-action="rerun"]',main);
      if(active) {
        active.disabled=false;
        active.innerHTML=icon('refresh')+'重新审查';
      }
    }
  }
}
async function runAction(action,button) {
  const ticket=serial;
  const previous=button.innerHTML;
  const targets=action==='evaluate'?document.querySelectorAll('.page-title button:enabled'):[button];
  targets.forEach(el=>{el.disabled=true;});
  button.innerHTML=icon('loader')+(action==='evaluate'?'评测中…':'恢复中…');
  try {
    const result=await api(action==='evaluate'?'evaluate':'runs/'+encodeURIComponent(view.run.id)+'/resume',{});
    if(ticket!==serial) return;
    if(action==='evaluate') showPolicy(result);
    else showReview(result);
  } catch(error) {
    if(ticket===serial) {
      targets.forEach(el=>{el.disabled=false;});
      button.innerHTML=previous;
      notify(error.message);
    }
  }
}
Object.assign(actions,{
  new:showImport,close:()=>dialog.close(),upload:()=>$('input[type=file]',dialog).click(),
  'github-tab':kind=>{
    showGithub(info.github,kind);
    $('.tabs [aria-pressed=true]').focus({preventScroll:true});
  },
  'github-sync':(_,button)=>githubAction('sync',button,{revision:info.github.revision}),
  'github-branches':showGithubBranches,
  'github-files':showGithubFiles,
  'github-review':(id,button)=>githubAction('review',button,{revision:info.github.revision,kind:button.dataset.kind,id}),
  'github-unbind':()=>modal('解绑仓库',`<p>确认解绑 ${esc(info.github.repo)}？本地审查历史会保留，GitHub 仓库不受影响。</p>`,'github-unbind','确认解绑'),
  demo:language=>{
    const sample=language==='java'?info.java_demo:info.demo;
    const {title,repo,diff}=$('form',dialog).elements;
    title.value=sample.title;
    repo.value=sample.repo;
    diff.value=sample.diff;
    diff.oninput();
  },
  tab, retry:route,
  expand:()=>{view.expanded=!view.expanded;drawWorkspace();},
  filter:value=>{view.filter=value;view.selected=filtered(view)[0];drawWorkspace();},
  issue:value=>{view.selected=Number(value);view.expanded=false;drawWorkspace();},
  'prev-issue':()=>moveIssue(-1),'next-issue':()=>moveIssue(1),
  'copy-id':()=>copy(view.run.id),
  'copy-snippet':()=>copy(view.run.findings[view.selected].snippet),
  'copy-patch':()=>copy(view.run.repair.patch),
  'copy-diff':()=>copy(view.run.diff),
  'show-line':()=>{
    const f=view.run.findings[view.selected];
    view.file=Math.max(0,view.run.files.findIndex(file=>file.path===f.path));
    view.focusLine=f.line;
    view.focusOld=f.evidence.side==='old';
    tab('diff');
  },
  file:value=>{view.file=Number(value);view.focusLine=0;view.focusOld=false;drawWorkspace();},
    'coverage-file':value=>{view.file=Number(value);view.focusLine=0;view.focusOld=false;tab('diff');},
  play,
  'prev-event':()=>{stopPlayback();moveEvent(view.event-1);},
  'next-event':()=>{stopPlayback();moveEvent(view.event+1);},
  event:value=>{stopPlayback();moveEvent(Number(value));},
  fp:()=>showFeedback('fp'),fn:()=>showFeedback('fn'),
  evolve:()=>showPolicyDialog('evolve'),rollback:()=>showPolicyDialog('rollback'),
  evaluate:(_,button)=>runAction('evaluate',button),
  resume:(_,button)=>runAction('resume',button),
  rerun,context:showContext,
});
connection.onclick=()=>modal('运行环境',`<dl>
  <dt>审查模式</dt><dd>${info.mode==='model'?'模型模式':'本地离线'}</dd>
  <dt>当前租户</dt><dd>${esc(info.tenant)}</dd>
  <dt>当前策略</dt><dd>${esc(info.version)}</dd>
  <dt>存储</dt><dd>${esc(info.storage)}</dd>
  </dl>`);
document.addEventListener('click',event=>{
  const button=event.target.closest('button[data-action]');
  if(!button||button.disabled) return;
  const {action,value}=button.dataset;
  if(Object.hasOwn(actions,action)) actions[action](value,button);
});
document.addEventListener('keydown',event=>{
  if(event.defaultPrevented||event.ctrlKey||event.altKey||event.metaKey||event.isComposing||dialog.open) return;
  if(event.target.closest('input,textarea,select,button,a,summary,pre,.code-scroll')) return;
  if(view?.tab==='issues' && ['ArrowLeft','ArrowRight'].includes(event.key)) {
    event.preventDefault();
    moveIssue(event.key==='ArrowLeft'?-1:1);
  }
});
route();
