// 用本地静态文件和模拟报告验证旧记录、逐文件覆盖与复审流程。所有请求都由 Playwright 拦截。
const assert = require('node:assert/strict');
const path = require('node:path');
const {test,before,after} = require('node:test');
const {chromium} = require('playwright');

const root=path.resolve(__dirname,'../../prism/static');
const site='http://127.0.0.1:9191';
const original={
  id:'previous',repo:'demo/project',title:'更改环境配置',status:'completed',verdict:'review',
  created_at:'2026-12-27T13:00:00Z',version:'v1',duration_ms:14,added:1,removed:1,file_count:1,
  files:[{path:'.gitignore',added:1,removed:1}],counts:{high:0,medium:0,low:0},
  roles:[],warnings:[],findings:[],trace:[],rejected:[],
  diff:['--- a/.gitignore','+++ b/.gitignore','@@ -1 +1 @@','-.env.*','+*.log',''].join('\n'),
};
const checked={path:'.gitignore',change:'modified',status:'checked',
  checks:['忽略规则变更'],details:['已核对删除的环境文件规则。']};
const partial={path:'config.yml',change:'added',status:'partial',
  checks:['基础检查'],details:['未执行语言专项检查。']};
const skipped={path:'logo.png',change:'binary',status:'skipped',checks:[],details:['二进制文件，需人工核实。']};
const rerun={...original,id:'again',rerun_of:original.id,roles:['reliability'],coverage:[checked]};
let browser;
before(async()=>{browser=await chromium.launch({channel:process.env.PRISM_BROWSER||undefined});});
after(async()=>{await browser?.close();});

async function fixture(t,overrides={},onRerun) {
  const page=await browser.newPage({viewport:{width:1366,height:850},colorScheme:'light'});
  page.setDefaultTimeout(3000);
  const posts=[],errors=[],run={...original,...overrides};
  page.on('pageerror',error=>errors.push(error.message));
  t.after(async()=>{await page.close();assert.deepEqual(errors,[]);});
  await page.route('**/*',async route=>{
    const req=route.request(),url=new URL(req.url()),p=url.pathname;
    const send=(json,status=200)=>route.fulfill({json,status});
    if(url.origin!==site) {errors.push(url.href);return route.abort();}
    if(p==='/'||/^\/static\/[a-z.-]+$/.test(p)) {
      return route.fulfill({path:path.join(root,p==='/'?'index.html':path.basename(p)),
        headers:{'Content-Security-Policy':"default-src 'self'; object-src 'none'; base-uri 'none'"}});
    }
    if(req.method()==='POST') {
      posts.push([p,req.postDataJSON()]);
      if(p==='/api/runs/previous/context') {
        if(onRerun && await onRerun(send,posts.length)) return;
        return send({id:'context'});
      }
      if(p==='/api/runs/previous/rerun') {
        if(onRerun && await onRerun(send,posts.length)) return;
        run.latest_rerun_id=rerun.id;
        return send({id:rerun.id});
      }
    } else {
      if(p==='/api/state') return send({mode:'offline',runs:[run],rules:{},java_available:true});
      if(p==='/api/runs') return send({runs:[run],total:1});
      if(p==='/api/runs/previous') return send(run);
      if(p==='/api/runs/again') return send(rerun);
      if(p==='/api/runs/context') return send({...rerun,id:'context',source:{...run.source,context_files:['src/tasks.py']},
        coverage:[{...checked,path:'src/tasks.py',python_hunks:{full:0,context:2,recovered:0,failed:0}}]});
    }
    errors.push(p);
    return send({error:p},404);
  });
  await page.goto(site+'/#review/previous');
  await page.getByRole('heading',{name:run.title}).waitFor();
  const link=name=>page.getByRole('link',{name,exact:true});
  const button=name=>page.getByRole('button',{name,exact:typeof name==='string'});
  return {page,posts,link,button,workspace:page.locator('#workspace')};
}

test('未执行内容检查的旧报告明确说明原因，按返回编号打开复审并可在两份报告间切换',async t=>{
  const {page,button,link,posts,workspace}=await fixture(t);
  assert.match(await workspace.innerText(),/本次未执行内容检查[\s\S]*重新审查/);
  assert.doesNotMatch(await workspace.innerText(),/已检查|未命中/);
  await button('重新审查').click();
  await link('查看原报告').waitFor();
  assert.equal(new URL(page.url()).hash,'#review/again');
  assert.deepEqual(posts,[['/api/runs/previous/rerun',{}]]);
  await link('查看原报告').click();
  await link('查看最新复审').click();
  await link('查看原报告').waitFor();
  assert.equal(posts.length,1);
});

