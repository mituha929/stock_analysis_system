// State-machine tests using the shipped script; no browser/network/DLL.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
async function main(){
  const code=fs.readFileSync('app/static/v3-ai.js','utf8');
  const ctx=vm.createContext({window:{},document:{addEventListener(){}},JSON,Date,AbortController,setTimeout,clearTimeout});
  vm.runInContext(code,ctx);const Flow=ctx.window.CapitalAIPreviewFlow;
  const preview={preview_id:'preview-id-for-test',revision:'revision-test',rule:{field:'rsi14',operator:'<=',value:70}};
  let calls=[],pending;
  const flow=new Flow(async(path,body)=>{calls.push({path,body});if(path==='/preview')return new Promise(r=>pending=r);return {invalidated:true};});
  const a=flow.parse({text:'old'});flow.dirty();pending({...preview});assert.equal(await a,null);
  assert.equal(flow.preview,null);assert(calls.some(c=>c.path==='/preview/invalidate'));
  assert(!calls.some(c=>c.path==='/execute'),'parse must never automatically execute');

  let resolveRun;
  calls=[];
  const f=new Flow(async(path,body)=>{calls.push({path,body});if(path==='/execute')return new Promise(r=>resolveRun=r);return {...preview};});
  await f.parse({text:'new'});const run=f.execute({confirmed:true,assumptions_confirmed:true});
  await assert.rejects(()=>f.execute({}),/尚無/);
  assert.equal(calls.filter(c=>c.path==='/execute').length,1);
  f.dirty();resolveRun({items:[]});assert.equal((await run).outdated,true,'input changes must not apply old results');

  calls=[];let releaseRevoke;
  const edit=new Flow(async(path,body)=>{calls.push({path,body});if(path==='/preview/invalidate')return new Promise(r=>releaseRevoke=r);if(path==='/preview/revise')return {...preview,preview_id:'revised'};return {...preview};});
  await edit.parse({});edit.beginEdit();assert.equal(edit.preview,null);
  assert.equal(calls.at(-1).body.editable,true);
  const revise=edit.revise({field:'rsi14',operator:'<=',value:60});
  await Promise.resolve();assert(!calls.some(c=>c.path==='/preview/revise'),'must await revocation before revising');
  releaseRevoke({invalidated:true});await revise;
  assert.equal(edit.preview.preview_id,'revised');assert.equal(calls.at(-1).body.rule.value,60);
  assert(!calls.some(c=>c.path==='/execute'));

  const busy=new Flow(async path=>{if(path==='/execute'){const e=new Error('busy');e.code='scan_busy';throw e;}return {...preview};});
  await busy.parse({});await assert.rejects(()=>busy.execute({}),/busy/);assert(busy.preview,'busy should not consume token');
  const fail=new Flow(async path=>{if(path==='/execute')throw new Error('database');return {...preview};});
  await fail.parse({});await assert.rejects(()=>fail.execute({}),/database/);assert.equal(fail.preview,null);

  let started=0,release;
  const duplicate=new Flow(async()=>{started++;return new Promise(r=>release=r);});
  const first=duplicate.parse({});await duplicate.parse({});assert.equal(started,1);release({...preview});await first;
  assert(!code.includes('.innerHTML'),'untrusted model/input must use text nodes, not HTML');
  const v3js=fs.readFileSync('app/static/v3.js','utf8');
  assert(!v3js.includes('.innerHTML'),'v3.js must use text nodes, not innerHTML');
  assert(!v3js.includes('localStorage.setItem("composite') && !v3js.includes("localStorage.setItem('composite"),'Bearer token must stay in memory only');
  const html=fs.readFileSync('app/static/v3.html','utf8');
  for(const id of [
    'ai-form','ai-preview','ai-result','ai-execute','ai-confirm-scope','ai-confirm-assumptions','ai-retry-qwen','ai-preview-model',
    'ai-use-prev-day','ai-save-panel','ai-save-name','ai-save-confirm','ai-save-btn','ai-result-fallback',
    'ai-alert-panel','ai-alert-form','ai-alert-confirm-btn','ai-alert-candidates',
    'ai-modify-panel','ai-modify-before','ai-modify-after','ai-modify-diff-list','ai-modify-confirm-btn',
    'schedule-panel','schedule-form','schedule-run-btn','schedule-runs',
    'composite-token','composite-market','composite-scope','composite-form','composite-save-form',
  ])assert(html.includes(`id="${id}"`),`missing id="${id}" in v3.html`);
  assert(!html.match(/id="ai-interval"[^]*?<\/select>/)[0].includes('value="1m"'));
  // Exercise the actual DOM branch for single-stock preview/confirmation and
  // result rendering, including the response shape with no screener items.
  class Element {
    constructor(){this.children=[];this.events={};this._text='';this.value='';this.checked=false;this.disabled=false;this.classes=new Set();this.classList={add:x=>this.classes.add(x),remove:x=>this.classes.delete(x),toggle:(x,on)=>on?this.classes.add(x):this.classes.delete(x)};}
    get textContent(){return this._text+this.children.map(c=>c.textContent||'').join('');}
    set textContent(value){this._text=String(value);this.children=[];}
    append(...children){this.children.push(...children);}
    replaceChildren(...children){this.children=children;this._text='';}
    addEventListener(name,fn){this.events[name]=fn;}
    setAttribute(){} focus(){} reportValidity(){return true;}
  }
  const elements=new Map(),node=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  let ready;const uiCalls=[];
  for(const [id,value] of Object.entries({'ai-universe':'markets','ai-source':'candles','ai-interval':'day','ai-bars':'360','ai-limit':'20','ai-timeout':'120','ai-sort':'default','ai-text':'我想要確認2454是否可以買進'}))node(id).value=value;
  const marketNodes=[0,1].map(n=>{const e=new Element();e.value=String(n);e.checked=true;return e;});
  const uiContext=vm.createContext({window:{},document:{
    addEventListener(name,fn){if(name==='DOMContentLoaded')ready=fn;},getElementById:node,
    createElement(){return new Element();},querySelectorAll(selector){return selector.includes('ai-market')?marketNodes:[];}},
    JSON,Date,AbortController,setTimeout,clearTimeout,setInterval(){},
    async fetch(url,options){
      uiCalls.push(url);const body=JSON.parse(options.body);let reply={invalidated:true};
      const sell=String(body.text||'').includes('賣出');
      const position=String(body.text||'').includes('加碼')?'加碼':String(body.text||'').includes('減碼')?'減碼':null;
      if(url.endsWith('/preview'))reply={...preview,intent:'single_stock_entry',entry_analysis:{symbol:'2454',strategy:{name:'20／60 根觀察',note:'需確認'}},
        settings:body.settings,original_text:body.text,data_policy:{expected_period_end:'2026-10-30'},unresolved_conditions:[],assumptions:[],warnings:[],status:'draft',expires_at:new Date(Date.now()+600000).toISOString()};
      if(url.endsWith('/preview')&&sell)reply={...reply,intent:'single_stock_exit',preview_id:'sell-preview-id',
        stock_analysis:{symbol:'2454',strategy:{name:'均線轉弱出場觀察',note:'需確認',logic_description:'兩組任一成立'}},
        explanation:{kind:'group',label:'任一符合（OR）',children:[{kind:'rule',label:'向下穿越 MA20'}]}};
      if(url.endsWith('/execute'))reply={intent:'single_stock_entry',symbol:'2454',name:'測試商品',complete:true,
        summary:'尚未全部符合觀察條件',data_status:'available',data_policy:{expected_period_end:'2026-10-30'},
        latest_candle_at:'2026-10-30',candle_count:90,price:123,strategy:{name:'20／60 根觀察'},warnings:[],
        facts:[{id:'condition_1',kind:'strategy_condition',status:'not_matched',label:'價格未高於均線'}],
        focus:['condition_1'],ai:{status:'explained'}};
      if(url.endsWith('/execute')&&sell)reply={...reply,intent:'single_stock_exit',summary:'目前未觸發已確認的出場觀察條件',
        strategy:{name:'均線轉弱出場觀察',logic_description:'兩組出場條件任一組成立即觸發'}};
      if(position){
        const strategy={name:`${position}觀察`,logic_description:'各項需同時成立',note:'未確認實際持股，不計算張數或比例',
          user_explanation:{purpose:`${position}目的說明`,when_met:'成立時仍需核對部位',when_not_met:'這套策略未成立'}};
        const intent=position==='加碼'?'single_stock_add':'single_stock_reduce';
        if(url.endsWith('/preview'))reply={...reply,intent,preview_id:`position-${intent}`,
          stock_analysis:{symbol:'2454',strategy},explanation:{kind:'rule',label:'確認觀察條件'}};
        if(url.endsWith('/execute'))reply={...reply,intent,strategy,assessment:'conditions_not_met',summary:`目前未符合${position}條件`};
      }
      return {ok:true,json:async()=>reply};
    }});
  vm.runInContext(code,uiContext);ready();
  await node('ai-form').events.submit({preventDefault(){}});
  assert(node('ai-scope').textContent.includes('本次僅分析 2454'));
  assert(node('ai-execute').disabled,'must explicitly confirm before reading data');
  assert(!uiCalls.some(p=>p.endsWith('/execute')));
  for(const id of ['ai-confirm-scope','ai-confirm-assumptions']){node(id).checked=true;node(id).events.change();}
  assert(!node('ai-execute').disabled);
  assert(node('ai-execute').textContent.includes('2454'));
  await node('ai-execute').events.click();
  assert(node('ai-result-title').textContent.includes('2454'));
  assert(node('ai-result-summary').textContent.includes('尚未全部符合'));
  assert(node('ai-result-items').textContent.includes('價格未高於均線'));
  assert.equal(uiCalls.filter(p=>p.endsWith('/execute')).length,1);
  node('ai-text').value='2454 是否可以賣出';
  await node('ai-form').events.submit({preventDefault(){}});
  assert(node('ai-scope').textContent.includes('出場'));
  assert(node('ai-explanation').textContent.includes('任一符合'));
  assert(node('ai-execute').textContent.includes('確認出場條件'));
  assert(node('ai-execute').disabled);
  assert.equal(uiCalls.filter(p=>p.endsWith('/execute')).length,1,'sell preview must not execute automatically');
  for(const id of ['ai-confirm-scope','ai-confirm-assumptions']){node(id).checked=true;node(id).events.change();}
  await node('ai-execute').events.click();
  assert(node('ai-result-title').textContent.includes('出場條件觀察'));
  assert(node('ai-result-summary').textContent.includes('未觸發'));
  assert(node('ai-result-summary').textContent.includes('任一組成立'));
  assert(!node('ai-result-summary').textContent.includes('三項條件需全部成立'));
  assert.equal(uiCalls.filter(p=>p.endsWith('/execute')).length,2);
  let executionCount=2;
  for(const word of ['加碼','減碼']){
    node('ai-text').value=`2454 是否可以${word}`;
    await node('ai-form').events.submit({preventDefault(){}});
    assert(node('ai-execute').textContent.includes(`確認${word}條件`));
    assert(node('ai-explanation').textContent.includes(`${word}目的說明`));
    assert(node('ai-execute').disabled);
    assert.equal(uiCalls.filter(p=>p.endsWith('/execute')).length,executionCount);
    for(const id of ['ai-confirm-scope','ai-confirm-assumptions']){node(id).checked=true;node(id).events.change();}
    await node('ai-execute').events.click();executionCount++;
    assert(node('ai-result-title').textContent.includes(`${word}條件觀察`));
    assert(node('ai-result-summary').textContent.includes(`目前未符合${word}條件`));
    assert(node('ai-result-summary').textContent.includes('不計算張數或比例'));
    assert(node('ai-result-summary').textContent.includes('這套策略未成立'));
  }
  assert.equal(uiCalls.filter(p=>p.endsWith('/execute')).length,4);

  // Exercise V3.14 save-strategy (preview + post-execution) and 17:30 stale fallback button.
  const v316Calls=[];
  let geminiFailure=false, qwenMemoryLow=false;
  const v316Elements=new Map(), v316Node=id=>{if(!v316Elements.has(id))v316Elements.set(id,new Element());return v316Elements.get(id);};
  let v316Ready;
  for(const [id,value] of Object.entries({'ai-universe':'markets','ai-source':'candles','ai-interval':'day','ai-bars':'360','ai-limit':'20','ai-timeout':'120','ai-sort':'default','ai-text':'股價高於MA20'}))v316Node(id).value=value;
  const v316Markets=[0,1].map(n=>{const e=new Element();e.value=String(n);e.checked=true;return e;});
  const v316Ctx=vm.createContext({window:{},document:{
    body:{dataset:{v3Mode:'standalone'}},
    addEventListener(name,fn){if(name==='DOMContentLoaded')v316Ready=fn;},getElementById:v316Node,
    createElement(){return new Element();},querySelectorAll(selector){return selector.includes('ai-market')?v316Markets:[];}},
    JSON,Date,AbortController,setTimeout,clearTimeout,setInterval(){},
    async fetch(url,options){
      const body=JSON.parse(options.body);v316Calls.push({url,body});
      if(url.endsWith('/preview')&&body.provider==='gemini'&&geminiFailure)return {ok:false,json:async()=>({
        detail:{code:'gemini_rate_limited',message:'Gemini 已達用量限制',can_retry_with_qwen:true},
      })};
      if(url.endsWith('/preview')&&body.provider==='qwen'&&qwenMemoryLow)return {ok:false,json:async()=>({
        detail:{code:'qwen_memory_low',message:'記憶體不足'},
      })};
      if(url.endsWith('/preview'))return {ok:true,json:async()=>({
        ...preview,preview_id:'screen-preview-1',revision:'rev-1',
        model:body.provider==='qwen'?'qwen3:4b-instruct':'gemini-3.5-flash-lite',
        save_token:{token_id:'save-tok-preview-0001',revision:'a'.repeat(40),expires_at:new Date(Date.now()+600000).toISOString(),source_kind:'preview'},
        settings:body.settings,original_text:body.text,data_policy:{expected_period_end:body.settings.use_previous_trading_day?'2026-10-29':'2026-10-30',day_ready_time:'17:30',note:'測試口徑'},
        unresolved_conditions:[],assumptions:[],warnings:[],status:'draft',expires_at:new Date(Date.now()+600000).toISOString(),
        explanation:{kind:'rule',label:'收盤價大於 MA20'},
      })};
      if(url.endsWith('/save-strategy'))return {ok:true,json:async()=>({saved:true,strategy_type:'technical',source_kind:'preview',strategy:{id:'strat-1',name:body.name,revision:1}})};
      if(url.endsWith('/execute'))return {ok:true,json:async()=>({
        complete:true,truncated:false,processed_count:1,universe_count:1,analyzed_count:0,matched_count:0,returned_count:0,
        items:[],warnings:[],remaining_symbols:[],
        save_token:{token_id:'save-tok-exec-000002',revision:'b'.repeat(40),expires_at:new Date(Date.now()+600000).toISOString(),source_kind:'execution'},
        excluded:[{symbol:'2330',status:'stale_data',can_fallback_to_previous_day:true,fallback_period_end:'2026-10-29',latest_candle_at:'2026-10-29',reasons:['今日資料未到齊']}],
      })};
      return {ok:true,json:async()=>({invalidated:true})};
    }});
  vm.runInContext(code,v316Ctx);v316Ready();
  assert(v316Node('ai-retry-qwen').disabled);
  geminiFailure=true;
  await v316Node('ai-form').events.submit({preventDefault(){}});
  assert(!v316Node('ai-retry-qwen').disabled);
  assert(v316Node('ai-execute').disabled);
  assert.equal(v316Calls.filter(c=>c.body.provider==='qwen').length,0,'Gemini error must not auto-load Qwen');
  qwenMemoryLow=true;
  await v316Node('ai-retry-qwen').events.click();
  assert(v316Node('ai-status').textContent.includes('記憶體不足'));
  assert(v316Node('ai-execute').disabled);
  qwenMemoryLow=false;
  await v316Node('ai-retry-qwen').events.click();
  assert(v316Node('ai-preview-model').textContent.includes('本機 Qwen'));
  assert(v316Node('ai-execute').disabled,'fallback preview still requires confirmation');
  assert(v316Node('ai-retry-qwen').disabled);
  assert(!v316Calls.some(c=>c.url.endsWith('/execute')));
  geminiFailure=true;
  await v316Node('ai-form').events.submit({preventDefault(){}});
  v316Node('ai-form').events.input();
  assert(v316Node('ai-retry-qwen').disabled,'editing must discard the old fallback request');
  geminiFailure=false;
  await v316Node('ai-form').events.submit({preventDefault(){}});
  assert(v316Node('ai-preview-model').textContent.includes('Gemini'));
  assert(!v316Node('ai-save-panel').classes.has('hidden'),'preview save panel should be visible');
  assert(v316Node('ai-save-btn').disabled,'save button must require explicit confirm checkbox');
  v316Node('ai-save-name').value='AI－站上月線';v316Node('ai-save-name').events.input();
  v316Node('ai-save-confirm').checked=true;v316Node('ai-save-confirm').events.change();
  assert(!v316Node('ai-save-btn').disabled);
  await v316Node('ai-save-btn').events.click();
  assert(v316Calls.some(c=>c.url.endsWith('/save-strategy')&&c.body.token_id==='save-tok-preview-0001'&&c.body.revision==='a'.repeat(40)&&c.body.confirmed===true));
  assert(v316Node('ai-save-status').textContent.includes('AI－站上月線') && !v316Node('ai-save-status').textContent.includes('undefined'));
  assert(v316Node('ai-save-btn').disabled,'save token must be single-use');

  for(const id of ['ai-confirm-scope','ai-confirm-assumptions']){v316Node(id).checked=true;v316Node(id).events.change();}
  await v316Node('ai-execute').events.click();
  assert(!v316Node('ai-save-panel').classes.has('hidden'),'post-execution save panel should appear');
  const fallbackBtn=v316Node('ai-result-fallback').children[0];
  assert(fallbackBtn && fallbackBtn.textContent.includes('2026-10-29'),'stale fallback button must appear');
  const execCountBefore=v316Calls.filter(c=>c.url.endsWith('/execute')).length;
  await fallbackBtn.events.click();
  assert.equal(v316Node('ai-use-prev-day').checked,true);
  assert(v316Calls.at(-1).url.endsWith('/preview')&&v316Calls.at(-1).body.settings.use_previous_trading_day===true);
  assert.equal(v316Calls.filter(c=>c.url.endsWith('/execute')).length,execCountBefore,'fallback button must never auto-execute');

  console.log('單股觀察介面通過：精確代號預覽、明確確認後單次執行，且證據／資料品質顯示正確。');
  console.log('賣出介面通過：獨立出場目的、任一符合（OR）說明、重新確認及出場專屬結果。');
  console.log('加碼／減碼介面通過：各自獨立意圖與確認、策略意義說明及不含張數／比例限制。');
  console.log('V3.14 與 17:30 前一交易日切換介面通過：預覽／執行後單次儲存、安全純文字渲染、過期資料僅重預覽不自動執行。');
  console.log('AI 前端狀態機全部通過：過期回應丟棄、禁止自動執行、防連點、修改撤銷、重新確認、舊結果隔離、忙碌／失敗狀態、安全純文字渲染與首版範圍限制。');
}
main().catch(e=>{console.error(e);process.exitCode=1;});
