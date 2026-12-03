export const MAX_BYTES = 20 * 1024 * 1024;
export const MAX_SECONDS = 5400;
export const DAY = 86400;
export const now = () => Math.floor(Date.now() / 1000);
export const one = (db, sql, ...args) => db.prepare(sql).bind(...args).first();
export const run = (db, sql, ...args) => db.prepare(sql).bind(...args).run();
export const all = async (db, sql, ...args) => (await db.prepare(sql).bind(...args).all()).results;
export const settings = db => one(db, 'SELECT * FROM bot_settings WHERE id=1');

export function eligibleRewards(rewards, duration) {
  const eligible = rewards.filter(reward => reward.limit >= duration);
  const minimum = Math.min(...eligible.map(reward => reward.limit));
  return eligible.filter(reward => reward.limit === minimum);
}
