const { app, Notification, BrowserWindow } = require('electron');
const fs = require('fs');
const say = (x) => fs.appendFileSync(process.env.PROBE_OUT || '/tmp/probe.log', `${new Date().toISOString()} ${x}\n`);
const held = [];
const put = (o) => { const n = new Notification(o); held.push(n); n.on('show', () => say(`${o.id} ${o.body}: show`)); n.on('failed', (_e, why) => say(`${o.id} ${o.body}: failed: ${why}`)); n.on('close', () => say(`${o.id} ${o.body}: close`)); n.show(); return n; };
const history = async (when) => say(`${when}: in the list ${JSON.stringify((await Notification.getHistory()).map((x) => [x.id, x.body]))}`);
app.whenReady().then(async () => {
  say(`start, supported ${Notification.isSupported()}`);
  const wait = (s) => new Promise((r) => setTimeout(r, s * 1000));
  for (let i = 0; i < 2; i += 1) { put({ id: `try${i}`, title: 'Probe', body: `try ${i}`, silent: true }); await wait(4); }
  await history('after the tries');
  const first = put({ id: 'task', title: 'Progress', body: 'first', silent: true, actions: [{ type: 'button', text: 'Approve' }, { type: 'button', text: 'Deny' }] }); await wait(2);
  await history('one');
  first.close(); put({ id: 'task', title: 'Progress', body: 'second', silent: true }); await wait(2);
  await history('replaced, the old one closed first');
  put({ id: 'task', title: 'Progress', body: 'third', silent: true }); await wait(2);
  await history('replaced without closing');
  held.length = 0; for (let i = 0; i < 30; i += 1) { const junk = []; for (let k = 0; k < 2e5; k += 1) junk.push({ k }); await wait(0.1); }
  await history('after the old objects were let go of');
  try { app.setLoginItemSettings({ openAtLogin: true }); say(`login item ${JSON.stringify(app.getLoginItemSettings())}`); app.setLoginItemSettings({ openAtLogin: false }); } catch (e) { say(`login item failed ${e.message}`); }
  say('end'); app.quit();
});
