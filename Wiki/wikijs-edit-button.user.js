// ==UserScript==
// @name         Wiki.js 编辑按钮
// @namespace    local.wikijs-edit-button
// @version      1.0.0
// @description  在 wiki.gzher.com 的页面右下角显示一个小巧的编辑按钮。
// @author       GZhonghui
// @homepageURL  https://github.com/GZhonghui/Tools
// @match        https://wiki.gzher.com/*
// @run-at       document-end
// @grant        window.onurlchange
// @noframes
// ==/UserScript==

(() => {
  'use strict';

  if (location.origin !== 'https://wiki.gzher.com') return;

  const editLink = document.createElement('a');
  editLink.textContent = '编辑';
  editLink.title = '编辑当前页面';
  editLink.style.cssText = `
    position: fixed;
    right: max(12px, env(safe-area-inset-right));
    bottom: max(12px, env(safe-area-inset-bottom));
    z-index: 2001;
    padding: 6px 10px;
    border-radius: 6px;
    background: #245789;
    color: #fff;
    font: 500 14px/20px system-ui, sans-serif;
    text-decoration: none;
  `;

  function updateEditLink() {
    const url = new URL(location.href);
    if (url.pathname === '/' || /^\/_edit(?:\/|$)/.test(url.pathname)) {
      editLink.remove();
      return;
    }

    url.pathname = '/_edit' + url.pathname;
    editLink.href = url.href;
    if (!editLink.isConnected) document.body.append(editLink);
  }

  window.addEventListener('urlchange', updateEditLink);
  updateEditLink();
})();
