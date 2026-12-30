// 可选浏览器测试。安装 Playwright 与 Chromium 后运行 node --test tests/ui/workbench.cjs。
// 设置 PRISM_BROWSER=msedge 时可改用本机 Edge，无需下载 Chromium。
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const { test, before, after } = require('node:test');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../../prism/static');
const site = 'http://127.0.0.1:9191';
const at = '2026-12-27T13:00:00Z';
const unsafe = '<img src=x onerror="alert(1)">';
const snippet = '    print("customer", customer_id)';
const diff = [
  'diff --git a/store/orders.py b/store/orders.py',
  '--- a/store/orders.py', '+++ b/store/orders.py', '@@ -6,4 +6,6 @@',
  ' def sync_order(customer_id):', '     result = fetch(customer_id)',
  '+' + snippet, '+    print("' + unsafe + '")', '     save(result)', '     return result',
  '@@ -29,2 +31,4 @@', ' def save(result):', '+    try:', '         save_one(result)',
  '+    except Exception: pass', '',
].join('\n');
const demo = {title:'改进订单同步与异常处理', repo:'demo/orders', diff};
const javaPath='src/TaskRunner.java';
const javaDemo={title:'检查任务取消与异常处理',repo:'demo/java',diff:[
  'diff --git a/'+javaPath+' b/'+javaPath,'--- /dev/null','+++ b/'+javaPath,'@@ -0,0 +1,6 @@',
  '+class TaskRunner {','+  void run() {','+    try { Integer.parseInt("x"); } catch (NumberFormatException e) {}',
  '+    try { Thread.sleep(5); } catch (InterruptedException e) { return; }','+  }','+}','',
].join('\n')};
const findings = [
  ['sensitive.print', '日志输出包含敏感信息', 8, snippet],
  ['debug.output', '调试输出未清理', 9, '    print("' + unsafe + '")'],
  ['except.pass', '捕获异常后未处理', 34, '    except Exception: pass'],
].map(([rule, title, line, snippet], i) => ({
  id:'f' + i, severity: i ? 'medium' : 'high', path:'store/orders.py', title, snippet,
  role: i ? 'reliability' : 'security', rule, line, confidence:.97,
  evidence:{kind:'ast', detail:'语法树定位到新增调用，参数包含客户标识。'},
  fix:'将敏感字段脱敏后再记录到日志。', test:'使用包含客户标识的订单，核对日志中没有明文标识。',
  gates:{format:true,evidence:true,confidence:true,release:true},
}));
const sample = {
  ...demo, id:'4abc1234', status:'completed', verdict:'block', created_at:at, version:'v1',
  duration_ms:26, added:4, removed:0, file_count:1, counts:{high:1,medium:2,low:0},
  error:'', warnings:[], files:[{path:'store/orders.py',added:4,removed:0}],
  roles:['security','reliability'], steps:11, rounds:1, max_steps:80, timeout:30, token_budget:4096,
  findings, rejected:[], repair:{patch:diff, verified:true, summary:'已复核修复后的代码。', fixed:['f0']},
  trace:['完成规划','定位敏感字段','已发布审查结果'].map((message,i) => ({
    seq:i+1, at, agent:['planner','security','reviewer'][i], action:['plan','inspect','publish'][i],
    message, data:{value:unsafe}, elapsed_ms:i,
  })), feedback:[],
};
const metrics = {count:30,tp:18,fp:2,fn:1,precision:.9,recall:.9474,f1:.9231,high_recall:.98,clean_accuracy:.82};
const baseline = {validation:metrics, holdout:metrics};
const report = {created_at:at, version:'v1', baseline, candidate:null, passed:null, reasons:[]};
const v1 = {version:'v1',parent:null,created_at:at,skills:{enable:[],suppress:[]}};
const evolution = {
  version:'v1',can_rollback:false,versions:[v1],feedback_count:1,
  clusters:[{kind:'fp',rule:'sensitive.print',count:1}],
  dataset:{train:40,validation:30,holdout:30},report:null,
};
let browser;
before(async () => {
  assert.ok(fs.existsSync(path.join(root, 'index.html')), '应提供 Prism 审查工作台首页');
  browser = await chromium.launch({channel:process.env.PRISM_BROWSER || undefined});
});
after(async () => {await browser?.close();});

