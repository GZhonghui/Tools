// ==UserScript==
// @name         Telegram Web 复制链接预览文字
// @namespace    local.telegram-copy-preview
// @version      1.0.0
// @description  在 Telegram Web（K 版和 A 版）的链接预览卡片上显示「复制」按钮，复制未截断的预览标题和正文，例如 Twitter 推文。
// @author       GZhonghui
// @homepageURL  https://github.com/GZhonghui/Tools
// @match        https://web.telegram.org/*
// @grant        none
// @run-at       document-idle
// @noframes
// ==/UserScript==

/*
 * 使用：安装到 Tampermonkey，鼠标移到链接预览卡片上，点右上角的「复制」。
 * 复制内容为“标题 + 空行 + 正文”，缺少其中一项时只复制另一项。
 * 也可以不装油猴，直接把整个文件粘贴到控制台运行，刷新页面后失效。
 *
 * 文字来源：卡片上显示的长文会被 Telegram 截断，所以优先读取原始数据：
 * - K 版（/k/）：从页面的 window.apiManagerProxy 查询消息。需要访问页面自身的
 *   window，因此 @grant 必须保持 none。
 * - A 版（/a/）：从 Telegram 写入 IndexedDB 的缓存中按链接查找。缓存约 5 秒更新一次，
 *   刚出现的消息可能还查不到；设了本地密码时没有这份缓存。
 * - 以上都拿不到时，改为复制卡片上显示的文字；如果结尾是省略号，按钮会提示“可能不全”。
 *
 * 限制：依赖 Telegram Web 的类名和内部数据结构，网页改版后可能需要调整。
 */

(() => {
  'use strict';

  // 防止重复运行（例如装了油猴，又在控制台粘贴了一次）
  if (window.__tgCopyPreview) return;
  window.__tgCopyPreview = true;

  // K 版是 .webpage，A 版是 .WebPage（类名区分大小写）
  const CARD = '.bubble .webpage, .WebPage';

  // ---------- 取文字 ----------

  // K 版：页面上挂着 window.apiManagerProxy，可以直接查到消息原始数据
  function fromK(card) {
    const { mid, peerId } = card.closest('.bubble')?.dataset ?? {};
    const page = window.apiManagerProxy?.getMessageByPeer(peerId, Number(mid))?.media?.webpage;
    return page && { title: page.title || page.author, text: page.description };
  }

  // A 版：内存数据拿不到，改读它写进 IndexedDB 的缓存
  async function fromA(card) {
    const href = card.querySelector('a.site-name')?.href;
    if (!href) return;
    // 多账号时，第 1 个账号的缓存键没有后缀，其余账号以 _序号 结尾
    const slot = Number(new URLSearchParams(location.search).get('account')) || 1;
    const state = await readCache(slot === 1 ? 'tt-global-state' : `tt-global-state_${slot}`);
    const page = Object.values(state?.messages?.webPageById ?? {})
      .find((p) => p.description && sameUrl(p.url, href));
    return page && { title: page.title, text: page.description };
  }

  // 读取 A 版缓存中的一项；任何一步失败都返回 undefined，由调用方兜底
  function readCache(key) {
    return new Promise((resolve) => {
      const open = indexedDB.open('tt-data');
      // 库不存在时放弃，避免替 Telegram 建出一个空库
      open.onupgradeneeded = () => open.transaction.abort();
      open.onerror = () => resolve();
      open.onsuccess = () => {
        const db = open.result;
        const done = (value) => { db.close(); resolve(value); };
        try {
          const req = db.transaction('store').objectStore('store').get(key);
          req.onsuccess = () => done(req.result);
          req.onerror = () => done();
        } catch {
          done();
        }
      };
    });
  }

  // 比较链接时忽略 http / https 和末尾斜杠的差异
  function sameUrl(a, b) {
    const norm = (u) => String(u).replace(/^https?:\/\//i, '').replace(/\/$/, '');
    return norm(a) === norm(b);
  }

  // 兜底：直接读卡片上显示的文字，长文会被 Telegram 截断
  function fromDom(card) {
    const read = (selector) => {
      const el = card.querySelector(selector)?.cloneNode(true);
      if (!el) return '';
      el.querySelectorAll('br').forEach((br) => br.replaceWith('\n'));
      el.querySelectorAll('img[alt]').forEach((img) => img.replaceWith(img.alt)); // emoji
      return el.textContent.trim();
    };
    return {
      title: read('.webpage-title, .site-title'),
      text: read('.webpage-text, .site-description'),
    };
  }

  // 返回 { content: 要复制的文字, truncated: 是否可能被截断 }
  async function getPreview(card) {
    let page;
    try {
      page = card.matches('.webpage') ? fromK(card) : await fromA(card);
    } catch (err) {
      console.warn('[复制预览] 读取原始数据失败，改用页面上的文字', err);
    }
    const full = Boolean(page?.text);
    if (!full) page = fromDom(card);
    return {
      content: [page.title, page.text].filter(Boolean).join('\n\n'),
      truncated: !full && /(\.\.\.|…)$/.test(page.text),
    };
  }

  // ---------- 按钮 ----------

  // 全页共用一个按钮，移到哪张卡片就定位到哪张，不改动 Telegram 自己的 DOM
  const btn = document.createElement('button');
  btn.textContent = '复制';
  btn.style.cssText = `
    position: fixed; z-index: 99999; display: none;
    padding: 3px 10px; border: 0; border-radius: 6px;
    font: 13px/1.5 sans-serif; color: #fff; background: rgba(0, 0, 0, .7); cursor: pointer;
  `;
  document.body.append(btn);

  let current; // 按钮当前对应的卡片
  let timer;   // 复制后自动隐藏按钮的定时器

  function hide() {
    clearTimeout(timer);
    current = undefined;
    btn.style.display = 'none';
  }

  function show(card) {
    if (card === current) return;
    clearTimeout(timer);
    current = card;
    btn.textContent = '复制';
    btn.style.display = 'block';
    const rect = card.getBoundingClientRect();
    btn.style.top = `${Math.max(rect.top + 4, 64)}px`; // 卡片顶部滚出屏幕时，停在聊天标题栏下方
    btn.style.right = `${document.documentElement.clientWidth - rect.right + 4}px`;
  }

  // 消息列表会动态增删，所以在 document 上统一监听，不逐张卡片绑定
  document.addEventListener('mouseover', (e) => {
    if (e.target === btn) return;
    const card = e.target.closest?.(CARD);
    if (card) show(card);
    else hide();
  });
  // 按钮是固定定位，不会跟着滚动；scroll 不冒泡，需要在捕获阶段监听
  document.addEventListener('scroll', hide, true);

  btn.addEventListener('click', async (e) => {
    e.stopPropagation();
    if (!current) return;
    const { content, truncated } = await getPreview(current);
    try {
      if (!content) throw new Error('这张卡片没有文字');
      await navigator.clipboard.writeText(content);
      btn.textContent = truncated ? '已复制（可能不全）' : '已复制';
    } catch (err) {
      console.error('[复制预览]', err, `\n${content}`);
      btn.textContent = content ? '失败，文字已打印到控制台' : '没有文字';
    }
    clearTimeout(timer);
    timer = setTimeout(hide, 1500);
  });
})();
