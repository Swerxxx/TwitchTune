import { download, forwardDraft, handleUpdate, notifyDraft } from './bot.mjs';
import { DAY, MAX_SECONDS, all, eligibleRewards, now, one, run, settings } from './store.mjs';

const json = (body, status = 200) => Response.json(body, {
  status, headers: { 'cache-control': 'no-store' },
});
const idPattern = /^[a-f0-9]{32}$/;
const twitchPattern = /^[0-9]{1,25}$/;
const codePattern = /^TT-[A-F0-9]{8}$/;
const rewardPattern = /^[\w-]{1,100}$/;
const redemptionPattern = /^[\w-]{1,100}$/;

class RequestError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function requireValue(condition) {
  if (!condition) throw new RequestError(400, 'Некорректный запрос синхронизации.');
}

async function authorized(actual, expected) {
  if (!expected || !actual || actual.length > 300) return false;
  const encoder = new TextEncoder();
  const [a, b] = await Promise.all([actual, expected].map(value =>
    crypto.subtle.digest('SHA-256', encoder.encode(value))));
  return crypto.subtle.timingSafeEqual(a, b);
}

async function readBody(request, limit = 128 * 1024) {
  requireValue(request.headers.get('content-type')?.startsWith('application/json'));
  const reader = request.body?.getReader();
  requireValue(reader);
  const buffer = new Uint8Array(limit);
  let length = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    if (length + value.byteLength > limit) {
      await reader.cancel();
      throw new RequestError(413, 'Запрос слишком большой.');
    }
    buffer.set(value, length);
    length += value.byteLength;
  }
  try {
    const data = JSON.parse(new TextDecoder().decode(buffer.subarray(0, length)));
    if (data && typeof data === 'object' && !Array.isArray(data)) return data;
  } catch {
    // The client receives the same response for invalid JSON and unexpected types.
  }
  throw new RequestError(400, 'Некорректный JSON.');
}

async function sync(db, body) {
  const { client_id: clientId, owner, rewards, link_orders: linkOrders = false,
    bare_order_codes: bareOrderCodes = false } = body;
  requireValue(typeof clientId === 'string' && /^[a-z\d]{1,80}$/i.test(clientId));
  requireValue(owner === '' || (typeof owner === 'string' && twitchPattern.test(owner)));
  requireValue(typeof linkOrders === 'boolean');
  requireValue(typeof bareOrderCodes === 'boolean');
  requireValue(rewards === null || (Array.isArray(rewards) && rewards.length <= 100 && rewards.every(reward =>
    typeof reward?.id === 'string' && rewardPattern.test(reward.id) &&
    Number.isInteger(reward.limit) && reward.limit > 0 && reward.limit <= MAX_SECONDS &&
    typeof reward.title === 'string' && reward.title.length > 0 && reward.title.length <= 300)));
  requireValue(!rewards?.length || owner);
  const cfg = await settings(db);
  if (cfg?.owner && owner && cfg.owner !== owner) {
    throw new RequestError(409, 'Облачный бот уже привязан к другому каналу Twitch.');
  }
  const timestamp = now();
  await db.batch([
    db.prepare(`INSERT INTO bot_settings (id,client_id,owner,rewards,online_until,link_orders,bare_order_codes)
      VALUES (1, ?, ?, COALESCE(?, '[]'), ?, ?, ?)
      ON CONFLICT(id) DO UPDATE SET client_id=excluded.client_id,
        owner=CASE WHEN excluded.owner='' THEN owner ELSE excluded.owner END,
        rewards=COALESCE(?, rewards), online_until=excluded.online_until,
        link_orders=?, bare_order_codes=?
      WHERE owner='' OR excluded.owner='' OR owner=excluded.owner`)
      .bind(clientId, owner, rewards && JSON.stringify(rewards), rewards?.length ? timestamp + 30 : 0,
        linkOrders, bareOrderCodes, rewards && JSON.stringify(rewards), linkOrders, bareOrderCodes),
    db.prepare(`UPDATE mp3_drafts SET state='expired', lyrics=NULL, file_id='', track=''
      WHERE state IN ('staged','ready') AND created<=?`).bind(timestamp - DAY),
  ]);
  const [drafts, viewers] = await Promise.all([
    all(db, "SELECT id FROM mp3_drafts WHERE state='staged' ORDER BY created LIMIT 5"),
    all(db, `SELECT a.twitch, a.login FROM viewer_accounts a LEFT JOIN viewer_stats s USING(twitch)
      WHERE a.stats_requested>=? AND (s.updated IS NULL OR s.updated<=?)
      ORDER BY COALESCE(s.updated,0), a.twitch LIMIT 25`, timestamp - 120, timestamp - 20),
  ]);
  return { drafts, viewers, public_queue: true };
}

