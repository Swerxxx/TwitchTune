import assert from 'node:assert/strict';
import {test} from 'node:test';
import {readFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {timingSafeEqual as safe} from 'node:crypto';
import {DatabaseSync} from 'node:sqlite';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import worker from './worker.mjs';

const schema=await readFile(new URL('./migrations/0001_queue.sql',import.meta.url),'utf8');
const token='only-for-offline-tests-'+'x'.repeat(32);
const make=(name,login='',state='waiting')=>({title:name,login,state});
const seed=()=>({version:1,sent:Date.now(),entries:[]});
const headers={Authorization:'Bearer '+token,'Content-Type':'application/json'};

async function run(t, mode){
  let call,exec;
  if(mode==='D1'){
    const {Miniflare}=createRequire(import.meta.url)(process.env.TT_QUEUE_MINIFLARE || 'miniflare');
    const mf=new Miniflare({modules:true, scriptPath:fileURLToPath(new URL('./worker.mjs',import.meta.url)),
        compatibilityDate:'2025-11-01',d1Databases:['DB'],bindings:{PUBLISH_TOKEN:token}});
    t.after(()=>mf.dispose());
    const db=await mf.getD1Database('DB');await db.exec(schema.replace(/\n/g,' '));
    exec=q=>db.exec(q); call=(p,o)=>mf.dispatchFetch('https://unit.example'+p,o);
  } else {
    const db=new DatabaseSync(':memory:');db.exec(schema);t.after(()=>db.close());
    Object.defineProperty(crypto.subtle,'timingSafeEqual',{configurable:true,value:safe});
    const env={PUBLISH_TOKEN:token,DB:{prepare:q=>{let args=[];const stmt=db.prepare(q);return{
      bind(...a){args=a;return this;},first:()=>stmt.get(...args),run:()=>stmt.run(...args)};}}};
    exec=q=>db.exec(q);call=(p,o)=>worker.fetch(new Request('https://unit.example'+p,o),env);
  }
  const get=async (p,opt)=>(await call(p,opt)).text();
  const post=async(s,h=headers)=>call('/snapshot',{method:'POST',headers:h,body:JSON.stringify(s)});
  assert.match(await get('/queue'),/недоступна/);
  assert.equal((await post(seed(),{'Content-Type':'application/json'})).status,401);
  assert.equal((await post({...seed(),extra:'forbidden'})).status,400);
  assert.equal((await post({...seed(),entries:[{...make('x'),url:'forbidden'}]})).status,400);
  let input=seed(); input.entries=[make('Уже играет','viewer','playing'),make('На оценке','viewer','rating'),
    ...Array.from({length:15},(_,i)=>make('Трек '+(i+1)+' '+'Я'.repeat(86),i===0||i===12?'viewer':'else'))];
  assert.equal((await post(input)).status,204);
  const top=await get('/queue'); assert.match(top,/1. Трек 1 /);assert.match(top,/10. Трек 10 /);
  assert.doesNotMatch(top,/Трек 11|Уже играет|На оценке/);assert.match(top,/ещё 5/);assert.ok(top.length<=460);
  const personal=await get('/mine',{headers:{'x-fossabot-message-userlogin':'VIEWER'}});
  assert.match(personal,/@viewer.*сейчас играет.*ждёт оценки.*1, 13/);
  assert.match(await get('/mine?login=view'),/заявок.*нет/);
  assert.equal((await call('/mine')).status,400);
  assert.equal((await post({...seed(),sent:input.sent-10})).status,204);
  assert.equal(await get('/queue'),top);
  await exec('UPDATE chat_queue SET refreshed=0');assert.match(await get('/mine?login=viewer'),/недоступна/);
  const full=seed(); full.entries=Array.from({length:100},()=>make('🎧'.repeat(50),'viewer'));
  assert.equal((await post(full)).status,204);
  assert.ok((await get('/mine?login=viewer')).length<=500);assert.ok((await get('/queue')).length<=460);
  const empty=seed();empty.sent=Math.max(Date.now(),full.sent+1);
  assert.equal((await post(empty)).status,204);assert.match(await get('/queue'),/нет следующих/);
  const proc=spawnSync(process.env.PYTHON || 'python3',['-c',
    "import json;from core import QueueStore;from queue_chat import snapshot;q=QueueStore(':memory:');a=q.add('https://youtu.be/12345678901',viewer_id='42',viewer_login='Viewer');q.update(a,title='Сквозной тест');print(json.dumps(snapshot(q)))"
  ],{cwd:new URL('../../',import.meta.url),encoding:'utf8'});
  assert.equal(proc.status,0,proc.stderr);
  assert.equal((await post({version:1,sent:Math.max(Date.now(),empty.sent+1),entries:JSON.parse(proc.stdout)})).status,204);
  assert.match(await get('/queue'),/1. Сквозной тест/);assert.match(await get('/mine?login=Viewer'),/очереди: 1/);
}
test('Worker HTTP routes + SQLite state + real Python QueueStore projection',t=>run(t,'sqlite'));
test('workerd + local D1 end to end',{skip:!process.env.TT_QUEUE_MINIFLARE},t=>run(t,'D1'));
