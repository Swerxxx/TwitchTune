import {authUrl,exchangeIdentity,fossilIdentity,hash,nonce,HEX,USER_ID} from './identity.mjs';
const ttl=10*60_000, lease=30*24*60*60_000, stale=5*60_000;
const headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer'};
const reply=(body,status=200)=>new Response(body,{status,headers:{...headers,'Content-Type':'text/plain; charset=utf-8'}});
const data=(v,status=200)=>new Response(JSON.stringify(v),{status,headers:{...headers,'Content-Type':'application/json; charset=utf-8'}});
const exact=(x,keys)=>x&&typeof x==='object'&&!Array.isArray(x)&&Object.keys(x).sort().join(',')===keys;
const clipped=(s,n)=>s.length<=n?s:s.slice(0,n-1).replace(/[\uD800-\uDBFF]$/,'').trimEnd()+'…';
const secret=(req)=>{const a=req.headers.get('authorization')||''; return a.startsWith('Bearer ')&&HEX.test(a.slice(7))?a.slice(7):null;};
const condition=(x)=>x?.meta?.changes===1;
// Explicit pilot gate. An empty, missing or malformed list denies every identity.
// These values are Twitch user IDs, not Cloudflare rate-limit namespace IDs.
function pilotIds(env){
 if(typeof env.PILOT_CHANNEL_IDS!=='string')return [];
 const ids=env.PILOT_CHANNEL_IDS.split(',').map(x=>x.trim());
 return ids.length<=10&&ids.every(x=>USER_ID.test(x))?ids:[];
}
const pilotAllowed=(env,channel)=>typeof channel==='string'&&pilotIds(env).includes(channel);
async function body(req,limit=96*1024){
 if((req.headers.get('content-type')||'').split(';')[0]!=='application/json'||Number(req.headers.get('content-length'))>limit)throw Error('body');
 const r=req.body?.getReader();if(!r)throw Error('body');let size=0,parts=[];
 try{for(;;){const {done,value}=await r.read();if(done)break;size+=value.length;
 if(size>limit){await r.cancel();throw Error('body');}parts.push(value);}}finally{r.releaseLock();}
 const arr=new Uint8Array(size);let offset=0;for(const p of parts){arr.set(p,offset);offset+=p.length;}
 return JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(arr));
}
function clean(s){
 let t=s.replace(/[\p{C}\p{Z}\s]+/gu,' ').replace(/[|]/g,'·').trim();
 if(/:\/\/|www\.|[/\\@]|\$\(|\b[\w.-]+\.(?:com|ru|net|org|io|gg|be)\b/i.test(t))t='';
 return clipped(t,100)||'Трек без названия';
}
function entries(v){
 if(!Array.isArray(v)||v.length>100)throw Error('payload');
 return v.map(e=>{
 if(!exact(e,'state,title,viewer')||typeof e.title!=='string'||Array.from(e.title).length>100||
 typeof e.viewer!=='string'||e.viewer!==''&&!USER_ID.test(e.viewer)||!['waiting','playing','rating'].includes(e.state))throw Error('payload');
 return {title:clean(e.title),viewer:e.viewer,state:e.state};
 });
}
async function allow(req,env,kind){
 const binding=kind==='start'?env.START_LIMIT:env.API_LIMIT;
 if(!binding)return false;
 const ip=req.headers.get('cf-connecting-ip')||'unknown';
 return (await binding.limit({key:kind+':'+ip})).success;
}
const unavailable='Очередь сейчас недоступна: TwitchTune не подключён или давно не обновлялся.';
async function pairStart(req,env,now){
 if(!env.TWITCH_IDENTITY_CLIENT_ID||!env.TWITCH_IDENTITY_CLIENT_SECRET||!env.QUEUE_ORIGIN)return reply('Вход пока не настроен',503);
 if(!await allow(req,env,'start'))return reply('Повтори позже',429);
 let p;try{p=await body(req,2048);}catch{return reply('Invalid pairing',400);}
 if(!exact(p,'expected,port,proof')||typeof p.expected!=='string'||!USER_ID.test(p.expected)||typeof p.proof!=='string'||!HEX.test(p.proof)||!Number.isInteger(p.port)||p.port<1024||p.port>65535)return reply('Invalid pairing',400);
 if(!pilotAllowed(env,p.expected))return reply('Pilot channel not enabled',403);
 const id=nonce(),state=nonce(),n=nonce();
 await env.DB.prepare("INSERT INTO pairings(id,state,nonce,proof,expected,expires,port,phase) VALUES(?,?,?,?,?,?,?,'started')").bind(id,state,n,p.proof,p.expected,now+ttl,p.port).run();
 return data({pair:id,auth_url:authUrl(env,state,n),expires:now+ttl});
}
async function callback(req,env,now){
 if(!await allow(req,env,'callback'))return reply('Повтори позже',429);
 const q=new URL(req.url).searchParams,state=q.get('state')||'',code=q.get('code')||'';
 if(!HEX.test(state))return reply('Неверная или устаревшая попытка входа',400);
 // Claim the CSRF state once before any external request; callback replay fails closed.
 const row=await env.DB.prepare("UPDATE pairings SET phase='checking' WHERE state=? AND phase='started' AND expires>? RETURNING id,nonce,expected,port").bind(state,now).first();
 if(!row)return reply('Неверная или устаревшая попытка входа',400);
 if(!pilotAllowed(env,row.expected)){
  await env.DB.prepare("UPDATE pairings SET phase='failed' WHERE id=?").bind(row.id).run();
  return reply('Pilot channel not enabled',403);
 }
 try{
 const channel=await exchangeIdentity(env,code,row);
 // Client's expected id is only a comparison; signed Twitch subject is authoritative.
 if(channel!==row.expected||!pilotAllowed(env,channel))throw Error('OIDC_ACCOUNT_MISMATCH');
 const grant=nonce(), grantHash=await hash(grant);
 const updated=await env.DB.prepare("UPDATE pairings SET phase='ready',channel_id=?,grant_hash=? WHERE id=? AND phase='checking' AND expires>?").bind(channel,grantHash,row.id,Date.now()).run();
 if(!condition(updated))throw Error('OIDC_PAIR_EXPIRED');
 // Proof is in the app; the browser receives an independent one-time grant on its own loopback.
 return new Response(null,{status:303,headers:{...headers,Location:'http://127.0.0.1:'+row.port+'/queue-auth?pair='+row.id+'&grant='+grant}});
 }catch(err){
 await env.DB.prepare("UPDATE pairings SET phase='failed' WHERE id=?").bind(row.id).run();
 // Closed pilot only: strictly whitelisted stage labels, never raw exception/provider data.
 const code=typeof err?.message==='string' && /^OIDC_(?:ID_TOKEN|FORMAT|HEADER|JWKS_FORMAT|JWKS_KID|JWKS_IMPORT|SIGNATURE|ISS|AUD|NONCE_MISSING|NONCE_MISMATCH|SUB|EXP|IAT|NBF|CODE_MISSING|CODE_FORMAT|TOKEN_FORMAT|TOKEN_NETWORK|SCOPE|JWKS_NETWORK|ACCOUNT_MISMATCH|PAIR_EXPIRED|TOKEN_HTTP_[1-5][0-9]{2}|TOKEN_HTTP_403_(?:CF_CHALLENGE|CF_PAGE|CF_HEADER|CLIENT|REDIRECT|CODE_OR_GRANT|SCOPE|POLICY_JSON|JSON_OTHER|HTML|PLAIN|UNREADABLE)|JWKS_HTTP_[1-5][0-9]{2})$/.test(err.message) ? err.message : 'OIDC_INTERNAL';
 return reply('Вход не подтверждён: '+code,401);
 }
}
async function issue(env,channel,now){
 const access=nonce(),refresh=nonce(),a=await hash(access),r=await hash(refresh);
 await env.DB.prepare("INSERT INTO tenants(channel_id,access_hash,refresh_hash,access_exp,refresh_exp) VALUES(?,?,?,?,?) ON CONFLICT(channel_id) DO UPDATE SET access_hash=excluded.access_hash,refresh_hash=excluded.refresh_hash,access_exp=excluded.access_exp,refresh_exp=excluded.refresh_exp,seq=0,last_write=0,refreshed=0,entries='[]'").bind(channel,a,r,now+ttl,now+lease).run();
 return {channel_id:channel,access,refresh,access_expires:now+ttl,refresh_expires:now+lease};
}
async function pairPoll(req,env,now){
 if(!await allow(req,env,'poll'))return reply('Повтори позже',429);
 let p;try{p=await body(req,2048);}catch{return reply('Invalid pairing',400);}
 if(!exact(p,'grant,pair,verifier')||typeof p.pair!=='string'||!HEX.test(p.pair)||typeof p.verifier!=='string'||!HEX.test(p.verifier)||typeof p.grant!=='string'||!HEX.test(p.grant))return reply('Invalid pairing',400);
 const proof=await hash(p.verifier), grantHash=await hash(p.grant);
 // Both independent factors are required; a link delivered to another browser cannot be claimed remotely.
 const cla=await env.DB.prepare("DELETE FROM pairings WHERE id=? AND proof=? AND grant_hash=? AND expires>? AND phase='ready' RETURNING channel_id").bind(p.pair,proof,grantHash,now).first();
 if(!cla)return reply('Invalid, expired or already claimed pairing',401);
 if(!pilotAllowed(env,cla.channel_id))return reply('Pilot channel not enabled',403);
 return data(await issue(env,cla.channel_id,now));
}
async function refresh(req,env,now){
 if(!await allow(req,env,'renew'))return reply('Повтори позже',429);
 const s=secret(req);if(!s)return reply('Unauthorized',401);
 const access=nonce(),refresh=nonce(),a=await hash(access),r=await hash(refresh),old=await hash(s);
 const oldSession=await env.DB.prepare('SELECT channel_id FROM tenants WHERE refresh_hash=? AND refresh_exp>?').bind(old,now).first();
 if(!oldSession)return reply('Unauthorized',401);
 if(!pilotAllowed(env,oldSession.channel_id))return reply('Pilot channel not enabled',403);
 const row=await env.DB.prepare("UPDATE tenants SET access_hash=?,refresh_hash=?,access_exp=MIN(?,refresh_exp),seq=0,last_write=0 WHERE refresh_hash=? AND refresh_exp>? RETURNING channel_id,access_exp,refresh_exp").bind(a,r,now+ttl,old,now).first();
 if(!row)return reply('Unauthorized',401);
 return data({channel_id:row.channel_id,access,refresh,access_expires:row.access_exp,refresh_expires:row.refresh_exp});
}
async function revoke(req,env,now){
 const s=secret(req);if(!s)return reply('Unauthorized',401);
 const h=await hash(s);
 const r=await env.DB.prepare("DELETE FROM tenants WHERE (refresh_hash=? AND refresh_exp>?) OR (access_hash=? AND access_exp>?)").bind(h,now,h,now).run();
 return condition(r)?reply(null,204):reply('Unauthorized',401);
}
async function snapshot(req,env,now){
 const s=secret(req);if(!s)return reply('Unauthorized',401);
 const h=await hash(s);
 // Check auth before allocating or parsing attacker-controlled payload.
 const a=await env.DB.prepare('SELECT channel_id,seq,last_write FROM tenants WHERE access_hash=? AND access_exp>? AND refresh_exp>?').bind(h,now,now).first();
 if(!a)return reply('Unauthorized',401);
 if(!pilotAllowed(env,a.channel_id))return reply('Pilot channel not enabled',403);
 let p,e;try{p=await body(req);if(!exact(p,'entries,seq,version')||p.version!==2||!Number.isSafeInteger(p.seq)||p.seq<1)throw Error();e=entries(p.entries);}
 catch{return reply('Invalid snapshot',400);}
 if(p.seq<=a.seq)return reply('Stale snapshot',409);
 if(a.last_write>now-1000)return reply('Too frequent',429);
 const r=await env.DB.prepare("UPDATE tenants SET seq=?,refreshed=?,last_write=?,entries=? WHERE access_hash=? AND access_exp>? AND refresh_exp>? AND seq<? AND last_write<=?").bind(p.seq,now,now,JSON.stringify(e),h,now,now,p.seq,now-1000).run();
 return condition(r)?reply(null,204):reply('Stale or superseded snapshot',409);
}
async function read(req,env,now,mine){
 if(!pilotIds(env).length)return reply(unavailable,403);
 if(!await allow(req,env,'bot'))return reply('Очередь временно недоступна. Повтори позже.',429);
 let v;try{v=await fossilIdentity(req,mine);}catch{return reply('Не удалось подтвердить запрос Fossabot.',403);}
 if(!pilotAllowed(env,v.channel))return reply(unavailable,403);
 const row=await env.DB.prepare('SELECT refreshed,entries FROM tenants WHERE channel_id=? AND refresh_exp>?').bind(v.channel,now).first();
 if(!row||row.refreshed<=now-stale)return reply(unavailable);
 const all=JSON.parse(row.entries),waiting=all.filter(x=>x.state==='waiting');
 if(mine){
 const own=all.filter(x=>x.viewer===v.viewer), positions=waiting.flatMap((x,i)=>x.viewer===v.viewer?[i+1]:[]);
 if(!own.length)return reply('@'+v.login+', заявок в очереди нет.');
 const parts=[];if(own.some(x=>x.state==='playing'))parts.push('твой трек сейчас играет');if(own.some(x=>x.state==='rating'))parts.push('твой трек ждёт оценки');if(positions.length)parts.push('места в очереди: '+positions.join(', '));
 return reply('@'+v.login+', '+parts.join('; ')+'.');
 }
 if(!waiting.length)return reply('В очереди пока нет следующих треков.');
 const top=waiting.slice(0,10), labels=top.map((_,i)=>(i+1)+'. '),prefix='Дальше: ',tail=waiting.length>10?' | ещё '+(waiting.length-10):'';
 const budget=Math.floor((460-prefix.length-tail.length-labels.join('').length-3*(top.length-1))/top.length);
 return reply(prefix+top.map((x,i)=>labels[i]+clipped(x.title,budget)).join(' | ')+tail);
}
export default {async fetch(req,env){
 const p=new URL(req.url).pathname,now=Date.now(),method=req.method;
 try{
 if(p==='/v2/identity/callback'&&method==='GET')return await callback(req,env,now);
 if((p==='/v2/queue'||p==='/v2/mine')&&method==='GET')return await read(req,env,now,p==='/v2/mine');
 if(method==='POST'){
 if(p==='/v2/pair/start')return await pairStart(req,env,now);
 if(p==='/v2/pair/claim')return await pairPoll(req,env,now);
 if(p==='/v2/session/refresh')return await refresh(req,env,now);
 if(p==='/v2/session/revoke'){if(!await allow(req,env,'revoke'))return reply('Повтори позже',429);return await revoke(req,env,now);}
 if(p==='/v2/snapshot'){if(!await allow(req,env,'snapshot'))return reply('Повтори позже',429);return await snapshot(req,env,now);}
 }
 return reply('Not found',404);
 }catch{return reply('Сервис временно недоступен.',503);}
 },async scheduled(_event,env){const now=Date.now();await env.DB.batch([
 env.DB.prepare('DELETE FROM pairings WHERE expires<=?').bind(now),
 env.DB.prepare('DELETE FROM tenants WHERE refresh_exp<=?').bind(now),
 env.DB.prepare("UPDATE tenants SET entries='[]',refreshed=0 WHERE refreshed>0 AND refreshed<=?").bind(now-stale)
 ]);}};