async function publishStats(db, { viewers }) {
  requireValue(Array.isArray(viewers) && viewers.length <= 25 && viewers.every(viewer => {
    const { twitch, queue, profile } = viewer ?? {};
    return typeof twitch === 'string' && twitchPattern.test(twitch) &&
      Array.isArray(queue?.positions) && queue.positions.length <= 100 &&
      queue.positions.every(value => Number.isInteger(value) && value >= 1 && value <= 100) &&
      Number.isInteger(queue.waiting) && queue.waiting >= 0 && queue.waiting <= 100 &&
      typeof queue.playing === 'boolean' && typeof queue.awaiting === 'boolean' &&
      Number.isInteger(profile?.total) && profile.total >= 0 &&
      Number.isInteger(profile.rated) && profile.rated >= 0 && profile.rated <= profile.total &&
      (profile.average === null || (Number.isFinite(profile.average) && profile.average >= 0 && profile.average <= 66));
  }));
  if (viewers.length) {
    await db.batch(viewers.map(({ twitch, queue, profile }) => db.prepare(
      `INSERT INTO viewer_stats (twitch, queue, profile, updated)
       SELECT twitch, ?, ?, ? FROM viewer_accounts WHERE twitch=?
       ON CONFLICT(twitch) DO UPDATE SET queue=excluded.queue,
         profile=excluded.profile, updated=excluded.updated`
    ).bind(JSON.stringify(queue), JSON.stringify(profile), now(), twitch)));
  }
  return {};
}

async function publishQueue(db, body) {
  const { total, entries } = body;
  requireValue(Number.isInteger(total) && total >= 0 && total <= 100000 &&
    Array.isArray(entries) && entries.length <= 100 && entries.every(entry => {
      if (typeof entry?.title !== 'string' || entry.title.length < 1 || entry.title.length > 80 ||
          typeof entry.private !== 'boolean' || !['mp3', 'link'].includes(entry.kind) ||
          typeof entry.url !== 'string' || entry.url.length > 500 ||
          (entry.nickname !== undefined && (typeof entry.nickname !== 'string' || entry.nickname.length > 25 ||
          (entry.nickname !== '' && !/^[a-z0-9_]{1,25}$/.test(entry.nickname))))) return false;
      if (entry.private) return entry.url === '';
      try {
        const url = new URL(entry.url);
        const host = url.hostname.toLowerCase();
        const normalizedHost = host.startsWith('www.') ? host.slice(4) : host;
        const hosts = new Set(['youtube.com','youtu.be','music.youtube.com','soundcloud.com','on.soundcloud.com',
          'm.soundcloud.com','music.yandex.ru','music.yandex.com','music.yandex.kz','music.yandex.by',
          'music.yandex.uz','open.spotify.com','vk.com','vk.ru','vkvideo.ru','music.vk.com','music.vk.ru']);
        const youtubeVideo = ['youtube.com','music.youtube.com'].includes(normalizedHost) && url.pathname === '/watch' &&
          /^\?v=[A-Za-z0-9_-]{11}$/.test(url.search) && !url.hash;
        const youtubeShort = normalizedHost === 'youtu.be' && /^\/[A-Za-z0-9_-]{11}$/.test(url.pathname) && !url.search && !url.hash;
        const safePath = (normalizedHost === 'soundcloud.com' && /^\/[A-Za-z0-9_-]+\/[A-Za-z0-9_-]+\/?$/.test(url.pathname)) ||
          (normalizedHost === 'open.spotify.com' && /^\/(?:intl-[a-z]+\/)?track\/[A-Za-z0-9]+\/?$/.test(url.pathname)) ||
          (/^music\.yandex\.(?:ru|com|kz|by|uz)$/.test(normalizedHost) && /^\/(?:album\/\d+\/)?track\/\d+\/?$/.test(url.pathname)) ||
          (['vk.com','vk.ru'].includes(normalizedHost) && /^\/audio-?\d+_\d+\/?$/.test(url.pathname));
        return url.protocol === 'https:' && !url.username && !url.password && !url.port &&
          (youtubeVideo || youtubeShort || (!url.search && !url.hash && safePath)) && hosts.has(normalizedHost) && entry.url === url.href;
      } catch { return false; }
    }));
  await run(db, `INSERT INTO public_queue (id,total,entries,updated) VALUES (1,?,?,?)
    ON CONFLICT(id) DO UPDATE SET total=excluded.total, entries=excluded.entries, updated=excluded.updated`,
    total, JSON.stringify(entries.map(({ title, url, private: isPrivate, kind, nickname }) =>
      ({ title, url, private: isPrivate, kind, nickname: nickname ?? '' }))), now());
  return {};
}