test('复审失败时可重试，待响应时切换标签不能重复提交，离开报告不被迟到响应带回',async t=>{
  let release;
  const pending=new Promise(resolve=>{release=resolve;});
  const {page,button,link,posts}=await fixture(t,{},async(send,attempt)=>{
    if(attempt===1) {await send({error:'复审失败，请重试。'},409);return true;}
    await pending;
  });
  const action=page.locator('[data-action=rerun]');
  await action.click();
  await page.getByText('复审失败，请重试。').waitFor();
  const response=page.waitForResponse(r=>r.url().endsWith('/rerun'));
  await action.click();
  try {
    assert.ok(await action.isDisabled());
    await button('代码变更').click();
    assert.ok(await action.isDisabled());
    await link('审查历史').click();
    await page.locator('.record').waitFor();
  } finally {release();}
  await response;await page.waitForLoadState('networkidle');
  assert.equal(new URL(page.url()).hash,'#history');
  assert.equal(posts.length,2);
});

test('零发现报告逐文件说明检查范围，长路径和含标签的文字可在窄屏上安全读取',async t=>{
  const unsafe='<img src=x onerror="alert(1)">';
  const coverage=[checked,{...partial,path:'x'.repeat(110)+unsafe,checks:['基础检查',unsafe],details:[unsafe]},skipped];
  const {page,workspace,button}=await fixture(t,{roles:['reliability'],file_count:3,coverage});
  const panel=workspace.locator('.coverage');
  assert.equal(await panel.count(),1);
  const summary=await panel.locator('summary').innerText();
  for(const name of ['已检查','部分覆盖','未覆盖']) assert.match(summary,new RegExp(name+'\\s*1'));
  for(const value of ['.gitignore','忽略规则变更','已核对删除的环境文件规则。',unsafe,'二进制文件，需人工核实。']) {
    assert.ok((await panel.innerText()).includes(value));
  }
  assert.equal(await panel.locator('img').count(),0);
  assert.match(await workspace.innerText(),/人工复核/);
  await button('切换到深色模式').click();
  for(const width of [768,390,320]) {
    await page.setViewportSize({width,height:840});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
    assert.ok(await panel.evaluate(el=>el.scrollWidth===el.clientWidth));
  }
});

for(const [name,overrides,expected] of [
  ['仅有基础检查',{coverage:[partial]},/仅.*基础检查/],
  ['全部未覆盖',{coverage:[skipped]},/未执行内容检查/],
  ['规则未命中',{coverage:[checked],verdict:'pass'},/未命中/],
  ['候选被退回',{coverage:[checked],rejected:[{rule:'config',reason:'证据不足'}]},/退回/],
  ['旧报告缺少明细',{},/未记录.*检查/],
]) test(name+'时给出相应说明，避免把零发现解释为无风险',async t=>{
  const {workspace}=await fixture(t,{roles:['reliability'],...overrides});
  const content=await workspace.innerText();
  assert.match(content,expected);
  assert.doesNotMatch(content,/没有风险|可放心合并|全部通过/);
  if(!overrides.coverage || overrides.rejected) assert.doesNotMatch(content,/未命中/);
});

test('暂停的审查保留恢复入口，提供新建审查时说明配置检查范围',async t=>{
  const {page,button}=await fixture(t,{status:'paused',verdict:'pending'});
  assert.ok(await button('恢复审查').isEnabled());
  assert.equal(await button('重新审查').count(),0);
  await button('新建审查').click();
  assert.match(await page.locator('dialog').innerText(),/\.env\.\*.*\.gitignore/);
});

test('检查范围可以按文件名跳转到对应变更，顺序与文件列表无关',async t=>{
  const diff=original.diff+'--- /dev/null\n+++ b/config.yml\n@@ -0,0 +1 @@\n+mode: local\n';
  const {page}=await fixture(t,{diff,roles:['reliability'],file_count:2,
    files:[...original.files,{path:'config.yml',added:1,removed:0}],coverage:[partial,checked]});
  await page.locator('.coverage').getByRole('button',{name:'查看 config.yml 的变更'}).click();
  assert.equal(await page.locator('.code-panel .section-title h3').innerText(),'config.yml');
  assert.match(await page.locator('.code-panel pre').innerText(),/mode: local/);
  assert.doesNotMatch(await page.locator('.code-panel pre').innerText(),/\.gitignore/);
});

const deleted={id:'old',title:'移除了环境文件忽略规则',severity:'low',role:'reliability',rule:'config',
  line:10,path:'.gitignore',snippet:'.env.*',confidence:.9,
  evidence:{kind:'context',side:'old',detail:'原文件中的忽略规则已删除。'},fix:'核实忽略规则。',test:'检查跟踪状态。'};
