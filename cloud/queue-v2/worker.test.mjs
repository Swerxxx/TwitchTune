import assert from 'node:assert/strict';
import {test} from 'node:test';
import {readFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
import {generateKeyPairSync,sign,createHash,randomBytes} from 'node:crypto';
import {verifyIdToken,classifyToken403} from './identity.mjs';

const origin='https://unit.queue.invalid', aud='fictional-twitch-oidc-client';
const {publicKey,privateKey}=generateKeyPairSync('rsa',{modulusLength:2048});
const jwk={...publicKey.export({format:'jwk'}),kid:'synthetic-kid',alg:'RS256',use:'sig'};
const keys={keys:[jwk]}, json=value=>Response.json(value);
const hex=()=>randomBytes(32).toString('hex'),hash=x=>createHash('sha256').update(x).digest('hex');
const now=()=>Math.floor(Date.now()/1000);
const claims=(n,sub='101',extra={})=>({iss:'https://id.twitch.tv/oauth2',aud,sub,nonce:n,iat:now(),exp:now()+120,...extra});
function jwt(p,key=privateKey){
 const h=Buffer.from(JSON.stringify({alg:'RS256',kid:jwk.kid})).toString('base64url');
 const v=Buffer.from(JSON.stringify(p)).toString('base64url'),input=h+'.'+v;
 return input+'.'+sign('RSA-SHA256',Buffer.from(input),key).toString('base64url');
}
test('real RSA signatures, fixed audience/issuer/nonce, bounded claims',async()=>{
 assert.equal(await verifyIdToken(jwt(claims('n')), 'n',aud,keys),'101');
 for(const bad of [{iss:'https://wrong.invalid'},{aud:'wrong'},{aud:[aud,'other']},{nonce:'wrong'},
 {exp:now()-1},{iat:now()-3600},{sub:'alice'},{azp:'other'}]){
  await assert.rejects(verifyIdToken(jwt(claims('n','101',bad)),'n',aud,keys));
 }
 const attacker=generateKeyPairSync('rsa',{modulusLength:2048}).privateKey;
 await assert.rejects(verifyIdToken(jwt(claims('n'),attacker),'n',aud,keys));
});

test('403 response classification is bounded and returns static labels only',async()=>{
 const raw='secret marker FAKE-test-secret';
 for(const [response,label] of [
  [Response.json({error:'invalid_client',message:raw},{status:403}),'CLIENT'],
  [Response.json({error:'invalid_grant',message:raw},{status:403}),'CODE_OR_GRANT'],
  [Response.json({error:'access_denied',message:raw},{status:403}),'POLICY_JSON'],
  [Response.json({message:'Invalid redirect URI '+raw},{status:403}),'REDIRECT'],
  [Response.json({message:'invalid_scope '+raw},{status:403}),'SCOPE'],
  [new Response('<html>Cloudflare 1020 '+raw+'</html>',{status:403,headers:{'content-type':'text/html'}}),'CF_PAGE'],
  [new Response(raw,{status:403,headers:{'cf-mitigated':'challenge'}}),'CF_CHALLENGE'],
  [new Response('<html>'+raw+'</html>',{status:403,headers:{'content-type':'text/html'}}),'HTML'],
  [new Response(raw,{status:403}),'PLAIN'],
  [new Response('x'.repeat(100000)+raw,{status:403}),'PLAIN']]){
   const result=await classifyToken403(response);assert.equal(result,label);assert.doesNotMatch(result,/FAKE|secret/i);
 }
});
test('genuine local workerd/D1: independent channels, OAuth and bot replay, session isolation',async t=>{
 const {Miniflare}=createRequire(import.meta.url)(process.env.TT_QUEUE_MINIFLARE||'miniflare');
 const codes=new Map(),bots=new Map();
 let refreshSecretsSeen=0;
 const options={modules:true,scriptPath:fileURLToPath(new URL('./worker.mjs',import.meta.url)),
   compatibilityDate:'2025-11-01',d1Databases:['DB'],
   bindings:{QUEUE_ORIGIN:origin,TWITCH_IDENTITY_CLIENT_ID:aud,TWITCH_IDENTITY_CLIENT_SECRET:'FAKE-only-offline-secret',PILOT_CHANNEL_IDS:'101,202'},
   ratelimits:{START_LIMIT:{namespace_id:'42001',simple:{limit:30,period:60}},API_LIMIT:{namespace_id:'42002',simple:{limit:200,period:60}}},
   outboundService:async req=>{
    const u=new URL(req.url);
    if(u.hostname==='id.twitch.tv'&&u.pathname==='/oauth2/keys')return json(keys);
    if(u.hostname==='id.twitch.tv'&&u.pathname==='/oauth2/token'){
      const d=new URLSearchParams(await req.text()),code=d.get('code'),v=codes.get(code);codes.delete(code);
      assert.equal(d.get('client_id'),aud);assert.equal(d.get('client_secret'),'FAKE-only-offline-secret');
      assert.equal(d.get('redirect_uri'),origin+'/v2/identity/callback');assert.equal(d.get('grant_type'),'authorization_code');
      if(!v)return new Response('invalid', {status:400});
      if(v.mockForbidden)return Response.json({error:'invalid_client',message:'FAKE-provider-private-details'},{status:403});
      refreshSecretsSeen++;
      return json({scope:['openid'],id_token:jwt(v),access_token:'FAKE-BROAD-TOKEN-NEVER-STORE',refresh_token:'FAKE-REFRESH-NEVER-STORE'});
    }
    const m=/^\/v2\/customapi\/(validate|context)\/([a-z0-9]+)$/.exec(u.pathname);
    if(u.hostname==='api.fossabot.com'&&m){
      const x=bots.get(m[2]);if(!x)return new Response('invalid',{status:400});
      if(m[1]==='validate'){if(x.used)return new Response('invalid',{status:400});x.used=true;
        return json({context_url:'https://api.fossabot.com/v2/customapi/context/'+m[2]});}
      if(!x.used)return new Response('invalid',{status:400});return json(x.ctx);
    }
    return new Response('forbidden test egress',{status:403});
   }};
 const mf=new Miniflare(options);t.after(()=>mf.dispose());
 const db=await mf.getD1Database('DB'),schema=await readFile(new URL('./migrations/0001_queue_v2.sql',import.meta.url),'utf8');
 await db.exec(schema.split(';').map(s=>s.trim().replace(/\s+/g,' ')).filter(Boolean).join(';\n')+';');
 const call=(path,opt={})=>mf.dispatchFetch(origin+path,{redirect:'manual',...opt});
 const post=(path,b={},key)=>call(path,{method:'POST',headers:{'content-type':'application/json',...(key?{Authorization:'Bearer '+key}:{})},body:JSON.stringify(b)});
 const begin=async(expected='101')=>{
   const verifier=hex(),s=await post('/v2/pair/start',{expected,proof:hash(verifier),port:45678});assert.equal(s.status,200);
   const p=await s.json(),u=new URL(p.auth_url);
   assert.equal(u.hostname,'id.twitch.tv');assert.equal(u.searchParams.get('scope'),'openid');assert.equal(u.searchParams.get('client_id'),aud);
   return {pair:p.pair,verifier,state:u.searchParams.get('state'),n:u.searchParams.get('nonce')};
 };
 const finish=async(p,id='101',extra={},status=303,reason='')=>{
   const code=hex();codes.set(code,claims(p.n,id,extra));
   const r=await call('/v2/identity/callback?state='+p.state+'&code='+code);
   assert.equal(r.status,status);
   if(reason)assert.equal(await r.text(),'Вход не подтверждён: '+reason);
   const replay=await call('/v2/identity/callback?state='+p.state+'&code='+code);assert.equal(replay.status,400);
   if(status!==303)return;
   const dest=new URL(r.headers.get('Location'));assert.equal(dest.hostname,'127.0.0.1');assert.equal(dest.port,'45678');assert.equal(dest.searchParams.get('pair'),p.pair);
   return dest.searchParams.get('grant');
 };
 const claim=(p,grant)=>post('/v2/pair/claim',{pair:p.pair,verifier:p.verifier,grant});
 const pair=async id=>{const p=await begin(id),grant=await finish(p,id);
   assert.equal((await claim(p,hex())).status,401);
   assert.equal((await claim({...p,verifier:hex()},grant)).status,401);
   const r=await claim(p,grant);assert.equal(r.status,200);assert.equal((await claim(p,grant)).status,401);return r.json();};
 assert.equal((await post('/v2/pair/start',{expected:'303',proof:hash(hex()),port:45678})).status,403);
 const a=await pair('101'),b=await pair('202');assert.equal(a.channel_id,'101');assert.equal(b.channel_id,'202');assert.notEqual(a.access,b.access);
 for(const [extra,reason] of [[{aud:'other'},'OIDC_AUD'],[{nonce:'wrong'},'OIDC_NONCE_MISMATCH'],[{nonce:undefined},'OIDC_NONCE_MISSING'],[{exp:now()-1},'OIDC_EXP'],[{iss:'https://wrong.invalid'},'OIDC_ISS']]){
   const p=await begin('101');await finish(p,'101',extra,401,reason);assert.equal((await claim(p,hex())).status,401);
 }
 const wrong=await begin('101');await finish(wrong,'202',{},401,'OIDC_ACCOUNT_MISMATCH');
 const badCode=await begin('101'),bad=await call('/v2/identity/callback?state='+badCode.state+'&code='+hex());
 assert.equal(bad.status,401);assert.equal(await bad.text(),'Вход не подтверждён: OIDC_TOKEN_HTTP_400');
 const denied=await begin('101');await finish(denied,'101',{mockForbidden:true},401,'OIDC_TOKEN_HTTP_403_CLIENT');
 const expired=await begin('101');await db.prepare('UPDATE pairings SET expires=0 WHERE id=?').bind(expired.pair).run();const code=hex();codes.set(code,claims(expired.n));
 assert.equal((await call('/v2/identity/callback?state='+expired.state+'&code='+code)).status,400);
 assert.ok(refreshSecretsSeen>=6);
 const track=(title,viewer='',state='waiting')=>({title,viewer,state});
 const snap=(session,seq,entries,extra={})=>post('/v2/snapshot',{version:2,seq,entries,...extra},session?.access);
 assert.equal((await snap(null,1,[])).status,401);
 assert.equal((await snap(a,1,[track('alpha','111','playing'),...Array.from({length:15},(_,i)=>track('Alpha '+(i+1),i===12||i===0?'111':'112'))])).status,204);
 assert.equal((await snap(b,1,[track('Beta private channel','333')])).status,204);
 assert.equal((await snap(a,2,[],{channel_id:'202'})).status,400);
 assert.equal((await snap(a,1,[])).status,409);
 assert.equal((await snap(a,2,[])).status,429);
 assert.equal((await snap(a,5,Array.from({length:101},()=>track('x')))).status,400);
 assert.equal((await snap(a,5,[{...track('x'),url:'leak'}])).status,400);
 assert.equal((await snap(a,5,[track('x'.repeat(100000))])).status,400);
 const bot=(channel,viewer='111',login='viewer')=>{
  const token=hex();bots.set(token,{ctx:{channel:{provider:'twitch',provider_id:channel},message:{provider:'twitch',user:{provider_id:viewer,login}}}});
  return token;
 };
 const get=(path,channel='101',viewer='111',extra={})=>call(path,{headers:{'x-fossabot-customapitoken':bot(channel,viewer),'x-fossabot-channelproviderid':channel,...extra}});
 assert.equal((await call('/v2/queue?channel=101',{headers:{'x-fossabot-channelproviderid':'101'}})).status,403);
 assert.equal((await get('/v2/queue','101','111',{'x-fossabot-channelproviderid':'202'})).status,403);
 assert.equal((await get('/v2/queue','303')).status,403);
 const ar=await (await get('/v2/queue')).text(),br=await(await get('/v2/queue','202')).text();
 assert.match(ar,/Alpha 1/);assert.doesNotMatch(ar,/Beta|Alpha 11/);assert.match(ar,/ещё 5/);assert.match(br,/Beta/);assert.doesNotMatch(br,/Alpha/);
 const my=await(await get('/v2/mine')).text();assert.match(my,/играет.*1, 13/);
 assert.match(await(await get('/v2/mine','202','111')).text(),/заявок.*нет/);
 assert.equal((await get('/v2/mine','101','111',{'x-fossabot-message-userproviderid':'222'})).status,403);
 const replayToken=bot('101');assert.equal((await call('/v2/queue',{headers:{'x-fossabot-customapitoken':replayToken}})).status,200);
 assert.equal((await call('/v2/queue',{headers:{'x-fossabot-customapitoken':replayToken}})).status,403);
 // Renewal rotates both secrets and sequence, refresh absolute TTL is preserved.
 const n=await post('/v2/session/refresh',{},a.refresh);assert.equal(n.status,200);const anew=await n.json();assert.equal(anew.channel_id,a.channel_id);assert.equal(anew.refresh_expires,a.refresh_expires);
 assert.equal((await post('/v2/session/refresh',{},a.refresh)).status,401);
 assert.equal((await snap(a,9,[])).status,401);
 assert.equal((await snap(anew,1,[track('https://host.invalid/secret','111')])).status,204);
 assert.match(await(await get('/v2/queue')).text(),/без названия/);
 await db.prepare('UPDATE tenants SET refreshed=0 WHERE channel_id=?').bind('101').run();
 assert.match(await(await get('/v2/queue')).text(),/недоступна/);
 assert.match(await(await get('/v2/queue','202')).text(),/Beta/);
 await db.prepare('UPDATE tenants SET access_exp=0 WHERE channel_id=?').bind('202').run();
 assert.equal((await snap(b,9,[])).status,401);
 await db.prepare('UPDATE tenants SET refresh_exp=0 WHERE channel_id=?').bind('202').run();
 assert.equal((await post('/v2/session/refresh',{},b.refresh)).status,401);
 assert.equal((await post('/v2/session/revoke',{},anew.refresh)).status,204);
 assert.equal((await snap(anew,10,[])).status,401);
 const stored=JSON.stringify(await db.prepare('SELECT * FROM tenants').all());
 assert.ok(!stored.includes(a.access)&&!stored.includes(b.refresh)&&!stored.includes('FAKE-BROAD')&&!stored.includes('FAKE-REFRESH'));
 const limit=[];
 for(let i=0;i<32;i++)limit.push((await post('/v2/pair/start',{expected:'101',proof:hash(hex()),port:45678})).status);
 assert.ok(limit.includes(429),'pairing rate limiter must throttle excessive starts');
});

test('empty/missing/malformed allowlist fails closed for old sessions and in-flight pairings',async t=>{
 const {Miniflare}=createRequire(import.meta.url)(process.env.TT_QUEUE_MINIFLARE||'miniflare');
 const config=JSON.parse(await readFile(new URL('./wrangler.example.jsonc',import.meta.url),'utf8'));
 assert.equal(config.vars.PILOT_CHANNEL_IDS,'');
 const schema=await readFile(new URL('./migrations/0001_queue_v2.sql',import.meta.url),'utf8');
 for(const list of ['',undefined,'101,not-an-id']){
  let outbound=0;
  const bindings={QUEUE_ORIGIN:origin,TWITCH_IDENTITY_CLIENT_ID:aud,TWITCH_IDENTITY_CLIENT_SECRET:'FAKE-only-offline-secret'};
  if(list!==undefined)bindings.PILOT_CHANNEL_IDS=list;
  const mf=new Miniflare({modules:true,scriptPath:fileURLToPath(new URL('./worker.mjs',import.meta.url)),
    compatibilityDate:'2025-11-01',d1Databases:['DB'],bindings,
    ratelimits:{START_LIMIT:{namespace_id:'42003',simple:{limit:30,period:60}},API_LIMIT:{namespace_id:'42004',simple:{limit:200,period:60}}},
    outboundService:async()=>{outbound++;return new Response('Must not call upstream', {status:500});}});
  try{
   const db=await mf.getD1Database('DB');await db.exec(schema.split(';').map(x=>x.trim().replace(/\s+/g,' ')).filter(Boolean).join(';\n')+';');
   const call=(path,opt={})=>mf.dispatchFetch(origin+path,{redirect:'manual',...opt});
   const post=(path,b={},key)=>call(path,{method:'POST',headers:{'content-type':'application/json',...(key?{Authorization:'Bearer '+key}:{})},body:JSON.stringify(b)});
   const access=hex(),refresh=hex(),future=Date.now()+60000;
   await db.prepare("INSERT INTO tenants(channel_id,access_hash,refresh_hash,access_exp,refresh_exp) VALUES(?,?,?,?,?)").bind('101',hash(access),hash(refresh),future,future).run();
   assert.equal((await post('/v2/pair/start',{expected:'101',proof:hash(hex()),port:45678})).status,403);
   assert.equal((await post('/v2/session/refresh',{},refresh)).status,403);
   assert.equal((await post('/v2/snapshot',{version:2,seq:1,entries:[]},access)).status,403);
   const id=hex(),state=hex(),nonce=hex(),proof=hex(),grant=hex();
   await db.prepare("INSERT INTO pairings(id,state,nonce,proof,expected,expires,port,phase) VALUES(?,?,?,?,?,?,?,'started')").bind(id,state,nonce,hash(proof),'101',future,45678).run();
   assert.equal((await call('/v2/identity/callback?state='+state+'&code=test')).status,403);
   await db.prepare("UPDATE pairings SET phase='ready',channel_id='101',grant_hash=? WHERE id=?").bind(hash(grant),id).run();
   assert.equal((await post('/v2/pair/claim',{pair:id,verifier:proof,grant})).status,403);
   assert.equal((await call('/v2/queue',{headers:{'x-fossabot-customapitoken':hex()}})).status,403);
   assert.equal((await call('/v2/mine',{headers:{'x-fossabot-customapitoken':hex()}})).status,403);
   assert.equal(outbound,0);
   assert.equal((await post('/v2/session/revoke',{},refresh)).status,204);
   assert.equal((await db.prepare("SELECT COUNT(*) AS n FROM tenants").first()).n,0);
  }finally{await mf.dispose();}
 }
});
