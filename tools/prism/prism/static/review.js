import {badge,delta,elapsed,empty,esc,icon,iconButton,percent,pick,roles,runPath,severity,stamp} from './ui.js';
import {githubSource} from './github.js';

const tabs = {issues:['list','审查发现'],diff:['code','代码变更'],patch:['patch','修复补丁'],trace:['trace','执行轨迹']};
const gates = {format:'结构',evidence:'证据',confidence:'置信度',release:'发布'};
const kinds = {ast:'AST 证据',call_chain:'调用链证据',line:'行证据',context:'上下文证据'};
const changeNames={added:'新增',modified:'修改',deleted:'删除',renamed:'重命名',copied:'复制',binary:'二进制',metadata:'元数据'};
const statuses={checked:'已检查',partial:'部分覆盖',skipped:'未覆盖'};
const statusColor={checked:'success',partial:'medium',skipped:'low'};
export function reviewState(run) {
  return {run, tab:'issues',filter:'all',selected:0,file:0,focusLine:0,focusOld:false,event:0,playing:false,expanded:false};
}
export function filtered(state) {
  const {run,filter}=state;
  return run.findings.map((_,i)=>i).filter(i=>filter==='all' || run.findings[i].severity===filter);
}

function notices(run) {
  const resume = ['dead','paused'].includes(run.status);
  const pending = ['queued','running'].includes(run.status);
  return `${run.error||resume||pending ? `<div class="notice ${pending?'':'warn'}" role="status">
    ${icon(pending?'loader':'medium')}<span>${esc(run.error||(pending?'正在等待审查完成，页面将自动更新。':'审查未完成，尚无最终结论。'))}</span>
    ${resume?'<button data-action="resume">恢复审查</button>':''}</div>` : ''}
    ${run.warnings?.length ? `<details class="notice warn" ${run.warnings.length<=3?'open':''}><summary>${icon('medium')}审查范围提醒 · ${run.warnings.length} 项${icon('down',15)}</summary>
    <ul>${run.warnings.map(w=>`<li>${esc(w)}</li>`).join('')}</ul></details>`:''}`;
}
export function reviewPage(state) {
  const {run}=state;
  return `<header class="review-top">
    <div class="identity">
      <div class="repo">${icon('repo')}<b>${esc(run.repo)}</b><span class="id">/</span>
        <span class="id" title="${esc(run.id)}">#${esc(run.id.slice(0,8))}</span>${iconButton('copy-id','copy','复制运行编号')}</div>
      <div class="heading"><h1>${esc(run.title)}</h1>${badge(run)}</div>
      <div class="meta">
        <span>${icon('file')}${esc(run.file_count)} 个文件 ${delta(run)}</span>
        <span>${icon('calendar')}${stamp(run.created_at)}</span>
        <span>${icon('clock')}${esc(elapsed(run.duration_ms))}</span>
        <span>${icon('branch')}策略 ${esc(run.version)}</span>
        ${githubSource(run)}
        ${run.source?.context_files?.length?`<span>${icon('file',15)}已补全 ${run.source.context_files.length} 个 Python 文件</span>`:''}
        ${run.rerun_of?`<a class="github-link" href="#review/${encodeURIComponent(run.rerun_of)}">${icon('history',15)}查看原报告</a>`:''}
        ${run.latest_rerun_id?`<a class="github-link" href="#review/${encodeURIComponent(run.latest_rerun_id)}">${icon('right',15)}查看最新复审</a>`:''}
      </div>
    </div>
    <div class="actions">
      ${run.status==='completed'?`<button data-action="rerun" title="用当前策略重新检查本地保存的差异，保留原报告" ${state.rerunning?'disabled':''}>
        ${state.rerunning?icon('loader')+'复审中…':icon('refresh')+'重新审查'}</button>`:''}
      <a download class="button" href="${runPath(run)}/report" title="下载 JSON 格式的审查报告">${icon('download')}下载报告</a>
      ${run.repair?.patch ? `<a download class="button tinted" href="${runPath(run)}/patch">${icon('patch')}下载补丁</a>`:''}
    </div>
    </header>${notices(run)}
    <div class="tab-bar">
      <div class="tabs" aria-label="报告内容">
        ${Object.entries(tabs).map(([key,[glyph,label]])=>`<button data-action="tab" data-value="${key}" aria-pressed="${state.tab===key}">${icon(glyph,18)}${label}${key==='issues'?`<span class="count">${run.findings.length}</span>`:''}</button>`).join('')}
      </div>
      ${run.status==='completed'?`<button class="subtle" data-action="fn" title="报告漏报" aria-label="报告漏报">${icon('message')}报告漏报</button>`:''}
    </div>
    <section id="workspace" aria-label="${tabs[state.tab][1]}">${reviewBody(state)}</section>`;
}