test('原行片段保留上下文，混合文件按路径定位删除行，窄屏能访问全部操作',async t=>{
  const diff=['diff --git a/logo.png b/logo.png','Binary files a/logo.png and b/logo.png differ',
    'diff --git a/.gitignore b/.gitignore','--- a/.gitignore','+++ b/.gitignore','@@ -9,3 +9,3 @@',
    ' shared','-.env.*','+*.log',' end',''].join('\n');
  const {page,workspace,button}=await fixture(t,{diff,findings:[deleted],roles:['reliability'],counts:{high:0,medium:0,low:1},
    files:[...original.files,{path:'logo.png',added:0,removed:0}],file_count:2,
    coverage:[checked,skipped],repair:{patch:diff,fixed:[]}});
  const source=page.locator('.source');
  assert.match(await source.innerText(),/原文件|删除前/);
  assert.match(await source.innerText(),/shared[\s\S]*\.env\.\*[\s\S]*end/);
  assert.doesNotMatch(await source.innerText(),/\*\.log/);
  assert.equal(await source.locator('.hit i').innerText(),'-');
  assert.match(await workspace.innerText(),/可靠性审查[\s\S]*上下文证据/);
  await page.locator('.coverage summary').click();
  await page.getByText(checked.details[0]).waitFor();
  for(const width of [941,801,731,550,390,320]) {
    await page.setViewportSize({width,height:840});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
    assert.ok(await page.locator('.review-top .actions').evaluate(el=>el.scrollWidth===el.clientWidth && el.children.length===3));
  }
  await button('查看代码变更').click();
  assert.equal(await workspace.locator('pre .anchor').innerText(),'-.env.*');
  await button(/logo.png/).click();
  assert.equal(await workspace.locator('pre .anchor').count(),0);
});

