// 与工作台测试共用 Playwright / Edge。所有请求均在浏览器内拦截，不连接 GitHub。
const assert = require('node:assert/strict');
const path = require('node:path');
const {test,before,after} = require('node:test');
const {chromium} = require('playwright');

const root=path.resolve(__dirname,'../../prism/static');
const site='http://127.0.0.1:9191';
const at='2026-12-27T13:00:00Z', repo='team/orders', sha='01ab'.repeat(10);
const commit={id:sha,sha,title:'修复订单查询',author:'zhang',date:at,run_id:'previous'};
const pull={...commit,id:'42',base_sha:'b'.repeat(40),title:'更新订单 <img src=x>',run_id:null};
const cached={repo,revision:'first',branch:'main',synced_at:at,language:'Java',pulls:[pull],commits:[commit]};
const file=(path,bytes=1024,hunks=1,binary=false)=>({path,bytes,hunks,binary});
const choices=[file('src/Order.java'),file('tests/OrderTest.java',2048,3),file('docs/"<img src=x>".png',1024,0,true)];
function review(id,kind,item) {
  return {id,repo,title:item.title,source:{provider:'github',kind,id:item.id,sha:item.sha},
    status:'completed',verdict:'review',created_at:at,version:'v1',findings:[],trace:[],warnings:[],
    file_count:1,added:1,removed:0,duration_ms:8,files:[],counts:{high:0,medium:0,low:0}};
}
let browser;
before(async()=>{browser=await chromium.launch({channel:process.env.PRISM_BROWSER||undefined});});
after(async()=>{await browser?.close();});

async function fixture(t,{binding=cached,intercept,files=choices,state}={}) {
  const page=await browser.newPage({viewport:{width:1366,height:850},colorScheme:'light'});
  page.setDefaultTimeout(3000);
  const posts=[],errors=[],runs=[review('previous','commit',commit)];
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
    if(p==='/api/state') return send({mode:'offline',github:binding?{repo:binding.repo}:null,runs,rules:{},...state});
    if(p==='/api/runs') return send({runs,total:runs.length});
    if(p.startsWith('/api/runs/')) return send(runs.find(run=>run.id===p.split('/')[3]));
    if(p==='/api/github') return send({binding});
    if(p.startsWith('/api/github/') && req.method()==='POST') {
      const action=p.slice('/api/github/'.length),data=req.postDataJSON();
      posts.push([action,data]);
      if(intercept && await intercept(action,route,send)) return;
      if(action==='files') return send({files});
      if(action==='branches') return send({branches:['main','feature/new-ui']});
      if(action==='bind') binding=cached;
      else if(action==='sync') binding={...cached,revision:'second',pulls:[]};
      else if(action==='unbind') binding=null;
      else if(action==='review') {
        const item=data.kind==='pull'?pull:commit;
        const run=review('created',data.kind,item);
        runs.unshift(run);
        return send(run);
      } else errors.push(p);
      if(action==='sync' && data.branch) binding={...binding,commit_branch:data.branch};
      return send({binding});
    }
    errors.push(p);
    return send({error:p},404);
  });
  await page.goto(site);
  const link=name=>page.getByRole('link',{name,exact:true});
  const button=name=>page.getByRole('button',{name,exact:typeof name==='string'});
  const text=value=>page.locator('main').getByText(value,{exact:typeof value==='string'}).first().waitFor();
  await link('GitHub').press('Enter');
  return {page,posts,link,button,text};
}

test('切换分支按需读取，保留默认分支标签并显示选中的提交来源',async t=>{
  const {page,posts,button,text}=await fixture(t);
  await text(pull.title);
  assert.deepEqual(posts,[]);
  await button('切换分支').click();
  const choice=page.getByRole('combobox',{name:'提交分支'});
  await choice.selectOption('feature/new-ui');
  await button('载入提交').click();
  await text(commit.title);
  await text(/默认分支.*main/);
  await text(/提交分支.*feature\/new-ui/);
  assert.deepEqual(posts,[['branches',{revision:'first'}],['sync',{revision:'first',branch:'feature/new-ui'}]]);
  await button('切换分支').click();
  await choice.getByRole('option',{name:'feature/new-ui'}).waitFor({state:'attached'});
  assert.equal(await choice.inputValue(),'feature/new-ui');
  await choice.selectOption('main');
  await button('载入提交').click();
  await text(/提交分支.*main/);
  assert.deepEqual(posts.at(-1),['sync',{revision:'second',branch:'main'}]);
});

