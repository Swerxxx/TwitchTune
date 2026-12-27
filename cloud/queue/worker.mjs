// One Worker + D1 per broadcaster. No external fetches, no Twitch/Telegram token.
const MAX_BODY = 96 * 1024, STALE_MS = 5 * 60_000;
const LOGIN = /^[a-z0-9_]{1,25}$/;
const reply = (s, status=200) => new Response(s, {status, headers: {
  'Content-Type': 'text/plain; charset=utf-8','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'
}});
const stale = 'Очередь сейчас недоступна: TwitchTune ещё не подключён или давно не обновлялся.';
const clip = (s, n) => {
  if (s.length <= n) return s;
  return s.slice(0, n-1).replace(/[\uD800-\uDBFF]$/,'').trimEnd()+'…';
};
function cleanTitle(s) {
  if (/[:](?:\/\/)|www\.|[/\\@]|\$\(|\b[\w.-]+\.(?:com|ru|net|org|io|gg|be)\b/i.test(s)) return 'Трек без названия';
  return clip(s.replace(/[\p{C}\p{Z}\s]+/gu,' ').replace(/[|]/g,'·').trim(),100) || 'Трек без названия';
}
async function body(req) {
  if (Number(req.headers.get('content-length')) > MAX_BODY) throw Error();
  const r = req.body?.getReader();
  if (!r) throw Error();
  const chunks = []; let size=0;
  try {
    for (;;) {
      const {done,value}=await r.read(); if(done) break;
      size+=value.length;
      if(size>MAX_BODY){await r.cancel();throw Error();}
      chunks.push(value);
    }
  } finally {r.releaseLock();}
  const out=new Uint8Array(size); let off=0;
  for(const a of chunks){out.set(a,off);off+=a.byteLength;}
  return JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(out));
}
const isObject = x => x !== null && typeof x === 'object' && !Array.isArray(x);
const exact = (x, fields) => isObject(x) && Object.keys(x).sort().join(',') === fields;
function normalize(s, now) {
  if(!exact(s,'entries,sent,version') || s.version!==1 || !Number.isSafeInteger(s.sent) ||
      s.sent > now+30_000 || s.sent < now-120_000 || !Array.isArray(s.entries) || s.entries.length>100) throw Error();
  return s.entries.map(x=>{
    if(!exact(x,'login,state,title') || typeof x.title!=='string' || Array.from(x.title).length>100 ||
        typeof x.login!=='string' || (x.login!==''&&!LOGIN.test(x.login)) ||
        !['playing','rating','waiting'].includes(x.state)) throw Error();
    return {title:cleanTitle(x.title),login:x.login,state:x.state};
  });
}
export default { async fetch(req, env) {
  const u=new URL(req.url), p=u.pathname;
  try {
    if(p==='/snapshot') {
      if(req.method!=='POST') return reply('Method not allowed',405);
      const key=env.PUBLISH_TOKEN;
      if(typeof key!=='string'||!/^[A-Za-z0-9_-]{32,128}$/.test(key)) return reply('Sync disabled',503);
      const a=new TextEncoder().encode(req.headers.get('authorization')||'');
      const b=new TextEncoder().encode('Bearer '+key);
      if(a.byteLength!==b.byteLength || !crypto.subtle.timingSafeEqual(a,b)) return reply('Unauthorized',401);
      if((req.headers.get('content-type')||'').split(';')[0].trim().toLowerCase()!=='application/json') return reply('JSON required',415);
      let s,entries; const now=Date.now();
      try{s=await body(req); entries=normalize(s,now);}catch{return reply('Invalid snapshot',400);}
      await env.DB.prepare('INSERT INTO chat_queue(id,sent,refreshed,entries) VALUES(1,?,?,?) ON CONFLICT(id) DO UPDATE SET sent=excluded.sent,refreshed=excluded.refreshed,entries=excluded.entries WHERE excluded.sent >= chat_queue.sent')
        .bind(s.sent,now,JSON.stringify(entries)).run();
      return reply(null,204);
    }
    if(!['/queue','/mine'].includes(p))return reply('Not found',404);
    if(req.method!=='GET')return reply('Method not allowed',405);
    const login=(req.headers.get('x-fossabot-message-userlogin')||u.searchParams.get('login')||'').toLowerCase();
    if(p==='/mine'&&!LOGIN.test(login))return reply('Не указан Twitch-логин зрителя.',400);
    const row=await env.DB.prepare('SELECT refreshed,entries FROM chat_queue WHERE id=1').first();
    if(!row || Date.now()-row.refreshed>STALE_MS)return reply(stale);
    const all=JSON.parse(row.entries), waiting=all.filter(x=>x.state==='waiting');
    if(p==='/queue'){
      if(!waiting.length)return reply('В очереди пока нет следующих треков.');
      const next=waiting.slice(0,10), labels=next.map((_,i)=>(i+1)+'. ');
      const prefix='Дальше: ', tail=waiting.length>10?' | ещё '+(waiting.length-10):'';
      const budget=Math.floor((460-prefix.length-tail.length-labels.join('').length-3*(next.length-1))/next.length);
      return reply(prefix+next.map((x,i)=>labels[i]+clip(x.title,budget)).join(' | ')+tail);
    }
    const mine=all.filter(x=>x.login===login);
    if(!mine.length)return reply('@'+login+', заявок с твоего Twitch-аккаунта в очереди нет.');
    const pos=waiting.flatMap((x,i)=>x.login===login?[i+1]:[]);
    const parts=[];
    if(mine.some(x=>x.state==='playing'))parts.push('твой трек сейчас играет');
    if(mine.some(x=>x.state==='rating'))parts.push('твой трек ждёт оценки');
    if(pos.length)parts.push('места в очереди: '+pos.join(', '));
    return reply('@'+login+', '+parts.join('; ')+'.');
  }catch{return reply('Очередь временно недоступна.',503);}
}};
