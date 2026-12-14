// UI/UX checks for Feeds. Run through uitest/run.py, which builds a demo
// database and starts the app; or directly:  node uitest/check.js BASE_URL OUT_DIR [info.json]
//
// Each page is loaded on a phone and a desktop viewport and checked against
// the design rules in the README (plain, text-dense, fast, readable,
// accessible, satire always labelled). Exit code 1 if anything fails.
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE = (process.argv[2] || 'http://127.0.0.1:5055').replace(/\/$/, '');
const OUT = process.argv[3] || path.join(__dirname, 'out');
const INFO = process.argv[4] ? JSON.parse(fs.readFileSync(process.argv[4], 'utf8')) : {};
const AXE = fs.readFileSync(require.resolve('axe-core/axe.min.js'), 'utf8');

const VIEWPORTS = {
  phone: { width: 375, height: 740, isMobile: true, hasTouch: true },
  desktop: { width: 1280, height: 800 },
};
const LIMITS = { pageBytes: 200 * 1024, cssLines: 50, serverMs: 800, minFontPx: 12,
                 minTarget: 24, maxLineChars: 95 };

const today = INFO.today || new Date().toISOString().slice(0, 10);
const PAGES = [
  ['home', '/'],
  ['home page 2', '/?page=2'],
  ['category news', '/c/news'],
  ['category satire', '/c/satire'],
  ['topic filter', '/?topic=sports'],
  ['language filter', '/?lang=es'],
  ['oldest first', '/?sort=old&to=all+time'],
  ['random', '/?sort=random&seed=7'],
  ['zoom millennia', '/?zoom=millennia&to=all+time'],
  ['zoom years', '/?zoom=years'],
  ['empty range', '/?from=1&to=500'],
  ['bad date', '/?from=notadate'],
  ['date suggestion', '/?from=186+5'],
  ['search', '/?q=central+bank'],
  ['search syntax', '/?q=%22rates%22+-cuts+or+storm&sort=old'],
  ['search no results', '/?q=zebra'],
  ['source filter', '/?src=herald&type=headline'],
  ['timeline', '/?zoom=centuries&to=all+time'],
  ['archive pages', '/?kind=archive&to=all+time'],
  ['on this day', '/onthisday'],
  ['feed detail', `/f/${INFO.satire_feed || 1}`],
  ['dead feed', `/f/${INFO.dead_feed || 2}`],
  ['reader', `/i/${INFO.reader_item || 1}`],
  ['all feeds', '/feeds'],
  ['all feeds sorted', '/feeds?sort=items&dir=desc'],
  ['quiz', '/quiz'],
  ['briefing', '/today'],
  ['speed reader', '/today/read'],
  ['headline reader', '/?read=1'],
  ['headline reader, history', '/?read=1&to=all+time&sort=old'],
  ['briefing quiz', '/quiz/briefing'],
  ['history quiz', '/quiz/history'],
  ['range quiz', '/quiz/range'],
  ['local, choose areas', '/c/local'],
  ['local, one area', '/c/local?area=southlake'],
  ['local, France', '/c/local?area=fr'],
  ['my feed', '/my'],
  ['settings', '/settings'],
  ['settings search', '/settings?q=herald'],
  ['hide confirm', `/source/${INFO.satire_feed || 1}?action=hide&next=/`],
  ['login', '/login'],
  ['submit', '/submit'],
  ['status', '/status'],
  ['about', '/about'],
  ['not found', '/no/such/page', 404],
];

const results = [];
function record(page, vp, check, ok, detail) {
  results.push({ page, vp, check, ok, detail: ok ? '' : String(detail).slice(0, 400) });
}