async function fixture(t, options={}) {
  const page = await browser.newPage({viewport:{width:1366,height:900}, colorScheme:'light'});
  const failures = [];
  const posts = [];
  let run = structuredClone({...sample,...options.run});
  let runs = options.empty ? [] : [run];
  let policy = structuredClone(evolution);
  let failed = false;
  page.setDefaultTimeout(3000);
  page.on('pageerror', error => failures.push(error.message));
  page.on('dialog', dialog => {failures.push(dialog.message()); return dialog.dismiss();});
  page.on('console', m => {if(m.type()==='error' && !m.text().includes('Failed to load resource')) failures.push(m.text());});
  t.after(async () => {await page.close(); assert.deepEqual(failures, []);});
  await page.route('**/*', async route=>{
    const req = route.request(), url = new URL(req.url()), p = url.pathname;
    const respond = (json, status=200)=>route.fulfill({status, json});
    if(url.origin !== site) {failures.push(url.href);return route.abort();}
    if(p==='/' || /^\/static\/[a-z.-]+$/.test(p)) {
      return route.fulfill({path:path.join(root, p==='/'?'index.html':path.basename(p)),
        headers:{'Content-Security-Policy':"default-src 'self'; object-src 'none'; base-uri 'none'"}});
    }
    const data=req.method()==='POST'?req.postDataJSON():null;
    if(data) posts.push([p,data]);
    if(p==='/api/state') {
      if(options.fail && !failed) {failed=true;return respond({error:'测试连接失败'},503);}
      return respond({mode:'offline', storage:'sqlite', tenant:'local',version:policy.version,
        runs,demo, rules:Object.fromEntries(findings.map(f=>[f.rule,f.title])),...options.state});
    }
    if(p==='/api/runs' && data) {
      if(options.reject && !failed) {failed=true;return respond({error:'服务拒绝了这份差异。'},400);}
      run={...sample,...options.created,...data,id:'created'};
      runs.unshift(run);
      return respond(run);
    }
    if(p==='/api/runs') return respond({runs,total:runs.length});
    if(p==='/api/runs/'+run.id+'/resume') {
      Object.assign(run,{status:'running',verdict:'pending'});return respond(run);
    }
    if(p.startsWith('/api/runs/')) {
      const found=runs.find(row=>row.id===p.split('/')[3]);
      if(found?.status==='running') Object.assign(found,{status:'completed',verdict:'block'});
      return found ? respond(found) : respond({error:'未知审查'},404);
    }
    if(p==='/api/feedback') {run.feedback.push({...data,created_at:at});return respond({created:true});}
    if(p==='/api/evolution') return respond(policy);
    if(p==='/api/evaluate') policy={...policy,report,message:'评测已完成'};
    else if(p==='/api/evolve') policy={...policy,version:'v2',message:'策略已更新',can_rollback:true,
      versions:[{...v1,version:'v2',parent:'v1',skills:{enable:['except.pass'],suppress:[]}},v1],
      report:{...report,candidate:{validation:{...metrics,f1:.98},holdout:metrics},passed:true}};
    else if(p==='/api/rollback') policy={...evolution,message:'已恢复上一版'};
    else {failures.push(p);return respond({error:p},404);}
    return respond(policy);
  });
  await page.goto(site);
  const button=(name, scope=page)=>scope.getByRole('button',{name, exact:typeof name==='string'});
  const text=(value)=>page.getByText(value,{exact:typeof value==='string'}).first().waitFor();
  const click=async name=>button(name).first().click();
  const submit=async name=>button(name, page.getByRole('dialog')).click();
  return {page,button,text,click,submit,posts};
}

async function capture(page, tag) {
  if(process.env.PRISM_SHOTS) {
    const dir=path.join(__dirname,'test-results');
    fs.mkdirSync(dir,{recursive:true});
    await page.screenshot({path:path.join(dir,tag+'.png'),animations:'disabled'});
  }
}

