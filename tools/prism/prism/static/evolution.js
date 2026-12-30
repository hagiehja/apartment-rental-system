import {empty,esc,icon,percent,stamp} from './ui.js';

const labels={f1:'F1 分数',precision:'精确率',recall:'召回率',high_recall:'高危召回率',clean_accuracy:'干净 PR 准确率'};
const stages={release:'发布后标记',planner:'未选派对应角色',scope:'覆盖范围受限',critic:'盲审退回',
  scan:'初筛未命中',coverage:'同类问题部分遗漏'};
function score(value) {
  return `<td><progress aria-hidden="true" value="${esc(value)}" max="1"></progress>${percent(value)}</td>`;
}
function change(before,after) {
  const pp=+((after-before)*100).toFixed(2);
  return `<td class="${pp<0?'red':pp>0?'green':''}">${pp>0?'+':''}${pp}</td>`;
}
function metrics(title,before,after) {
  return `<section class="scores">
    <h3>${title}<small>${esc(before.count)} 份样本</small></h3>
    <table>
      <thead><tr><th>指标</th><th>${after?'基线':'实测'}</th>${after?'<th>候选</th><th>变化¹</th>':''}</tr></thead>
      <tbody>${Object.entries(labels).map(([key,label])=>
        `<tr><th>${label}</th>${score(before[key])}${after?score(after[key])+change(before[key],after[key]):''}</tr>`).join('')}
      </tbody>
    </table>
    ${[before,after].map((m,i)=>m ? `<div class="totals"><b>${i?'候选':after?'基线':'实测'}</b>
    <span>命中 ${esc(m.tp)}</span><span>误报 ${esc(m.fp)}</span><span>漏报 ${esc(m.fn)}</span></div>`:'').join('')}
  </section>`;
}
function evaluation(report) {
  if(!report) return empty('还没有评测报告','运行基准，查看当前策略的精确率、召回率和 F1 分数。','','chart');
  const {candidate,baseline,passed,reasons}=report;
  return `<div class="section-title">
    <h2>${candidate?'候选策略对比':'基准评测'}<code>${esc(report.version)}${report.activated?' → '+esc(report.activated):''}</code></h2>
    ${passed!=null?`<span class="badge ${passed?'success':'medium'}">${passed?'满足启用条件':'未达启用条件'}</span>`:''}
    <small>${stamp(report.created_at)}</small>
    </div>
    ${reasons?.length?`<p>${esc(reasons.join(' · '))}</p>`:''}
    <div class="columns">
      ${metrics('验证集',baseline.validation,candidate?.validation)}
      ${metrics('留出集',baseline.holdout,candidate?.holdout)}
    </div>
    <small>${candidate?'¹ 变化以百分点计。':''}受控样本仅用于版本比较，不能推断真实仓库的准确率。</small>`;
}
function versionRules(policy,version) {
  const groups=[['enable','新增检查'],['suppress','限定豁免']];
  return groups.flatMap(([action,label])=>version.skills[action].map(key=>{
    const item=policy.skills?.[key];
    return `<p><b>${label}</b>　<code>${esc(item?.rule??key)}</code>　${esc(item?.description??key)}</p>`;
  })).join('') || '<p>使用六项默认检查，未启用额外规则。</p>';
}
export function evolutionPage(policy,rules) {
  const {version,versions,can_rollback,dataset,report,clusters}=policy;
  const traces=(row)=>(policy.trace_clusters||[]).filter(item=>item.rule===row.rule && item.kind===row.kind)
    .map(item=>`<small>${esc(stages[item.stage]||item.stage)} · ${esc(item.count)} 次</small>`).join(' ');
  return `<header class="page-title">
    <div><h1>策略演进 <span class="badge success">${icon('branch',15)}${esc(version)}</span></h1>
      <p>训练集 ${esc(dataset.train)} 份 · 验证集 ${esc(dataset.validation)} 份 · 留出集 ${esc(dataset.holdout)} 份</p>
    </div>
    <div class="actions">
      <button data-action="rollback" ${can_rollback?'':'disabled'}>${icon('history')}回滚</button>
      <button data-action="evaluate">${icon('chart')}运行基准</button>
      <button class="primary" data-action="evolve">${icon('branch')}演进策略</button>
    </div>
    </header>
    <section class="sheet evaluation">${evaluation(report)}</section>
    <div class="columns">
      <section class="sheet">
        <h2>${icon('message',19)}反馈汇总 <span class="count">${esc(policy.feedback_count)}</span></h2>
        ${clusters.length ? clusters.map(row=>`<div class="cluster">
          <span class="badge ${row.kind==='fp'?'medium':'low'}">${row.kind==='fp'?'误报':'漏报'}</span>
          <div>${esc(rules[row.rule]||row.rule)}<code>${esc(row.rule)}</code>${traces(row)}</div>
          <b>${esc(row.count)} 次</b></div>`).join(''):
          '<p>暂无人工反馈。可在审查工作台标记误报或报告漏报。</p>'}
        ${report?.failure_clusters?.length?`<details class="version"><summary>${icon('right',15)}训练集误漏分组
          <small>${report.failure_clusters.length} 组</small></summary>
          ${report.failure_clusters.map(item=>`<p><code>${esc(item.rule)}</code>　${item.kind==='fp'?'误报':'漏报'} ${esc(item.count)} 次</p>`).join('')}
          </details>`:''}
      </section>
      <section class="sheet">
        <h2>${icon('branch',19)}版本记录</h2>
        ${versions.map(v=>`<details class="version"><summary>
          ${icon('right',15)}<code>${esc(v.version)}</code>${version===v.version?'<span class="badge success">当前</span>':''}
          <small>${stamp(v.created_at)}</small>
          </summary>
          <p>${v.parent?'父版本 '+esc(v.parent):'初始版本'}</p>
          ${versionRules(policy,v)}
        </details>`).join('')}
      </section>
    </div>`;
}