async function validateDraft(env, ctx, id, body) {
  const { duration, artist = '', track = '', error } = body;
  requireValue(typeof artist === 'string' && artist.length <= 300 && typeof track === 'string' && track.length <= 300);
  requireValue(error === undefined
    ? Number.isFinite(duration) && duration > 0 && duration <= MAX_SECONDS
    : typeof error === 'string' && error.length > 0 && error.length <= 300);
  const changed = await run(env.DB, `UPDATE mp3_drafts SET state=?, duration=?, artist=?, track=?,
    notice=?, lyrics=CASE WHEN ? IS NULL THEN lyrics ELSE NULL END,
    file_id=CASE WHEN ? IS NULL THEN file_id ELSE '' END
    WHERE id=? AND state='staged' AND created>?`,
  error ? 'failed' : 'ready', duration ?? null, artist, track,
  error ?? 'MP3 проверен. Открой /pending, чтобы продолжить.', error ?? null, error ?? null, id, now() - DAY);
  if (changed.meta.changes) {
    ctx.waitUntil(notifyDraft(env, id));
    if (!error) ctx.waitUntil(forwardDraft(env, id));
  }
  return {};
}

async function claim(db, { code, twitch, reward, redemption }) {
  requireValue(typeof code === 'string' && codePattern.test(code) &&
    typeof twitch === 'string' && twitchPattern.test(twitch) &&
    typeof reward === 'string' && rewardPattern.test(reward) &&
    typeof redemption === 'string' && redemptionPattern.test(redemption));
  const order = await one(db, 'SELECT * FROM mp3_drafts WHERE code=? AND twitch=?', code, twitch);
  if (!order) throw new RequestError(422, 'Код MP3 не найден у этого Twitch-аккаунта.');
  if (order.redemption === redemption && order.state === 'accepted') return { accepted: true };
  if (order.redemption === redemption && order.state === 'claimed') {
    return { order: orderDetails(order) };
  }
  if (order.created <= now() - DAY || order.state !== 'ready') {
    throw new RequestError(422, 'Код MP3 истёк, ещё не готов или уже использован.');
  }
  if (order.kind === 'link') {
    const cfg = await settings(db);
    if (!cfg?.link_orders) throw new RequestError(422, 'Обнови TwitchTune до версии с поддержкой ссылок и повтори награду.');
  } else if (order.lyrics === null) throw new RequestError(422, 'Сначала добавь текст или нажми «Текста нет» в боте.');
  const cfg = await settings(db);
  const suitable = order.kind === 'link'
    ? JSON.parse(cfg?.rewards ?? '[]')
    : eligibleRewards(JSON.parse(cfg?.rewards ?? '[]'), order.duration);
  const selected = suitable.find(item => item.id === reward);
  if (!selected) {
    throw new RequestError(422, suitable.length
      ? 'Нужна награда «' + suitable.map(item => item.title).join(' / ').slice(0, 250) + '».'
      : 'Нет подходящей награды.');
  }
  const changed = await run(db, `UPDATE OR IGNORE mp3_drafts SET state='claimed', redemption=?
    WHERE id=? AND state='ready' AND created>?`, redemption, order.id, now() - DAY);
  if (!changed.meta.changes) {
    const current = await one(db, 'SELECT state, redemption FROM mp3_drafts WHERE id=?', order.id);
    if (current?.redemption === redemption && current.state === 'accepted') return { accepted: true };
    if (current?.redemption !== redemption || current.state !== 'claimed') {
      throw new RequestError(422, 'Этот MP3 или эта награда уже обработаны.');
    }
  }
  return { order: orderDetails(order) };
}

function orderDetails({ id, code, twitch, title, artist, track, duration, lyrics, kind }) {
  return { id, code, twitch, title, artist, track, duration, lyrics, kind,
    url: kind === 'link' ? track : '' };
}

async function finish(env, ctx, id, { redemption, state, error = '' }) {
  requireValue(typeof redemption === 'string' && redemptionPattern.test(redemption) &&
    ['accepted', 'failed', 'cancelled'].includes(state) && typeof error === 'string' && error.length <= 300);
  const notice = state === 'accepted' ? 'Награда подтверждена. Трек добавлен в очередь TwitchTune.'
    : (error || 'Награда отменена. Пришли MP3 заново для новой заявки.');
  const result = await run(env.DB, `UPDATE mp3_drafts SET state=?, lyrics=NULL, file_id='', track='', notice=?
    WHERE id=? AND redemption=? AND state='claimed'`, state, notice, id, redemption);
  if (!result.meta.changes) {
    const order = await one(env.DB, 'SELECT state FROM mp3_drafts WHERE id=? AND redemption=?', id, redemption);
    if (order?.state !== state) throw new RequestError(409, 'Статус MP3 уже изменился.');
  }
  ctx.waitUntil(notifyDraft(env, id));
  return {};
}