test('默认聚焦证据，按风险筛选，查看原始行与修复范围，内容保持为文本', async t=>{
  const {page,text,click}=await fixture(t);
  await text(sample.title);
  await text('阻止合并');
  await text(findings[0].evidence.detail);
  await text(findings[0].fix);
  await text(findings[0].test);
  assert.ok((await page.locator('main').innerText()).includes(snippet.trim()));
  assert.equal(await page.locator('main img').count(), 0);
  await capture(page,'workbench');
  await click(/中危\s*2/);
  await text(/<img src=x/);
  assert.equal(await page.locator('main img').count(), 0);
  await click(/捕获异常后未处理/);
  await text(/except Exception: pass/);
  await click('查看代码变更');
  await text(/@@ -29,2/);
  await click(/修复补丁/);
  await text(sample.repair.summary);
  assert.ok(await page.locator('a[href="/api/runs/4abc1234/patch"]').count());
  assert.ok(await page.locator('a[href="/api/runs/4abc1234/report"]').count());
  await capture(page,'patch');
});

test('事件回放允许逐步检查并展示原始数据', async t=>{
  const {page,text,click}=await fixture(t);
  await click(/执行轨迹/);
  await click('下一步');
  await page.locator('[aria-current="step"]').filter({hasText:'定位敏感字段'}).waitFor();
  await capture(page,'trace');
  await click('播放');
  await page.locator('[aria-current="step"]').filter({hasText:'已发布审查结果'}).waitFor();
  await click('上一步');
  await text(/<img src/);
});

test('可导入示例和本地 diff，再从历史打开', async t=>{
  const {page,posts,text,click,submit}=await fixture(t,{empty:true});
  await click('新建审查');
  assert.equal(await page.getByRole('button',{name:'Java 示例'}).count(),0);
  await click('填入示例');
  assert.equal(await page.getByLabel('审查标题').inputValue(),demo.title);
  await page.getByLabel('审查标题').fill(unsafe);
  await page.locator('input[type=file]').setInputFiles({name:'orders.diff',mimeType:'text/plain',buffer:Buffer.from(diff)});
  await capture(page,'import');
  await submit('开始审查');await text(unsafe);
  assert.deepEqual(posts[0][1].diff,diff);
  assert.equal(posts[0][1].repo,demo.repo);
  await page.getByRole('link',{name:'审查历史'}).click();
  await page.getByRole('link',{name:new RegExp('img src')}).click();
  await text(findings[0].test);
  assert.equal(await page.locator('main img').count(), 0);
});

test('Java 示例可与原示例切换，提交后可查看两项中危证据',async t=>{
  const javaFindings=['Java 异常捕获块为空','Java 线程中断未恢复或传递'].map((title,i)=>({
    ...findings[i+1],title,rule:['REL005','REL006'][i],path:javaPath,line:3+i,
    snippet:javaDemo.diff.split('\n')[6+i].slice(1),evidence:{kind:'ast',detail:title},
    fix:i?'恢复线程中断标志。':'记录异常或向上传递。',test:'检查异常路径。',
  }));
  const {page,text,button,click,submit,posts}=await fixture(t,{empty:true,
    state:{java_demo:javaDemo,java_available:true},created:{verdict:'review',findings:javaFindings,
      files:[{path:javaPath,added:6,removed:0}],counts:{high:0,medium:2,low:0},added:6,
      repair:{patch:'',verified:false,fixed:[],summary:'无建议补丁'}}});
  await click('新建审查');
  const dialog=page.getByRole('dialog');
  assert.equal(await button('Java 示例',dialog).count(),1);
  assert.match(await dialog.innerText(),/空 catch.*中断处理/);
  assert.match(await dialog.innerText(),/JDK 11\+/);
  assert.doesNotMatch(await dialog.innerText(),/未检测到|未找到/);
  await click('Java 示例');await click('填入示例');
  assert.equal(await page.locator('#diff').inputValue(),demo.diff);
  await button('Java 示例').press('Enter');
  for(const [key,value] of Object.entries(javaDemo)) {
    assert.equal(await dialog.locator('[name='+key+']').inputValue(),value);
  }
  assert.equal(await page.locator('#file-size').innerText(),(Buffer.byteLength(javaDemo.diff)/1024).toFixed(1)+' KiB');
  assert.deepEqual(posts,[]);
  await capture(page,'java-import');
  await submit('开始审查');await text(javaDemo.title);
  assert.deepEqual(posts,[['/api/runs',{...javaDemo,max_steps:80,timeout:30,token_budget:4096}]]);
  await click(/中危\s*2/);await text('REL005');
  await click('下一个问题');await text('REL006');
  await click('查看代码变更');
  assert.match(await page.locator('main pre .anchor').innerText(),/InterruptedException/);
  assert.equal(await page.locator('a[href$="/patch"]').count(),0);
});