function luminance([r, g, b]) {
  const f = (c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}

async function inPage(page) {
  // Everything measured inside the browser in one pass.
  return page.evaluate(({ LIMITS }) => {
    const out = {};
    const doc = document.documentElement;
    out.overflowX = doc.scrollWidth - doc.clientWidth;
    out.scripts = document.querySelectorAll('script:not([data-harness])').length;
    out.images = [...document.images].map((i) => i.src);
    out.styles = [...document.querySelectorAll('style')].map((s) => s.textContent);
    out.extCss = document.querySelectorAll('link[rel=stylesheet]').length;
    out.title = document.title;
    out.lang = doc.lang;
    out.h1 = [...document.querySelectorAll('h1')].map((h) => h.textContent.trim());
    // Heading levels in order, to find skipped levels.
    out.headings = [...document.querySelectorAll('h1,h2,h3,h4,h5,h6')].map((h) => +h.tagName[1]);
    // Smallest computed font size on visible text.
    let minFont = 99, minFontText = '';
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const t = walker.currentNode;
      if (!t.textContent.trim()) continue;
      const el = t.parentElement;
      const cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.visibility === 'hidden' || el.closest('.hp')) continue;
      const fs = parseFloat(cs.fontSize);
      if (fs < minFont) { minFont = fs; minFontText = t.textContent.trim().slice(0, 40); }
    }
    out.minFont = minFont; out.minFontText = minFontText;
    // Interactive controls smaller than the target size (inline links in
    // running text are exempt under WCAG 2.5.8, so only controls and links
    // that stand alone are measured).
    out.smallTargets = [];
    for (const el of document.querySelectorAll('input:not([type=hidden]), select, button, textarea')) {
      if (el.closest('.hp')) continue;
      const r = el.getBoundingClientRect();
      if (r.width === 0) continue;
      const min = el.type === 'radio' || el.type === 'checkbox' ? 13 : LIMITS.minTarget;
      if (r.height < min - 0.5) out.smallTargets.push(`${el.tagName.toLowerCase()}[${el.type || ''}] ${el.name || el.value || ''} ${Math.round(r.width)}x${Math.round(r.height)}`);
    }
    // Links: empty text, and the colours of unvisited links.
    out.emptyLinks = [...document.querySelectorAll('a')].filter((a) => !a.textContent.trim() && !a.getAttribute('aria-label')).map((a) => a.outerHTML.slice(0, 80));
    out.linkColors = [...new Set([...document.querySelectorAll('a[href]')].map((a) => getComputedStyle(a).color))];
    // Long lines of running text are hard to read on desktop.
    out.longLines = [];
    for (const p of document.querySelectorAll('p, blockquote')) {
      const cs = getComputedStyle(p);
      const chars = p.getBoundingClientRect().width / (parseFloat(cs.fontSize) * 0.5);
      if (p.textContent.length > 200 && chars > LIMITS.maxLineChars + 25) out.longLines.push(`${p.tagName} ~${Math.round(chars)} chars wide: ${p.textContent.trim().slice(0, 40)}`);
    }
    // Satire: every list row from a satire source carries a visible satire tag.
    out.unlabelledSatire = [...document.querySelectorAll('li')].filter((li) => /The Daily Spoof/.test(li.textContent) && !li.querySelector('.sat') && !/\[satire\]/.test(li.textContent)).map((li) => li.textContent.trim().slice(0, 80));
    // Visual flourishes the design forbids.
    out.decor = [];
    for (const el of document.querySelectorAll('body *')) {
      const cs = getComputedStyle(el);
      if (cs.boxShadow !== 'none') out.decor.push(`box-shadow on ${el.tagName}`);
      if (parseFloat(cs.borderTopLeftRadius) > 0 && !['INPUT', 'SELECT', 'BUTTON', 'TEXTAREA'].includes(el.tagName) && !el.matches('.chip, .sat')) out.decor.push(`rounded ${el.tagName}`);
      if (cs.animationName !== 'none' || (cs.transitionDuration !== '0s' && cs.transitionProperty !== 'all')) out.decor.push(`animation on ${el.tagName}`);
    }
    out.decor = [...new Set(out.decor)].slice(0, 5);
    out.bg = getComputedStyle(document.body).backgroundColor;
    out.fontFamily = getComputedStyle(document.body).fontFamily;
    out.text = document.body.innerText.slice(0, 20000);
    out.hrefs = [...document.querySelectorAll('a[href]')].map((a) => a.href);
    return out;
  }, { LIMITS });
}

