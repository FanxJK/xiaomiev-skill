#!/usr/bin/env node
/**
 * 把年度报告 HTML 导出为 A4 PDF（无头 Chrome + CDP，保留背景色/图表）。
 *
 * 用法:
 *   node scripts/export_annual_report_pdf.mjs [年度报告.html] [输出.pdf]
 * 默认读取 assets/annual-report-template.html，默认输出同名 .pdf。
 *
 * 依赖: Node 22+（全局 WebSocket）与本机 Chrome / Chromium。
 *       可用 CHROME_BIN 指定浏览器路径。
 */
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const skillDir = resolve(here, '..');
const html = resolve(process.argv[2] || join(skillDir, 'assets', 'annual-report-template.html'));
const pdf = resolve(process.argv[3] || html.replace(/\.html?$/i, '') + '.pdf');

const CHROME_CANDIDATES = [
  process.env.CHROME_BIN,
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/Applications/Chromium.app/Contents/MacOS/Chromium',
  '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
  '/usr/bin/google-chrome',
  '/usr/bin/chromium',
  '/usr/bin/chromium-browser',
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
].filter(Boolean);
const CHROME = CHROME_CANDIDATES.find((p) => existsSync(p));

const port = 9300 + Math.floor(Math.random() * 400);
const profile = mkdtempSync(join(tmpdir(), 'xiaomiev-report-chrome-'));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

if (!existsSync(html)) {
  console.error('找不到报告 HTML:', html);
  process.exit(1);
}
if (!CHROME) {
  console.error('找不到 Chrome/Chromium，可用环境变量 CHROME_BIN 指定路径');
  process.exit(1);
}
if (typeof WebSocket === 'undefined') {
  console.error('需要 Node 22+（全局 WebSocket 不可用）');
  process.exit(1);
}

const chrome = spawn(CHROME, [
  '--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run',
  '--no-default-browser-check', '--disable-extensions',
  `--user-data-dir=${profile}`, `--remote-debugging-port=${port}`, 'about:blank',
], { stdio: 'ignore' });

let ws;
const cleanup = () => {
  try { ws?.close(); } catch {}
  try { chrome.kill('SIGTERM'); } catch {}
  try { rmSync(profile, { recursive: true, force: true }); } catch {}
};

async function waitForDevtools() {
  for (let i = 0; i < 150; i++) {
    try {
      const r = await fetch(`http://127.0.0.1:${port}/json/version`);
      if (r.ok) return;
    } catch {}
    await sleep(100);
  }
  throw new Error('Chrome DevTools 端口没有起来');
}

let seq = 0;
const pending = new Map();
const eventWaiters = new Map();
function send(method, params = {}) {
  return new Promise((res, rej) => {
    const id = ++seq;
    pending.set(id, { res, rej });
    ws.send(JSON.stringify({ id, method, params }));
  });
}
function once(method, timeoutMs = 20000) {
  return new Promise((res, rej) => {
    const t = setTimeout(() => { eventWaiters.delete(method); rej(new Error(`等待 ${method} 超时`)); }, timeoutMs);
    eventWaiters.set(method, (p) => { clearTimeout(t); res(p); });
  });
}

try {
  await waitForDevtools();
  const fileUrl = pathToFileURL(html).href;
  const target = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(fileUrl)}`, { method: 'PUT' })).json();

  await new Promise((resolveOpen, reject) => {
    ws = new WebSocket(target.webSocketDebuggerUrl);
    ws.onopen = () => resolveOpen();
    ws.onerror = () => reject(new Error('WebSocket 连接失败'));
  });
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id);
      pending.delete(m.id);
      m.error ? rej(new Error(m.error.message)) : res(m.result);
    } else if (m.method && eventWaiters.has(m.method)) {
      const cb = eventWaiters.get(m.method);
      eventWaiters.delete(m.method);
      cb(m.params);
    }
  };

  await send('Page.enable');
  const loaded = once('Page.loadEventFired');
  await send('Page.navigate', { url: fileUrl });
  await loaded;
  // 等字体与脚本渲染（图表在 DOMContentLoaded 后同步生成）
  await send('Runtime.evaluate', {
    expression: 'document.fonts.ready.then(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))))',
    awaitPromise: true,
  });
  await sleep(400);

  const { data } = await send('Page.printToPDF', {
    printBackground: true,
    preferCSSPageSize: true,
    displayHeaderFooter: false,
    scale: 1,
  });
  writeFileSync(pdf, Buffer.from(data, 'base64'));
  console.log('已导出', pdf);
} catch (err) {
  console.error('导出失败:', err.message);
  process.exitCode = 1;
} finally {
  cleanup();
  await sleep(200);
  process.exit(process.exitCode || 0);
}