export function reviewBody(state) {
  switch(state.tab) {
    case 'diff': return diffPanel(state);
    case 'patch': return patchPanel(state.run);
    case 'trace': return tracePanel(state);
    default: return issuesPanel(state);
  }
}

function rejected(run) {
  if(!run.rejected?.length) return '';
  return `<details class="rejections"><summary>${icon('low',16)}退回 ${run.rejected.length} 项${icon('down',14)}</summary>
    ${run.rejected.map(row=>`<p><code>${esc(row.rule)}</code><br>${esc(row.reason)}</p>`).join('')}</details>`;
}

function pythonCoverage(run) {
  const counts={full:0,recovered:0,failed:0,context:0};
  for(const {python_hunks:hunks} of run.coverage) {
    if(!hunks) continue;
    for(const key of Object.keys(counts)) {
      if(Number.isSafeInteger(hunks[key]) && hunks[key]>0) counts[key]+=hunks[key];
    }
  }
  const {full,recovered,failed,context}=counts;
  if(!recovered && !failed && !context) return '';
  return `<div class="python-coverage">
    <strong>Python · 共 ${full+recovered+failed+context} 个片段</strong>
    <span>整段解析 ${full}</span>
    ${context?`<span class="success">全文解析 ${context}</span>`:''}
    <span class="${recovered?'medium':''}" title="只排除两端不完整的旧上下文，保留全部新增行">恢复解析 ${recovered}</span>
    <span class="${failed?'medium':''}">未解析 ${failed}</span>
    ${run.source?.provider==='github' && run.context_paths?.length?
      `<button class="text-button" data-action="context">${icon('file',15)}补全上下文</button>`:''}
  </div>`;
}

function coveragePanel(run) {
  const items=run.coverage;
  if(!items?.length || run.status!=='completed') return '';
  const positions=new Map(run.files.map((file,index)=>[file.path,index]));
  function fileLink(path) {
    const label=`<code>${esc(path)}</code>`;
    if(!positions.has(path)) return label;
    return `<button class="text-button" data-action="coverage-file" data-value="${positions.get(path)}"
      aria-label="查看 ${esc(path)} 的变更" title="查看代码变更">${label}${icon('right',14)}</button>`;
  }
  return `<details class="coverage" ${run.findings.length?'':'open'}>
    <summary>${icon('right',15)}<strong>检查范围</strong>
      ${Object.entries(statuses).map(([key,label])=>`<span class="${statusColor[key]}">${label} ${items.filter(item=>item.status===key).length}</span>`).join('')}
    </summary>
    ${pythonCoverage(run)}
    ${items.length>6?`<div class="coverage-filter">
      <div class="search">${icon('search')}<input type="search" aria-label="筛选检查路径" placeholder="按文件路径筛选"></div>
      <select aria-label="覆盖状态"><option value="">全部状态</option>
        ${Object.entries(statuses).map(([key,label])=>`<option value="${key}">${label}</option>`).join('')}
      </select>
      <output aria-live="polite">${items.length} / ${items.length} 个文件</output>
    </div>`:''}
    <ul>${items.map(item=>`<li data-status="${esc(item.status)}">
      <div><span class="badge ${statusColor[item.status]||'low'}">${esc(pick(statuses,item.status))}</span>
        <small>${esc(pick(changeNames,item.change))}</small>${fileLink(item.path)}</div>
      <div>${item.checks?.length?`<strong>${esc(item.checks.join(' · '))}</strong>`:''}
        ${item.details.map(detail=>`<p>${esc(detail)}</p>`).join('')}</div>
    </li>`).join('')}</ul><p class="coverage-empty" hidden>没有匹配的文件</p>
  </details>`;
}