async function desktop(request, env, ctx, path) {
  if (request.method === 'GET' && path === '/v1/connection') {
    await one(env.DB, 'SELECT count(*) FROM bot_settings');
    return json({ ok: true });
  }
  const file = /^\/v1\/drafts\/([a-f0-9]{32})\/file$/.exec(path);
  if (request.method === 'GET' && file) {
    if (!env.TELEGRAM_BOT_TOKEN) throw new RequestError(503, 'Токен облачного бота ещё не настроен.');
    const order = await one(env.DB, `SELECT file_id FROM mp3_drafts WHERE id=? AND kind IN ('audio','document')
      AND (state='claimed' OR (state='staged' AND created>?))`, file[1], now() - DAY);
    if (!order) throw new RequestError(404, 'MP3 больше не доступен.');
    return download(env, order.file_id);
  }
  if (request.method !== 'POST') return json({ message: 'Маршрут не найден.' }, 404);
  const body = await readBody(request);
  if (path === '/v1/sync') return json(await sync(env.DB, body));
  if (path === '/v1/stats') return json(await publishStats(env.DB, body));
  if (path === '/v1/queue') return json(await publishQueue(env.DB, body));
  if (path === '/v1/claim') return json(await claim(env.DB, body));
  const action = /^\/v1\/drafts\/([^/]+)\/(validate|finish)$/.exec(path);
  if (action && idPattern.test(action[1])) {
    return json(await (action[2] === 'validate'
      ? validateDraft(env, ctx, action[1], body) : finish(env, ctx, action[1], body)));
  }
  return json({ message: 'Маршрут не найден.' }, 404);
}

export default {
  async fetch(request, env, ctx) {
    const path = new URL(request.url).pathname;
    try {
      if (request.method === 'GET' && path === '/health') {
        await one(env.DB, 'SELECT count(*) FROM bot_settings');
        return json({ ok: true, telegram: Boolean(env.TELEGRAM_BOT_TOKEN && env.TELEGRAM_WEBHOOK_SECRET),
          desktop: Boolean(env.DESKTOP_SYNC_KEY) });
      }
      if (request.method === 'POST' && path === '/telegram/webhook') {
        if (!await authorized(request.headers.get('X-Telegram-Bot-Api-Secret-Token'), env.TELEGRAM_WEBHOOK_SECRET)) {
          return json({ message: 'Доступ запрещён.' }, 403);
        }
        const update = await readBody(request);
        requireValue(Number.isSafeInteger(update.update_id));
        if (!await one(env.DB, 'SELECT 1 FROM telegram_updates WHERE id=?', update.update_id)) {
          await handleUpdate(env, update);
          await run(env.DB, 'INSERT OR IGNORE INTO telegram_updates VALUES (?,?)', update.update_id, now());
        }
        return json({ ok: true });
      }
      if (path.startsWith('/v1/')) {
        const auth = request.headers.get('authorization') ?? '';
        if (!auth.startsWith('Bearer ') || !await authorized(auth.slice(7), env.DESKTOP_SYNC_KEY)) {
          return json({ message: 'Неверный ключ синхронизации.' }, 401);
        }
        return await desktop(request, env, ctx, path);
      }
      return json({ message: 'Маршрут не найден.' }, 404);
    } catch (error) {
      if (error instanceof RequestError) return json({ message: error.message }, error.status);
      return json({ message: 'Облачный бот временно недоступен.' }, 503);
    }
  },

  async scheduled(_event, env) {
    const timestamp = now();
    await env.DB.batch([
      env.DB.prepare('DELETE FROM viewer_sessions WHERE expires<=?').bind(timestamp),
      env.DB.prepare('DELETE FROM unlink_confirmations WHERE expires<=?').bind(timestamp),
      env.DB.prepare('DELETE FROM telegram_updates WHERE received<=?').bind(timestamp - 2 * DAY),
      env.DB.prepare(`UPDATE mp3_drafts SET state='expired', lyrics=NULL, file_id='', track='', notice=NULL
        WHERE (state IN ('staged','ready') AND created<=?) OR (state='claimed' AND created<=?)`)
        .bind(timestamp - DAY, timestamp - 7 * DAY),
      env.DB.prepare(`DELETE FROM mp3_drafts WHERE state NOT IN ('staged','ready','claimed')
        AND created<=?`).bind(timestamp - 14 * DAY),
    ]);
    if (env.TELEGRAM_BOT_TOKEN) {
      const drafts = await all(env.DB, 'SELECT id FROM mp3_drafts WHERE notice IS NOT NULL LIMIT 20');
      for (const { id } of drafts) await notifyDraft(env, id);
    }
  },
};
