import {$,badge,empty,esc,icon,reviewScope,stamp} from './ui.js';

// 只接受仓库主页或简称。外链始终从仓库名和编号构造，忽略第三方提供的网址。
const repository=/^[a-z0-9-]+\/(?!\.{1,2}$)[a-z0-9_.-]+$/i;
export const validRepository=value=>repository.test(value.replace(/^https:\/\/github\.com\//i,'').replace(/\/$/,''));
function external(repo,suffix,label) {
  if(!repository.test(repo)) return esc(label);
  return `<a class="github-link" href="https://github.com/${esc(repo)}${suffix}" target="_blank" rel="noopener noreferrer">${esc(label)}${icon('open',14)}</a>`;
}
function changeLink(repo,kind,{id,sha},label) {
  if(kind==='pull' && /^[1-9]\d*$/.test(id)) return external(repo,'/pull/'+id,label);
  if(kind==='commit' && /^[a-f0-9]{40}$/i.test(sha)) return external(repo,'/commit/'+sha,label);
  return esc(label);
}
export function githubSource({source,repo}) {
  if(source?.provider!=='github') return '';
  const label=source.kind==='pull'?'PR #'+source.id:'提交 '+String(source.sha).slice(0,8);
  const branch=source.kind==='commit'&&source.branch?
    `<span class="commit-branch">${icon('branch',15)}<code title="${esc(source.branch)}">${esc(source.branch)}</code></span>`:'';
  return branch+changeLink(repo,source.kind,source,'GitHub · '+label);
}

function bindPage() {
  return `<header class="page-title"><div><h1>GitHub 仓库</h1>
    <p>从公开仓库选择 PR 或提交，直接开始审查。</p></div></header>
    <form class="sheet github-bind" id="github-bind">
      <label for="github-repo">GitHub 仓库</label>
      <div><input type="text" id="github-repo" name="repo" autocomplete="off" spellcheck="false"
        required maxlength="200" placeholder="仓库主页网址或 owner/repo" aria-describedby="github-help">
        <button class="primary" type="submit">${icon('repo')}绑定仓库</button></div>
      <p id="github-help">${icon('shield',16)}只读访问公开仓库，无需令牌。绑定时同步一次，之后由你手动同步。</p>
      <p class="form-error" role="alert" hidden></p>
    </form>`;
}
function lastReview(run) {
  if(!run) return '';
  if(run.status!=='completed') return badge(run);
  const count=run.counts.high+run.counts.medium+run.counts.low;
  const files=run.total_files>run.file_count ? run.file_count+' / '+run.total_files : run.file_count;
  return `${badge(run)}<span>${esc(files)} 个文件 · ${count?esc(count)+' 条发现':'未发布发现'}</span>`;
}
function row(repo,kind,item) {
  const previous=item.run_id;
  return `<article class="github-item">
    <div>
      <h2>${changeLink(repo,kind,item,item.title)}</h2>
      <div class="meta">${kind==='pull'?`<strong>#${esc(item.id)}</strong>`:''}
        <code title="${esc(item.sha)}">${esc(item.sha.slice(0,8))}</code>
        <span>${esc(item.author)}</span><time datetime="${esc(item.date)}">${stamp(item.date)}</time>
        ${previous?lastReview(item.review):''}
      </div>
    </div>
    <div class="actions">
      ${previous?`<a class="github-link" href="#review/${encodeURIComponent(previous)}" title="查看最近一次审查，可能只包含部分文件">查看结果${icon('right',15)}</a>`:''}
      <button type="button" class="subtle" data-action="github-files" data-kind="${kind}" data-value="${esc(item.id)}">选择文件</button>
      <button type="button" class="${previous?'':'tinted'}" data-action="github-review" data-kind="${kind}" data-value="${esc(item.id)}" title="审查完整变更">
        ${icon(previous?'refresh':'play',15)}${previous?'再次审查':'开始审查'}
      </button>
    </div>
  </article>`;
}

function sizeLabel(bytes) {
  if(bytes<1024) return bytes+' B';
  return bytes<1048576 ? +(bytes/1024).toFixed(1)+' KiB' : +(bytes/1048576).toFixed(2)+' MiB';
}

export function fileChoices(form,files,limit,showError) {
  const picker=$('#github-files',form),submit=$('[type=submit]',form);
  if(!files.length) {
    picker.innerHTML='<p>本次变更没有可选文件。</p>';
    return;
  }
  picker.innerHTML=`<div class="search">${icon('search')}<input type="search" aria-label="筛选文件" placeholder="按文件名或路径筛选" spellcheck="false"></div>
    <div class="file-actions">
      <span id="github-matches"></span>
      <button type="button" class="text-button" id="github-all">全选匹配</button>
      <button type="button" class="text-button" id="github-clear">清空选择</button>
    </div>
    <div class="github-options" role="group" aria-label="变更文件">
      ${files.map(file=>`<label>
        <input type="checkbox" name="files" value="${esc(file.path)}" aria-label="${esc(file.path)}">
        <code>${esc(file.path)}</code>
        <small>${file.binary?'<span>二进制</span> ':''}${sizeLabel(file.bytes)}</small>
      </label>`).join('')}
      <p hidden>没有匹配的文件</p>
    </div>
    <output aria-live="polite"></output>
    <small>最多 128 个文件、1 MiB、512 个差异段。</small>`;
  const filter=$('input[type=search]',picker),list=$('.github-options',picker);
  const inputs=[...list.querySelectorAll('input')],all=$('#github-all',picker),clear=$('#github-clear',picker);
  function update() {
    let count=0,bytes=0,hunks=0;
    inputs.forEach((input,i)=>{
      if(!input.checked) return;
      count++;
      bytes+=files[i].bytes;
      hunks+=files[i].hunks;
    });
    $('output',picker).textContent=`已选 ${count} 个文件 · ${sizeLabel(bytes)} · ${hunks} 个差异段`;
    const error=count>128?'最多选择 128 个文件。':bytes>limit?'所选差异超过 1 MiB。':
      hunks>512?'所选文件超过 512 个差异段。':'';
    clear.disabled=!count;
    submit.disabled=!count || !!error;
    showError(error);
  }
  filter.oninput=()=>{
    const query=filter.value.trim().toLowerCase();
    let matched=0;
    for(const input of inputs) {
      input.parentElement.hidden=!input.value.toLowerCase().includes(query);
      if(!input.parentElement.hidden) matched++;
    }
    $('#github-matches',picker).textContent=matched+' / '+files.length+' 个文件';
    $('p',list).hidden=!!matched;
    all.disabled=!matched;
    list.scrollTop=0;
  };
  filter.onkeydown=event=>{
    if(event.key==='Enter' && !event.ctrlKey && !event.metaKey) event.preventDefault();
  };
  all.onclick=()=>{
    for(const input of inputs) if(!input.parentElement.hidden) input.checked=true;
    update();
  };
  clear.onclick=()=>{
    for(const input of inputs) input.checked=false;
    update();
  };
  list.onchange=update;
  filter.oninput();
  update();
  filter.focus();
}
export function githubPage(binding,kind,info) {
  if(!binding) return bindPage();
  const {repo,branch,synced_at,language,pulls,commits}=binding;
  const selected=binding.commit_branch||branch;
  const rows=kind==='pull'?pulls:commits;
  const source=selected===branch?'默认分支':'所选分支';
  const emptyPulls=binding.pulls_enabled===false?'此仓库已关闭 PR 功能，可从'+source+'选择提交。':
    commits.length?'暂无开放 PR，下方为'+source+'的最近提交。':'暂无开放 PR。';
  const tab=(value,title,count)=>`<button data-action="github-tab" data-value="${value}" aria-pressed="${value===kind}"
    ${!count && value!==kind?'disabled':''}>${title}<span class="count">${count}</span></button>`;
  return `<header class="review-top github-top">
    <div class="identity">
      <div class="repo">${icon('repo')}GitHub<span>已绑定 · 只读</span></div>
      <h1>${esc(repo)}</h1>
      <div class="meta">
        <span>${icon('branch')}默认分支 <code>${esc(branch)}</code></span>
        ${language?`<span>${icon('code')}${esc(language)}</span>`:''}
        <span>${icon('clock')}上次同步 ${stamp(synced_at)}</span>
        ${external(repo,'','打开仓库')}
      </div>
    </div>
    <div class="actions">
      <button class="primary" data-action="github-sync">${icon('refresh')}同步</button>
      <button data-action="github-unbind">解绑</button>
    </div>
    </header>
    <div class="notice">${icon('low')}<span>${reviewScope(info)}${info.mode==='model'?'已启用模型模式，请确认变更可发送至模型服务。':''}</span></div>
    <div class="tab-bar">
      <div class="tabs" role="group" aria-label="变更类型">
        ${tab('pull','开放 PR',pulls.length)}${tab('commit','最近提交',commits.length)}
      </div>
      <div class="github-branch">
        <span class="commit-branch">提交分支 <code title="${esc(selected)}">${esc(selected)}</code></span>
        <button type="button" data-action="github-branches">${icon('branch',15)}切换分支</button>
      </div>
    </div>
    <p class="form-error" role="alert" hidden></p>
    <section class="sheet records github-list" aria-label="${kind==='pull'?'开放 PR':'最近提交'}">
      ${!pulls.length?`<p>${emptyPulls}</p>`:''}
      ${rows.length?rows.map(item=>row(repo,kind,item)).join(''):empty('暂无提交','有新提交后，请手动同步。','','branch')}
    </section>`;
}