test('本机缺少 Java 工具时提示执行端配置，窄屏仍可使用示例和上传',async t=>{
  const {page,button,click}=await fixture(t,{state:{java_demo:javaDemo,java_available:false}});
  await click('切换到深色模式');await click('新建审查');
  const dialog=page.getByRole('dialog');
  assert.match(await dialog.innerText(),/本机.*执行端.*JDK 11\+.*javac.*PATH/);
  for(const width of [390,320]) {
    await page.setViewportSize({width,height:844});
    assert.ok(await dialog.evaluate(el=>el.scrollWidth===el.clientWidth));
    assert.ok(await dialog.locator('.file-actions').evaluate(el=>el.scrollWidth===el.clientWidth &&
      [...el.children].every(child=>child.hidden || child.getBoundingClientRect().height<36)));
  }
  await click('Java 示例');
  assert.equal(await page.locator('#diff').inputValue(),javaDemo.diff);
  assert.ok(await button('开始审查',dialog).isEnabled());
  assert.ok(await button('选择文件',dialog).isEnabled());
  await capture(page,'dark-java-mobile-import');
});

test('拒绝超过 1 MiB 和无效 UTF-8 文件；可用 Esc 关闭对话框', async t=>{
  const {page,posts,text,click}=await fixture(t);
  await click('新建审查');
  const upload=buffer=>page.locator('input[type=file]').setInputFiles({name:'test.diff',mimeType:'text/plain',buffer});
  await upload(Buffer.alloc(1048577));await text(/超过 1 MiB/);
  await upload(Buffer.of(255,254,255));await text(/有效的 UTF-8/);
  await page.keyboard.press('Escape');
  assert.equal(await page.getByRole('dialog').count(),0);
  assert.equal(posts.length,0);
});

test('误报绑定当前发现，漏报绑定所选规则',async t=>{
  const {page,posts,click,submit,text}=await fixture(t);
  await click('标记误报');
  await page.getByLabel('补充说明').fill('已在上游脱敏');
  await submit('提交反馈');await text('已标记误报');
  await click('报告漏报');
  await page.locator('dialog select').selectOption('except.pass');
  await submit('提交反馈');
  await page.locator('dialog[open]').waitFor({state:'hidden'});
  assert.deepEqual(posts.map(([p,d])=>[p,d.kind,d.run_id,d.finding_id||d.rule]),[
    ['/api/feedback','fp',sample.id,'f0'],['/api/feedback','fn',sample.id,'except.pass'],
  ]);
});

test('运行受控基准，比较验证与留出结果，确认后回滚',async t=>{
  const {page,text,click,submit,posts}=await fixture(t);
  await page.getByRole('link',{name:'策略演进'}).click();
  await click('运行基准');await text(/92\.3/);
  await click('演进策略');await submit('开始演进');await text(/98(\.0)?%/);
  await capture(page,'evolution');
  await click('回滚');await submit('确认回滚');await text('已恢复上一版');
  assert.deepEqual(posts.map(x=>x[0]),['/api/evaluate','/api/evolve','/api/rollback']);
  assert.equal(posts[1][1].train,true);
});

test('失败时可重试，暂停时可恢复，排队任务自动更新',async t=>{
  const {click,text}=await fixture(t,{fail:true,run:{status:'paused',verdict:'pending',error:'预算不足'}});
  await text('测试连接失败');await click('重试');
  await click('恢复审查');await text('阻止合并');
});

test('手机与窄屏无横向溢出，暗色模式与键盘导航可用', async t=>{
  const {page,click,text}=await fixture(t);
  await text(sample.title);await click('切换到深色模式');
  for (const width of [1024,768,390,320]){
    await page.setViewportSize({width,height:844});
    await capture(page,'dark-'+width);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
  }
  await click('下一个问题');await text(/<img src=x/);
  await click('新建审查');await capture(page,'dark-mobile-import');
  assert.equal(await page.locator('dialog').evaluate(d=>d.scrollWidth===d.clientWidth),true);
  await page.keyboard.press('Escape');
  await page.getByRole('link',{name:'策略演进'}).click();
  await click('运行基准');await text(/92\.3/);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
});