function noFindings(run) {
  if(run.status!=='completed') return empty('尚无审查结果','可在执行轨迹中查看当前进度。',
    '<button data-action="tab" data-value="trace">查看执行轨迹</button>','low');
  const coverage=run.coverage;
  let title='暂无已发布的发现', detail, glyph='low';
  if(run.rejected?.length) {
    detail='候选发现被退回，请查看下方退回原因并人工复核。';
  } else if(!coverage?.length && run.roles?.length===0) {
    title='本次未执行内容检查';
    detail=run.latest_rerun_id?'旧版未为这些变更分配审查角色。请打开上方的「查看最新复审」。':
      '旧版未为这些变更分配审查角色。点击上方的「重新审查」，用当前规则复查这份差异。';
  } else if(!coverage?.length) {
    detail='旧报告未记录逐文件检查范围。可重新审查，查看每个文件的检查结果。';
  } else if(coverage.every(item=>item.status==='skipped')) {
    title='本次未执行内容检查';
    detail='请按下方未覆盖原因补充差异或人工复核。';
  } else if(!coverage.some(item=>item.status==='checked')) {
    const basic=coverage.every(item=>item.checks.every(name=>['基础检查','合并冲突标记','删除范围'].includes(name)));
    title=basic?'本次仅完成基础检查':'本次仅覆盖部分变更';
    detail='下方列出了各文件的检查内容。请人工复核其余逻辑。';
  } else {
    title='本次检查未命中规则';
    detail=coverage.some(item=>item.status!=='checked') || run.verdict!=='pass'
      ?'请人工复核范围提醒与下方未覆盖的内容。':'本次只检查列出的规则，仍需结合业务逻辑核对变更。';
    if(run.verdict==='pass') glyph='ok';
  }
  return empty(title,detail,'<button data-action="tab" data-value="diff">查看代码变更</button>',glyph)
    +rejected(run)+coveragePanel(run);
}

function issuesPanel(state) {
  const {run,filter,selected,expanded}=state;
  const items=filtered(state), pos=items.indexOf(selected), finding=run.findings[selected];
  if(!run.findings.length) return noFindings(run);
  const counts={...run.counts,all:run.findings.length};
  return `${coveragePanel(run)}<div class="split issues ${expanded?'expanded':''}">
      <div class="mobile-picker">
        <button class="subtle" data-action="expand" aria-expanded="${expanded}">${icon('list')}${filter==='all'?'全部问题':pick(severity,filter)} · ${pos+1} / ${items.length}${icon(expanded?'up':'down',14)}</button>
      </div>
      <aside class="issue-list" aria-label="问题清单">
        <div class="filters">${Object.entries({all:'全部',...severity}).map(([key,label])=>`<button data-action="filter" data-value="${key}"
            ${!counts[key]?'disabled':''} aria-pressed="${key===filter}">${key!=='all'?`<i class="dot ${key}"></i>`:''}${label} <b>${esc(counts[key])}</b></button>`).join('')}</div>
        <div class="scroll-list">
          ${items.map(i=>{
            const f=run.findings[i];
            return `<button data-action="issue" data-value="${i}" class="issue" aria-current="${i===selected}">
              <span class="${esc(f.severity)}">${icon(f.severity,18)}</span>
              <span class="item-main"><strong>${esc(f.title)}</strong>
                <code title="${esc(f.path)}:${esc(f.line)}">${esc(f.path)}:${esc(f.line)}</code></span>
              ${i===selected?icon('right',15):''}</button>`;
          }).join('')}
        </div>
        ${rejected(run)}
      </aside>
      <article class="finding">
        <div class="step-controls">
          ${iconButton('prev-issue','left','上一个问题',pos<=0)}
          <span>${pos+1} / ${items.length}</span>
          ${iconButton('next-issue','right','下一个问题',pos===items.length-1)}
        </div>
        ${finding ? findingDetail(run,finding):''}
      </article>
    </div>`;
}

