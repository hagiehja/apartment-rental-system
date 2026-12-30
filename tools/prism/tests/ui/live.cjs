/* A real browser, a real HTTP server and an isolated SQLite database. No intercepted API calls. */
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {createInterface} = require('node:readline');
const {test} = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs/promises');
const {chromium} = require('playwright');

const root = path.resolve(__dirname, '../..');
const sample = path.join(root, 'examples', 'demo.diff');

test('真实 HTTP 工作台可导入、恢复、导出、追溯、反馈、演进和回滚', {timeout:90000}, async t=>{
  const host = spawn(process.env.PRISM_PYTHON || 'python', ['-X', 'utf8', '-m', 'tests.ui_host'], {
    cwd:root, stdio:['pipe', 'pipe', 'inherit'], windowsHide:true,
  });
  t.after(async()=>{
    if(host.exitCode===null) {
      const ended=once(host,'exit');
      host.stdin.end('stop\n');
      assert.equal((await ended)[0],0);
    }
  });
  const reader=createInterface({input:host.stdout});
  const [url]=await Promise.race([once(reader,'line'),once(host,'exit').then(()=>[''])]);
  assert.match(url,/^http:\/\/127\.0\.0\.1:\d+\/$/);
  const browser=await chromium.launch({channel:process.env.PRISM_BROWSER || undefined});
  t.after(()=>browser.close());
  const page=await browser.newPage({viewport:{width:1440,height:960},colorScheme:'light',reducedMotion:'reduce'});
  const problems=[];
  page.on('pageerror',e=>problems.push(e.message));
  page.on('request',r=>{if(!r.url().startsWith(url)) problems.push(r.url());});
  page.on('response',r=>{if(!r.ok()) problems.push(r.url()+' '+r.status());});
  page.setDefaultTimeout(10000);
  const press=name=>page.getByRole('button',{name,exact:typeof name==='string'}).first().click();
  const link=name=>page.getByRole('link',{name,exact:true}).click();
  const text=value=>page.getByText(value,{exact:typeof value==='string'}).first().waitFor();
  async function capture(name) {
    if(!process.env.PRISM_SHOTS) return;
    await page.locator('#toast').waitFor({state:'hidden'});
    const dir=path.join(root,'docs/images');
    await fs.mkdir(dir,{recursive:true});
    await page.screenshot({path:path.join(dir,name+'.png'),fullPage:true,animations:'disabled'});
  }

  await page.goto(url);
  await text('阻止合并');
  await text('AST 证据');
  await text('SEC002');
  await capture('review');
  const current=await (await page.request.get(url+'api/state')).json();
  const demo=await (await page.request.get(url+'api/runs/'+current.runs[0].id)).json();
  assert.equal(demo.repair.fixed.length,2);
  for(const [name,kind] of [['下载补丁','patch'],['下载报告','json']]) {
    const [download]=await Promise.all([page.waitForEvent('download'),link(name)]);
    assert.ok(download.suggestedFilename().endsWith('.'+kind));
    const raw=await fs.readFile(await download.path(),'utf8');
    if(kind==='patch') assert.equal(raw,demo.repair.patch);
    else assert.deepEqual(JSON.parse(raw),demo);
  }
  await press('执行轨迹');
  await press('下一步');
  await text('2 / 9');
  await page.locator('.timeline button').nth(6).click();
  await text('定向反思');
  await capture('trace');
  await press('修复补丁');
  await text(/已消除 2 项发现/);
  await press('新建审查');
  await page.locator('input[type=file]').setInputFiles(sample);
  await page.waitForFunction(()=>document.querySelector('#diff').value.length>10);
  await page.getByLabel('审查标题').fill('手工导入真实变更');
  await page.locator('dialog input[name=repo]').fill('shop/api');
  await page.locator('dialog summary').click();
  await page.locator('input[name=max_steps]').fill('2');
  await press('开始审查');
  await text('已暂停');
  await press('恢复审查');
  await text('阻止合并');
  await press('标记误报');
  await press('提交反馈');
  await text('已标记误报');
  await press('报告漏报');
  await page.locator('select[name=rule]').selectOption('REL002');
  await press('提交反馈');
  await page.locator('dialog').waitFor({state:'hidden'});
  await link('审查历史');
  await text('手工导入真实变更');
  await link('策略演进');
  await text(/训练集 60/);
  await text(/发布后标记/);
  await text(/初筛未命中/);
  await press('运行基准');
  await text(/75\.9%/);
  await press('演进策略');
  await press('开始演进');
  await text('满足启用条件');
  const policyEntry=page.locator('details.version').filter({hasText:'v2'}).first();
  await policyEntry.locator('summary').click();
  await policyEntry.getByText(/httpx 模块请求/).waitFor();
  await capture('evaluation');
  await press('回滚');
  await press('确认回滚');
  await text(/已回滚至 v1/);
  const policy=await (await page.request.get(url+'api/evolution')).json();
  assert.equal(policy.version,'v1');
  assert.equal(policy.feedback_count,2);
  assert.ok(policy.report.passed);

  await page.setViewportSize({width:390,height:844});
  await link('审查工作台');
  await text('手工导入真实变更');
  await press('下一个问题');
  await page.getByRole('heading',{name:/请求缺少超时/}).waitFor();
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);
  if(current.java_available) {
    await press('新建审查');
    await press('Java 示例');
    assert.equal(await page.locator('input[name=repo]').inputValue(),'demo/java');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);
    page.setDefaultTimeout(35000);
    const created=page.waitForResponse(r=>r.url()===url+'api/runs' && r.request().method()==='POST');
    await press('开始审查');
    const actual=await (await created).json();
    assert.equal(actual.status,'completed');
    assert.deepEqual(actual.findings.map(f=>f.rule),['REL005','REL006']);
    assert.equal(actual.repair.verified,false);
    await text('REL005');
    await press('下一个问题');
    await text('REL006');
    await page.setViewportSize({width:1440,height:960});
    await text('AST 证据');
    await capture('java-review');
  }
  assert.deepEqual(problems,[]);
});
