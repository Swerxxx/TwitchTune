import assert from 'node:assert/strict';
import { readFile, readdir } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { Miniflare, convertV4MiniflareOptions } = require(process.env.TWITCHTUNE_MINIFLARE_DIR || 'miniflare');
const mp3 = await readFile(new URL('../../tests/fixtures/silence-6s.mp3', import.meta.url));

test('Telegram draft, Twitch identity, desktop validation and single-use redemption', async t => {
  const messages = [];
  let telegramFileLookups = 0;
  const modules = await Promise.all(['worker.mjs', 'bot.mjs', 'store.mjs'].map(async name => {
    const url = new URL('./' + name, import.meta.url);
    return { type: 'ESModule', path: fileURLToPath(url), contents: await readFile(url, 'utf8') };
  }));
  const options = {
    name: 'telegram-test',
    modules,
    modulesRoot: fileURLToPath(new URL('./', import.meta.url)),
    compatibilityDate: '2026-11-30',
    d1Databases: ['DB'],
    bindings: {
      DESKTOP_SYNC_KEY: 'test-key-' + 'a'.repeat(32),
      TELEGRAM_WEBHOOK_SECRET: 'test-webhook',
      TELEGRAM_BOT_TOKEN: '123:fake',
    },
    outboundService: async request => {
      const { hostname, pathname } = new URL(request.url);
      if (hostname === 'id.twitch.tv') {
        switch (pathname) {
          case '/oauth2/device':
            return Response.json({ device_code: 'test-device', user_code: 'ABCDEFGH',
              verification_uri: 'https://www.twitch.tv/activate?public=true&device-code=ABCDEFGH', interval: 5 });
          case '/oauth2/token': return Response.json({ access_token: 'mock-access-token' });
          case '/oauth2/validate': return Response.json({ client_id: 'mock', user_id: '2020', login: 'viewer' });
        }
      }
      if (hostname === 'api.telegram.org') {
        const method = pathname.split('/').at(-1);
        if (method === 'file_0.mp3') return new Response(mp3);
        if (method === 'sendMessage') messages.push(await request.json());
        if (method === 'getFile') {
          telegramFileLookups += 1;
          return Response.json({ ok: true, result: { file_path: 'documents/file_0.mp3', file_size: mp3.length } });
        }
        if (['sendMessage', 'answerCallbackQuery'].includes(method)) return Response.json({ ok: true });
      }
      return new Response('Unexpected upstream route', { status: 501 });
    },
  };
  const runtime = new Miniflare(convertV4MiniflareOptions ? convertV4MiniflareOptions(options) : options);
  t.after(() => runtime.dispose());
  const db = await runtime.getD1Database('DB');
  const migrations = new URL('./migrations/', import.meta.url);
  for (const migration of (await readdir(migrations)).sort()) {
    const sql = await readFile(new URL(migration, migrations), 'utf8');
    await db.batch(sql.split(';').map(statement => statement.trim()).filter(Boolean).map(statement => db.prepare(statement)));
  }
  const dispatch = (path, params) => runtime.dispatchFetch('http://localhost' + path, params);
  const post = (path, body, headers = {}) => dispatch(path, {
    method: 'POST', headers: { 'content-type': 'application/json', ...headers }, body: JSON.stringify(body),
  });
  const syncKey = { authorization: 'Bearer test-key-' + 'a'.repeat(32) };
  const webhookKey = { 'X-Telegram-Bot-Api-Secret-Token': 'test-webhook' };
  const desktop = (path, body) => post('/v1/' + path, body, syncKey);
  const webhook = payload => post('/telegram/webhook', payload, webhookKey);
  const from = { id: 1010 };
  const chat = { id: 1010, type: 'private' };
  const message = (update_id, body) => webhook({ update_id,
    message: { from, chat, date: Math.floor(Date.now() / 1000), message_id: update_id, ...body },
  });
  const callback = (update_id, data) => webhook({ update_id,
    callback_query: { id: String(update_id), from, message: { chat }, data },
  });
  const configuration = { client_id: 'mock', owner: '3030',
    link_orders: true,
    rewards: [{ id: 'small', title: 'Короткий трек', limit: 10 }, { id: 'big', title: 'Длинный трек', limit: 20 }],
  };

  assert.deepEqual(await (await dispatch('/health')).json(), { ok: true, telegram: true, desktop: true });
  assert.equal((await dispatch('/v1/connection')).status, 401);
  assert.deepEqual(await (await dispatch('/v1/connection', { headers: syncKey })).json(), { ok: true });
  assert.equal((await post('/v1/sync', configuration)).status, 401);
  assert.equal((await post('/telegram/webhook', {})).status, 403);
  assert.equal((await desktop('sync', configuration)).status, 200);
  assert.equal((await message(1, { text: '/start' })).status, 200);
  assert.match(messages.at(-1).text, /ABCDEFGH/);
  await db.prepare('UPDATE viewer_sessions SET next_poll=0').run();
  assert.equal((await callback(2, 'login')).status, 200);
  assert.match(messages.at(-1).text, /Twitch подключён: viewer/);

  // The viewer can submit the MP3 and lyrics while desktop sync is offline.
  assert.equal((await desktop('sync', { ...configuration, rewards: null })).status, 200);
  const submission = { document: { file_name: 'fixture.mp3', file_id: 'tg-file', file_size: mp3.length } };
  assert.equal((await message(3, submission)).status, 200);
  const issuedMessages = messages.length;
  assert.equal((await message(3, submission)).status, 200);
  assert.equal(messages.length, issuedMessages);
  assert.equal((await message(4, { text: 'Текст песни' })).status, 200);
  assert.match(messages.at(-1).text, /после проверки файла/);
  const snapshot = await (await desktop('sync', configuration)).json();
  assert.deepEqual(snapshot.viewers, [{ twitch: '2020', login: 'viewer' }]);
  assert.equal(snapshot.drafts.length, 1);
  const { id } = snapshot.drafts[0];
  assert.equal((await dispatch('/v1/drafts/' + id + '/file')).status, 401);
  const file = await dispatch('/v1/drafts/' + id + '/file', { headers: syncKey });
  assert.equal(file.status, 200);
  assert.equal(file.headers.get('location'), null);
  assert.equal(file.headers.get('cache-control'), 'no-store');
  assert.deepEqual(Buffer.from(await file.arrayBuffer()), mp3);
  assert.equal((await desktop('drafts/' + id + '/validate', { duration: 6.03 })).status, 200);
  assert.equal((await message(5, { text: '/pending' })).status, 200);
  const pendingText = messages.find(item => item.text.includes('Короткий трек')).text;
  assert.match(pendingText, /в тг TT-[A-F0-9]{8}/);
  assert.match(pendingText, /TT-[A-F0-9]{8}/);
  const code = pendingText.match(/TT-[A-F0-9]{8}/)[0];
  const claim = { code, twitch: '2020', reward: 'small', redemption: 'reward-1' };
  assert.equal((await desktop('claim', { ...claim, twitch: '3030' })).status, 422);
  assert.equal((await desktop('claim', { ...claim, reward: 'big' })).status, 422);
  const first = await (await desktop('claim', claim)).json();
  assert.equal(first.order.lyrics, 'Текст песни');
  assert.equal(first.order.id, id);
  assert.deepEqual(await (await desktop('claim', claim)).json(), first);
  assert.equal((await desktop('claim', { ...claim, redemption: 'reward-2' })).status, 422);
  const finish = { redemption: 'reward-1', state: 'accepted' };
  assert.equal((await desktop('drafts/' + id + '/finish', finish)).status, 200);
  assert.equal((await desktop('drafts/' + id + '/finish', finish)).status, 200);
  assert.deepEqual(await (await desktop('claim', claim)).json(), { accepted: true });
  assert.equal((await dispatch('/v1/drafts/' + id + '/file', { headers: syncKey })).status, 404);
  assert.deepEqual(await db.prepare('SELECT file_id, lyrics FROM mp3_drafts').first(), { file_id: '', lyrics: null });
  assert.equal((await desktop('stats', { viewers: [{ twitch: '2020',
    queue: { positions: [1], waiting: 1, playing: false, awaiting: false },
    profile: { total: 1, rated: 1, average: 55 },
  }] })).status, 200);
  const queueSnapshot = { total: 3, entries: [
    { title: 'Public track', url: 'https://music.yandex.ru/album/1/track/2', private: false, kind: 'link', nickname: 'coolviewer' },
    { title: 'Telegram MP3', url: '', private: true, kind: 'mp3', nickname: 'mp3viewer' },
    { title: 'Private link', url: '', private: true, kind: 'link' },
  ] };
  const longQueue = { total: 12, entries: [...queueSnapshot.entries,
    ...Array.from({ length: 9 }, (_, i) => ({ title: 'Track ' + (i + 4), url: '', private: true, kind: 'link' }))] };
  assert.equal((await desktop('queue', longQueue)).status, 200);
  assert.equal((await desktop('queue', { ...queueSnapshot, entries: [{ ...queueSnapshot.entries[0], url: 'https://evil.example/song' }] })).status, 400);
  assert.equal((await message(6, { text: '/queue' })).status, 200);
  assert.ok(messages.some(item => item.text.includes('В очереди: 12 треков') && item.text.includes('MP3 из Telegram')));
  assert.ok(messages.at(-1).text.includes('1. Public track · заказал coolviewer'));
  assert.ok(messages.at(-1).text.includes('2. MP3 из Telegram · заказал mp3viewer'));
  assert.ok(messages.at(-1).reply_markup.inline_keyboard.flat().some(button => button.callback_data === 'queue:1'));
  await db.prepare('UPDATE public_queue SET updated=? WHERE id=1').bind(Math.floor(Date.now() / 1000) - 181).run();
  assert.equal((await callback(7, 'queue:1')).status, 200);
  assert.match(messages.at(-1).text, /Последние данные\. TwitchTune офлайн/);
  assert.match(messages.at(-1).text, /Track 6/);
  assert.equal((await message(8, { text: '/myqueue' })).status, 200);
  assert.ok(messages.some(item => item.text.includes('1 из 1')));
  assert.equal((await message(9, { text: '/profile' })).status, 200);
  assert.ok(messages.some(item => item.text.includes('55.00/66')));

  assert.equal((await desktop('sync', { ...configuration, bare_order_codes: true })).status, 200);
  const url = 'https://music.yandex.ru/album/1/track/2';
  assert.equal((await message(10, { text: url })).status, 200);
  assert.match(messages.at(-1).text, /Ссылка на трек/);
  assert.match(messages.at(-1).text, /Достаточно кода/);
  const linkCode = messages.at(-1).text.match(/TT-[A-F0-9]{8}/)[0];
  const linkClaim = { code: linkCode, twitch: '2020', reward: 'small', redemption: 'link-reward' };
  assert.equal((await desktop('claim', { ...linkClaim, twitch: '3030' })).status, 422);
  assert.equal((await desktop('claim', { ...linkClaim, reward: 'invalid' })).status, 422);
  const linkOrder = await (await desktop('claim', linkClaim)).json();
  assert.equal(linkOrder.order.kind, 'link');
  assert.equal(linkOrder.order.url, url);
  assert.deepEqual(await (await desktop('claim', linkClaim)).json(), linkOrder);
  assert.equal((await desktop('claim', { ...linkClaim, redemption: 'link-reward-2' })).status, 422);
  const fileLookupsBeforeLink = telegramFileLookups;
  assert.equal((await dispatch('/v1/drafts/' + linkOrder.order.id + '/file', { headers: syncKey })).status, 404);
  assert.equal(telegramFileLookups, fileLookupsBeforeLink);
  assert.equal((await desktop('drafts/' + linkOrder.order.id + '/finish', { redemption: 'link-reward', state: 'accepted' })).status, 200);
  assert.equal((await db.prepare('SELECT track FROM mp3_drafts WHERE id=?').bind(linkOrder.order.id).first()).track, '');
  assert.equal((await message(11, { text: 'https://youtube.com/playlist?list=private' })).status, 200);
  assert.match(messages.at(-1).text, /Плейлисты не принимаются/);
  assert.equal(await db.prepare("SELECT COUNT(*) AS n FROM mp3_drafts WHERE kind='link'").first().then(row => row.n), 1);
});
