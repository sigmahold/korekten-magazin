// Изпраща една поръчка към Pazaruvaj с официалния им код TrustedShop.mjs.
// Пуска се от korekten_magazin.py:  node send.mjs  (данните идват през stdin като JSON)
//   {"email": "...", "products": [{"Name": "...", "Id": "..."}]}
import fetch from 'node-fetch';
import TrustedShop from './TrustedShop.mjs';

const chunks = [];
for await (const c of process.stdin) chunks.push(c);
const order = JSON.parse(Buffer.concat(chunks).toString('utf8'));

const key = (process.env.PAZARUVAJ_WEBAPI_KEY || '').trim();
const ts = new TrustedShop(key);
ts.setEmail(order.email);
for (const p of order.products) ts.addProduct(p.Name, p.Id || null);

try {
  // 1) официалният код взема токен и подготвя кода за потвърждение
  const html = await ts.prepare();
  // 2) потвърждението без браузър - адресът от <noscript><img src="..."> в техния код
  const m = html.match(/<noscript><img src="([^"]+)"/);
  if (!m) throw new Error('не намерих адреса за потвърждение в кода на Pazaruvaj');
  const res = await fetch(m[1]);
  if (!res.ok) throw new Error(`потвърждението върна ${res.status}`);
  console.log('OK');
} catch (e) {
  console.error(e.message);
  process.exit(1);
}