// 片段和完整变更共用行号映射。删除证据按原文件计数，新增证据按新文件计数。
const hunkHeader=/^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/;
function* sideRows(raw,old) {
  let line=0,remaining=0,hunk=0;
  const sign=old?'-':'+';
  for(let index=0;index<raw.length;index++) {
    const text=raw[index], match=text.match(hunkHeader);
    if(match) {
      line=Number(match[old?1:3]);
      remaining=Number(match[old?2:4]??1);
      hunk++;
    } else if(remaining && (text[0]===sign || text[0]===' ')) {
      yield {index,hunk,line,sign:text[0]===sign?sign:''};
      line++;
      remaining--;
    }
  }
}
function excerpt(run,finding) {
  const old=finding.evidence.side==='old';
  const fallback=[{line:finding.line,text:finding.snippet,sign:old?'-':'+'}];
  // 配置证据已在后端脱敏，避免从原始 Diff 带入相邻变量值。
  if(/(?:^|\/)\.env(?:\.|$)|\.env$/i.test(finding.path)) return fallback;
  const chunk=fileDiffs(run)?.[run.files.findIndex(item=>item.path===finding.path)];
  if(!chunk) return fallback;
  const raw=chunk.split(/\r?\n/), rows=[];
  for(const row of sideRows(raw,old)) {
    if(row.line>finding.line+2) break;
    if(Math.abs(row.line-finding.line)<=2) rows.push({...row,text:raw[row.index].slice(1)});
  }
  const anchor=rows.find(row=>row.sign && row.line===finding.line && row.text.trim()===finding.snippet.trim());
  return anchor?rows.filter(row=>row.hunk===anchor.hunk):fallback;
}