test('分支读取失败可重试，切换失败保留原列表且长分支名不会撑开小屏幕',async t=>{
  const feature='feature/'+'z'.repeat(115);
  let retry=true;
  const {page,posts,button,text}=await fixture(t,{binding:{...cached,commit_branch:feature,pulls:[]},
    intercept:async(action,_,send)=>{
      if(action==='branches' && retry){retry=false;await send({error:'分支读取失败'},502);return true;}
      if(action==='branches'){await send({branches:['main',feature,'safe/<img>']});return true;}
      if(action==='sync'){await send({error:'分支已变化'},409);return true;}
  }});
  await page.setViewportSize({width:320,height:844});
  await text(commit.title);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
  await button('切换分支').click();
  await page.getByText('分支读取失败').waitFor();
  assert.equal(await button('载入提交').isDisabled(),true);
  await button('重试').click();
  await page.getByRole('combobox',{name:'提交分支'}).selectOption('main');
  assert.equal(await page.locator('dialog img').count(),0);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
  await button('载入提交').click();
  await page.getByText('分支已变化').waitFor();
  await button('取消').click();await text(commit.title);
  assert.equal(posts.length,3);
});

test('GitHub 列表读取已绑定报告的发现数、覆盖文件数和复核状态',async t=>{
  const summary={status:'completed',verdict:'review',counts:{high:0,medium:0,low:1},file_count:2,total_files:18};
  const binding={...cached,pulls:[],commits:[{...commit,review:summary}]};
  const {page,posts}=await fixture(t,{binding});
  const row=page.locator('.github-item');
  assert.match(await row.innerText(),/需复核/);
  assert.match(await row.innerText(),/1 条发现/);
  assert.match(await row.innerText(),/2 \/ 18 个文件/);
  assert.deepEqual(posts,[]);
  await page.setViewportSize({width:390,height:800});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);
});

test('打开 GitHub 只读取本地列表，优先开放 PR，审查后可回到原始 PR',async t=>{
  const {page,posts,link,button,text}=await fixture(t,{state:{java_available:true}});
  await text(/只读/);await text(/默认分支.*main/);await text(/上次同步.*2026/);
  const notice=await page.locator('main .notice').innerText();
  assert.match(notice,/Python.*Java.*空 catch.*中断处理.*字符串.*finally.*人工复核/);
  assert.match(notice,/JDK 11\+/);
  assert.doesNotMatch(notice,/未检测到|未找到/);
  await text(pull.title);
  assert.equal(await link('GitHub').getAttribute('aria-current'),'page');
  assert.equal(await link('打开仓库').getAttribute('href'),'https://github.com/'+repo);
  assert.equal(await page.locator('main img').count(),0);
  assert.equal(await page.getByText(commit.title).count(),0);
  assert.equal(await link(pull.title).getAttribute('href'),'https://github.com/team/orders/pull/42');
  assert.deepEqual(posts,[]);
  await button('开始审查').press('Enter');
  assert.equal(await link('GitHub · PR #42').getAttribute('href'),'https://github.com/team/orders/pull/42');
  assert.equal(new URL(page.url()).hash,'#review/created');
  assert.deepEqual(posts,[['review',{revision:'first',kind:'pull',id:'42'}]]);
});

