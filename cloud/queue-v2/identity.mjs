const OAUTH='https://id.twitch.tv/oauth2';
const FOSS='https://api.fossabot.com/v2/customapi';
export const USER_ID=/^[1-9]\d{0,19}$/;
export const HEX=/^[a-f0-9]{64}$/;
export const loginRE=/^[a-z0-9_]{1,25}$/;
const encoder=new TextEncoder();
const decoder=new TextDecoder('utf-8',{fatal:true});
const b64=/^[A-Za-z0-9_-]+$/;
const bytes=s=>Uint8Array.from(atob(s.replace(/-/g,'+').replace(/_/g,'/')),c=>c.charCodeAt(0));
export const hash=async s=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',encoder.encode(s))),x=>x.toString(16).padStart(2,'0')).join('');
export const nonce=()=>Array.from(crypto.getRandomValues(new Uint8Array(32)),x=>x.toString(16).padStart(2,'0')).join('');
const obj=x=>x!==null&&typeof x==='object'&&!Array.isArray(x);
const safeId=x=>typeof x==='string'&&USER_ID.test(x);
// workerd supports manual redirects; every response must pass .ok before use.
const noRedirect=()=>({redirect:'manual',signal:AbortSignal.timeout(8000)});
export function authUrl(env,state,n) {
 const u=new URL(OAUTH+'/authorize');
 u.search=new URLSearchParams({client_id:env.TWITCH_IDENTITY_CLIENT_ID,redirect_uri:env.QUEUE_ORIGIN+'/v2/identity/callback',
  response_type:'code',scope:'openid',state,nonce:n}).toString();
 return u.href;
}
// Diagnostic stage labels are deliberately fixed strings; no input or provider body is echoed.
export async function verifyIdToken(jwt, expectedNonce, clientId, jwks, now=Date.now()/1000){
 if(typeof jwt!=='string'||jwt.length>8192)throw Error('OIDC_ID_TOKEN');
 const parts=jwt.split('.');
 if(parts.length!==3||!parts.every(x=>b64.test(x)))throw Error('OIDC_FORMAT');
 const [header,payload,sig]=parts;
 let h,p;
 try{h=JSON.parse(decoder.decode(bytes(header)));p=JSON.parse(decoder.decode(bytes(payload)));}
 catch{throw Error('OIDC_FORMAT');}
 if(!obj(h)||!obj(p)||h.alg!=='RS256'||typeof h.kid!=='string'||h.kid.length>128||h.crit!==undefined)throw Error('OIDC_HEADER');
 if(!Array.isArray(jwks?.keys))throw Error('OIDC_JWKS_FORMAT');
 const matching=jwks.keys.filter(k=>obj(k)&&k.kid===h.kid&&k.kty==='RSA'&&(k.alg===undefined||k.alg==='RS256')&&(k.use===undefined||k.use==='sig'));
 if(matching.length!==1)throw Error('OIDC_JWKS_KID');
 let key;
 try{key=await crypto.subtle.importKey('jwk',matching[0],{name:'RSASSA-PKCS1-v1_5',hash:'SHA-256'},false,['verify']);}
 catch{throw Error('OIDC_JWKS_IMPORT');}
 let verified=false;
 try{verified=await crypto.subtle.verify('RSASSA-PKCS1-v1_5',key,bytes(sig),encoder.encode(header+'.'+payload));}
 catch{throw Error('OIDC_SIGNATURE');}
 if(!verified)throw Error('OIDC_SIGNATURE');
 if(p.iss!==OAUTH)throw Error('OIDC_ISS');
 if(!(p.aud===clientId||Array.isArray(p.aud)&&p.aud.length===1&&p.aud[0]===clientId)||(p.azp!==undefined&&p.azp!==clientId))throw Error('OIDC_AUD');
 if(p.nonce===undefined)throw Error('OIDC_NONCE_MISSING');
 if(p.nonce!==expectedNonce)throw Error('OIDC_NONCE_MISMATCH');
 if(!safeId(p.sub))throw Error('OIDC_SUB');
 if(!Number.isSafeInteger(p.exp)||p.exp<=now)throw Error('OIDC_EXP');
 if(!Number.isSafeInteger(p.iat)||p.iat>now+60||p.iat<now-900)throw Error('OIDC_IAT');
 if(p.nbf!==undefined&&(!Number.isSafeInteger(p.nbf)||p.nbf>now+60))throw Error('OIDC_NBF');
 return p.sub;
}
// Classify a provider 403 with a bounded read. The body and headers never leave this function.
export async function classifyToken403(response){
 if(response.headers.get('cf-mitigated')?.toLowerCase()==='challenge')return 'CF_CHALLENGE';
 const contentType=(response.headers.get('content-type')||'').toLowerCase();
 const reader=response.body?.getReader();
 const out=new Uint8Array(4096);let size=0;
 if(reader){
  try{
   while(size<out.length){const {done,value}=await reader.read();if(done)break;
    const take=Math.min(value.byteLength,out.length-size);out.set(value.subarray(0,take),size);size+=take;}
  }catch{return 'UNREADABLE';}
  finally{try{await reader.cancel();}catch{}reader.releaseLock();}
 }
 const sample=new TextDecoder().decode(out.subarray(0,size)).trim();
 if(contentType.includes('json')||sample.startsWith('{')){
  let obj;
  try{obj=JSON.parse(sample);}catch{return 'JSON_OTHER';}
  const msg=[obj?.error,obj?.error_description,obj?.message].filter(x=>typeof x==='string').join(' ').toLowerCase();
  if(/redirect[_ -]?uri|redirect url/.test(msg))return 'REDIRECT';
  if(/invalid[_ -]?client|unauthorized[_ -]?client|client[_ -]?secret|client[_ -]?credentials/.test(msg))return 'CLIENT';
  if(/invalid[_ -]?scope|scope.*(?:invalid|not allowed|denied)/.test(msg))return 'SCOPE';
  if(/invalid[_ -]?grant|authorization[_ -]?code|expired[_ -]?code/.test(msg))return 'CODE_OR_GRANT';
  if(/access[_ -]?denied|forbidden|request blocked|not permitted|policy/.test(msg))return 'POLICY_JSON';
  return 'JSON_OTHER';
 }
 if(/cloudflare|cf-ray|error\s+10(?:10|20)/i.test(sample))return 'CF_PAGE';
 if(contentType.includes('html')||/<(?:html|!doctype)/i.test(sample))return 'HTML';
 if(response.headers.has('cf-ray'))return 'CF_HEADER';
 return 'PLAIN';
}
export async function exchangeIdentity(env, code, row) {
 if(!code)throw Error('OIDC_CODE_MISSING');
 if(!/^[A-Za-z0-9._~-]{1,2048}$/.test(code)) throw Error('OIDC_CODE_FORMAT');
 let r;
 try{r=await fetch(OAUTH+'/token',{method:'POST',...noRedirect(),headers:{'content-type':'application/x-www-form-urlencoded'},body:new URLSearchParams({
  client_id:env.TWITCH_IDENTITY_CLIENT_ID,client_secret:env.TWITCH_IDENTITY_CLIENT_SECRET,
  grant_type:'authorization_code',code,redirect_uri:env.QUEUE_ORIGIN+'/v2/identity/callback'
 })});}catch{throw Error('OIDC_TOKEN_NETWORK');}
 if(!r.ok){const suffix=r.status===403?'_'+await classifyToken403(r):'';throw Error('OIDC_TOKEN_HTTP_'+r.status+suffix);}
 let token;
 try{token=await r.json();}catch{throw Error('OIDC_TOKEN_FORMAT');}
 if(!obj(token))throw Error('OIDC_TOKEN_FORMAT');
 // This exchange is ONLY for the separately registered openid identity client.
 // No access/refresh token from Twitch is stored, returned or logged.
 if(token.scope!==undefined&&(!Array.isArray(token.scope)||token.scope.some(s=>s!=='openid')))throw Error('OIDC_SCOPE');
 let k;
 try{k=await fetch(OAUTH+'/keys',noRedirect());}catch{throw Error('OIDC_JWKS_NETWORK');}
 if(!k.ok)throw Error('OIDC_JWKS_HTTP_'+k.status);
 let jwks;
 try{jwks=await k.json();}catch{throw Error('OIDC_JWKS_FORMAT');}
 return await verifyIdToken(token.id_token,row.nonce,env.TWITCH_IDENTITY_CLIENT_ID,jwks);
}
export async function fossilIdentity(req,mine){
 const t=req.headers.get('x-fossabot-customapitoken')||'';
 if(!/^[A-Za-z0-9_.~-]{8,512}$/.test(t))throw Error('bot');
 const path=encodeURIComponent(t);
 const v=await fetch(FOSS+'/validate/'+path,noRedirect());
 if(!v.ok)throw Error('bot');
 const d=await v.json();
 // Never follow an externally supplied context URL; construct exact official endpoint.
 if(d.context_url!==FOSS+'/context/'+path)throw Error('bot');
 const c=await fetch(FOSS+'/context/'+path,noRedirect());
 if(!c.ok)throw Error('bot');
 const ctx=await c.json(),channel=ctx.channel, msg=ctx.message;
 if(channel?.provider!=='twitch'||!safeId(channel.provider_id))throw Error('bot');
 const h=req.headers.get('x-fossabot-channelproviderid');
 if(h!==null&&h!==channel.provider_id)throw Error('bot');
 if(req.headers.get('x-fossabot-channelprovider')&&req.headers.get('x-fossabot-channelprovider')!=='twitch')throw Error('bot');
 if(!mine)return {channel:channel.provider_id};
 const user=msg?.user;
 if(msg?.provider!=='twitch'||!safeId(user?.provider_id)||typeof user.login!=='string'||!loginRE.test(user.login.toLowerCase()))throw Error('bot');
 const sender=req.headers.get('x-fossabot-message-userproviderid'), senderLogin=req.headers.get('x-fossabot-message-userlogin');
 if(sender!==null&&sender!==user.provider_id||senderLogin!==null&&senderLogin.toLowerCase()!==user.login.toLowerCase())throw Error('bot');
 return {channel:channel.provider_id,viewer:user.provider_id,login:user.login.toLowerCase()};
}
