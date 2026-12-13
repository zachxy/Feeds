// node xss_browser.js BASE '["/","/c/news",...]' MARK
// Loads every page with the CSP switched off and reports any dialog or
// injected script that ran: proof of an escaping bug, not just a CSP save.
const { chromium } = require('playwright');
(async () => {
  const [base, urlsJson, mark] = process.argv.slice(2);
  const urls = JSON.parse(urlsJson);
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ bypassCSP: true, javaScriptEnabled: true });
  const found = [];
  for (const u of urls) {
    const page = await ctx.newPage();
    page.on('dialog', async d => { found.push(`${u}: dialog "${d.message()}"`); await d.dismiss(); });
    page.on('console', m => { if (m.text().includes(mark)) found.push(`${u}: console ${m.text()}`); });
    try {
      await page.goto(base + u, { waitUntil: 'load', timeout: 15000 });
      await page.waitForTimeout(300);
      // Click every link whose href is a script URL (should be none).
      const bad = await page.$$eval('a[href]', as => as.filter(a => /^\s*(javascript|data|vbscript):/i.test(a.getAttribute('href'))).map(a => a.getAttribute('href')));
      for (const h of bad) found.push(`${u}: script link ${h}`);
    } catch (e) { found.push(`${u}: load failed ${e.message.split('\n')[0]}`); }
    await page.close();
  }
  await browser.close();
  console.log(JSON.stringify(found));
})();