test('GitHub 列表提示 Java 执行端要求，保留模型提示与手动审查入口',async t=>{
  const {page,button,text}=await fixture(t,{state:{java_available:false,mode:'model'}});
  await text(pull.title);
  const notice=await page.locator('main .notice').innerText();
  assert.match(notice,/本机.*执行端.*JDK 11\+.*javac.*PATH/);
  assert.match(notice,/模型服务/);
  await button('切换到深色模式').click();
  await page.setViewportSize({width:320,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
  await button('开始审查').click();await text('暂无已发布的发现');
});

test('绑定失败保留输入，支持公开仓库网址与简称，手动导入默认使用已绑定仓库',async t=>{
  let fail=true;
  const {page,posts,button,text}=await fixture(t,{binding:null,intercept:async(_,route,send)=>{
    if(fail) {fail=false;await send({error:'未找到公开仓库'},404);return true;}
  }});
  await text(/公开仓库/);await text(/只读/);
  const input=page.getByRole('textbox',{name:'GitHub 仓库'});
  await page.setViewportSize({width:320,height:844});
  assert.ok(await input.evaluate(el=>{
    const style=getComputedStyle(el),ctx=document.createElement('canvas').getContext('2d');
    ctx.font=style.font;
    return ctx.measureText(el.placeholder).width <= el.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);
  }),'窄屏下应完整显示仓库输入格式');
  await input.fill('https://user:secret@github.com/team/orders');
  await input.press('Enter');await page.getByRole('alert').waitFor();
  assert.deepEqual(posts,[]);
  const url='https://github.com/team/orders';
  await input.fill(url);await input.press('Enter');await text('未找到公开仓库');
  assert.equal(await input.inputValue(),url);
  await input.fill('  '+repo+'  ');await button('绑定仓库').click();
  await text(pull.title);
  assert.deepEqual(posts,[['bind',{repo:url}],['bind',{repo}]]);
  await button('新建审查').click();
  assert.equal(await page.locator('dialog input[name=repo]').inputValue(),repo);
});

test('切换到最近提交可直达历史结果，无开放 PR 时默认显示提交并能再次审查',async t=>{
  const {page,posts,button,link,text}=await fixture(t);
  await button(/最近提交/).press('Enter');
  await text(commit.title);
  await link('查看结果').click();
  const source=link('GitHub · 提交 '+sha.slice(0,8));
  assert.equal(await source.getAttribute('href'),'https://github.com/team/orders/commit/'+sha);
  assert.equal(new URL(page.url()).hash,'#review/previous');
  await link('GitHub').click();
  await button('同步').click();await text(/暂无开放 PR/);await text(commit.title);
  await button('再次审查').click();
  assert.equal(await source.getAttribute('href'),'https://github.com/team/orders/commit/'+sha);
  assert.equal(new URL(page.url()).hash,'#review/created');
  assert.deepEqual(posts,[['sync',{revision:'first'}],['review',{revision:'second',kind:'commit',id:sha}]]);
});

test('解绑须确认，取消后仍可操作，解绑后恢复手动仓库输入',async t=>{
  const {page,posts,button,text}=await fixture(t);
  await button('解绑').click();
  await page.getByRole('dialog').getByText(new RegExp(repo)).waitFor();
  await page.keyboard.press('Escape');assert.deepEqual(posts,[]);
  await button('解绑').click();await button('确认解绑').click();
  await text(/公开仓库/);await button('绑定仓库').waitFor();
  assert.deepEqual(posts,[['unbind',{revision:'first'}]]);
  await button('新建审查').click();
  assert.equal(await page.locator('dialog input[name=repo]').inputValue(),'');
});

test('仓库已关闭 PR 功能时明确说明，不把关闭误报为暂无开放 PR',async t=>{
  const {page,text,posts}=await fixture(t,{binding:{...cached,pulls:[],pulls_enabled:false}});
  await text('此仓库已关闭 PR 功能，可从默认分支选择提交。');await text(commit.title);
  assert.equal(await page.getByText(/暂无开放 PR/).count(),0);
  assert.deepEqual(posts,[]);
});

test('PR 可按文件筛选并跨搜索多选，二进制文件可选，路径安全显示后原样提交',async t=>{
  const {page,button,posts,link}=await fixture(t);
  const dialog=page.getByRole('dialog'),filter=dialog.getByRole('searchbox');
  await button('选择文件').press('Enter');
  await dialog.getByText('二进制',{exact:true}).waitFor();
  assert.equal(await dialog.locator('img').count(),0);
  assert.equal(await button('审查所选文件').isDisabled(),true);
  const check=path=>dialog.getByRole('checkbox',{name:path,exact:true});
  await filter.fill('src/');
  await check(choices[0].path).press('Space');
  await filter.fill('missing');await dialog.getByText(/没有匹配/).waitFor();
  await filter.fill('PNG');await filter.press('Enter');
  await check(choices[2].path).check();
  await dialog.getByText(/已选 2 个文件.*2 KiB/).waitFor();
  await filter.fill('');
  assert.equal(await check(choices[0].path).isChecked(),true);
  assert.equal(await check(choices[1].path).isChecked(),false);
  await button('审查所选文件').click();
  await link('GitHub · PR #42').waitFor();
  assert.equal(new URL(page.url()).hash,'#review/created');
  const payload={revision:'first',kind:'pull',id:'42'};
  assert.deepEqual(posts,[['files',payload],['review',{...payload,files:[choices[0].path,choices[2].path]}]]);
});

test('文件体积、数量与变更块限制分别生效，恰好达到上限可提交，手机上可取消后整条审查',async t=>{
  const files=Array.from({length:128},(_,i)=>file('part/'+i+'.java',8192,4));
  files.push(file('extra/'+'file'.repeat(40)+'.py',1),file('huge.py',1048577),file('many.py',1024,513));
  const {page,button,posts,text}=await fixture(t,{binding:{...cached,pulls:[]},files});
  await page.setViewportSize({width:320,height:844});
  await button('切换到深色模式').click();
  await button('选择文件').click();
  const dialog=page.getByRole('dialog'),filter=dialog.getByRole('searchbox'),submit=button('审查所选文件');
  await filter.fill('part/');
  await button('全选匹配').click();
  await dialog.getByText(/已选 128 个文件.*1 MiB.*512/).waitFor();
  assert.equal(await submit.isEnabled(),true);
  await filter.fill('extra/');
  await button('全选匹配').click();await dialog.getByRole('alert').getByText(/128 个文件/).waitFor();
  assert.equal(await submit.isDisabled(),true);
  assert.equal(await dialog.evaluate(el=>el.scrollWidth===el.clientWidth),true);
  await filter.fill('');await button('清空选择').click();
  for(const [path,limit] of [['huge.py',/1 MiB/],['many.py',/512/]]) {
    await filter.fill(path);await button('全选匹配').click();
    await dialog.getByRole('alert').getByText(limit).waitFor();
    assert.equal(await submit.isDisabled(),true);
    await button('清空选择').click();
  }
  await page.keyboard.press('Escape');
  await dialog.waitFor({state:'hidden'});
  await button('再次审查').click();await text('暂无已发布的发现');
  const payload={revision:'first',kind:'commit',id:sha};
  assert.deepEqual(posts,[['files',payload],['review',payload]]);
});

test('提交的文件列表加载失败可重试，部分审查失败会保留选择和错误提示',async t=>{
  let filesFailed=false,reviewFailed=false;
  const {page,button,posts,link}=await fixture(t,{binding:{...cached,pulls:[]},intercept:async(action,_,send)=>{
    if(action==='files' && !filesFailed) {filesFailed=true;await send({error:'读取文件列表失败'},502);return true;}
    if(action==='review' && !reviewFailed) {reviewFailed=true;await send({error:'重新同步后再试'},409);return true;}
  }});
  const dialog=page.getByRole('dialog');
  await button('选择文件').click();
  await dialog.getByText('读取文件列表失败').waitFor();await button('重试').click();
  const choice=dialog.getByRole('checkbox',{name:choices[1].path,exact:true});
  await choice.check();await button('审查所选文件').click();
  await dialog.getByText('重新同步后再试').waitFor();
  assert.equal(await choice.isChecked(),true);
  await button('审查所选文件').press('Control+Enter');
  await link('GitHub · 提交 '+sha.slice(0,8)).waitFor();
  const payload={revision:'first',kind:'commit',id:sha};
  assert.deepEqual(posts,[['files',payload],['files',payload],
    ['review',{...payload,files:[choices[1].path]}],['review',{...payload,files:[choices[1].path]}]]);
});

test('加载中取消文件选择，迟到的响应不能替换新开的手动导入弹窗',async t=>{
  let release;
  const pending=new Promise(resolve=>{release=resolve;});
  const {page,button,posts}=await fixture(t,{intercept:async()=>{await pending;}});
  await button('选择文件').click();
  const response=page.waitForResponse(r=>r.url().endsWith('/github/files'));
  try {
    await button('取消').click();await button('新建审查').click();
    await page.getByLabel('审查标题').fill('保留输入');
  } finally {release();}
  await response;await page.waitForLoadState('networkidle');
  assert.equal(await page.getByLabel('审查标题').inputValue(),'保留输入');
  assert.equal(posts.length,1);
});

test('同步断网或审查失败时保留当前列表，显示错误并允许重试',async t=>{
  let fail=true;
  const {posts,button,text}=await fixture(t,{intercept:async(action,route,send)=>{
    if(action==='sync') {await route.abort();return true;}
    if(fail) {fail=false;await send({error:'变更已更新，请重新同步'},409);return true;}
  }});
  await button('同步').click();await text(/无法连接/);await text(pull.title);
  await button('开始审查').click();await text('变更已更新，请重新同步');await text(pull.title);
  await button('开始审查').click();await text('暂无已发布的发现');
  assert.equal(posts.length,3);
});

test('审查请求提交期间禁止重复操作，响应到达时不能覆盖其他页面',async t=>{
  let release;
  const pending=new Promise(resolve=>{release=resolve;});
  const {page,posts,button,link,text}=await fixture(t,{intercept:async()=>{await pending;}});
  await button('开始审查').click();
  const response=page.waitForResponse(r=>r.url().endsWith('/github/review'));
  try {
    assert.equal(await button('同步').isDisabled(),true);
    assert.equal(await button('解绑').isDisabled(),true);
    await link('审查历史').click();await text(commit.title);
  } finally {release();}
  await response;await page.waitForLoadState('networkidle');
  assert.equal(new URL(page.url()).hash,'#history');
  assert.equal(posts.length,1);
});

test('绑定过程中离开 GitHub，成功后保留当前位置并更新手动导入的默认仓库',async t=>{
  let release;
  const pending=new Promise(resolve=>{release=resolve;});
  const {page,button,link,text}=await fixture(t,{binding:null,intercept:async()=>{await pending;}});
  await page.getByRole('textbox',{name:'GitHub 仓库'}).fill(repo);
  await button('绑定仓库').click();
  const response=page.waitForResponse(r=>r.url().endsWith('/github/bind'));
  try {
    await link('审查历史').click();await text(commit.title);
  } finally {release();}
  await response;await page.waitForLoadState('networkidle');
  assert.equal(new URL(page.url()).hash,'#history');
  await button('新建审查').click();
  assert.equal(await page.locator('dialog input[name=repo]').inputValue(),repo);
});

test('长仓库与长提交标题在亮色和暗色窄屏下可换行，空列表可再次同步',async t=>{
  const binding={...cached,repo:'backend/'+'orders'.repeat(16),branch:'projects/'.repeat(15),
    pulls:[],commits:[{...commit,title:'long-title-'.repeat(25),author:'author'.repeat(20)}]};
  const {page,button,text}=await fixture(t,{binding});
  await text(/暂无开放 PR/);await text(binding.commits[0].title);
  for(const width of [1024,941,801,731,768,390,320]) {
    await page.setViewportSize({width,height:844});
    if(width===768) await button('切换到深色模式').click();
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
  }
  binding.commits=[];await page.reload();await text(/暂无提交/);
  await button('同步').click();await text(commit.title);
});