function highlight(text) {
  if(text.length>3000) return esc(text);
  const tokens=/(#.*)|("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')|\b(import|from|as|def|class|for|in|if|elif|else|return|raise|try|except|pass|finally|with|not|is|and|or|None|True|False|await|async|yield|lambda)\b|(\b\w+)(?=\()|(\b\d+\b)/g;
  let html='',start=0;
  for(const m of text.matchAll(tokens)) {
    html+=esc(text.slice(start,m.index));
    html+=`<span class="tok-${m.slice(1).findIndex(Boolean)}">${esc(m[0])}</span>`;
    start=m.index+m[0].length;
  }
  return html+esc(text.slice(start));
}
function findingDetail(run,f) {
  const marked=run.feedback?.some(row=>row.kind==='fp' && row.finding_id===f.id);
  const availability = run.repair?.fixed?.includes(f.id) && run.repair?.patch;
  return `<div class="finding-title">
      <span class="badge ${esc(f.severity)}">${esc(pick(severity,f.severity))}</span><h2>${esc(f.title)}</h2>
    </div>
    <div class="meta detail-meta">
      <span>${icon(f.role==='security'?'shield':'trace',16)}${esc(pick(roles,f.role))}</span>
      <span>${icon('target',16)}置信度 ${percent(f.confidence)}</span><code>${esc(f.rule)}</code>
    </div>
    <section class="source" aria-label="源码证据">
      <header>${icon('code')}<code>${f.evidence.side==='old'?'原文件 · ':''}${esc(f.path)}<b>:${esc(f.line)}</b></code>
        ${iconButton('copy-snippet','copy','复制证据代码')}
        <button class="subtle" data-action="show-line" aria-label="查看代码变更" title="查看代码变更">查看变更${icon('open',15)}</button>
      </header>
      <div class="code-scroll" tabindex="0" aria-label="证据代码">
        <div class="code-lines">${excerpt(run,f).map(row=>`<div class="line ${row.line===f.line?'hit':''} ${row.sign==='-'?'deleted':''}"><span>${esc(row.line)}</span><i>${row.sign}</i><code>${highlight(row.text)}</code></div>`).join('')}</div>
      </div>
    </section>
    <div class="evidence"><strong>${esc(pick(kinds,f.evidence.kind))}</strong><p>${esc(f.evidence.detail)}</p></div>
    <section class="advice">
      <div><h3>${icon('fix',18)}修复建议 ${availability?`<button data-action="tab" data-value="patch" class="text-button">查看补丁 ${icon('right',14)}</button>`:''}</h3>
      <p>${esc(f.fix)}</p></div>
      <div><h3>${icon('test',18)}测试建议</h3><p>${esc(f.test)}</p>
      ${f.model_test?`<p><b>模型补充建议</b>　${esc(f.model_test)}</p>`:''}</div>
    </section>
    <footer class="gates">
      <div title="仅表示这条发现能否发布，不代表 PR 合并结论。"><strong>发布门禁</strong>
      ${Object.entries(gates).map(([key,label])=>`<span>${f.gates?.[key]===true?`<i class="success" aria-label="通过">${icon('ok',15)}</i>`:`<i class="high" aria-label="未通过">${icon('block',15)}</i>`}${label}</span>`).join('')}</div>
      <button class="subtle" data-action="fp" ${marked?'disabled':''}>${icon(marked?'check':'flag',16)}${marked?'已标记误报':'标记误报'}</button>
    </footer>`;
}

// 大型 Diff 使用单个文本节点，避免为每一行创建节点。
function diffCode(value,target=0,old=false) {
  const raw=value.split(/\r?\n/);
  let anchor=-1;
  if(target) {
    for(const row of sideRows(raw,old)) {
      if(row.sign && row.line===target) {anchor=row.index;break;}
    }
  }
  const render=(line,i)=>{
    const kind=hunkHeader.test(line)?'hunk':line.startsWith('+')?'added':line.startsWith('-')?'removed':'';
    return `<span class="${kind} ${i===anchor?'anchor':''}">${esc(line)}</span>`;
  };
  if(raw.length>3000) {
    if(anchor<0) return `<pre tabindex="0">${esc(value)}</pre>`;
    return `<pre tabindex="0">${esc(raw.slice(0,anchor).join('\n'))}\n${render(raw[anchor],anchor)}\n${esc(raw.slice(anchor+1).join('\n'))}</pre>`;
  }
  return `<pre tabindex="0">${raw.map(render).join('\n')}</pre>`;
}
// 与服务端一致，解码 Git 的八进制 UTF-8 路径。无法确认时保留整份差异。
function headerPath(value) {
  const path=value.split('\t')[0].trimEnd();
  if(!path.startsWith('"')) return path;
  try {
    return decodeURIComponent(path.slice(1,-1).replaceAll('%','%25')
      .replace(/\\([0-3][0-7]{2})/g,(_,digits)=>'%'+parseInt(digits,8).toString(16).padStart(2,'0')));
  } catch {return '';}
}
// 分析器可按风险重排文件。只能用路径匹配，不能按数组下标对齐原始差异。
function fileDiffs({diff,files}) {
  if(files.length===1) return [diff];
  const chunks=[];
  for(const part of diff.replace(/^\uFEFF/,'').split(/^(?=diff --git |--- [^\n]+\n\+\+\+ [^\n]+\n@@ )/m)) {
    if(!part.trim()) continue;
    const prev=chunks[chunks.length-1];
    if(part.startsWith('--- ') && prev?.startsWith('diff --git ') && !/^(?:@@ |Binary files |GIT binary patch)/m.test(prev))
      chunks[chunks.length-1]+=part;
    else chunks.push(part);
  }
  if(chunks.length!==files.length) return null;
  const byPath=new Map();
  for(const chunk of chunks) {
    const header=chunk.match(/^--- ([^\n]+)\n\+\+\+ ([^\n]+)/m);
    let path;
    if(header) {
      const [oldName,newName]=header.slice(1).map(headerPath);
      path=newName==='/dev/null'?oldName.replace(/^a\//,''):newName.replace(/^b\//,'');
    } else {
      // 二进制、重命名或空文件只有 Git 文件头。
      const first=chunk.split(/\r?\n/,1)[0];
      const quoted=first.match(/ ("b\/[^"]+")$/);
      const dest=quoted?headerPath(quoted[1]):'';
      const matching=files.filter(item=>dest?'b/'+item.path===dest:first.endsWith(' b/'+item.path));
      if(matching.length===1) path=matching[0].path;
    }
    if(!path || byPath.has(path)) return null;
    byPath.set(path,chunk);
  }
  const ordered=files.map(item=>byPath.get(item.path));
  return ordered.every(Boolean)?ordered:null;
}
function diffPanel({run,file,focusLine,focusOld}) {
  const chunks=fileDiffs(run);
  const canSplit=Boolean(chunks);
  return `<div class="split code-panel">
    <aside>
      <h3>变更文件 <span class="count">${run.files.length}</span></h3>
      ${run.files.map((item,i)=>`<button data-action="file" data-value="${i}" aria-current="${file===i}" ${canSplit?'':'disabled'}>
        ${icon('file')}<code>${esc(item.path)}</code>${delta(item)}</button>`).join('')}
    </aside>
    <article>
      <div class="section-title"><h3>${canSplit?esc(run.files[file]?.path):'完整变更'}</h3>${iconButton('copy-diff','copy','复制完整变更')}</div>
      ${diffCode(canSplit?chunks[file]:run.diff,canSplit?focusLine:0,focusOld)}
    </article></div>`;
}
function patchPanel(run) {
  const repair=run.repair;
  if(!repair?.patch) return empty('暂无可下载的补丁',repair?.summary||'请参考各项发现中的修复与测试建议。','','patch');
  return `<article class="patch">
    <div class="section-title"><h2>${icon('patch',20)}建议补丁</h2>
      <span class="badge ${repair.verified?'success':'medium'}">${icon(repair.verified?'ok':'medium',16)}${repair.verified?'复核通过':'未通过验证'}</span>
      ${iconButton('copy-patch','copy','复制补丁')}</div>
    <p>${esc(repair.summary)}</p>
    <details><summary>覆盖 ${repair.fixed.length} / ${run.findings.length} 项发现，查看修复范围 ${icon('down',16)}</summary>
      ${run.findings.map(f=>`<div class="scope">${repair.fixed.includes(f.id)?'<b class="green">已覆盖</b>':'<b>需人工处理</b>'} ${esc(f.title)} · ${esc(f.path)}:${esc(f.line)}</div>`).join('')}
    </details>
    <div class="notice">${icon('low')}补丁尚未应用。复核仅针对变更代码，应用前请检查补丁并运行项目测试。</div>
    ${diffCode(repair.patch)}
    </article>`;
}
export function eventDetails(event) {
  return `<div class="meta"><span>${icon('clock',16)}${esc(elapsed(event.elapsed_ms))}</span><span>${esc(event.at)}</span></div>
    <h2>${esc(pick(roles,event.agent))}<code>${esc(event.action)}</code></h2>
    <p>${esc(event.message)}</p>
    <h3>事件数据</h3><pre tabindex="0">${esc(JSON.stringify(event.data,null,2))}</pre>`;
}
function tracePanel({run,event,playing}) {
  const n=run.trace.length;
  if(!n) return empty('暂无执行轨迹','阶段事件写入后会出现在这里。','','trace');
  return `<section class="playback">
    <header>
      <div class="controls">
        ${iconButton('prev-event','left','上一步',!event)}
        <button class="primary" data-action="play">${playing?icon('pause')+'暂停':icon('play')+'播放'}</button>
        ${iconButton('next-event','right','下一步',event===n-1)}
        <span id="progress">${event+1} / ${n}</span>
      </div>
      <div class="meta"><span>步骤 ${esc(run.steps)} / ${esc(run.max_steps)}</span><span>反思 ${esc(run.rounds)} 轮</span>
        <span>限时 ${esc(run.timeout)} s</span><span>令牌预算 ${esc(run.token_budget)}</span></div>
    </header>
    <div class="split">
      <aside class="timeline">
        ${run.trace.map((point,i)=>`<button data-action="event" data-value="${i}" aria-current="${i===event?'step':'false'}">
          <span>${esc(point.seq)}</span><span><strong>${esc(pick(roles,point.agent))}</strong>${esc(point.message)}</span></button>`).join('')}
      </aside>
      <article id="event-data">${eventDetails(run.trace[event])}</article>
    </div>
    </section>`;
}