test('长路径和长标题在窄屏可读，源码证据按可用宽度折行', async t=>{
  const long='orders/'.repeat(14)+'sync.py';
  const sampleFinding={...findings[0],path:long,title:'保存前未检查下游接口的响应'.repeat(4),
    snippet:'    customer_id = result.'+'field_'.repeat(20),rule:'attr.validation.'.repeat(6)};
  const {page,click,text}=await fixture(t,{run:{title:'工单导入'.repeat(30),repo:'订单/'.repeat(30)+'接口',
    files:[{path:long,added:2,removed:0}],findings:[sampleFinding],counts:{high:1,medium:0,low:0}}});
  await text(sampleFinding.evidence.detail);
  for(const width of [1024,801,768,551,390,320]) {
    await page.setViewportSize({width,height:865});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
    if(width<=550) assert.equal(await page.locator('.code-scroll').evaluate(el=>el.scrollWidth===el.clientWidth),true);
  }
  await click('查看代码变更');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
  await page.getByRole('link',{name:'审查历史'}).click();
  await text('工单导入'.repeat(30));
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
});

test('多文件按路径定位，即使顺序不同仍显示对应变更', async t=>{
  const diffB=['diff --git a/misc.py b/misc.py','--- a/misc.py','+++ b/misc.py','@@ -0,0 +1 @@','+print(1)',''].join('\n');
  const {page,click,text}=await fixture(t,{run:{diff:diffB+diff,
    files:[...sample.files,{path:'misc.py',added:1,removed:0}],file_count:2}});
  await text(sample.title);
  await click('查看代码变更');
  assert.ok((await page.locator('main pre').innerText()).includes(snippet));
  assert.ok((await page.locator('main pre .anchor').innerText()).includes(snippet));
  await click(/misc\.py/);
  assert.ok((await page.locator('main pre').innerText()).includes('print(1)'));
});

test('未完成或出现告警时保留说明，没有补丁时不展示下载入口', async t=>{
  const {page,click,text}=await fixture(t,{run:{verdict:'review',warnings:['仅审查已提供的代码。'],
    findings:[],rejected:[{rule:'debug.output',reason:'证据不足'}],repair:{patch:'',fixed:[],verified:false,summary:'无建议补丁'}}});
  await text('仅审查已提供的代码。');
  await text('暂无已发布的发现');
  await page.getByText(/退回 1 项/).click();
  await text(/证据不足/);
  assert.equal(await page.locator('a[href$="/patch"]').count(),0);
  await click(/修复补丁/);
  await text('无建议补丁');
});

test('导入异常后不会误提交上一次 Diff，手动编辑可解除错误', async t=>{
  const {page,posts,text,click,submit}=await fixture(t);
  await click('新建审查');await click('填入示例');
  await page.locator('input[type=file]').setInputFiles({name:'bad.diff',mimeType:'text/plain',buffer:Buffer.of(255,254,255)});
  await text(/有效的 UTF-8/);
  assert.equal(await page.locator('dialog [type=submit]').isDisabled(),true);
  assert.equal(posts.length,0);
  await page.locator('#diff').fill(diff+'\n');
  await submit('开始审查');
  await page.locator('dialog').waitFor({state:'hidden'});
  assert.equal(posts[0][1].diff,diff+'\n');
});

test('服务端拒绝后可保留原输入，键盘重试只创建一次审查',async t=>{
  const {page,posts,click,text}=await fixture(t,{reject:true});
  await click('新建审查');await click('填入示例');
  await page.locator('#diff').press('Control+Enter');
  await text('服务拒绝了这份差异。');
  assert.equal(await page.locator('#diff').inputValue(),diff);
  await page.locator('#diff').press('Control+Enter');
  await page.locator('dialog').waitFor({state:'hidden'});
  assert.equal(posts.length,2);
});

test('跳至内容链接只移动焦点，保留当前策略页', async t=>{
  const {page,text}=await fixture(t);
  await page.getByRole('link',{name:'策略演进'}).click();
  await text('还没有评测报告');
  await page.getByRole('link',{name:'跳至内容'}).press('Enter');
  assert.equal(new URL(page.url()).hash,'#evolution');
  assert.equal(await page.evaluate(()=>document.activeElement.id),'main');
});
