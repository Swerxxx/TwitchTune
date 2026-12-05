import { DAY, MAX_BYTES, eligibleRewards, now, one, run, settings } from './store.mjs';

const menu = [{ text: 'Главное меню', callback_data: 'menu' }];
const queueButton = [{ text: 'Вся очередь', callback_data: 'queue' }];
const noLyrics = order => [{ text: 'Текста нет', callback_data: 'skip:' + order.code }];
const linkPattern = /^https:\/\/(?:www\.)?(?:youtube\.com|music\.youtube\.com|youtu\.be|soundcloud\.com|m\.soundcloud\.com|on\.soundcloud\.com|music\.yandex\.(?:ru|com|kz|by|uz)|open\.spotify\.com|vk\.com|vk\.ru|vkvideo\.ru|music\.vk\.(?:com|ru))\//i;
function validTrackUrl(value) {
  try {
    const url = new URL(value);
    const host = url.hostname.toLowerCase().replace(/^www\./, '');
    if (url.protocol !== 'https:' || url.username || url.password || url.port || url.hash) return false;
    if (['youtube.com', 'music.youtube.com'].includes(host)) {
      if (url.pathname === '/watch') return /^[A-Za-z0-9_-]{11}$/.test(url.searchParams.get('v') ?? '');
      return /^\/(?:shorts|live)\/[A-Za-z0-9_-]{11}\/?$/.test(url.pathname) && !url.search;
    }
    if (host === 'youtu.be') return /^\/[A-Za-z0-9_-]{11}\/?$/.test(url.pathname) &&
      [...url.searchParams.keys()].every(key => key === 'si');
    if (host === 'open.spotify.com') return /^\/(?:intl-[a-z]+\/)?track\/[A-Za-z0-9]+\/?$/.test(url.pathname);
    if (/^music\.yandex\.(?:ru|com|kz|by|uz)$/.test(host)) return /^\/(?:album\/\d+\/)?track\/\d+\/?$/.test(url.pathname);
    if (['soundcloud.com','m.soundcloud.com'].includes(host)) return /^\/[A-Za-z0-9_-]+\/[A-Za-z0-9_-]+\/?$/.test(url.pathname) && !url.search;
    if (host === 'on.soundcloud.com') return /^\/[A-Za-z0-9]+\/?$/.test(url.pathname) && !url.search;
    return ['vk.com','vk.ru'].includes(host) && /^\/audio-?\d+_\d+\/?$/.test(url.pathname) && !url.search;
  } catch { return false; }
}
function canonicalOrderUrl(value) {
  const url = new URL(value);
  if (['youtube.com', 'music.youtube.com'].includes(url.hostname.toLowerCase().replace(/^www\./, '')) && url.pathname === '/watch') {
    return 'https://www.youtube.com/watch?v=' + encodeURIComponent(url.searchParams.get('v'));
  }
  if (url.hostname.toLowerCase().replace(/^www\./, '') === 'youtu.be') {
    return 'https://youtu.be' + url.pathname;
  }
  return value;
}
export const commands = [
  ['start', 'Главное меню и вход через Twitch'],
  ['profile', 'Профиль, заявки и средняя оценка'],
  ['pending', 'Трек в ожидании и код награды'],
  ['queue', 'Общая очередь и ссылки'],
  ['myqueue', 'Место моих заявок в очереди'],
  ['cancel', 'Отменить подготовку MP3'],
  ['unlink', 'Отвязать или сменить Twitch'],
  ['streamer', 'Статус стримера'],
  ['help', 'Команды и инструкция'],
];

class TelegramError extends Error {
  constructor(status) {
    super('Ошибка Telegram Bot API');
    this.status = status;
  }
}