async function checkPage(browser, vpName, name, url, expectStatus = 200) {
  const ctx = await browser.newContext({ viewport: { width: VIEWPORTS[vpName].width, height: VIEWPORTS[vpName].height },
    isMobile: !!VIEWPORTS[vpName].isMobile, hasTouch: !!VIEWPORTS[vpName].hasTouch, bypassCSP: true });
  const page = await ctx.newPage();
  const errors = [];
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  page.on('pageerror', (e) => errors.push(e.message));
  let bytes = 0;
  const external = [];
  page.on('response', async (r) => {
    try { bytes += (await r.body()).length; } catch (e) { /* redirects have no body */ }
    if (!r.url().startsWith(BASE) && !r.url().startsWith('data:')) external.push(r.url());
  });
  const t0 = Date.now();
  const resp = await page.goto(BASE + url, { waitUntil: 'load' });
  const ms = Date.now() - t0;
  const status = resp.status();
  record(name, vpName, 'status', status === expectStatus, `got ${status}, expected ${expectStatus}`);
  record(name, vpName, 'server time', ms < LIMITS.serverMs, `${ms} ms`);
  record(name, vpName, 'page weight', bytes < LIMITS.pageBytes, `${bytes} bytes`);
  if (expectStatus === 404) errors.splice(0, errors.length, ...errors.filter((e) => !/404/.test(e)));
  record(name, vpName, 'no console errors', errors.length === 0, errors.join(' | '));
  record(name, vpName, 'no outside requests', external.length === 0, external.join(' '));
  const d = await inPage(page);
  record(name, vpName, 'no sideways scroll', d.overflowX <= 0, `${d.overflowX}px too wide`);
  record(name, vpName, /reader$|reader, /.test(name) && name !== 'reader' ? 'only the reader script' : 'no JavaScript', /reader$|reader, /.test(name) && name !== 'reader' ? d.scripts === 2 : d.scripts === 0, `${d.scripts} script tags`);
  record(name, vpName, 'no images (outside articles)', d.images.length === 0 || name === 'reader', d.images.join(' '));
  const cssLines = d.styles.join('\n').split('\n').filter((l) => l.trim()).length;
  record(name, vpName, 'CSS under 50 lines', cssLines <= LIMITS.cssLines && d.extCss === 0, `${cssLines} lines, ${d.extCss} external sheets`);
  // Morning Mist: a pale grey-green page, the self-hosted Inter font with
  // the system font as its fallback.
  record(name, vpName, 'mist background', /rgb\(243, 245, 243\)|rgb\(255, 255, 255\)|rgba\(0, 0, 0, 0\)/.test(d.bg), d.bg);
  record(name, vpName, 'site font', /Inter/.test(d.fontFamily) && /system-ui|-apple-system/.test(d.fontFamily), d.fontFamily);
  record(name, vpName, 'html lang', !!d.lang, 'missing');
  record(name, vpName, 'has title', d.title.length > 0 && d.title.length < 90, JSON.stringify(d.title));
  record(name, vpName, 'one h1', d.h1.length === 1, `${d.h1.length}: ${d.h1.join(' / ')}`);
  const skipped = d.headings.find((h, i) => i > 0 && h > d.headings[i - 1] + 1);
  record(name, vpName, 'heading order', !skipped && (d.headings[0] || 1) === 1, d.headings.join(','));
  record(name, vpName, `text at least ${LIMITS.minFontPx}px`, d.minFont >= LIMITS.minFontPx, `${d.minFont}px: "${d.minFontText}"`);
  record(name, vpName, 'control size', d.smallTargets.length === 0, d.smallTargets.join('; '));
  record(name, vpName, 'no empty links', d.emptyLinks.length === 0, d.emptyLinks.join(' '));
  // Links stay in the Morning Mist palette: sage, visited plum, muted grey
  // (navigation and meta), chip green and the masthead ink.
  const palette = /rgb\((47, 93, 78|91, 79, 122|93, 107, 100|60, 90, 78|36, 48, 43)\)/;
  record(name, vpName, 'palette link colours', d.linkColors.every((c) => palette.test(c)), d.linkColors.join(' '));
  record(name, vpName, 'satire labelled', d.unlabelledSatire.length === 0, d.unlabelledSatire.join(' | '));
  record(name, vpName, 'no shadows/rounding/animation', d.decor.length === 0, d.decor.join('; '));
  if (vpName === 'desktop') record(name, vpName, 'readable line length', d.longLines.length === 0, d.longLines.slice(0, 3).join('; '));
  record(name, vpName, 'no server error text', !/Traceback|Internal Server Error|jinja2|undefined|\(\s+of\b|\{\{/.test(d.text), d.text.match(/.{0,40}(Traceback|Internal Server Error|jinja2|undefined|\(\s+of\b|\{\{).{0,40}/)?.[0]);

  // Accessibility: axe-core, WCAG 2.2 A and AA.
  await page.addScriptTag({ content: AXE }).catch(() => {});
  const axe = await page.evaluate(async () => {
    document.querySelectorAll('script').forEach((s) => s.setAttribute('data-harness', '1'));
    const r = await window.axe.run(document, { runOnly: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'] });
    return r.violations.map((v) => `${v.id} (${v.impact}, ${v.nodes.length}): ${v.nodes.slice(0, 2).map((n) => n.target.join(' ')).join(', ')}`);
  }).catch((e) => [`axe failed: ${e.message}`]);
  record(name, vpName, 'accessibility (axe)', axe.length === 0, axe.join(' || '));

  const shot = path.join(OUT, `${vpName}-${name.replace(/[^a-z0-9]+/gi, '-')}.png`);
  await page.screenshot({ path: shot, fullPage: true });
  await ctx.close();
  return d.hrefs;
}

async function flows(browser) {
  const ctx = await browser.newContext({ viewport: { width: 375, height: 740 } });
  const page = await ctx.newPage();
  const f = 'flows';
  // Answer today's quiz and see the marked results.
  await page.goto(BASE + '/quiz');
  const radios = await page.$$('input[type=radio]');
  record(f, 'phone', 'quiz has radio options', radios.length >= 4, `${radios.length} radios`);
  const groups = await page.$$eval('input[type=radio]', (rs) => [...new Set(rs.map((r) => r.name))]);
  for (const [n, g] of groups.entries()) await page.check(`input[name="${g}"] >> nth=${n === 0 ? 1 : 0}`);
  await Promise.all([page.waitForNavigation(), page.click('form [type=submit]')]);
  const body = await page.innerText('body');
  record(f, 'phone', 'quiz shows score', /\d+\s*(of|\/)\s*\d+/.test(body), body.slice(0, 200));
  record(f, 'phone', 'quiz marks answers', /right|correct/i.test(body) && /wrong/i.test(body), body.slice(0, 300));
  await page.screenshot({ path: path.join(OUT, 'flow-quiz-result.png'), fullPage: true });
  // Submitting with nothing chosen should not crash.
  await page.goto(BASE + '/quiz');
  const r0 = await Promise.all([page.waitForNavigation(), page.click('form [type=submit]')]).then(() => page.innerText('body'));
  record(f, 'phone', 'empty quiz submit is handled', !/Internal Server Error|Traceback/.test(r0), r0.slice(0, 200));
  // Date form: a BCE range through the visible form.
  await page.goto(BASE + '/');
  await page.fill('input[name=from]', '500 bce');
  await page.fill('input[name=to]', '1500');
  await Promise.all([page.waitForNavigation(), page.click('form.ctl [type=submit], form [type=submit] >> nth=0')]);
  const u = new URL(page.url());
  record(f, 'phone', 'date form keeps a shareable URL', u.searchParams.get('from') === '500 bce', page.url());
  record(f, 'phone', 'date form finds history', /Marathon|Rome|Magna/.test(await page.innerText('body')), page.url());
  // Search from the box, then remove the search with its ✕ link.
  await page.goto(BASE + '/');
  await page.fill('input[name=q]', 'central bank');
  await Promise.all([page.waitForNavigation(), page.click('form[role=search] [type=submit] >> nth=0')]);
  const sres = await page.innerText('main');
  record(f, 'phone', 'search finds the story', /Central bank holds/.test(sres) && /2 items/.test(sres), sres.slice(0, 300));
  await Promise.all([page.waitForNavigation(), page.click('a[aria-label^="remove"]')]);
  record(f, 'phone', 'search ✕ removes it', !new URL(page.url()).searchParams.get('q'), page.url());
  // Hide a source, then check it is gone from the home page.
  await page.goto(BASE + `/source/${INFO.satire_feed || 1}?action=hide&next=/`);
  await Promise.all([page.waitForNavigation(), page.click('form [type=submit] >> nth=0')]);
  const hidden = !(await page.innerText('body')).includes('The Daily Spoof');
  record(f, 'phone', 'hidden source disappears', hidden, 'still listed');
  // Speed reader: play, words advance, pause, skip a story.
  await page.goto(BASE + '/today/read');
  const first = await page.innerText('#rv');
  await page.click('#bplay');
  await page.waitForTimeout(1500);
  const moving = await page.innerText('#rv');
  const prog = +(await page.getAttribute('#rg', 'value')) || await page.$eval('#rg', (e) => e.value);
  record(f, 'phone', 'speed reader advances', moving !== first && prog > 2, `word "${moving}", progress ${prog}`);
  await page.click('#bplay');
  const paused = await page.$eval('#rg', (e) => e.value);
  await page.waitForTimeout(800);
  record(f, 'phone', 'speed reader pauses', paused === await page.$eval('#rg', (e) => e.value), 'kept moving');
  const s1 = await page.innerText('#rs');
  await page.click('#bnt');
  const s2 = await page.innerText('#rs');
  record(f, 'phone', 'speed reader skips a story', s2 !== s1 && /story 2 of/.test(s2), s2);
  await page.click('#bnx');
  record(f, 'phone', 'speed reader skips a section', /^Small talk/.test(await page.innerText('#rs')), await page.innerText('#rs'));
  await page.selectOption('#wpm', '3000');
  await page.click('[data-sec="Need to know"]');
  await page.waitForTimeout(250);
  await page.click('#bplay');
  record(f, 'phone', 'speed reader jumps to a section and plays at 3000 wpm', /^Need to know/.test(await page.innerText('#rs')) && (await page.$eval('#rg', (e) => e.value)) > 3, await page.innerText('#rs'));
  await page.screenshot({ path: path.join(OUT, 'flow-speed-reader.png'), fullPage: true });
  // Headline reader: play the list, stop on a headline, read its article,
  // come back and carry on from the next headline.
  await page.goto(BASE + '/');
  await page.click('text=speed-read these headlines');
  record(f, 'phone', 'list links to the headline reader', /read=1/.test(page.url()), page.url());
  await page.selectOption('#wpm', '1500');
  await page.click('#bnt'); await page.click('#bnt');
  const h3 = await page.innerText('#rs');
  record(f, 'phone', 'headline reader skips headlines', /headline 3 of/.test(h3), h3);
  await page.click('#bart');
  await page.waitForLoadState('load');
  record(f, 'phone', 'stop opens the article in the app', /\/i\/\d+\?back=/.test(page.url()), page.url());
  await page.click('text=← keep speed-reading');
  await page.waitForTimeout(700);
  const h4 = await page.innerText('#rs');
  record(f, 'phone', 'coming back carries on from the next headline, playing', /headline 4 of|headline 5 of/.test(h4) && (await page.$eval('#bplay', (e) => e.value)) === 'pause', `${h4} / ${await page.$eval('#bplay', (e) => e.value)}`);
  await page.click('#bplay');
  // (A fresh session: an earlier flow hid the satire source in this one.)
  const fresh = await browser.newPage();
  await fresh.goto(BASE + '/c/satire?read=1');
  const rm = await fresh.innerText('#rm', { timeout: 5000 }).catch(() => '(no reader)');
  record(f, 'phone', 'satire stays labelled while speed-reading', rm.toLowerCase().includes('[satire]'), rm);
  await fresh.close();
  await page.screenshot({ path: path.join(OUT, 'flow-headline-reader.png'), fullPage: true });
  // Log in with the demo account.
  await page.goto(BASE + '/login');
  const forms = await page.$$('form');
  await page.fill('form >> nth=0 >> input[name=username]', 'demo');
  await page.fill('form >> nth=0 >> input[name=password]', 'demo-password');
  await Promise.all([page.waitForNavigation(), page.click('form >> nth=0 >> [type=submit]')]);
  record(f, 'phone', 'login works', (await page.innerText('body')).includes('demo'), `forms: ${forms.length}`);
  await ctx.close();
}

async function crawl(hrefs) {
  // Every internal link found on the pages must answer without an error.
  const seen = new Set();
  const bad = [];
  for (const h of hrefs) {
    if (!h.startsWith(BASE)) continue;
    const u = h.split('#')[0];
    if (seen.has(u) || seen.size > 400) continue;
    seen.add(u);
    const r = await fetch(u, { redirect: 'manual' });
    if (r.status >= 400 && !u.includes('/no/such/page')) bad.push(`${r.status} ${u.slice(BASE.length)}`);
  }
  record('all pages', '-', `internal links answer (${seen.size} checked)`, bad.length === 0, bad.slice(0, 10).join(', '));
}

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();
  const hrefs = [];
  for (const [name, url, status] of PAGES) {
    for (const vp of Object.keys(VIEWPORTS)) {
      try { hrefs.push(...await checkPage(browser, vp, name, url, status)); }
      catch (e) { record(name, vp, 'page loads', false, e.message); }
    }
  }
  try { await flows(browser); } catch (e) { record('flows', 'phone', 'flows run', false, e.message); }
  await crawl(hrefs);
  await browser.close();

  const failed = results.filter((r) => !r.ok);
  // Group identical failures so the report reads as a to-do list.
  const groups = {};
  for (const r of failed) {
    const k = `${r.check} | ${r.detail.replace(/\d+ ms|\d+ bytes/g, '#')}`;
    (groups[k] = groups[k] || []).push(`${r.page} (${r.vp})`);
  }
  const lines = [`${results.length - failed.length}/${results.length} checks passed`, ''];
  for (const [k, where] of Object.entries(groups)) lines.push(`FAIL ${k}\n     on: ${where.join(', ')}`);
  fs.writeFileSync(path.join(OUT, 'report.json'), JSON.stringify(results, null, 1));
  fs.writeFileSync(path.join(OUT, 'report.txt'), lines.join('\n') + '\n');
  console.log(lines.join('\n'));
  process.exit(failed.length ? 1 : 0);
})();