test('删除整个文件时可定位旧侧行号，超长变更只保留一个证据锚点',async t=>{
  const diff=['--- a/.gitignore','+++ /dev/null','@@ -1,3001 +0,0 @@',...Array(3000).fill('-# comment'),'-.env.*',''].join('\n');
  const finding={...deleted,line:3001,evidence:{...deleted.evidence,kind:'line'}};
  const {workspace,button}=await fixture(t,{diff,findings:[finding],roles:['reliability'],counts:{high:0,medium:0,low:1}});
  assert.match(await workspace.innerText(),/行证据/);
  assert.match(await workspace.locator('.source').innerText(),/# comment/);
  await button('查看代码变更').click();
  assert.equal(await workspace.locator('pre .anchor').innerText(),'-.env.*');
});

test('环境变量在发现页面只展示已脱敏的证据，主动查看差异才打开原文',async t=>{
  const path='deploy/.env.app.example';
  const diff=['--- a/'+path,'+++ b/'+path,'@@ -8,2 +8,3 @@',' NAME=visible-only-in-diff',
    '+APP_PORT=…',' FLAG=private-test-value',''].join('\n');
  const finding={...deleted,path,line:9,snippet:'APP_PORT=…',rule:'CFG003',evidence:{kind:'line',side:'new',detail:'请核查端口。'}};
  const {workspace,button}=await fixture(t,{diff,files:[{path,added:1,removed:0}],findings:[finding],roles:['reliability'],
    counts:{high:0,medium:1,low:0}});
  assert.doesNotMatch(await workspace.innerText(),/visible-only-in-diff|private-test-value/);
  assert.match(await workspace.locator('.source').innerText(),/APP_PORT=…/);
  await button('查看代码变更').click();
  assert.equal(await workspace.locator('pre .anchor').innerText(),'+APP_PORT=…');
  assert.match(await workspace.innerText(),/visible-only-in-diff/);
});

test('专项规则仅部分覆盖时保留检查名，不把它描述成只有基础检查',async t=>{
  const coverage=[{...partial,path:'Task.java',checks:['合并冲突标记','Java 新增 catch 语句筛选'],
    details:['未检查调用方的异常处理。']}];
  const {workspace}=await fixture(t,{roles:['reliability'],coverage});
  assert.match(await workspace.innerText(),/Java 新增 catch 语句筛选/);
  assert.doesNotMatch(await workspace.innerText(),/仅完成基础检查/);
});

test('Git 二进制文件与普通差异混合时按解码后的路径定位删除行',async t=>{
  const diff=['diff --git a/logo.png b/logo.png','Binary files a/logo.png and b/logo.png differ',
    '--- "a/\\346\\265\\213\\350\\257\\225/.gitignore"','+++ /dev/null','@@ -9,2 +0,0 @@','-cache/','-.env.*',''].join('\n');
  const path='测试/.gitignore';
  const {workspace,button}=await fixture(t,{diff,findings:[{...deleted,path}],roles:['reliability'],
    files:[{path,added:0,removed:2},{path:'logo.png',added:0,removed:0}],file_count:2});
  assert.match(await workspace.locator('.source').innerText(),/cache\//);
  await button('查看代码变更').click();
  assert.equal(await workspace.locator('pre .anchor').innerText(),'-.env.*');
  await button(/logo.png/).click();
  assert.doesNotMatch(await workspace.locator('pre').innerText(),/cache\//);
});

test('Python 片段汇总只统计本次有解析数据的变更，区分整段、恢复和失败',async t=>{
  const coverage=[checked, {...partial,path:'one.py',python_hunks:{full:2,recovered:2,failed:0}},
    {...partial,path:'two.py',python_hunks:{full:1,recovered:1,failed:1}}];
  const {page}=await fixture(t,{roles:['reliability'],coverage});
  const scope=page.locator('.coverage .python-coverage');
  await scope.waitFor();
  assert.match(await scope.innerText(),/Python.*7 个片段\s+整段解析 3\s+恢复解析 3\s+未解析 1/);
  await page.setViewportSize({width:320,height:820});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
});

test('补全上下文需先确认文件，失败保留选择，复审按原报告编号且不提交自填的来源',async t=>{
  const source={provider:'github',kind:'commit',id:'c'.repeat(40),sha:'c'.repeat(40)};
  const coverage=[{...partial,path:'src/tasks.py',python_hunks:{full:0,recovered:1,failed:1}}];
  const context_paths=['src/tasks.py','long/'.repeat(16)+'lib.py'];
  const {page,button,posts,link}=await fixture(t,{roles:['reliability'],source,coverage,context_paths},
    async(send,n)=>{if(n===1){await send({error:'文件与原差异不匹配'},400);return true;}});
  await button('补全上下文').click();
  const dialog=page.getByRole('dialog');
  assert.match(await dialog.innerText(),/cccccccc/);
  assert.deepEqual(posts,[]);
  const pick=dialog.getByRole('checkbox').last();
  await pick.uncheck();
  await page.setViewportSize({width:320,height:800});
  assert.ok(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth));
  await button('读取并复审').click();
  await dialog.getByText('文件与原差异不匹配').waitFor();
  assert.equal(await pick.isChecked(),false);
  await button('读取并复审').click();
  await link('查看原报告').waitFor();
  assert.deepEqual(posts,[1,2].map(()=>['/api/runs/previous/context',{files:['src/tasks.py']}]));
  assert.equal(await button('补全上下文').count(),0);
  assert.match(await page.locator('.python-coverage').innerText(),/全文解析 2/);
  assert.equal(new URL(page.url()).hash,'#review/context');
});

test('补全请求期间离开再返回，迟到响应解除等待并显示新报告链接',async t=>{
  const source={provider:'github',kind:'commit',id:'c'.repeat(40),sha:'c'.repeat(40)};
  const coverage=[{...partial,path:'src/tasks.py',python_hunks:{full:0,recovered:1,failed:1}}];
  let release,started;
  const wait=new Promise(resolve=>release=resolve);
  const posted=new Promise(resolve=>started=resolve);
  const {page,button,link}=await fixture(t,{roles:['reliability'],source,coverage,context_paths:['src/tasks.py']},
    async send=>{started();await wait;await send({id:'context'});return true;});
  try {
    await button('补全上下文').click();
    await button('读取并复审').click();
    await posted;
    await page.evaluate(()=>{location.hash='history';});
    await page.locator('nav a[href="#history"][aria-current="page"]').waitFor();
    await page.evaluate(()=>{location.hash='review/previous';});
    await button('复审中…').waitFor();
  } finally {release();}
  await button('重新审查').waitFor();
  assert.equal(await button('重新审查').isEnabled(),true);
  assert.equal(await link('查看最新复审').getAttribute('href'),'#review/context');
  assert.equal(new URL(page.url()).hash,'#review/previous');
});

test('大批量文件的提醒默认折叠，检查范围可按路径和覆盖状态交叉筛选',async t=>{
  const coverage=[checked,partial,skipped,...Array.from({length:41},(_,i)=>({...partial,path:'assets/img'+i+'.css'}))];
  const warnings=coverage.map(x=>x.path+' 需核对');
  const {page}=await fixture(t,{roles:['reliability'],coverage,warnings});
  const panel=page.locator('.coverage');
  assert.equal(await page.locator('details.notice[open]').count(),0);
  await page.locator('details.notice summary').click();
  assert.equal(await page.locator('details.notice li').count(),44);
  await page.locator('details.notice summary').click();
  await panel.getByRole('searchbox',{name:'筛选检查路径'}).fill('IMG4');
  assert.equal(await panel.locator('li:visible').count(),2);
  await panel.getByRole('combobox',{name:'覆盖状态'}).selectOption('skipped');
  assert.equal(await panel.locator('li:visible').count(),0);
  await panel.getByText('没有匹配的文件').waitFor();
  await panel.getByRole('searchbox').fill('');
  assert.equal(await panel.locator('li:visible').count(),1);
  assert.match(await panel.locator('li:visible').innerText(),/logo\.png/);
  await page.setViewportSize({width:320,height:820});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
});