export async function telegram(env, method, body) {
  const response = await fetch('https://api.telegram.org/bot' + env.TELEGRAM_BOT_TOKEN + '/' + method, {
    method: 'POST', redirect: 'manual', signal: AbortSignal.timeout(12000),
    headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok || !data.ok) throw new TelegramError(data.error_code ?? response.status);
  return data.result;
}

async function send(env, chat, text, buttons = []) {
  try {
    await telegram(env, 'sendMessage', {
      chat_id: chat, text: text.slice(0, 4000), reply_markup: { inline_keyboard: buttons },
    });
  } catch (error) {
    if (error.status !== 403) throw error;
  }
}

export async function download(env, fileId) {
  const failure = (status, message) => Response.json({ message }, { status });
  let info;
  try {
    info = await telegram(env, 'getFile', { file_id: fileId });
  } catch (error) {
    if (error.status === 400) return failure(422, 'Telegram не смог выдать MP3 размером до 20 МБ.');
    throw error;
  }
  const path = info.file_path;
  if (!path || !path.split('/').every(part => /^[\w.-]+$/.test(part) && !['.', '..'].includes(part))
      || (info.file_size ?? 0) > MAX_BYTES) {
    return failure(422, 'Telegram не смог выдать MP3 размером до 20 МБ.');
  }
  const response = await fetch('https://api.telegram.org/file/bot' + env.TELEGRAM_BOT_TOKEN + '/' + path, {
    redirect: 'manual', signal: AbortSignal.timeout(45000),
  });
  if (!response.ok || !response.body) return failure(503, 'Telegram временно не отдал MP3.');
  if (Number(response.headers.get('content-length')) > MAX_BYTES) {
    await response.body.cancel();
    return failure(422, 'Размер MP3 превышает 20 МБ.');
  }
  return new Response(response.body, {
    headers: { 'content-type': 'application/octet-stream', 'cache-control': 'no-store' },
  });
}

export async function notifyDraft(env, id) {
  if (!env.TELEGRAM_BOT_TOKEN) return;
  const draft = await one(env.DB, 'SELECT chat, notice FROM mp3_drafts WHERE id=?', id);
  if (!draft?.notice) return;
  try {
    await send(env, draft.chat, draft.notice);
    await run(env.DB, 'UPDATE mp3_drafts SET notice=NULL WHERE id=? AND notice=?', id, draft.notice);
  } catch {
    // Keep the notice in D1 for the next scheduled delivery.
  }
}

export async function forwardDraft(env, id) {
  if (!env.TELEGRAM_BOT_TOKEN) return;
  const draft = await one(env.DB, `SELECT d.*, a.chat AS recipient, sender.login AS sender
    FROM mp3_drafts d JOIN bot_settings s ON s.id=1 JOIN viewer_accounts a ON a.twitch=s.owner
    JOIN viewer_accounts sender ON sender.twitch=d.twitch
    WHERE d.id=? AND d.state='ready'`, id);
  if (!draft || draft.recipient === draft.chat) return;
  try {
    await telegram(env, draft.kind === 'audio' ? 'sendAudio' : 'sendDocument', {
      chat_id: draft.recipient, [draft.kind]: draft.file_id,
      caption: '🎵 ' + draft.title + '\nОт Twitch: ' + draft.sender,
    });
  } catch {
    // A Telegram delivery error does not invalidate a verified viewer request.
  }
}

const account = (db, chat) => one(db, 'SELECT * FROM viewer_accounts WHERE chat=?', chat);
const pending = (db, chat) => one(db, `SELECT * FROM mp3_drafts WHERE chat=? AND
  (state='claimed' OR (state IN ('staged','ready') AND created>?))`, chat, now() - DAY);

async function sendMenu(env, chat, viewer) {
  if (!viewer) return beginLogin(env, chat);
  await send(env, chat, '🎧 TwitchTune\n\nTwitch подключён: ' + viewer.login
    + '\nПришли MP3 как аудио или файл.', [
    [{ text: 'Моя заявка', callback_data: 'pending' }, { text: 'Мой профиль', callback_data: 'profile' }],
      [{ text: 'Вся очередь', callback_data: 'queue' }, { text: 'Мои места', callback_data: 'myqueue' }],
  ]);
}

async function twitch(endpoint, params, token) {
  const response = await fetch('https://id.twitch.tv/oauth2/' + endpoint, {
    method: params ? 'POST' : 'GET', body: params && new URLSearchParams(params),
    headers: token ? { Authorization: 'OAuth ' + token } : undefined,
    redirect: 'manual', signal: AbortSignal.timeout(10000),
  });
  return { ok: response.ok, body: await response.json() };
}

async function beginLogin(env, chat) {
  const cfg = await settings(env.DB);
  if (!cfg) return send(env, chat, 'Бот ждёт первой синхронизации с TwitchTune. Попробуй позже.', [menu]);
  const timestamp = now();
  let session = await one(env.DB, 'SELECT * FROM viewer_sessions WHERE chat=? AND expires>?', chat, timestamp);
  if (!session) {
    const { ok, body } = await twitch('device', { client_id: cfg.client_id, scopes: '' });
    const url = /^https:\/\/(?:www\.)?twitch\.tv\/activate(?:\?[^#\s]*)?$/.test(body.verification_uri);
    if (!ok || !url || !body.user_code || !body.device_code) {
      return send(env, chat, 'Не удалось начать вход. Проверь публичный Client ID Twitch.', [menu]);
    }
    const interval = Math.max(5, Number(body.interval) || 5);
    const expiry = timestamp + Math.min(1800, Number(body.expires_in) || 1800);
    session = { device: body.device_code, user_code: body.user_code, url: body.verification_uri };
    await run(env.DB, 'INSERT OR REPLACE INTO viewer_sessions VALUES (?,?,?,?,?,?,?)',
      chat, session.device, session.user_code, session.url, expiry, timestamp + interval, interval);
  }
  await send(env, chat, '🎧 TwitchTune\n\nВведи код ' + session.user_code
    + ' на Twitch. После подтверждения вернись сюда и нажми «Проверить вход».', [
    [{ text: 'Войти через Twitch', url: session.url }], [{ text: 'Проверить вход', callback_data: 'login' }],
    queueButton,
  ]);
}

async function finishLogin(env, chat, viewer) {
  if (viewer) return sendMenu(env, chat, viewer);
  const timestamp = now();
  const session = await one(env.DB, 'SELECT * FROM viewer_sessions WHERE chat=? AND expires>?', chat, timestamp);
  if (!session) return send(env, chat, 'Код входа истёк. Начни заново командой /start.', [menu]);
  const reserved = await run(env.DB, `UPDATE viewer_sessions SET next_poll=?
    WHERE chat=? AND device=? AND next_poll<=?`, timestamp + session.interval_seconds, chat, session.device, timestamp);
  if (!reserved.meta.changes) return send(env, chat, 'Подожди несколько секунд и снова проверь вход.');
  const cfg = await settings(env.DB);
  const { ok, body } = await twitch('token', { client_id: cfg.client_id, device_code: session.device,
    grant_type: 'urn:ietf:params:oauth:grant-type:device_code' });
  const status = body.message || body.error;
  if (!ok && ['authorization_pending', 'slow_down'].includes(status)) {
    if (status === 'slow_down') {
      await run(env.DB, 'UPDATE viewer_sessions SET interval_seconds=interval_seconds+5, next_poll=next_poll+5 WHERE chat=?', chat);
    }
    return send(env, chat, 'Дождись подтверждения на Twitch и снова нажми «Проверить вход».');
  }
  if (!ok || !body.access_token) {
    await run(env.DB, 'DELETE FROM viewer_sessions WHERE chat=?', chat);
    return send(env, chat, 'Вход не завершён. Запроси новый код через /start.', [menu]);
  }
  const checked = await twitch('validate', undefined, body.access_token);
  const { user_id: id, login, client_id: clientId } = checked.body;
  if (!checked.ok || clientId !== cfg.client_id || !/^[0-9]{1,25}$/.test(id ?? '') || !/^\w{1,25}$/.test(login ?? '')) {
    await run(env.DB, 'DELETE FROM viewer_sessions WHERE chat=?', chat);
    return send(env, chat, 'Twitch не подтвердил аккаунт. Начни заново через /start.', [menu]);
  }
  await env.DB.batch([
    env.DB.prepare('INSERT OR IGNORE INTO viewer_accounts VALUES (?,?,?,?)').bind(chat, id, login, timestamp),
    env.DB.prepare('DELETE FROM viewer_sessions WHERE chat=?').bind(chat),
  ]);
  const linked = await account(env.DB, chat);
  if (!linked) return send(env, chat, 'Этот аккаунт Twitch уже привязан к другому Telegram.', [menu]);
  await sendMenu(env, chat, linked);
}

async function sendPending(env, chat) {
  const order = await pending(env.DB, chat);
  if (!order) return send(env, chat, 'Нет MP3 в ожидании. Пришли новый трек.', [menu]);
  if (order.state === 'claimed') return send(env, chat, 'Награда получена. TwitchTune добавляет MP3 в очередь.', [menu]);
  if (order.kind !== 'link' && order.lyrics === null) {
    return send(env, chat, order.title + '\n\nПришли текст песни одним сообщением или нажми «Текста нет».',
      [noLyrics(order), menu]);
  }
  if (order.state === 'staged') {
    return send(env, chat, 'MP3 и текст сохранены. Код появится после проверки файла настольным TwitchTune.', [menu]);
  }
  const cfg = await settings(env.DB);
  if (!cfg || cfg.online_until <= now()) {
    return send(env, chat, 'Заявка готова. Награду можно оформить после подключения TwitchTune. Проверь /pending.', [menu]);
  }
  if (order.kind === 'link' && !cfg.link_orders) {
    return send(env, chat, 'Ссылка сохранена. Обнови TwitchTune до версии с поддержкой ссылок, чтобы получить код награды.', [menu]);
  }
  const rewards = order.kind === 'link' ? JSON.parse(cfg.rewards) : eligibleRewards(JSON.parse(cfg.rewards), order.duration);
  if (!rewards.length) return send(env, chat, 'Подходящих наград пока нет. Проверь /pending позже.', [menu]);
  const names = rewards.map(reward => reward.title).join(' / ').slice(0, 2500);
  const linkNote = order.kind === 'link'
    ? '\nВыбери награду с подходящим лимитом: TwitchTune измерит реальную длительность при загрузке и отклонит более длинный трек.' : '';
  const prompt = cfg.bare_order_codes
    ? 'Выбери награду «' + names + '» и вставь код в поле награды. Достаточно кода. Формат «в тг TT-…» тоже работает:\n\n'
    : 'Выбери награду «' + names + '» и вставь в её поле:\n\nв тг ';
  await send(env, chat, order.title + '\n\n' + prompt + order.code + '\n\nКод действует 24 часа.' + linkNote, [menu]);
}

async function stage(env, chat, viewer, message, file, kind) {
  if (message.date <= now() - DAY) return;
  const title = [file.performer, file.title].filter(Boolean).join(' — ') || file.file_name || 'MP3';
  if ((file.file_size ?? 0) > MAX_BYTES) return send(env, chat, 'Бот принимает MP3 до 20 МБ.', [menu]);
  if (await one(env.DB, 'SELECT 1 FROM mp3_drafts WHERE chat=? AND message=?', chat, message.message_id)) {
    return sendPending(env, chat);
  }
  if (await pending(env.DB, chat)) return send(env, chat, 'У тебя уже есть MP3. Продолжи через /pending.', [menu]);
  await run(env.DB, `UPDATE mp3_drafts SET state='expired', lyrics=NULL, file_id='', track='', notice=NULL
    WHERE chat=? AND state IN ('staged','ready') AND created<=?`, chat, now() - DAY);
  const id = crypto.randomUUID().replaceAll('-', '');
  const created = now();
  const result = await run(env.DB, `INSERT OR IGNORE INTO mp3_drafts
    (id,code,chat,twitch,message,file_id,kind,title,created,state)
    SELECT ?,?,?,?,?,?,?,?,?,'staged' WHERE (SELECT COUNT(*) FROM mp3_drafts
    WHERE state='claimed' OR (state IN ('staged','ready') AND created>?))<100`,
  id, 'TT-' + id.slice(0, 8).toUpperCase(), chat, viewer.twitch, message.message_id, file.file_id,
  kind, String(title).slice(0, 500), created, created - DAY);
  if (!result.meta.changes) return send(env, chat, 'Бот не смог принять MP3. Попробуй ещё раз позже.', [menu]);
  await sendPending(env, chat);
}

async function stageLink(env, chat, viewer, message, url) {
  if (message.date <= now() - DAY) return;
  if (url.length > 2048 || /\s/.test(url) || !linkPattern.test(url) || !validTrackUrl(url)) {
    return send(env, chat, 'Пришли одну прямую HTTPS-ссылку на трек из YouTube, SoundCloud, Яндекс Музыки, Spotify или VK. Плейлисты не принимаются.', [menu]);
  }
  url = canonicalOrderUrl(url);
  if (await one(env.DB, 'SELECT 1 FROM mp3_drafts WHERE chat=? AND message=?', chat, message.message_id)) return sendPending(env, chat);
  if (await pending(env.DB, chat)) return send(env, chat, 'У тебя уже есть заявка. Продолжи через /pending.', [menu]);
  await run(env.DB, `UPDATE mp3_drafts SET state='expired', lyrics=NULL, file_id='', track='', notice=NULL
    WHERE chat=? AND state IN ('staged','ready') AND created<=?`, chat, now() - DAY);
  const id = crypto.randomUUID().replaceAll('-', '');
  const created = now();
  const result = await run(env.DB, `INSERT OR IGNORE INTO mp3_drafts
    (id,code,chat,twitch,message,file_id,kind,title,created,state,lyrics,track)
    SELECT ?,?,?,?,?,?,'link','Ссылка на трек',?,'ready','',? WHERE
    (SELECT COUNT(*) FROM mp3_drafts WHERE state='claimed' OR (state IN ('staged','ready') AND created>?))<100`,
    id, 'TT-' + id.slice(0, 8).toUpperCase(), chat, viewer.twitch, message.message_id, '', created,
    url, created - DAY);
  if (!result.meta.changes) return send(env, chat, 'Бот не смог принять ссылку. Попробуй позже.', [menu]);
  await sendPending(env, chat);
}

async function saveLyrics(env, chat, order, text) {
  await run(env.DB, `UPDATE mp3_drafts SET lyrics=? WHERE id=? AND lyrics IS NULL
    AND state IN ('staged','ready')`, text.slice(0, 4096), order.id);
  await sendPending(env, chat);
}

async function showStats(env, chat, viewer, mode) {
  await run(env.DB, 'UPDATE viewer_accounts SET stats_requested=? WHERE chat=?', now(), chat);
  const row = await one(env.DB, 'SELECT * FROM viewer_stats WHERE twitch=?', viewer.twitch);
  if (!row) return send(env, chat, 'Данные ещё не получены от TwitchTune. Попробуй чуть позже.', [menu]);
  let text = 'Twitch: ' + viewer.login;
  if (mode === 'profile') {
    const profile = JSON.parse(row.profile);
    const average = profile.average === null ? 'пока нет оценок' : profile.average.toFixed(2) + '/66';
    text += '\nЗаявок: ' + profile.total + '\nОценено: ' + profile.rated + '\nСредняя оценка: ' + average;
  } else {
    const queue = JSON.parse(row.queue);
    const lines = [];
    if (queue.positions.length) lines.push('Места в очереди: ' + queue.positions.join(', ') + ' из ' + queue.waiting + '.');
    if (queue.playing) lines.push('Твоя заявка сейчас играет.');
    if (queue.awaiting) lines.push('Есть заявка, которая ждёт оценки.');
    text += '\n' + (lines.join('\n') || 'Сейчас у тебя нет заявок в очереди.');
  }
  if (row.updated < now() - 90) text += '\n\nДанные последней синхронизации.';
  await send(env, chat, text, [menu]);
}

async function showPublicQueue(env, chat, page = 0) {
  const row = await one(env.DB, 'SELECT total, entries, updated FROM public_queue WHERE id=1');
  if (!row) return send(env, chat, 'Общая очередь пока недоступна: TwitchTune ещё не прислал снимок.', [menu]);
  const entries = JSON.parse(row.entries);
  const age = now() - row.updated;
  const pageSize = 5;
  const lines = [(age > 180 ? 'Последние данные. TwitchTune офлайн. ' : '') + '🎵 В очереди: ' + row.total + ' треков.'];
  if (!entries.length) lines.push(row.total ? 'Названия и ссылки пока не опубликованы.' : 'Сейчас очередь пуста.');
  for (const [index, entry] of entries.slice(page * pageSize, (page + 1) * pageSize).entries()) {
    const title = entry.title.replace(/[<>\[\]]/g, '');
    const position = page * pageSize + index + 1;
    const nickname = entry.nickname ? ' · заказал ' + entry.nickname : '';
    lines.push(position + '. ' + (entry.kind === 'mp3'
      ? 'MP3 из Telegram' + nickname : title + nickname + (entry.private ? ' · ссылка скрыта' : '\n' + entry.url)));
  }
  if (entries.length < row.total) lines.push('Показано ' + Math.min((page + 1) * pageSize, entries.length) + ' из ' + row.total + '.');
  const controls = [];
  if (page > 0) controls.push({ text: '← Назад', callback_data: 'queue:' + (page - 1) });
  if ((page + 1) * pageSize < entries.length) controls.push({ text: 'Дальше →', callback_data: 'queue:' + (page + 1) });
  const buttons = [];
  if (controls.length) buttons.push(controls);
  buttons.push(menu);
  await send(env, chat, lines.join('\n'), buttons);
}

async function unlink(env, chat, viewer, action) {
  if (action === 'unlink') {
    const nonce = crypto.randomUUID().replaceAll('-', '');
    await run(env.DB, 'INSERT OR REPLACE INTO unlink_confirmations VALUES (?,?,?,?)', chat, nonce, viewer.twitch, now() + 300);
    return send(env, chat, 'Сменить привязанный Twitch? Текущий черновик MP3 будет отменён.', [
      [{ text: 'Отвязать Twitch', callback_data: 'unlink:' + nonce }], menu,
    ]);
  }
  const confirm = await one(env.DB, 'SELECT * FROM unlink_confirmations WHERE chat=? AND expires>?', chat, now());
  if (!confirm || action !== 'unlink:' + confirm.nonce || viewer.twitch !== confirm.twitch) {
    return send(env, chat, 'Подтверждение устарело. Открой /unlink снова.', [menu]);
  }
  await env.DB.batch([
    env.DB.prepare(`UPDATE mp3_drafts SET state='cancelled', lyrics=NULL, file_id='', track='', notice=NULL
      WHERE chat=? AND state IN ('staged','ready')`).bind(chat),
    env.DB.prepare('DELETE FROM viewer_stats WHERE twitch=?').bind(viewer.twitch),
    env.DB.prepare('DELETE FROM viewer_accounts WHERE chat=?').bind(chat),
    env.DB.prepare('DELETE FROM unlink_confirmations WHERE chat=?').bind(chat),
  ]);
  await send(env, chat, 'Twitch отвязан. Используй /start, чтобы подключить аккаунт.');
}

export async function handleUpdate(env, update) {
  const callback = update.callback_query;
  const message = callback ? callback.message : update.message;
  const sender = callback ? callback.from : message?.from;
  if (message?.chat?.type !== 'private' || !sender?.id || sender.is_bot ||
      sender.id !== message.chat.id || message.sender_chat) return;
  const chat = String(sender.id);
  if (callback) {
    try { await telegram(env, 'answerCallbackQuery', { callback_query_id: callback.id }); }
    catch (error) { if (error.status !== 400) throw error; }
  }
  const text = message.text?.trim() ?? '';
  const command = /^\/([a-z]+)(?:@\w+)?(?:\s|$)/i.exec(text)?.[1].toLowerCase();
  const action = callback ? callback.data ?? '' : command ?? '';
  if (action === 'help') {
    return send(env, chat, commands.map(([name, desc]) => '/' + name + ' — ' + desc).join('\n')
      + '\n\nВойди через Twitch, пришли MP3 и текст, затем вставь код в указанную награду.', [menu]);
  }
  if (action === 'queue' || /^queue:\d+$/.test(action)) {
    return showPublicQueue(env, chat, action === 'queue' ? 0 : Math.min(19, Number(action.slice(6))));
  }
  const viewer = await account(env.DB, chat);
  if (action === 'login') return finishLogin(env, chat, viewer);
  if (!viewer || ['start', 'menu'].includes(action)) return sendMenu(env, chat, viewer);
  if (action === 'pending') return sendPending(env, chat);
  if (action === 'profile' || action === 'myqueue') return showStats(env, chat, viewer, action === 'myqueue' ? 'queue' : action);
  if (action === 'unlink' || action.startsWith('unlink:')) return unlink(env, chat, viewer, action);
  if (action === 'streamer') {
    const cfg = await settings(env.DB);
    return send(env, chat, cfg?.owner === viewer.twitch
      ? 'Статус: стример. Сюда будут приходить проверенные MP3.'
      : 'Статус стримера доступен владельцу подключённого Twitch-канала.', [menu]);
  }
  if (action === 'cancel') {
    const result = await run(env.DB, `UPDATE mp3_drafts SET state='cancelled', lyrics=NULL, file_id='', track='', notice=NULL
      WHERE chat=? AND state IN ('staged','ready') AND created>?`, chat, now() - DAY);
    return send(env, chat, result.meta.changes ? 'Подготовка MP3 отменена.' : 'Нет черновика MP3 для отмены.', [menu]);
  }
  if (!callback && text && !command && linkPattern.test(text)) return stageLink(env, chat, viewer, message, text);
  const file = message.audio ?? message.document;
  if (!callback && file?.file_id) {
    if (!/\.mp3$/i.test(file.file_name ?? '') && !['audio/mpeg', 'audio/mp3'].includes(file.mime_type)) {
      return send(env, chat, 'Пришли файл в формате MP3.', [menu]);
    }
    return stage(env, chat, viewer, message, file, message.audio ? 'audio' : 'document');
  }
  const order = await pending(env.DB, chat);
  if (order?.lyrics === null && order.state !== 'claimed') {
    if (action === 'skip:' + order.code) return saveLyrics(env, chat, order, '');
    if (!callback && text && !command) return saveLyrics(env, chat, order, text);
  }
  return sendMenu(env, chat, viewer);
}
