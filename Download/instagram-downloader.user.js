// ==UserScript==
// @name         Instagram 帖子与主页批量下载器
// @namespace    local.instagram-downloader
// @version      1.4.0
// @description  在 Instagram 用户主页批量下载全部普通帖子，在帖子页面下载当前帖子；支持开关“包含视频”与“包含协作者帖子（非原作者）”；支持只导出文件名清单，以及导入已下载清单做增量下载；在用户的 Reels 标签页批量下载全部 Reels；普通帖子命名为 用户名_帖子数字ID_01.ext，Reels 命名为 用户名_数字ID.mp4
// @author       GZhonghui
// @homepageURL  https://github.com/GZhonghui/Tools
// @match        https://www.instagram.com/*
// @run-at       document-start
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        unsafeWindow
// @connect      instagram.com
// @connect      cdninstagram.com
// @connect      fbcdn.net
// @connect      *
// ==/UserScript==

(function () {
  'use strict';

  const PAGE_WINDOW = typeof unsafeWindow !== 'undefined' ? unsafeWindow : window;

  // =========================
  // 配置与常量
  // =========================
  const STORAGE_KEYS = {
    includeVideos: 'ig_dl_include_videos',
    includeCollabPosts: 'ig_dl_include_collab_posts',
    pageDelayMs: 'ig_dl_page_delay_ms',
    fileDelayMs: 'ig_dl_file_delay_ms',
    minimized: 'ig_dl_minimized',
    skipListMode: 'ig_dl_skip_list_mode', // 'strict' | 'loose'
  };

  const DEFAULT_IG_APP_ID = '936619743392459';
  const SHORTCODE_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';

  const RESERVED_ROUTES = new Set([
    'p', 'reel', 'reels', 'tv', 'stories', 'explore', 'direct', 'accounts',
    'emails', 'about', 'developer', 'developers', 'legal', 'privacy', 'terms',
    'session', 'challenge', 'consent', 'oauth', 'graphql', 'api', 'static',
    'notifications', 'create', 'your_activity', 'call', 'fxcal', 'nametag',
    'directory', 'lite', 'web', 'download', 'press', 'blog', 'jobs', 'help',
    'support', 'ads', 'business', 'creators', 'channels', 'audio', 'locations',
    'tags', 'popular', 'login', 'signup',
  ]);

  // 运行时捕获状态（被动嗅探页面请求，增强抗改版能力）
  const runtimeState = {
    igAppId: DEFAULT_IG_APP_ID,
    mediaCacheByCode: new Map(),           // shortcode -> raw media object
    mediaCacheByPk: new Map(),             // numeric pk -> raw media object
    userIdByUsername: new Map(),           // lower(username) -> numeric user id
    userPostCountByUsername: new Map(),    // lower(username) -> total post count
    profileStreamByUsername: new Map(),    // lower(username) -> Map<pkOrCode, raw media object>
    profileEndReachedByUsername: new Map(),// lower(username) -> boolean
    gqlProfileReq: new Map(),              // lower(username) -> { url, headers, bodyParams, variables }
    lastGqlTimelineTpl: null,              // 最近一次捕获到的通用主页 GraphQL 模板
  };

  // 防风控冷却参数（长批量任务阶段性休息）
  const COOLDOWN_EVERY_POSTS = 25;
  const COOLDOWN_EVERY_FILES = 50;
  const COOLDOWN_BASE_MS = 5000;
  const COOLDOWN_JITTER_MS = 3000;

  // 单独补查一个帖子的详情失败后，最多再重试几次
  const DETAIL_MAX_RETRIES = 2;

  function createEmptyStats() {
    return {
      postsScanned: 0,
      postsMatched: 0,
      postsFailed: 0,         // 补查详情后仍拿不到媒体列表的帖子
      postsSkippedReels: 0,   // Reels 始终不下载，与“包含视频”开关无关
      postsSkippedCollab: 0,  // 当前账号只是协作者，不是原作者
      postsSkippedByList: 0,  // 宽松模式：帖子 ID 已在清单中
      postsLookedUp: 0,       // 列表信息不全，单独访问补查过的帖子
      filesDownloaded: 0,
      filesListed: 0,         // 仅导出：已列出的文件名数量
      filesSkippedVideo: 0,   // 未勾选“包含视频”
      filesSkippedByList: 0,  // 严格模式：文件名（忽略后缀）已在清单中
      filesFailed: 0,
    };
  }

  // 从本地 txt 导入的已下载清单；只保存在内存里，刷新页面后需要重新导入
  // { fileName, names: Set<不含后缀的文件名>, postIds: Set<帖子数字ID> }
  let skipList = null;
  let skipListError = '';

  // 下载任务控制状态
  const taskState = {
    running: false,
    paused: false,
    aborted: false,
    mode: null, // 'post' | 'profile' | 'reels'
    action: 'download', // 'download' | 'export'
    targetLabel: '',
    progress: {
      current: 0,
      total: 0,   // 0 表示总数未知
      unit: '帖', // '帖' | '文件'
    },
    stats: createEmptyStats(),
    statusText: '就绪',
    detailText: '',
  };

  // =========================
  // 持久化读写辅助
  // =========================
  function getStoredValue(key, defaultValue) {
    try {
      if (typeof GM_getValue === 'function') {
        return GM_getValue(key, defaultValue);
      }
    } catch (_) {}
    try {
      const raw = localStorage.getItem(key);
      return raw === null ? defaultValue : JSON.parse(raw);
    } catch (_) {
      return defaultValue;
    }
  }

  function setStoredValue(key, value) {
    try {
      if (typeof GM_setValue === 'function') {
        GM_setValue(key, value);
        return;
      }
    } catch (_) {}
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch (_) {}
  }

  // =========================
  // 通用工具函数
  // =========================
  function getCookie(name) {
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const match = document.cookie.match(new RegExp(`(?:^|;\\s*)${escaped}=([^;]*)`));
    return match ? decodeURIComponent(match[1]) : '';
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function cancellableSleep(ms) {
    const step = 150;
    let remaining = ms;
    while (remaining > 0) {
      if (taskState.aborted) throw new AbortError();
      const wait = Math.min(step, remaining);
      await sleep(wait);
      remaining -= wait;
    }
    while (taskState.paused && !taskState.aborted) {
      await sleep(200);
    }
    if (taskState.aborted) throw new AbortError();
  }

  async function sleepWithCountdown(ms, labelPrefix, detailText = null) {
    let remaining = ms;
    while (remaining > 0) {
      if (taskState.aborted) throw new AbortError();
      while (taskState.paused && !taskState.aborted) {
        await sleep(200);
      }
      if (taskState.aborted) throw new AbortError();
      const sec = Math.ceil(remaining / 1000);
      updateStatus(`${labelPrefix}（剩余 ${sec}s）`, detailText);
      const chunk = Math.min(1000, remaining);
      await cancellableSleep(chunk);
      remaining -= chunk;
    }
  }

  class AbortError extends Error {
    constructor() {
      super('用户已停止下载');
      this.name = 'AbortError';
    }
  }

  function sanitizeFilenamePart(str) {
    return String(str || 'instagram')
      .trim()
      .replace(/[\\/:*?"<>|\x00-\x1f]/g, '_')
      .replace(/\.+$/g, '') || 'instagram';
  }

  function normalizePk(val, allowUnsafeNumber = false) {
    if (val === null || val === undefined) return '';
    if (typeof val === 'number') {
      if (!Number.isFinite(val)) return '';
      if (!allowUnsafeNumber && !Number.isSafeInteger(val)) return '';
    }
    const raw = String(val).trim();
    const head = raw.split('_')[0];
    return /^\d+$/.test(head) ? head : '';
  }

  /**
   * Instagram shortcode -> 纯数字 media PK（使用 BigInt 避免 64 位精度丢失）
   * 某些私密/分享链接会在 shortcode 末尾附加 28 位校验后缀，需要先截掉。
   */
  function shortcodeToMediaId(shortcode) {
    if (!shortcode || typeof shortcode !== 'string') return '';
    let code = shortcode.trim();
    if (code.length > 28) {
      code = code.slice(0, -28);
    }
    let id = 0n;
    for (let i = 0; i < code.length; i++) {
      const idx = SHORTCODE_ALPHABET.indexOf(code[i]);
      if (idx === -1) return '';
      id = id * 64n + BigInt(idx);
    }
    return id > 0n ? id.toString() : '';
  }

  /**
   * 识别当前 Instagram 页面类型
   * 返回：
   *  - { type: 'post', shortcode, usernameHint }
   *  - { type: 'profile', username }
   *  - { type: 'reels', username }
   *  - { type: 'other' }
   */
  function detectPageContext(pathname = location.pathname) {
    const clean = (pathname || '/').replace(/\/+$/, '') || '/';
    const parts = clean.split('/').filter(Boolean);

    if (parts.length === 0) return { type: 'other' };

    // 仅匹配普通帖子页面: /p/<shortcode>
    if (parts.length === 2 && parts[0].toLowerCase() === 'p') {
      const code = parts[1];
      if (!RESERVED_ROUTES.has(code.toLowerCase()) && /^[A-Za-z0-9_-]{5,}$/.test(code)) {
        return { type: 'post', shortcode: code, usernameHint: '' };
      }
      return { type: 'other' };
    }

    // 带用户名前缀的普通帖子路径: /<username>/p/<shortcode>
    if (parts.length === 3 && parts[1].toLowerCase() === 'p') {
      const userSeg = parts[0];
      const code = parts[2];
      if (
        !RESERVED_ROUTES.has(userSeg.toLowerCase()) &&
        !RESERVED_ROUTES.has(code.toLowerCase()) &&
        /^[A-Za-z0-9_-]{5,}$/.test(code)
      ) {
        return { type: 'post', shortcode: code, usernameHint: userSeg };
      }
      return { type: 'other' };
    }

    // 仅匹配用户主页主标签（帖子列表页）: /<username>
    const first = parts[0];
    if (
      parts.length === 1 &&
      !RESERVED_ROUTES.has(first.toLowerCase()) &&
      /^[A-Za-z0-9._]{1,30}$/.test(first)
    ) {
      return { type: 'profile', username: first };
    }

    // 用户主页的 Reels 标签页: /<username>/reels
    if (
      parts.length === 2 &&
      parts[1].toLowerCase() === 'reels' &&
      !RESERVED_ROUTES.has(first.toLowerCase()) &&
      /^[A-Za-z0-9._]{1,30}$/.test(first)
    ) {
      return { type: 'reels', username: first };
    }

    return { type: 'other' };
  }

  /** 只看直链路径就能确定的后缀名；路径里没有已知后缀时返回空串 */
  function extensionFromUrl(url) {
    try {
      const pathname = new URL(url).pathname.toLowerCase();
      if (pathname.endsWith('.mp4') || pathname.endsWith('.m4v')) return 'mp4';
      if (pathname.endsWith('.mov')) return 'mov';
      if (pathname.endsWith('.webp')) return 'webp';
      if (pathname.endsWith('.png')) return 'png';
      if (pathname.endsWith('.heic')) return 'heic';
      if (pathname.endsWith('.jpg') || pathname.endsWith('.jpeg')) return 'jpg';
    } catch (_) {}
    return '';
  }

  function inferExtension(url, mediaType, contentType = '') {
    const urlExt = extensionFromUrl(url);
    if (urlExt) return urlExt;

    const ct = (contentType || '').toLowerCase();
    if (ct.includes('video/mp4')) return 'mp4';
    if (ct.includes('image/webp')) return 'webp';
    if (ct.includes('image/png')) return 'png';
    if (ct.includes('image/heic')) return 'heic';
    if (ct.includes('image/jpeg')) return 'jpg';

    return mediaType === 'video' ? 'mp4' : 'jpg';
  }

  // =========================
  // 媒体结构解析（兼容 v1 / XDT / 经典 GraphQL）
  // =========================
  function pickBestImageUrl(node) {
    if (!node) return '';

    // 1. v1 / XDT: image_versions2.candidates
    const candidates = node?.image_versions2?.candidates;
    if (Array.isArray(candidates) && candidates.length > 0) {
      const origW = Number(node.original_width) || 0;
      const origH = Number(node.original_height) || 0;
      if (origW > 0 && origH > 0) {
        const exact = candidates.find(
          (c) => c && c.url && Number(c.width) === origW && Number(c.height) === origH
        );
        if (exact) return exact.url;
      }
      let best = null;
      let bestArea = -1;
      for (const c of candidates) {
        if (!c || !c.url) continue;
        const area = (Number(c.width) || 0) * (Number(c.height) || 0);
        if (area > bestArea) {
          bestArea = area;
          best = c;
        }
      }
      if (best?.url) return best.url;
    }

    // 2. 经典 GraphQL: display_resources / display_url
    const resources = node?.display_resources;
    if (Array.isArray(resources) && resources.length > 0) {
      let best = null;
      let bestArea = -1;
      for (const r of resources) {
        if (!r || !r.src) continue;
        const area = (Number(r.config_width) || 0) * (Number(r.config_height) || 0);
        if (area > bestArea) {
          bestArea = area;
          best = r;
        }
      }
      if (best?.src) return best.src;
    }

    return node.display_url || node.thumbnail_src || '';
  }

  function pickBestVideoUrl(node) {
    if (!node) return '';

    // 1. v1 / XDT: video_versions
    const versions = node?.video_versions;
    if (Array.isArray(versions) && versions.length > 0) {
      let best = null;
      let bestArea = -1;
      for (const v of versions) {
        if (!v || !v.url) continue;
        const area = (Number(v.width) || 0) * (Number(v.height) || 0);
        if (area > bestArea) {
          bestArea = area;
          best = v;
        }
      }
      if (best?.url) return best.url;
    }

    // 2. 经典 GraphQL: video_url
    if (typeof node.video_url === 'string' && node.video_url) {
      return node.video_url;
    }

    return '';
  }

  function isVideoNode(node) {
    if (!node) return false;
    if (node.media_type === 2) return true;
    if (node.is_video === true) return true;
    if (node.__typename === 'GraphVideo') return true;
    if (Array.isArray(node.video_versions) && node.video_versions.length > 0) return true;
    if (typeof node.video_url === 'string' && node.video_url.length > 0) return true;
    return false;
  }

  function extractSingleMediaEntry(node, index) {
    if (isVideoNode(node)) {
      const videoUrl = pickBestVideoUrl(node);
      if (videoUrl) {
        return {
          index,
          type: 'video',
          url: videoUrl,
          ext: inferExtension(videoUrl, 'video'),
        };
      }
      // 列表摘要有时只标明是视频但省略了 video_url / video_versions，标记待补查详情
      return {
        index,
        type: 'video',
        url: '',
        ext: 'mp4',
        missingUrl: true,
      };
    }
    const imageUrl = pickBestImageUrl(node);
    if (imageUrl) {
      return {
        index,
        type: 'image',
        url: imageUrl,
        ext: inferExtension(imageUrl, 'image'),
      };
    }
    return null;
  }

  /**
   * 将任意格式的帖子对象统一解析为标准下载结构：
   * { pk, shortcode, username, authorUsername, authorId, items: [{ index, type, url, ext }], needsDetail }
   */
  function extractPostMedia(rawPost, fallbackUsername = '') {
    if (!rawPost || typeof rawPost !== 'object') return null;

    const shortcode = rawPost.code || rawPost.shortcode || '';
    const pk =
      normalizePk(rawPost.pk) ||
      normalizePk(rawPost.id) ||
      (shortcode ? shortcodeToMediaId(shortcode) : '') ||
      normalizePk(rawPost.pk, true);

    if (!pk) return null;

    const authorUsername =
      rawPost?.user?.username ||
      rawPost?.owner?.username ||
      '';
    const authorId =
      normalizePk(rawPost?.user?.pk) ||
      normalizePk(rawPost?.user?.id) ||
      normalizePk(rawPost?.owner?.pk) ||
      normalizePk(rawPost?.owner?.id) ||
      '';
    const username =
      authorUsername ||
      fallbackUsername ||
      'instagram';

    const items = [];
    let needsDetail = false;

    const isCarousel =
      rawPost.media_type === 8 ||
      rawPost.__typename === 'GraphSidecar' ||
      Number(rawPost.carousel_media_count) > 1;

    // 情况 1: v1 / XDT 多图/混合轮播 carousel_media
    if (Array.isArray(rawPost.carousel_media) && rawPost.carousel_media.length > 0) {
      rawPost.carousel_media.forEach((child, idx) => {
        const entry = extractSingleMediaEntry(child, idx + 1);
        if (entry) items.push(entry);
      });
    }
    // 情况 2: 经典 GraphQL 轮播 edge_sidecar_to_children
    else if (
      Array.isArray(rawPost?.edge_sidecar_to_children?.edges) &&
      rawPost.edge_sidecar_to_children.edges.length > 0
    ) {
      rawPost.edge_sidecar_to_children.edges.forEach((edge, idx) => {
        const entry = extractSingleMediaEntry(edge?.node, idx + 1);
        if (entry) items.push(entry);
      });
    }
    // 情况 3: 是轮播帖但列表接口未返回子项，标记需要补查单帖详情
    else if (isCarousel) {
      needsDetail = true;
    }
    // 情况 4: 单图或单视频
    else {
      const entry = extractSingleMediaEntry(rawPost, 1);
      if (entry) items.push(entry);
    }

    if (items.some((it) => it.missingUrl)) {
      needsDetail = true;
    }

    return { pk, shortcode, username, authorUsername, authorId, items, needsDetail };
  }

  /**
   * 判断该帖子在当前用户主页下是否属于“以协作者身份（非原作者）”参与的共创帖
   */
  function isNonOriginalAuthorPost(post, profileUsername, profileUserId = '') {
    if (!post) return false;
    const targetUser = String(profileUsername || '').trim().toLowerCase();
    const authorUser = String(post.authorUsername || '').trim().toLowerCase();
    if (authorUser && targetUser) {
      return authorUser !== targetUser;
    }
    const targetUid = normalizePk(profileUserId);
    const authorUid = normalizePk(post.authorId);
    if (authorUid && targetUid) {
      return authorUid !== targetUid;
    }
    return false;
  }

  /** index 为 0 时不带序号（Reels 每条只有一个视频，命名为 用户名_ID.mp4） */
  function buildFilename(username, pk, index, ext) {
    const safeUser = sanitizeFilenamePart(username);
    const numPart = index ? `_${String(index).padStart(2, '0')}` : '';
    return `${safeUser}_${pk}${numPart}${ext ? `.${ext}` : ''}`;
  }

  /**
   * 与清单比较时用的文件名，不含后缀：Instagram 可能给同一张图片换后缀（如 .jpg 变成 .png），
   * 而同一帖子的同一序号就是同一个文件
   */
  function buildSkipKey(post, item) {
    return buildFilename(post.username, post.pk, item.index, '');
  }

  /** 按“包含视频”开关筛出帖子里真正要下载的媒体（下载与导出共用，保证两边一致） */
  function selectTargetItems(post, includeVideos) {
    return includeVideos ? post.items : post.items.filter((it) => it.type !== 'video');
  }

  // =========================
  // 已下载清单（导入 txt，用于增量下载）
  // =========================
  /**
   * 从任意文本中提取文件名与帖子 ID。
   * 文本可能来自 ls / ls -l / tree / find 等命令，因此不按行解析，而是按“文件名字符”切词，
   * 这样树形线条、路径、引号、权限和大小等内容都会被自然隔开。
   */
  function parseSkipListText(rawText) {
    // 去掉终端颜色控制符，否则会和文件名粘在一起（如 tree -C、ls --color=always）
    const text = rawText.replace(/\x1b\[[0-9;?]*[A-Za-z]/g, '');

    // 整个词必须完全符合命名格式，保存时去掉后缀；只认图片/视频后缀（或没有后缀），
    // 避免把 xxx_01.jpg.crdownload 之类的未完成文件、xxx_01.json 之类的附属文件算作已有
    const names = new Set();
    for (const token of text.match(/[\p{L}\p{M}\p{N}._-]+/gu) || []) {
      const m = token
        .replace(/^-+/, '')
        .match(/^(.+_\d+_\d{2,})(?:\.(?:jpe?g|png|webp|heic|heif|avif|gif|mp4|m4v|mov))?$/i);
      if (m) names.add(m[1]);
    }

    // 帖子 ID：文件名中的 _ID_01，或单独出现的长数字（位数下限用来排除 ls -l 的文件大小、日期等）
    const postIds = new Set();
    for (const m of text.matchAll(/_(\d+)_\d{2}(?!\d)|\d{15,}/g)) {
      postIds.add(m[1] || m[0]);
    }
    return { names, postIds };
  }

  async function importSkipListFile(file) {
    skipList = null;
    skipListError = '';
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      // Windows PowerShell 的 ls > a.txt 默认写成 UTF-16
      let encoding = 'utf-8';
      if (bytes[0] === 0xff && bytes[1] === 0xfe) encoding = 'utf-16le';
      else if (bytes[0] === 0xfe && bytes[1] === 0xff) encoding = 'utf-16be';

      const parsed = parseSkipListText(new TextDecoder(encoding).decode(bytes));
      if (parsed.names.size === 0 && parsed.postIds.size === 0) {
        skipListError = `${file.name} 中没有识别到文件名或帖子 ID，未导入`;
      } else {
        skipList = { fileName: file.name, ...parsed };
      }
    } catch (err) {
      skipListError = `读取 ${file.name} 失败: ${err.message || err}`;
    }
    renderPanel();
  }

  function getSkipListMode() {
    return getStoredValue(STORAGE_KEYS.skipListMode, 'strict') === 'loose' ? 'loose' : 'strict';
  }

  // =========================
  // 被动网络嗅探（缓存帖子数据 + 捕获活跃 GraphQL 参数）
  // =========================
  function mediaRichnessScore(obj) {
    if (!obj || typeof obj !== 'object') return 0;
    let score = 0;
    if (obj?.user?.username || obj?.owner?.username) score += 2;
    if (Array.isArray(obj.carousel_media) && obj.carousel_media.length > 0) score += 5;
    if (Array.isArray(obj?.edge_sidecar_to_children?.edges) && obj.edge_sidecar_to_children.edges.length > 0) score += 5;
    if (Array.isArray(obj.video_versions) && obj.video_versions.length > 0) score += 4;
    if (obj.video_url) score += 4;
    if (Array.isArray(obj?.image_versions2?.candidates) && obj.image_versions2.candidates.length > 0) score += 3;
    if (obj.display_url) score += 2;
    return score;
  }

  function cacheMediaObject(obj) {
    const code = obj.code || obj.shortcode;
    const pk =
      normalizePk(obj.pk) ||
      normalizePk(obj.id) ||
      (code ? shortcodeToMediaId(code) : '') ||
      normalizePk(obj.pk, true);
    if (!code && !pk) return;

    const newScore = mediaRichnessScore(obj);
    if (newScore < 2) return;

    if (code) {
      const prev = runtimeState.mediaCacheByCode.get(code);
      if (!prev || newScore >= mediaRichnessScore(prev)) {
        runtimeState.mediaCacheByCode.set(code, obj);
      }
    }
    if (pk) {
      const prev = runtimeState.mediaCacheByPk.get(pk);
      if (!prev || newScore >= mediaRichnessScore(prev)) {
        runtimeState.mediaCacheByPk.set(pk, obj);
      }
    }
  }

  /**
   * 兼容标准 JSON、for (;;); 防劫持前缀、以及 Meta Relay 多行 NDJSON 响应
   */
  function parseJsonChunks(text) {
    if (!text || typeof text !== 'string') return [];
    const cleaned = text.replace(/^\s*for\s*\(\s*;\s*;\s*\)\s*;\s*/, '').trim();
    if (!cleaned) return [];
    try {
      return [JSON.parse(cleaned)];
    } catch (_) {}

    const chunks = [];
    for (const line of cleaned.split(/\r?\n/)) {
      const trimmed = line.trim();
      if (!trimmed || (trimmed[0] !== '{' && trimmed[0] !== '[')) continue;
      try {
        chunks.push(JSON.parse(trimmed));
      } catch (_) {}
    }
    return chunks;
  }

  function recordProfileStreamNode(username, node) {
    if (!username || !node || typeof node !== 'object') return;
    const lower = username.toLowerCase();
    const key = normalizePk(node.pk || node.id) || node.code || node.shortcode;
    if (!key) return;
    let map = runtimeState.profileStreamByUsername.get(lower);
    if (!map) {
      map = new Map();
      runtimeState.profileStreamByUsername.set(lower, map);
    }
    const prev = map.get(key);
    if (!prev || mediaRichnessScore(node) >= mediaRichnessScore(prev)) {
      map.set(key, node);
    }
  }

  function nodeHasCoauthor(node, lowerUsername) {
    if (!node || !lowerUsername) return false;
    const lists = [node.coauthor_producers, node.invited_coauthor_producers];
    for (const list of lists) {
      if (!Array.isArray(list)) continue;
      for (const u of list) {
        if (typeof u?.username === 'string' && u.username.toLowerCase() === lowerUsername) {
          return true;
        }
      }
    }
    return false;
  }

  function captureTimelineConnection(conn, reqMeta = null) {
    if (!conn || !Array.isArray(conn.edges)) return;

    let parsedVars = null;
    let uname = '';
    if (reqMeta?.bodyParams) {
      try {
        const rawVars = reqMeta.bodyParams.get('variables');
        if (rawVars) {
          parsedVars = JSON.parse(rawVars);
          uname = parsedVars?.username || parsedVars?.data?.username || '';
        }
      } catch (_) {}
    }

    // SSR 场景无请求参数，且首帖可能是别人发起的共创帖：优先校验当前主页用户是否出现在作者或协作者中
    if (!uname) {
      const ctx = detectPageContext();
      const ctxLower = ctx.type === 'profile' ? ctx.username.toLowerCase() : '';
      if (ctxLower) {
        const matchesCtx = conn.edges.some((edge) => {
          const n = edge?.node;
          if (!n) return false;
          const u = (n?.user?.username || n?.owner?.username || '').toLowerCase();
          return u === ctxLower || nodeHasCoauthor(n, ctxLower);
        });
        if (matchesCtx) {
          uname = ctx.username;
        }
      }
    }

    if (!uname) {
      const counts = new Map();
      let bestU = '';
      let bestCount = 0;
      for (const edge of conn.edges) {
        const u = edge?.node?.user?.username || edge?.node?.owner?.username;
        if (!u) continue;
        const lowerU = u.toLowerCase();
        const nextCount = (counts.get(lowerU) || 0) + 1;
        counts.set(lowerU, nextCount);
        if (nextCount > bestCount) {
          bestCount = nextCount;
          bestU = u;
        }
      }
      uname = bestU;
    }

    if (!uname) {
      const ctx = detectPageContext();
      if (ctx.type === 'profile') uname = ctx.username;
    }

    const lower = uname ? uname.toLowerCase() : '';
    for (const edge of conn.edges) {
      if (edge?.node) {
        cacheMediaObject(edge.node);
        if (lower) recordProfileStreamNode(lower, edge.node);
      }
    }

    if (lower && conn.page_info && conn.page_info.has_next_page === false) {
      runtimeState.profileEndReachedByUsername.set(lower, true);
    }

    if (reqMeta?.bodyParams && parsedVars) {
      const tpl = {
        url: reqMeta.url,
        headers: reqMeta.headers || {},
        bodyParams: new URLSearchParams(reqMeta.bodyParams.toString()),
        variables: parsedVars,
        hasAfterParam: Object.prototype.hasOwnProperty.call(parsedVars, 'after'),
      };
      if (lower) {
        const prev = runtimeState.gqlProfileReq.get(lower);
        // 优先保留带 after 参数的分页查询模板（如 PolarisProfilePostsTabContentQuery_connection）
        if (!prev || (tpl.hasAfterParam && !prev.hasAfterParam) || Boolean(parsedVars.after)) {
          runtimeState.gqlProfileReq.set(lower, tpl);
        }
      }
      if (typeof parsedVars.username === 'string' && parsedVars.username) {
        if (!runtimeState.lastGqlTimelineTpl || tpl.hasAfterParam || Boolean(parsedVars.after)) {
          runtimeState.lastGqlTimelineTpl = tpl;
        }
      }
    }
  }

  function ingestJsonPayload(root, reqMeta = null) {
    if (!root || typeof root !== 'object') return;

    // 优先检查顶层主页 GraphQL timeline 连接
    try {
      const topTimeline = root?.data?.xdt_api__v1__feed__user_timeline_graphql_connection;
      if (topTimeline) {
        captureTimelineConnection(topTimeline, reqMeta);
      }
    } catch (_) {}

    // 有界广度优先扫描，提取媒体对象、用户 ID、总帖数与嵌套 timeline 连接
    const queue = [root];
    const visited = new Set();
    let scannedNodes = 0;
    const MAX_SCAN = 3500;

    while (queue.length > 0 && scannedNodes < MAX_SCAN) {
      const cur = queue.shift();
      if (!cur || typeof cur !== 'object' || visited.has(cur)) continue;
      visited.add(cur);
      scannedNodes++;

      if (Array.isArray(cur)) {
        for (let i = 0; i < cur.length; i++) {
          if (cur[i] && typeof cur[i] === 'object') queue.push(cur[i]);
        }
        continue;
      }

      // 捕获嵌套在 SSR / Relay defer 块中的主页 timeline
      if (cur.xdt_api__v1__feed__user_timeline_graphql_connection) {
        try {
          captureTimelineConnection(cur.xdt_api__v1__feed__user_timeline_graphql_connection, reqMeta);
        } catch (_) {}
      }

      // 检测用户信息
      if (
        typeof cur.username === 'string' &&
        cur.username &&
        (cur.pk || cur.id) &&
        ('follower_count' in cur ||
          'edge_followed_by' in cur ||
          'biography' in cur ||
          'profile_pic_url' in cur ||
          'media_count' in cur)
      ) {
        const uid = normalizePk(cur.pk || cur.id);
        const lowerUname = cur.username.toLowerCase();
        if (uid) {
          runtimeState.userIdByUsername.set(lowerUname, uid);
        }
        const postCount =
          typeof cur?.edge_owner_to_timeline_media?.count === 'number'
            ? cur.edge_owner_to_timeline_media.count
            : typeof cur.media_count === 'number'
              ? cur.media_count
              : null;
        if (postCount !== null && postCount >= 0) {
          runtimeState.userPostCountByUsername.set(lowerUname, postCount);
        }
        if (Array.isArray(cur?.edge_owner_to_timeline_media?.edges)) {
          for (const edge of cur.edge_owner_to_timeline_media.edges) {
            if (edge?.node) {
              cacheMediaObject(edge.node);
              recordProfileStreamNode(lowerUname, edge.node);
            }
          }
        }
      }

      // 检测帖子对象
      if (
        (typeof cur.code === 'string' || typeof cur.shortcode === 'string') &&
        (cur.image_versions2 || cur.carousel_media || cur.video_versions || cur.display_url || cur.edge_sidecar_to_children)
      ) {
        cacheMediaObject(cur);
      }

      for (const key of Object.keys(cur)) {
        const val = cur[key];
        if (val && typeof val === 'object') {
          queue.push(val);
        }
      }
    }
  }

  function isGraphqlUrl(url) {
    return typeof url === 'string' && (url.includes('/graphql/query') || url.includes('/api/graphql'));
  }

  function isSniffableUrl(url) {
    return typeof url === 'string' && (url.includes('/api/v1/') || isGraphqlUrl(url));
  }

  function parseGraphqlReqMeta(url, headers, body) {
    if (!isGraphqlUrl(url)) return null;
    try {
      let bodyParams = null;
      if (typeof body === 'string') {
        bodyParams = new URLSearchParams(body);
      } else if (body instanceof URLSearchParams) {
        bodyParams = new URLSearchParams(body.toString());
      } else if (typeof FormData !== 'undefined' && body instanceof FormData) {
        bodyParams = new URLSearchParams();
        body.forEach((v, k) => {
          if (typeof v === 'string') bodyParams.append(k, v);
        });
      }
      if (!bodyParams || !bodyParams.get('doc_id')) return null;
      return { url, headers, bodyParams };
    } catch (_) {
      return null;
    }
  }

  function normalizeHeadersObj(rawHeaders) {
    const out = {};
    if (!rawHeaders) return out;
    try {
      if (rawHeaders instanceof Headers) {
        rawHeaders.forEach((v, k) => {
          out[k.toLowerCase()] = v;
        });
      } else if (Array.isArray(rawHeaders)) {
        for (const [k, v] of rawHeaders) {
          if (k) out[String(k).toLowerCase()] = String(v);
        }
      } else if (typeof rawHeaders === 'object') {
        for (const [k, v] of Object.entries(rawHeaders)) {
          out[k.toLowerCase()] = String(v);
        }
      }
    } catch (_) {}
    if (out['x-ig-app-id']) {
      runtimeState.igAppId = out['x-ig-app-id'];
    }
    return out;
  }

  function installNetworkSniffer() {
    // Hook fetch
    try {
      const origFetch = PAGE_WINDOW.fetch;
      if (typeof origFetch === 'function' && !origFetch.__igDlPatched) {
        const wrappedFetch = function (input, init) {
          const url = typeof input === 'string' ? input : input?.url || '';
          const headers = normalizeHeadersObj(init?.headers || (input instanceof Request ? input.headers : null));
          const reqMeta = parseGraphqlReqMeta(url, headers, init?.body);

          const promise = origFetch.apply(this, arguments);
          if (isSniffableUrl(url)) {
            promise
              .then((res) => {
                if (!res || !res.ok) return;
                res
                  .clone()
                  .text()
                  .then((text) => {
                    for (const chunk of parseJsonChunks(text)) {
                      ingestJsonPayload(chunk, reqMeta);
                    }
                  })
                  .catch(() => {});
              })
              .catch(() => {});
          }
          return promise;
        };
        wrappedFetch.__igDlPatched = true;
        PAGE_WINDOW.fetch = wrappedFetch;
      }
    } catch (_) {}

    // Hook XMLHttpRequest
    try {
      const XHR = PAGE_WINDOW.XMLHttpRequest;
      if (XHR && XHR.prototype && !XHR.prototype.__igDlPatched) {
        const origOpen = XHR.prototype.open;
        const origSetHeader = XHR.prototype.setRequestHeader;
        const origSend = XHR.prototype.send;

        XHR.prototype.open = function (method, url) {
          this.__igDlUrl = typeof url === 'string' ? url : String(url || '');
          this.__igDlHeaders = {};
          return origOpen.apply(this, arguments);
        };

        XHR.prototype.setRequestHeader = function (name, value) {
          try {
            if (this.__igDlHeaders && name) {
              const lower = String(name).toLowerCase();
              this.__igDlHeaders[lower] = String(value);
              if (lower === 'x-ig-app-id' && value) {
                runtimeState.igAppId = String(value);
              }
            }
          } catch (_) {}
          return origSetHeader.apply(this, arguments);
        };

        XHR.prototype.send = function (body) {
          const url = this.__igDlUrl || '';
          if (isSniffableUrl(url)) {
            const reqMeta = parseGraphqlReqMeta(url, this.__igDlHeaders || {}, body);
            this.addEventListener('load', function () {
              try {
                if (this.status >= 200 && this.status < 300 && typeof this.responseText === 'string') {
                  for (const chunk of parseJsonChunks(this.responseText)) {
                    ingestJsonPayload(chunk, reqMeta);
                  }
                }
              } catch (_) {}
            });
          }
          return origSend.apply(this, arguments);
        };

        XHR.prototype.__igDlPatched = true;
      }
    } catch (_) {}
  }

  /**
   * 扫描页面内嵌的 <script type="application/json">（SSR 数据兜底）
   */
  function scanEmbeddedPageScripts(keyword = '', doc = document) {
    const scripts = doc.querySelectorAll('script[type="application/json"]');
    for (const s of scripts) {
      const txt = s.textContent;
      if (!txt) continue;
      if (keyword) {
        if (!txt.includes(keyword)) continue;
      } else if (
        !txt.includes('xdt_api__v1__') &&
        !txt.includes('image_versions2') &&
        !txt.includes('edge_owner_to_timeline_media') &&
        !txt.includes('media_count')
      ) {
        continue;
      }
      for (const chunk of parseJsonChunks(txt)) {
        ingestJsonPayload(chunk);
      }
    }
  }

  // =========================
  // Instagram API 请求层
  // =========================
  function buildIgHeaders(extra = {}) {
    const headers = {
      'Accept': 'application/json, text/plain, */*',
      'X-IG-App-ID': runtimeState.igAppId || DEFAULT_IG_APP_ID,
      'X-Requested-With': 'XMLHttpRequest',
      ...extra,
    };
    const csrf = getCookie('csrftoken');
    if (csrf) {
      headers['X-CSRFToken'] = csrf;
    }
    return headers;
  }

  async function igFetchJson(url, options = {}, retryCount = 0) {
    if (taskState.aborted) throw new AbortError();

    const res = await fetch(url, {
      credentials: 'include',
      ...options,
      headers: buildIgHeaders(options.headers || {}),
    });

    if (res.status === 429) {
      if (retryCount >= 3) {
        throw new Error('触发 Instagram 频率限制 (HTTP 429)，请稍后再试或调大翻页间隔');
      }
      const waitSec = 15 * (retryCount + 1);
      await sleepWithCountdown(
        waitSec * 1000,
        `触发限流 (429)，自动重试 ${retryCount + 1}/3`
      );
      return igFetchJson(url, options, retryCount + 1);
    }

    if (res.status >= 500 && retryCount < 2) {
      const waitSec = 5 * (retryCount + 1);
      await sleepWithCountdown(
        waitSec * 1000,
        `服务器临时错误 (${res.status})，稍后重试`
      );
      return igFetchJson(url, options, retryCount + 1);
    }

    const text = await res.text();
    if (!res.ok) {
      const shortPath = String(url).split('?')[0];
      throw new Error(`HTTP ${res.status} (${shortPath})`);
    }

    const chunks = parseJsonChunks(text);
    if (chunks.length === 0) {
      throw new Error('接口返回非 JSON 内容（可能需要重新登录或账号受限）');
    }

    for (const c of chunks) {
      if (c?.require_login) {
        throw new Error('需要登录 Instagram 后才能获取数据');
      }
    }

    // 多段 NDJSON 时优先返回包含 data / items 的主块
    const primary =
      chunks.find((c) => c?.data?.xdt_api__v1__feed__user_timeline_graphql_connection) ||
      chunks.find((c) => c?.data || c?.items) ||
      chunks[0];
    return primary;
  }

  /**
   * 兜底：直接拉取帖子 HTML 页面并提取 SSR 内嵌 JSON
   */
  async function fetchPostFromHtmlSsr(shortcode) {
    const res = await fetch(`/p/${encodeURIComponent(shortcode)}/`, {
      credentials: 'include',
      headers: { Accept: 'text/html,application/xhtml+xml' },
    });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status} (/p/${shortcode}/)`);
    }
    const html = await res.text();
    const doc = new DOMParser().parseFromString(html, 'text/html');
    scanEmbeddedPageScripts(shortcode, doc);
    return (
      runtimeState.mediaCacheByCode.get(shortcode) ||
      runtimeState.mediaCacheByPk.get(shortcodeToMediaId(shortcode)) ||
      null
    );
  }

  /**
   * 最终 DOM 兜底（仅当当前打开的正是该帖子页且所有接口/SSR 都未命中时使用）
   */
  function extractCurrentPostFromDom(shortcode, usernameHint = '') {
    const ctx = detectPageContext();
    if (ctx.type !== 'post' || ctx.shortcode !== shortcode) return null;

    const pk = shortcodeToMediaId(shortcode);
    if (!pk) return null;

    const article =
      document.querySelector('div[role="dialog"] article') ||
      document.querySelector('main article') ||
      document.querySelector('article');
    if (!article) return null;

    let username = usernameHint || '';
    if (!username) {
      const headerLink = article.querySelector('header a[href^="/"]');
      const href = headerLink?.getAttribute('href') || '';
      const seg = href.split('/').filter(Boolean)[0] || '';
      if (seg && !RESERVED_ROUTES.has(seg.toLowerCase())) username = seg;
    }

    const items = [];
    const seenUrls = new Set();

    const pickLargestSrcset = (img) => {
      const srcset = img.getAttribute('srcset') || '';
      let bestUrl = img.currentSrc || img.src || '';
      let bestW = 0;
      for (const part of srcset.split(',')) {
        const m = part.trim().match(/^(\S+)\s+(\d+)w$/);
        if (m) {
          const w = parseInt(m[2], 10);
          if (w > bestW) {
            bestW = w;
            bestUrl = m[1];
          }
        }
      }
      return bestUrl;
    };

    const imgs = article.querySelectorAll('img');
    for (const img of imgs) {
      if (img.closest('header')) continue;
      const w = img.naturalWidth || img.width || 0;
      if (w > 0 && w < 200) continue;
      const url = pickLargestSrcset(img);
      if (!url || url.startsWith('data:') || seenUrls.has(url)) continue;
      seenUrls.add(url);
      items.push({
        index: items.length + 1,
        type: 'image',
        url,
        ext: inferExtension(url, 'image'),
      });
    }

    return items.length > 0
      ? {
          pk,
          shortcode,
          username: username || 'instagram',
          authorUsername: username || '',
          authorId: '',
          items,
          needsDetail: false,
        }
      : null;
  }

  /**
   * 获取单个帖子的标准媒体结构（多重兜底）
   * needAuthor 为 true 时，缓存里缺少作者用户名的数据不算数，必须重新请求
   */
  async function fetchSinglePost(shortcode, usernameHint = '', needAuthor = false) {
    const mediaId = shortcodeToMediaId(shortcode);
    const isCacheUsable = (parsed) =>
      parsed && parsed.items.length > 0 && !parsed.needsDetail && (!needAuthor || parsed.authorUsername);

    // 策略 1: 优先命中被动嗅探缓存（零额外请求）
    const cached =
      runtimeState.mediaCacheByCode.get(shortcode) ||
      (mediaId ? runtimeState.mediaCacheByPk.get(mediaId) : null);
    if (cached) {
      const parsed = extractPostMedia(cached, usernameHint);
      if (isCacheUsable(parsed)) return parsed;
    }

    // 策略 2: 扫描当前页面 SSR 内嵌 JSON（零额外请求）
    scanEmbeddedPageScripts(shortcode);
    const afterScan =
      runtimeState.mediaCacheByCode.get(shortcode) ||
      (mediaId ? runtimeState.mediaCacheByPk.get(mediaId) : null);
    if (afterScan) {
      const parsed = extractPostMedia(afterScan, usernameHint);
      if (isCacheUsable(parsed)) return parsed;
    }

    // 策略 3: 直接请求 /api/v1/media/{mediaId}/info/
    if (mediaId) {
      try {
        const json = await igFetchJson(`/api/v1/media/${mediaId}/info/`);
        const item = json?.items?.[0];
        if (item) {
          cacheMediaObject(item);
          const parsed = extractPostMedia(item, usernameHint);
          if (parsed && parsed.items.length > 0 && !parsed.needsDetail) return parsed;
        }
      } catch (err) {
        if (err instanceof AbortError) throw err;
        console.warn('[IG-DL] /api/v1/media/info 失败，尝试兜底:', err.message);
      }
    }

    // 策略 4: 经典 ?__a=1&__d=dis 兜底
    try {
      const json = await igFetchJson(`/p/${encodeURIComponent(shortcode)}/?__a=1&__d=dis`);
      const item = json?.items?.[0] || json?.graphql?.shortcode_media;
      if (item) {
        cacheMediaObject(item);
        const parsed = extractPostMedia(item, usernameHint);
        if (parsed && parsed.items.length > 0 && !parsed.needsDetail) return parsed;
      }
    } catch (err) {
      if (err instanceof AbortError) throw err;
    }

    // 策略 5: 拉取帖子页面 HTML 解析 SSR 内嵌 JSON（不依赖 /api/v1/）
    try {
      const htmlObj = await fetchPostFromHtmlSsr(shortcode);
      if (htmlObj) {
        const parsed = extractPostMedia(htmlObj, usernameHint);
        if (parsed && parsed.items.length > 0 && !parsed.needsDetail) return parsed;
      }
    } catch (err) {
      if (err instanceof AbortError) throw err;
      console.warn('[IG-DL] 帖子 HTML SSR 兜底失败:', err.message);
    }

    // 策略 6: 当前正处于该帖子页时的 DOM 兜底
    const domParsed = extractCurrentPostFromDom(shortcode, usernameHint);
    if (domParsed && domParsed.items.length > 0) {
      return domParsed;
    }

    throw new Error('无法获取该帖子的媒体数据（请确认已登录且对该帖子有访问权限）');
  }

  function parsePostCountFromProfileDom() {
    try {
      const header = document.querySelector('main header') || document.querySelector('header');
      if (!header) return 0;
      const text = header.innerText || '';
      // 匹配 "1,234 posts" / "1,234 帖子" / "1,234 貼文" / "投稿1,234件" 等常见格式
      const patterns = [
        /([\d,.\s]+)\s*(?:posts?|帖子|貼文|条帖子|則貼文)/i,
        /(?:投稿|帖子|貼文)\s*([\d,.\s]+)/i,
      ];
      for (const re of patterns) {
        const m = text.match(re);
        if (m) {
          const digits = m[1].replace(/[^\d]/g, '');
          const n = parseInt(digits, 10);
          if (Number.isFinite(n) && n > 0) return n;
        }
      }
    } catch (_) {}
    return 0;
  }

  async function fetchUserProfileMeta(username) {
    const lower = username.toLowerCase();

    // 先扫描页面 SSR 脚本，避免多余请求
    scanEmbeddedPageScripts();

    let uid = runtimeState.userIdByUsername.get(lower) || '';
    let postCount = runtimeState.userPostCountByUsername.has(lower)
      ? runtimeState.userPostCountByUsername.get(lower)
      : 0;

    if (!uid || !runtimeState.userPostCountByUsername.has(lower)) {
      try {
        const json = await igFetchJson(
          `/api/v1/users/web_profile_info/?username=${encodeURIComponent(username)}`
        );
        const user = json?.data?.user;
        const fetchedUid = normalizePk(user?.id || user?.pk);
        if (fetchedUid) {
          uid = fetchedUid;
          runtimeState.userIdByUsername.set(lower, uid);
        }
        const fetchedCount =
          typeof user?.edge_owner_to_timeline_media?.count === 'number'
            ? user.edge_owner_to_timeline_media.count
            : typeof user?.media_count === 'number'
              ? user.media_count
              : null;
        if (fetchedCount !== null && fetchedCount >= 0) {
          postCount = fetchedCount;
          runtimeState.userPostCountByUsername.set(lower, postCount);
        }
      } catch (err) {
        if (err instanceof AbortError) throw err;
        console.warn('[IG-DL] web_profile_info 获取失败，尝试从页面提取:', err.message);
      }
    }

    if (!postCount) {
      postCount = parsePostCountFromProfileDom();
    }

    return { userId: uid, postCount };
  }

  async function resolveUserId(username) {
    const { userId } = await fetchUserProfileMeta(username);
    if (!userId) {
      throw new Error(`找不到用户 @${username} 的 ID`);
    }
    return userId;
  }

  function getCapturedGqlTemplate(username) {
    const lower = username.toLowerCase();
    return runtimeState.gqlProfileReq.get(lower) || runtimeState.lastGqlTimelineTpl || null;
  }

  function collectProfileDomPostShortcodes(username) {
    const out = [];
    const seen = new Set();
    const lowerUser = username.toLowerCase();
    const scope = document.querySelector('main') || document;
    const links = scope.querySelectorAll('a[href*="/p/"]');

    for (const a of links) {
      const href = a.getAttribute('href') || '';
      const clean = href.split('?')[0].replace(/\/+$/, '');
      const parts = clean.split('/').filter(Boolean);
      let code = '';
      if (parts.length === 2 && parts[0].toLowerCase() === 'p') {
        code = parts[1];
      } else if (
        parts.length === 3 &&
        parts[0].toLowerCase() === lowerUser &&
        parts[1].toLowerCase() === 'p'
      ) {
        code = parts[2];
      }
      if (code && /^[A-Za-z0-9_-]{5,}$/.test(code) && !seen.has(code)) {
        seen.add(code);
        out.push(code);
      }
    }
    return out;
  }

  /**
   * 异步生成器：分页拉取用户的所有帖子
   * 策略顺序：
   *  1. 若已捕获页面实时 GraphQL 模板 -> 直接走 GraphQL 分页
   *  2. /api/v1/feed/user/{username}/username/?count=33
   *  3. /api/v1/feed/user/{userId}/?count=33
   *  4. 永不 404 终极兜底：页面平滑自动滚动 + 实时嗅探 GraphQL/SSR + DOM 链接收集
   */
  async function* iterateUserPosts(username, pageDelayMs) {
    const lowerUser = username.toLowerCase();
    scanEmbeddedPageScripts();

    let strategy = getCapturedGqlTemplate(username) ? 'captured_gql' : 'v1_username';
    let userId = '';
    let maxId = '';
    let gqlCursor = '';
    const seenGqlCursors = new Set();
    let pageNum = 0;

    while (true) {
      if (taskState.aborted) throw new AbortError();
      while (taskState.paused && !taskState.aborted) {
        await sleep(200);
      }
      if (taskState.aborted) throw new AbortError();

      // --- 策略 1/3: 复用页面自身发出的 GraphQL 主页查询 ---
      if (strategy === 'captured_gql') {
        pageNum++;
        updateStatus(`正在获取 @${username} 第 ${pageNum} 页帖子列表 (GraphQL)...`);
        try {
          const tpl = getCapturedGqlTemplate(username);
          if (!tpl) {
            strategy = 'dom_autoscroll';
            pageNum = 0;
            continue;
          }
          const params = new URLSearchParams(tpl.bodyParams.toString());
          const nextVars = {
            ...tpl.variables,
            username,
            after: gqlCursor || null,
            before: null,
            first: 12,
          };
          params.set('variables', JSON.stringify(nextVars));

          const headers = {
            'Content-Type': 'application/x-www-form-urlencoded',
          };
          for (const k of ['x-fb-friendly-name', 'x-fb-lsd', 'x-asbd-id', 'x-bloks-version-id']) {
            if (tpl.headers[k]) headers[k] = tpl.headers[k];
          }

          const json = await igFetchJson(tpl.url || '/graphql/query', {
            method: 'POST',
            headers,
            body: params.toString(),
          });

          const conn = json?.data?.xdt_api__v1__feed__user_timeline_graphql_connection;
          if (!conn || !Array.isArray(conn.edges)) {
            throw new Error('GraphQL 未返回有效的帖子列表');
          }
          for (const edge of conn.edges) {
            if (edge?.node) {
              cacheMediaObject(edge.node);
              yield edge.node;
            }
          }
          const pageInfo = conn.page_info;
          if (!pageInfo?.has_next_page || !pageInfo?.end_cursor) {
            return;
          }
          const nextCursor = String(pageInfo.end_cursor);
          if (nextCursor === gqlCursor || seenGqlCursors.has(nextCursor)) {
            console.warn('[IG-DL] GraphQL 游标未推进，无缝切换至页面自动滚动模式');
            strategy = 'dom_autoscroll';
            pageNum = 0;
            continue;
          }
          seenGqlCursors.add(nextCursor);
          gqlCursor = nextCursor;
        } catch (err) {
          if (err instanceof AbortError) throw err;
          if (pageNum <= 2) {
            console.warn('[IG-DL] GraphQL 模板失败，无缝切换至页面自动滚动模式:', err.message);
            strategy = 'dom_autoscroll';
            pageNum = 0;
            continue;
          }
          throw err;
        }
      }
      // --- 策略 2: /api/v1/feed/user/{username}/username/ ---
      else if (strategy === 'v1_username') {
        pageNum++;
        updateStatus(`正在获取 @${username} 第 ${pageNum} 页帖子列表...`);
        try {
          const qs = new URLSearchParams({ count: '33' });
          if (maxId) qs.set('max_id', maxId);
          const json = await igFetchJson(
            `/api/v1/feed/user/${encodeURIComponent(username)}/username/?${qs.toString()}`
          );
          const items = Array.isArray(json?.items) ? json.items : [];
          for (const item of items) {
            cacheMediaObject(item);
            yield item;
          }
          if (!json?.more_available || !json?.next_max_id) {
            return;
          }
          maxId = String(json.next_max_id);
        } catch (err) {
          if (err instanceof AbortError) throw err;
          if (pageNum === 1) {
            console.warn('[IG-DL] v1_username 接口失败，切换至 v1_userid:', err.message);
            strategy = 'v1_userid';
            pageNum = 0;
            continue;
          }
          throw err;
        }
      }
      // --- 策略 3: /api/v1/feed/user/{userId}/ ---
      else if (strategy === 'v1_userid') {
        pageNum++;
        updateStatus(`正在获取 @${username} 第 ${pageNum} 页帖子列表...`);
        try {
          if (!userId) {
            userId = await resolveUserId(username);
          }
          const qs = new URLSearchParams({ count: '33' });
          if (maxId) qs.set('max_id', maxId);
          const json = await igFetchJson(`/api/v1/feed/user/${encodeURIComponent(userId)}/?${qs.toString()}`);
          const items = Array.isArray(json?.items) ? json.items : [];
          for (const item of items) {
            cacheMediaObject(item);
            yield item;
          }
          if (!json?.more_available || !json?.next_max_id) {
            return;
          }
          maxId = String(json.next_max_id);
        } catch (err) {
          if (err instanceof AbortError) throw err;
          if (pageNum === 1) {
            console.warn('[IG-DL] v1_userid 接口失败，切换至页面自动滚动模式:', err.message);
            strategy = getCapturedGqlTemplate(username) ? 'captured_gql' : 'dom_autoscroll';
            pageNum = 0;
            continue;
          }
          throw err;
        }
      }
      // --- 策略 4: 页面自动滚动 + 实时嗅探 GraphQL/SSR + DOM 链接收集（免疫 API 404）---
      else if (strategy === 'dom_autoscroll') {
        const yieldedKeys = new Set();
        let stagnantRounds = 0;
        let lastScrollHeight = 0;

        while (true) {
          if (taskState.aborted) throw new AbortError();
          while (taskState.paused && !taskState.aborted) {
            await sleep(200);
          }
          if (taskState.aborted) throw new AbortError();

          let foundInRound = 0;

          // 4a. 优先消费嗅探到的该用户 GraphQL / SSR 完整帖子流
          const streamMap = runtimeState.profileStreamByUsername.get(lowerUser);
          if (streamMap) {
            for (const node of streamMap.values()) {
              const code = node.code || node.shortcode || '';
              const pk = normalizePk(node.pk || node.id) || (code ? shortcodeToMediaId(code) : '');
              const dedupeKey = pk || code;
              if (!dedupeKey || yieldedKeys.has(dedupeKey)) continue;
              yieldedKeys.add(dedupeKey);
              if (code) yieldedKeys.add(`code:${code}`);
              foundInRound++;
              yield node;
            }
          }

          // 4b. 补充扫描当前 DOM 中的普通帖子链接 (/p/<shortcode>/)
          const domCodes = collectProfileDomPostShortcodes(username);
          for (const code of domCodes) {
            const pk = shortcodeToMediaId(code);
            if ((pk && yieldedKeys.has(pk)) || yieldedKeys.has(`code:${code}`)) continue;
            yieldedKeys.add(`code:${code}`);
            if (pk) yieldedKeys.add(pk);
            foundInRound++;

            const cachedObj =
              runtimeState.mediaCacheByCode.get(code) ||
              (pk ? runtimeState.mediaCacheByPk.get(pk) : null);
            if (cachedObj) {
              yield cachedObj;
            } else {
              yield {
                code,
                pk,
                user: { username },
                __fromDomOnly: true,
              };
            }
          }

          const curScrollHeight = document.documentElement.scrollHeight;
          const heightGrew = curScrollHeight > lastScrollHeight + 20;
          lastScrollHeight = curScrollHeight;

          if (foundInRound > 0 || heightGrew) {
            stagnantRounds = 0;
          } else {
            stagnantRounds++;
          }

          const endReachedByGql = runtimeState.profileEndReachedByUsername.get(lowerUser) === true;
          const nonScrollablePage = curScrollHeight <= window.innerHeight + 120;

          if (
            (endReachedByGql && foundInRound === 0 && stagnantRounds >= 2) ||
            (nonScrollablePage && foundInRound === 0 && stagnantRounds >= 2) ||
            stagnantRounds >= 6
          ) {
            return;
          }

          // 平滑向下滚动，触发 Instagram 官方前端自动加载下一页
          const gridLinks = document.querySelectorAll('main a[href*="/p/"], main a[href*="/reel/"]');
          if (gridLinks.length > 0) {
            try {
              gridLinks[gridLinks.length - 1].scrollIntoView({ behavior: 'smooth', block: 'end' });
            } catch (_) {}
          }
          window.scrollBy({
            top: Math.max(500, Math.floor(window.innerHeight * 0.9)),
            behavior: 'smooth',
          });

          const jitter = Math.floor(Math.random() * 500);
          const scrollWait = Math.max(1200, pageDelayMs) + jitter;
          updateStatus(
            `正在滚动页面加载更多帖子...（第 ${stagnantRounds + 1} 轮等待）`,
            `已发现帖子 ${taskState.stats.postsScanned} 条`
          );
          await cancellableSleep(scrollWait);
        }
      }

      // 翻页防风控延迟（附带随机抖动）
      const jitter = Math.floor(Math.random() * 500);
      const waitMs = Math.max(500, pageDelayMs) + jitter;
      updateStatus(`等待翻页防风控间隔 (${(waitMs / 1000).toFixed(1)}s)...`);
      await cancellableSleep(waitMs);
    }
  }

  // =========================
  // 文件下载层（GM_xmlhttpRequest Blob -> 精确自定义文件名）
  // =========================
  /** method 为 HEAD 时只取响应头（用于确认后缀名），不下载内容 */
  function fetchMediaBlob(url, method = 'GET') {
    return new Promise((resolve, reject) => {
      if (typeof GM_xmlhttpRequest !== 'function') {
        reject(new Error('当前环境缺少 GM_xmlhttpRequest 权限'));
        return;
      }
      GM_xmlhttpRequest({
        method,
        url,
        responseType: 'blob',
        headers: {
          Referer: 'https://www.instagram.com/',
        },
        onload: (res) => {
          if (res.status >= 200 && res.status < 300 && (res.response || method === 'HEAD')) {
            const headersStr = res.responseHeaders || '';
            const ctMatch = headersStr.match(/content-type:\s*([^\r\n;]+)/i);
            resolve({
              blob: res.response,
              contentType: ctMatch ? ctMatch[1].trim() : res.response?.type || '',
            });
          } else {
            reject(new Error(`媒体下载失败 (HTTP ${res.status})`));
          }
        },
        onerror: () => reject(new Error('媒体下载网络错误')),
        ontimeout: () => reject(new Error('媒体下载超时')),
      });
    });
  }

  function triggerBlobDownload(blob, filename) {
    const objectUrl = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = objectUrl;
    a.download = filename;
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    a.remove();
    // 延迟释放 ObjectURL，确保浏览器已接管下载任务
    setTimeout(() => URL.revokeObjectURL(objectUrl), 15000);
  }

  async function downloadMediaFile(mediaItem, username, pk, retryCount = 0) {
    if (taskState.aborted) throw new AbortError();
    if (!mediaItem.url) {
      throw new Error('缺少媒体直链');
    }
    try {
      const { blob, contentType } = await fetchMediaBlob(mediaItem.url);
      const ext = inferExtension(mediaItem.url, mediaItem.type, contentType);
      const filename = buildFilename(username, pk, mediaItem.index, ext);
      triggerBlobDownload(blob, filename);
      return filename;
    } catch (err) {
      if (err instanceof AbortError) throw err;
      if (retryCount < 2) {
        await cancellableSleep(1500 * (retryCount + 1));
        return downloadMediaFile(mediaItem, username, pk, retryCount + 1);
      }
      throw err;
    }
  }

  // =========================
  // 下载主流程：单帖子 & 用户主页批量
  // =========================
  function resetTaskState(mode, targetLabel, action = 'download') {
    taskState.running = true;
    taskState.paused = false;
    taskState.aborted = false;
    taskState.mode = mode;
    taskState.action = action;
    taskState.targetLabel = targetLabel;
    taskState.progress = {
      current: 0,
      total: 0,
      unit: mode === 'post' ? '文件' : mode === 'reels' ? '个' : '帖',
    };
    taskState.stats = createEmptyStats();
    taskState.statusText = '准备开始...';
    taskState.detailText = '';
    renderPanel();
  }

  function updateStatus(statusText, detailText = null) {
    taskState.statusText = statusText;
    if (detailText !== null) {
      taskState.detailText = detailText;
    }
    renderPanel();
  }

  /**
   * @param {Set<string>|null} skipNames 严格模式下的已有文件名集合（不含后缀），命中则跳过该文件
   */
  async function downloadPostItems(post, includeVideos, fileDelayMs, trackFileProgress = false, skipNames = null) {
    const targetItems = selectTargetItems(post, includeVideos);
    const skippedVideos = post.items.length - targetItems.length;
    taskState.stats.filesSkippedVideo += skippedVideos;

    if (trackFileProgress) {
      taskState.progress.current = 0;
      taskState.progress.total = targetItems.length;
      taskState.progress.unit = '文件';
      renderPanel();
    }

    if (targetItems.length === 0) {
      updateStatus('跳过视频帖（未勾选“包含视频”）', `帖子 ID: ${post.pk}`);
      return { downloaded: 0, skippedVideos, failed: 0 };
    }

    let downloaded = 0;
    let failed = 0;
    for (const item of targetItems) {
      if (taskState.aborted) throw new AbortError();
      while (taskState.paused && !taskState.aborted) {
        await sleep(200);
      }
      if (taskState.aborted) throw new AbortError();

      const previewName = buildFilename(post.username, post.pk, item.index, item.ext);
      if (skipNames?.has(buildSkipKey(post, item))) {
        taskState.stats.filesSkippedByList++;
        updateStatus(`跳过清单中已有的文件: ${previewName}`, `帖子 ID: ${post.pk}`);
        continue;
      }
      updateStatus(`正在下载: ${previewName}`, `帖子 ID: ${post.pk}`);
      try {
        await downloadMediaFile(item, post.username, post.pk);
        downloaded++;
        taskState.stats.filesDownloaded++;
      } catch (err) {
        if (err instanceof AbortError) throw err;
        failed++;
        taskState.stats.filesFailed++;
        console.error(`[IG-DL] 下载失败 (${previewName}):`, err);
      }
      if (trackFileProgress) {
        taskState.progress.current = downloaded + failed;
      }
      renderPanel();
      if (fileDelayMs > 0) {
        const jitter = Math.floor(Math.random() * 250);
        await cancellableSleep(fileDelayMs + jitter);
      }
    }
    return { downloaded, skippedVideos, failed };
  }

  async function runSinglePostDownload(shortcode, usernameHint) {
    if (taskState.running) return;
    const includeVideos = Boolean(getStoredValue(STORAGE_KEYS.includeVideos, false));
    const fileDelayMs = Number(getStoredValue(STORAGE_KEYS.fileDelayMs, 450)) || 450;

    resetTaskState('post', shortcode);
    try {
      updateStatus('正在解析当前帖子信息...');
      const post = await fetchSinglePost(shortcode, usernameHint);
      taskState.stats.postsScanned = 1;

      if (!post.items.length) {
        updateStatus('未找到可下载的媒体文件');
        return;
      }

      const res = await downloadPostItems(post, includeVideos, fileDelayMs, true);
      if (res.downloaded === 0 && res.failed === 0 && res.skippedVideos > 0) {
        updateStatus('该帖子仅包含视频，请勾选“包含视频”后再下载');
      } else if (res.failed > 0) {
        updateStatus(`完成（成功 ${res.downloaded}，失败 ${res.failed}）`);
      } else {
        updateStatus(`下载完成，共 ${res.downloaded} 个文件`, `示例前缀: ${sanitizeFilenamePart(post.username)}_${post.pk}_01`);
      }
    } catch (err) {
      if (err instanceof AbortError) {
        updateStatus('已停止下载');
      } else {
        console.error('[IG-DL] 单帖下载出错:', err);
        updateStatus(`出错: ${err.message || err}`);
      }
    } finally {
      taskState.running = false;
      taskState.paused = false;
      renderPanel();
    }
  }

  function recordCollabSkip(post) {
    taskState.stats.postsSkippedCollab++;
    updateStatus(
      `跳过协作者帖（原作者 @${post.authorUsername || post.username}）`,
      `帖子 ID: ${post.pk}`
    );
  }

  /** 列表数据里没有作者信息，无法判断当前账号是不是原作者 */
  function isAuthorUnknown(post, profileUid) {
    return !post.authorUsername && !(post.authorId && profileUid);
  }

  /** 未勾选“包含协作者帖子”、帖子里又有要下载的内容时，必须知道原作者是谁 */
  function needsAuthorLookup(post, profileUid, { includeVideos, includeCollabPosts }) {
    return (
      !includeCollabPosts &&
      isAuthorUnknown(post, profileUid) &&
      (post.items.length === 0 || post.needsDetail || selectTargetItems(post, includeVideos).length > 0)
    );
  }

  /** 单独访问一个帖子，补全列表里缺少的媒体与作者信息；失败会重试，最终仍失败时 post 保持原样 */
  async function completePostDetail(post, username) {
    if (!post.shortcode) return;
    taskState.stats.postsLookedUp++;
    for (let attempt = 0; ; attempt++) {
      try {
        const retryLabel = attempt > 0 ? `（重试 ${attempt}/${DETAIL_MAX_RETRIES}）` : '';
        updateStatus(`正在补查帖子详情: ${post.shortcode}${retryLabel}`, `帖子 ID: ${post.pk}`);
        const detailed = await fetchSinglePost(post.shortcode, username, !post.authorUsername);
        if (detailed.items.length > 0) post.items = detailed.items;
        if (detailed.authorUsername) post.authorUsername = detailed.authorUsername;
        if (detailed.authorId) post.authorId = detailed.authorId;
        post.username = detailed.username || post.username;
        await cancellableSleep(450);
        return;
      } catch (err) {
        if (err instanceof AbortError) throw err;
        if (attempt >= DETAIL_MAX_RETRIES) {
          console.warn(`[IG-DL] 补查帖子 ${post.shortcode} (ID ${post.pk}) 详情失败:`, err.message);
          return;
        }
        await cancellableSleep(1500 * (attempt + 1));
      }
    }
  }

  function coolDown(detailText) {
    const coolMs = COOLDOWN_BASE_MS + Math.floor(Math.random() * COOLDOWN_JITTER_MS);
    return sleepWithCountdown(coolMs, '防风控阶段冷却中', detailText);
  }

  /**
   * 异步生成器：遍历主页帖子，完成去重、数量上限、Reels 与协作者过滤（下载与导出共用）
   * 只使用列表数据，不会逐帖请求；产出 { post, profileUid }
   */
  async function* iterateEligiblePosts(username, { pageDelayMs, includeCollabPosts, maxPostsLimit }) {
    const lowerProfileUser = username.toLowerCase();
    const seenPostPks = new Set(); // 去重（防止置顶帖或翻页重叠重复处理）
    const reachedLimit = () => maxPostsLimit > 0 && taskState.stats.postsScanned >= maxPostsLimit;

    // 先获取用户总帖子数与用户 ID，用于进度条展示及协作者帖子判定兜底
    updateStatus(`正在获取 @${username} 的帖子总数...`);
    let profileTotalPosts = 0;
    let profileUserId = '';
    try {
      const meta = await fetchUserProfileMeta(username);
      profileTotalPosts = meta.postCount || 0;
      profileUserId = meta.userId || '';
    } catch (metaErr) {
      if (metaErr instanceof AbortError) throw metaErr;
      console.warn('[IG-DL] 获取总帖子数失败，将按动态计数显示进度:', metaErr.message);
    }

    taskState.progress.current = 0;
    taskState.progress.total =
      maxPostsLimit > 0
        ? profileTotalPosts > 0
          ? Math.min(profileTotalPosts, maxPostsLimit)
          : maxPostsLimit
        : profileTotalPosts;
    taskState.progress.unit = '帖';
    renderPanel();

    for await (const rawItem of iterateUserPosts(username, pageDelayMs)) {
      if (taskState.aborted) throw new AbortError();

      const post = rawItem?.__fromDomOnly
        ? {
            pk: rawItem.pk || shortcodeToMediaId(rawItem.code),
            shortcode: rawItem.code,
            username,
            authorUsername: '',
            authorId: '',
            items: [],
            needsDetail: true,
          }
        : extractPostMedia(rawItem, username);
      if (!post || !post.pk) continue;
      if (seenPostPks.has(post.pk)) continue;
      seenPostPks.add(post.pk);

      if (reachedLimit()) break;

      taskState.stats.postsScanned++;
      taskState.progress.current = taskState.stats.postsScanned;
      if (taskState.progress.total > 0 && taskState.progress.current > taskState.progress.total) {
        taskState.progress.total = taskState.progress.current;
      }
      renderPanel();

      const profileUid =
        profileUserId || runtimeState.userIdByUsername.get(lowerProfileUser) || '';

      if (rawItem?.product_type === 'clips') {
        // 仅处理普通帖子，跳过 Reels (clips)
        taskState.stats.postsSkippedReels++;
        updateStatus('跳过 Reels', `帖子 ID: ${post.pk}`);
      } else if (!includeCollabPosts && isNonOriginalAuthorPost(post, username, profileUid)) {
        // 未勾选“包含协作者帖子”时，跳过非当前用户主发的共创帖子
        recordCollabSkip(post);
      } else {
        yield { post, profileUid };
      }

      // 达到上限后立即结束，避免多翻一页
      if (reachedLimit()) break;
    }

    // 正常跑完所有帖子时对齐总数为实际数量，使进度条走到 100%
    if (taskState.stats.postsScanned > 0) {
      taskState.progress.current = taskState.stats.postsScanned;
      taskState.progress.total = taskState.stats.postsScanned;
    }
  }

  function readProfileTaskOptions(maxPostsLimit) {
    return {
      includeVideos: Boolean(getStoredValue(STORAGE_KEYS.includeVideos, false)),
      includeCollabPosts: Boolean(getStoredValue(STORAGE_KEYS.includeCollabPosts, false)),
      pageDelayMs: Math.max(500, Number(getStoredValue(STORAGE_KEYS.pageDelayMs, 1500)) || 1500),
      maxPostsLimit,
    };
  }

  async function runProfileBatchDownload(username, maxPostsLimit) {
    if (taskState.running) return;
    const options = readProfileTaskOptions(maxPostsLimit);
    const { includeVideos, includeCollabPosts } = options;
    const fileDelayMs = Math.max(200, Number(getStoredValue(STORAGE_KEYS.fileDelayMs, 450)) || 450);
    const skipMode = getSkipListMode();
    const skipPostIds = skipList && skipMode === 'loose' ? skipList.postIds : null;
    const skipNames = skipList && skipMode === 'strict' ? skipList.names : null;

    resetTaskState('profile', `@${username}`);
    let postsSinceCooldown = 0;
    let filesSinceCooldown = 0;

    try {
      for await (const { post, profileUid } of iterateEligiblePosts(username, options)) {
        // 宽松模式：清单里有这个帖子 ID 就整帖跳过（放在补查详情之前，省掉请求）
        if (skipPostIds?.has(post.pk)) {
          taskState.stats.postsSkippedByList++;
          updateStatus('跳过清单中已有的帖子', `帖子 ID: ${post.pk}`);
          continue;
        }

        // 严格模式：仅凭列表数据就能确认要下载的文件全部在清单里，同样不必补查详情
        const plannedItems = selectTargetItems(post, includeVideos);
        const allInSkipList =
          skipNames !== null &&
          plannedItems.length > 0 &&
          plannedItems.every((it) => skipNames.has(buildSkipKey(post, it)));
        if (allInSkipList) {
          await downloadPostItems(post, includeVideos, fileDelayMs, false, skipNames);
          continue;
        }

        // 如果列表接口里的轮播子项、视频直链或作者信息不完整，按需补查单帖详情
        const onlyMissingSkippedVideo =
          !includeVideos &&
          post.items.length > 0 &&
          post.items.every((it) => it.type === 'video' && it.missingUrl);

        if (
          (post.needsDetail ||
            post.items.length === 0 ||
            needsAuthorLookup(post, profileUid, options)) &&
          !onlyMissingSkippedVideo
        ) {
          await completePostDetail(post, username);
        }

        // 补查详情后再次校验是否为非原作者的协作者帖子（如 DOM 兜底路径）
        if (!includeCollabPosts && isNonOriginalAuthorPost(post, username, profileUid)) {
          recordCollabSkip(post);
          continue;
        }

        let downloadedInPost = 0;
        if (post.items.length > 0) {
          taskState.stats.postsMatched++;
          const postRes = await downloadPostItems(post, includeVideos, fileDelayMs, false, skipNames);
          downloadedInPost = postRes.downloaded;
        } else {
          taskState.stats.postsFailed++;
        }

        postsSinceCooldown++;
        filesSinceCooldown += downloadedInPost;
        renderPanel();

        // 达到上限后不再做多余冷却等待
        if (maxPostsLimit > 0 && taskState.stats.postsScanned >= maxPostsLimit) {
          continue;
        }

        // 长任务阶段性防风控冷却：每处理 25 条帖子或每下载 50 个文件自动休息 5~8 秒
        if (postsSinceCooldown >= COOLDOWN_EVERY_POSTS || filesSinceCooldown >= COOLDOWN_EVERY_FILES) {
          postsSinceCooldown = 0;
          filesSinceCooldown = 0;
          await coolDown(
            `已处理 ${taskState.stats.postsScanned} 帖 / 已下 ${taskState.stats.filesDownloaded} 文件`
          );
        } else if (downloadedInPost > 0) {
          // 帖子之间短暂缓冲，避免连续触发下载
          await cancellableSleep(250 + Math.floor(Math.random() * 250));
        }
      }

      // 跳过原因与数量统一在统计栏里逐行显示，这里只说明成败
      const { postsScanned, postsFailed, filesDownloaded, filesFailed } = taskState.stats;
      let detail = filesDownloaded > 0 ? '全部成功' : '没有需要下载的文件';
      if (filesFailed > 0 || postsFailed > 0) detail = '有失败项，详情见浏览器控制台';
      updateStatus(`批量下载完成！帖子 ${postsScanned} 条，文件 ${filesDownloaded} 个`, detail);
    } catch (err) {
      if (err instanceof AbortError) {
        updateStatus(
          `已手动停止（已下载 ${taskState.stats.filesDownloaded} 个文件）`
        );
      } else {
        console.error('[IG-DL] 批量下载出错:', err);
        updateStatus(`出错: ${err.message || err}`);
      }
    } finally {
      taskState.running = false;
      taskState.paused = false;
      renderPanel();
    }
  }

  /** 导出用：直链路径里没有后缀时，只请求响应头来确认，规则与实际下载一致 */
  async function resolveExtension(item) {
    // 列表里缺直链的只会是视频，固定为 mp4
    const ext = item.missingUrl ? item.ext : extensionFromUrl(item.url);
    if (ext) return ext;
    try {
      const { contentType } = await fetchMediaBlob(item.url, 'HEAD');
      return inferExtension(item.url, item.type, contentType);
    } catch (err) {
      console.warn('[IG-DL] 无法确认后缀名，按默认处理:', item.url, err.message);
      return inferExtension(item.url, item.type);
    }
  }

  /**
   * 把一个帖子预计下载的文件名追加到 lines，每行格式固定为 用户名_帖子ID_01.ext
   * 列表信息足够时不发请求；不够时才单独补查这一帖，补查失败的不写入清单
   */
  async function appendPlannedFilenames(lines, post, profileUid, username, options) {
    const { includeVideos, includeCollabPosts } = options;
    const stats = taskState.stats;

    if (post.items.length === 0 || needsAuthorLookup(post, profileUid, options)) {
      await completePostDetail(post, username);
      if (stats.postsLookedUp > 0 && stats.postsLookedUp % COOLDOWN_EVERY_POSTS === 0) {
        await coolDown(`已补查 ${stats.postsLookedUp} 帖`);
      }
      if (!includeCollabPosts && isNonOriginalAuthorPost(post, username, profileUid)) {
        recordCollabSkip(post);
        return;
      }
    }
    if (post.items.length === 0) {
      stats.postsFailed++;
      return;
    }

    const targetItems = selectTargetItems(post, includeVideos);
    stats.filesSkippedVideo += post.items.length - targetItems.length;
    if (targetItems.length > 0) stats.postsMatched++;
    for (const item of targetItems) {
      const ext = await resolveExtension(item);
      lines.push(buildFilename(post.username, post.pk, item.index, ext));
      stats.filesListed++;
    }
  }

  function saveFilenameList(username, lines, partial = false) {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    const stamp =
      `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}` +
      `-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
    const filename = `${sanitizeFilenamePart(username)}_filelist_${stamp}${partial ? '_partial' : ''}.txt`;
    triggerBlobDownload(new Blob([`${lines.join('\n')}\n`], { type: 'text/plain;charset=utf-8' }), filename);
    return filename;
  }

  async function runProfileExport(username, maxPostsLimit) {
    if (taskState.running) return;
    const options = readProfileTaskOptions(maxPostsLimit);
    const lines = [];

    resetTaskState('profile', `@${username}`, 'export');
    try {
      for await (const { post, profileUid } of iterateEligiblePosts(username, options)) {
        await appendPlannedFilenames(lines, post, profileUid, username, options);
      }

      const { postsFailed } = taskState.stats;
      const failedNote = postsFailed > 0 ? `；有 ${postsFailed} 帖拿不到信息，未写入清单` : '';
      if (lines.length === 0) {
        updateStatus(`没有可导出的文件名，未生成清单${failedNote}`, '');
      } else {
        const saved = saveFilenameList(username, lines);
        updateStatus(`导出完成，共 ${lines.length} 个文件名${failedNote}`, `已保存: ${saved}`);
      }
    } catch (err) {
      if (err instanceof AbortError) {
        updateStatus('已手动停止，未生成清单', '');
      } else {
        console.error('[IG-DL] 导出清单出错:', err);
        // 中途出错时保留已拿到的部分，文件名带 _partial 以免误当成完整清单
        const saved = lines.length > 0 ? saveFilenameList(username, lines, true) : '';
        updateStatus(
          `出错: ${err.message || err}`,
          saved ? `清单不完整，仅含前 ${taskState.stats.postsScanned} 帖: ${saved}` : ''
        );
      }
    } finally {
      taskState.running = false;
      taskState.paused = false;
      renderPanel();
    }
  }

  // =========================
  // Reels 批量下载（用户的 Reels 标签页，与普通帖子下载相互独立）
  // =========================
  /** 列表里的 Reels 可能没写 media_type，会被误认成图片而拿到封面，这里补上 */
  function markAsReel(node) {
    node.media_type ??= 2;
    return node;
  }

  /**
   * 异步生成器：遍历用户的全部 Reels
   *  1. 优先用 /api/v1/clips/user/ 翻页，列表里直接带视频直链
   *  2. 接口不可用（或中途失败）时，滚动 Reels 标签页收集链接，再由调用方逐个补查；重复项由调用方去重
   */
  async function* iterateUserReels(username, userId, pageDelayMs) {
    const seenCursors = new Set();
    let maxId = '';
    try {
      if (!userId) throw new Error('找不到用户 ID');
      for (let pageNum = 1; ; pageNum++) {
        await cancellableSleep(0);
        updateStatus(`正在获取 @${username} 第 ${pageNum} 页 Reels 列表...`);
        const params = new URLSearchParams({
          target_user_id: userId,
          page_size: '50',
          include_feed_video: 'true',
        });
        if (maxId) params.set('max_id', maxId);
        const json = await igFetchJson('/api/v1/clips/user/', {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
          body: params.toString(),
        });
        const medias = (Array.isArray(json?.items) ? json.items : []).map((it) => it?.media).filter(Boolean);
        if (pageNum === 1 && medias.length === 0) throw new Error('接口没有返回 Reels');
        for (const media of medias) {
          cacheMediaObject(markAsReel(media));
          yield media;
        }

        const nextId = String(json?.paging_info?.max_id || '');
        if (!json?.paging_info?.more_available || !nextId) return;
        if (seenCursors.has(nextId)) throw new Error('翻页游标未推进');
        seenCursors.add(nextId);
        maxId = nextId;

        const waitMs = pageDelayMs + Math.floor(Math.random() * 500);
        updateStatus(`等待翻页防风控间隔 (${(waitMs / 1000).toFixed(1)}s)...`);
        await cancellableSleep(waitMs);
      }
    } catch (err) {
      if (err instanceof AbortError) throw err;
      console.warn('[IG-DL] Reels 列表接口失败，改为滚动页面收集:', err.message);
    }
    yield* iterateReelsByScrolling(username, pageDelayMs);
  }

  async function* iterateReelsByScrolling(username, pageDelayMs) {
    const lowerUser = username.toLowerCase();
    const findLinks = () => [...document.querySelectorAll('main a[href*="/reel/"]')];
    const seenCodes = new Set();
    let idleRounds = 0;

    // 连续 6 轮没有新内容即视为到底
    while (idleRounds < 6) {
      await cancellableSleep(0);
      const ctx = detectPageContext();
      if (ctx.type !== 'reels' || ctx.username.toLowerCase() !== lowerUser) {
        throw new Error('页面已离开该用户的 Reels 标签页，无法继续滚动加载');
      }

      const countBefore = seenCodes.size;
      for (const link of findLinks()) {
        const code = (link.getAttribute('href') || '').match(/\/reel\/([A-Za-z0-9_-]{5,})/)?.[1];
        if (!code || seenCodes.has(code)) continue;
        seenCodes.add(code);
        yield markAsReel(runtimeState.mediaCacheByCode.get(code) || { code });
      }
      idleRounds = seenCodes.size > countBefore ? 0 : idleRounds + 1;

      findLinks().pop()?.scrollIntoView({ behavior: 'smooth', block: 'end' });
      window.scrollBy({
        top: Math.max(500, Math.floor(window.innerHeight * 0.9)),
        behavior: 'smooth',
      });
      updateStatus('正在滚动页面加载更多 Reels...', `已发现 ${seenCodes.size} 个`);
      await cancellableSleep(Math.max(1200, pageDelayMs) + Math.floor(Math.random() * 500));
    }
  }

  /** 下载单个 Reel；列表缺少视频直链或作者信息时先补查 */
  async function downloadReel(post, username, profileUid, includeCollabPosts) {
    const stats = taskState.stats;
    const findVideo = () => post.items.find((it) => it.type === 'video' && it.url);
    const authorKnown = post.authorUsername || (post.authorId && post.authorId === profileUid);

    if (!findVideo() || !authorKnown) {
      await completePostDetail(post, username);
      if (!includeCollabPosts && isNonOriginalAuthorPost(post, username, profileUid)) {
        recordCollabSkip(post);
        return;
      }
    }

    const video = findVideo();
    if (!video) {
      stats.postsFailed++;
      return;
    }
    const item = { ...video, index: 0 };
    const previewName = buildFilename(post.username, post.pk, item.index, item.ext);
    updateStatus(`正在下载: ${previewName}`, `Reel ID: ${post.pk}`);
    try {
      await downloadMediaFile(item, post.username, post.pk);
      stats.filesDownloaded++;
    } catch (err) {
      if (err instanceof AbortError) throw err;
      stats.filesFailed++;
      console.error(`[IG-DL] 下载失败 (${previewName}):`, err);
    }
  }

  async function runReelsDownload(username, maxReels) {
    if (taskState.running) return;
    const { includeCollabPosts, pageDelayMs } = readProfileTaskOptions(maxReels);
    const fileDelayMs = Math.max(200, Number(getStoredValue(STORAGE_KEYS.fileDelayMs, 450)) || 450);
    const skipIds = skipList ? skipList.postIds : null; // 每个 Reel 只有一个文件，按 ID 判断即可

    resetTaskState('reels', `@${username}`);
    const { stats, progress } = taskState;
    const seenPks = new Set();
    let sinceCooldown = 0;

    try {
      updateStatus(`正在获取 @${username} 的用户信息...`);
      const { userId } = await fetchUserProfileMeta(username);
      progress.total = maxReels; // 接口不提供 Reels 总数，未设上限时只显示已处理数量

      for await (const rawItem of iterateUserReels(username, userId, pageDelayMs)) {
        const post = extractPostMedia(rawItem, username);
        if (!post || seenPks.has(post.pk)) continue;
        seenPks.add(post.pk);
        stats.postsScanned++;
        progress.current = stats.postsScanned;
        const isLast = maxReels > 0 && stats.postsScanned >= maxReels;

        if (!includeCollabPosts && isNonOriginalAuthorPost(post, username, userId)) {
          recordCollabSkip(post);
        } else if (skipIds?.has(post.pk)) {
          stats.postsSkippedByList++;
          updateStatus('跳过清单中已有的 Reel', `Reel ID: ${post.pk}`);
        } else {
          await downloadReel(post, username, userId, includeCollabPosts);
          renderPanel();
          sinceCooldown++;
          if (!isLast && sinceCooldown >= COOLDOWN_EVERY_POSTS) {
            sinceCooldown = 0;
            await coolDown(`已处理 ${stats.postsScanned} 个 / 已下 ${stats.filesDownloaded} 个`);
          } else if (!isLast) {
            await cancellableSleep(fileDelayMs + Math.floor(Math.random() * 250));
          }
        }
        if (isLast) break;
      }

      progress.total = progress.current;
      if (stats.postsScanned === 0) {
        updateStatus('没有找到 Reels', '');
      } else {
        let detail = stats.filesDownloaded > 0 ? '全部成功' : '没有需要下载的 Reels';
        if (stats.filesFailed > 0 || stats.postsFailed > 0) detail = '有失败项，详情见浏览器控制台';
        updateStatus(`Reels 下载完成！共 ${stats.postsScanned} 个，下载 ${stats.filesDownloaded} 个`, detail);
      }
    } catch (err) {
      if (err instanceof AbortError) {
        updateStatus(`已手动停止（已下载 ${stats.filesDownloaded} 个 Reels）`);
      } else {
        console.error('[IG-DL] Reels 下载出错:', err);
        updateStatus(`出错: ${err.message || err}`, `已下载 ${stats.filesDownloaded} 个 Reels`);
      }
    } finally {
      taskState.running = false;
      taskState.paused = false;
      renderPanel();
    }
  }

  // =========================
  // 悬浮 UI（Shadow DOM 隔离样式）
  // =========================
  let uiHost = null;
  let shadowRoot = null;
  let currentContext = { type: 'other' };
  let lastUrl = location.href;

  function ensureUiMounted() {
    if (!document.body) return;
    if (uiHost) {
      if (!uiHost.isConnected) {
        document.body.appendChild(uiHost);
      }
      return;
    }

    uiHost = document.createElement('div');
    uiHost.id = 'ig-dl-shadow-host';
    uiHost.style.cssText = 'position:fixed;right:20px;bottom:20px;z-index:2147483647;';
    shadowRoot = uiHost.attachShadow({ mode: 'open' });

    shadowRoot.innerHTML = `
      <style>
        :host {
          all: initial;
          font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
        }
        * {
          box-sizing: border-box;
        }
        .hidden {
          display: none !important;
        }
        .pill-btn {
          display: inline-flex;
          align-items: center;
          gap: 6px;
          padding: 9px 14px;
          border-radius: 999px;
          border: 1px solid rgba(255, 255, 255, 0.16);
          background: rgba(24, 24, 27, 0.92);
          color: #f4f4f5;
          font-size: 13px;
          font-weight: 600;
          cursor: pointer;
          box-shadow: 0 8px 24px rgba(0, 0, 0, 0.32);
          backdrop-filter: blur(10px);
          transition: transform 0.12s ease, background 0.15s ease;
        }
        .pill-btn:hover {
          background: rgba(39, 39, 42, 0.96);
          transform: translateY(-1px);
        }
        .card {
          width: 286px;
          border-radius: 14px;
          border: 1px solid rgba(255, 255, 255, 0.14);
          background: rgba(22, 22, 26, 0.94);
          color: #f4f4f5;
          box-shadow: 0 12px 32px rgba(0, 0, 0, 0.42);
          backdrop-filter: blur(12px);
          overflow: hidden;
          font-size: 13px;
          line-height: 1.45;
        }
        .header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          padding: 10px 12px;
          border-bottom: 1px solid rgba(255, 255, 255, 0.08);
        }
        .title-wrap {
          display: flex;
          align-items: center;
          gap: 7px;
          min-width: 0;
        }
        .badge {
          flex-shrink: 0;
          font-size: 11px;
          font-weight: 600;
          padding: 2px 7px;
          border-radius: 999px;
          background: rgba(0, 149, 246, 0.22);
          color: #60b8ff;
        }
        .badge.post {
          background: rgba(168, 85, 247, 0.22);
          color: #d8b4fe;
        }
        .target-name {
          font-weight: 600;
          color: #fafafa;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        .icon-btn {
          background: transparent;
          border: none;
          color: #a1a1aa;
          cursor: pointer;
          font-size: 15px;
          line-height: 1;
          padding: 4px 6px;
          border-radius: 6px;
        }
        .icon-btn:hover {
          background: rgba(255, 255, 255, 0.08);
          color: #fff;
        }
        .body {
          padding: 12px;
          display: flex;
          flex-direction: column;
          gap: 10px;
        }
        .row {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 8px;
        }
        .checkbox-label {
          display: inline-flex;
          align-items: center;
          gap: 7px;
          cursor: pointer;
          user-select: none;
          color: #e4e4e7;
          font-size: 13px;
        }
        .checkbox-label input {
          width: 15px;
          height: 15px;
          accent-color: #0095f6;
          cursor: pointer;
          margin: 0;
        }
        .naming-hint {
          font-size: 11px;
          color: #a1a1aa;
          background: rgba(255, 255, 255, 0.04);
          border-radius: 7px;
          padding: 5px 8px;
          word-break: break-all;
        }
        .options-grid {
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: 8px;
        }
        .field {
          display: flex;
          flex-direction: column;
          gap: 3px;
        }
        .field label {
          font-size: 11px;
          color: #a1a1aa;
        }
        .field input {
          width: 100%;
          padding: 5px 7px;
          border-radius: 7px;
          border: 1px solid rgba(255, 255, 255, 0.14);
          background: rgba(255, 255, 255, 0.06);
          color: #f4f4f5;
          font-size: 12px;
          outline: none;
        }
        .field input:focus {
          border-color: #0095f6;
        }
        .btn {
          width: 100%;
          padding: 9px 12px;
          border: none;
          border-radius: 9px;
          font-size: 13px;
          font-weight: 600;
          cursor: pointer;
          transition: opacity 0.15s ease, background 0.15s ease;
        }
        .btn:disabled {
          opacity: 0.5;
          cursor: not-allowed;
        }
        .btn-primary {
          background: #0095f6;
          color: #fff;
        }
        .btn-primary:hover:not(:disabled) {
          background: #1877f2;
        }
        .btn-secondary {
          background: rgba(255, 255, 255, 0.12);
          color: #f4f4f5;
        }
        .btn-secondary:hover:not(:disabled) {
          background: rgba(255, 255, 255, 0.18);
        }
        .btn-danger {
          background: rgba(239, 68, 68, 0.85);
          color: #fff;
        }
        .btn-danger:hover:not(:disabled) {
          background: rgba(220, 38, 38, 0.95);
        }
        .ctrl-row {
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: 8px;
        }
        .status-box {
          padding: 8px 9px;
          border-radius: 8px;
          background: rgba(255, 255, 255, 0.05);
          font-size: 12px;
          color: #e4e4e7;
          display: flex;
          flex-direction: column;
          gap: 4px;
        }
        .status-main {
          word-break: break-word;
        }
        .status-sub {
          font-size: 11px;
          color: #a1a1aa;
          word-break: break-word;
        }
        .progress-wrap {
          display: flex;
          flex-direction: column;
          gap: 4px;
          margin-bottom: 2px;
        }
        .progress-meta {
          display: flex;
          align-items: center;
          justify-content: space-between;
          font-size: 11px;
          font-weight: 600;
          color: #e4e4e7;
        }
        .progress-track {
          width: 100%;
          height: 6px;
          border-radius: 999px;
          background: rgba(255, 255, 255, 0.12);
          overflow: hidden;
        }
        .progress-fill {
          height: 100%;
          width: 0%;
          border-radius: 999px;
          background: linear-gradient(90deg, #0095f6, #38bdf8);
          transition: width 0.25s ease;
        }
        .progress-fill.indeterminate {
          width: 35% !important;
          animation: igDlSlide 1.2s ease-in-out infinite;
        }
        @keyframes igDlSlide {
          0% { transform: translateX(-100%); }
          100% { transform: translateX(320%); }
        }
        .inc-box {
          display: flex;
          flex-direction: column;
          gap: 7px;
          padding: 8px 9px;
          border-radius: 9px;
          border: 1px solid rgba(255, 255, 255, 0.1);
        }
        .inc-title {
          font-size: 12px;
          font-weight: 600;
        }
        .hint-text {
          font-size: 11px;
          color: #a1a1aa;
          word-break: break-word;
        }
        .hint-text.ok {
          color: #86efac;
        }
        .hint-text.error {
          color: #fca5a5;
        }
        .btn-small {
          padding: 6px 10px;
          font-size: 12px;
        }
        .stats-bar {
          display: flex;
          flex-direction: column;
          gap: 2px;
          font-size: 11px;
          color: #cbd5e1;
          padding-top: 2px;
          border-top: 1px solid rgba(255, 255, 255, 0.07);
        }
      </style>

      <button id="pillBtn" class="pill-btn hidden" title="展开下载面板">⬇ IG 下载</button>

      <div id="card" class="card hidden">
        <div class="header">
          <div class="title-wrap">
            <span id="modeBadge" class="badge">用户主页</span>
            <span id="targetName" class="target-name"></span>
          </div>
          <button id="minBtn" class="icon-btn" title="收起">—</button>
        </div>

        <div class="body">
          <div id="videoOptionRow" class="row">
            <label class="checkbox-label">
              <input type="checkbox" id="includeVideosChk" />
              <span>包含视频</span>
            </label>
          </div>

          <div id="collabOptionRow" class="row hidden">
            <label class="checkbox-label" title="开启后会同时下载当前用户作为协作者（非原作者）参与的共创帖子，文件名前缀保留原作者用户名">
              <input type="checkbox" id="includeCollabChk" />
              <span>包含协作者帖子（非原作者）</span>
            </label>
          </div>

          <div id="profileOptions" class="options-grid hidden">
            <div class="field">
              <label id="maxPostsLabel" for="maxPostsInput">最多帖子数 (留空=全部)</label>
              <input type="number" id="maxPostsInput" min="1" placeholder="全部" />
            </div>
            <div class="field">
              <label for="pageDelayInput">翻页间隔 (ms)</label>
              <input type="number" id="pageDelayInput" min="500" step="100" />
            </div>
          </div>

          <div id="namingHint" class="naming-hint">命名：用户名_帖子ID_01.jpg</div>

          <div id="incrementalBox" class="inc-box hidden">
            <div class="row">
              <span class="inc-title">增量下载（可选）</span>
              <button id="clearListBtn" class="icon-btn hidden" title="清除已导入的清单">✕</button>
            </div>
            <button id="importBtn" class="btn btn-secondary btn-small">导入已下载清单 (.txt)</button>
            <input type="file" id="importInput" class="hidden" accept=".txt,text/plain" />
            <div id="listInfo" class="hint-text"></div>
            <div id="skipModeRow" class="row">
              <label class="checkbox-label">
                <input type="radio" name="skipMode" id="skipStrictRadio" />
                <span>严格（文件名）</span>
              </label>
              <label class="checkbox-label">
                <input type="radio" name="skipMode" id="skipLooseRadio" />
                <span>宽松（帖子 ID）</span>
              </label>
            </div>
            <div id="skipModeHint" class="hint-text"></div>
          </div>

          <button id="actionBtn" class="btn btn-primary">下载</button>

          <button id="exportBtn" class="btn btn-secondary hidden">仅导出文件名清单 (.txt)</button>
          <div id="exportHint" class="hint-text hidden">只翻页读取帖子列表，不下载媒体；仅当列表信息不全时才单独访问该帖。导出全部符合条件的文件名，不受已导入清单影响。</div>
          <div id="reelsHint" class="hint-text hidden">以上功能都不包含 Reels；要下载 Reels，请切换到该用户的 Reels 标签页。</div>

          <div id="runningControls" class="ctrl-row hidden">
            <button id="pauseBtn" class="btn btn-secondary">暂停</button>
            <button id="stopBtn" class="btn btn-danger">停止</button>
          </div>

          <div id="statusBox" class="status-box hidden">
            <div id="progressWrap" class="progress-wrap hidden">
              <div class="progress-meta">
                <span id="progressLabel">进度</span>
                <span id="progressCounter">0 / 0</span>
              </div>
              <div class="progress-track">
                <div id="progressFill" class="progress-fill"></div>
              </div>
            </div>
            <div id="statusMain" class="status-main"></div>
            <div id="statusSub" class="status-sub hidden"></div>
            <div id="statsBar" class="stats-bar hidden"></div>
          </div>
        </div>
      </div>
    `;

    // 初始化表单持久化状态
    const includeChk = shadowRoot.getElementById('includeVideosChk');
    includeChk.checked = Boolean(getStoredValue(STORAGE_KEYS.includeVideos, false));
    includeChk.addEventListener('change', () => {
      setStoredValue(STORAGE_KEYS.includeVideos, includeChk.checked);
    });

    const includeCollabChk = shadowRoot.getElementById('includeCollabChk');
    includeCollabChk.checked = Boolean(getStoredValue(STORAGE_KEYS.includeCollabPosts, false));
    includeCollabChk.addEventListener('change', () => {
      setStoredValue(STORAGE_KEYS.includeCollabPosts, includeCollabChk.checked);
      renderPanel();
    });

    const pageDelayInput = shadowRoot.getElementById('pageDelayInput');
    pageDelayInput.value = String(getStoredValue(STORAGE_KEYS.pageDelayMs, 1500));
    pageDelayInput.addEventListener('change', () => {
      const val = Math.max(500, Number(pageDelayInput.value) || 1500);
      pageDelayInput.value = String(val);
      setStoredValue(STORAGE_KEYS.pageDelayMs, val);
    });

    shadowRoot.getElementById('minBtn').addEventListener('click', () => {
      setStoredValue(STORAGE_KEYS.minimized, true);
      renderPanel();
    });

    shadowRoot.getElementById('pillBtn').addEventListener('click', () => {
      setStoredValue(STORAGE_KEYS.minimized, false);
      renderPanel();
    });

    const importInput = shadowRoot.getElementById('importInput');
    shadowRoot.getElementById('importBtn').addEventListener('click', () => importInput.click());
    importInput.addEventListener('change', () => {
      const file = importInput.files?.[0];
      if (file) {
        // 读完再清空，保证同一个文件修改后可以再次导入
        importSkipListFile(file).finally(() => {
          importInput.value = '';
        });
      }
    });

    shadowRoot.getElementById('clearListBtn').addEventListener('click', () => {
      skipList = null;
      skipListError = '';
      renderPanel();
    });

    for (const [id, mode] of [['skipStrictRadio', 'strict'], ['skipLooseRadio', 'loose']]) {
      shadowRoot.getElementById(id).addEventListener('change', () => {
        setStoredValue(STORAGE_KEYS.skipListMode, mode);
        renderPanel();
      });
    }

    const readMaxPosts = () => {
      const rawMax = shadowRoot.getElementById('maxPostsInput').value.trim();
      return rawMax ? Math.max(1, parseInt(rawMax, 10) || 0) : 0;
    };

    shadowRoot.getElementById('actionBtn').addEventListener('click', () => {
      if (taskState.running) return;
      const ctx = detectPageContext();
      if (ctx.type === 'post') {
        runSinglePostDownload(ctx.shortcode, ctx.usernameHint);
      } else if (ctx.type === 'profile') {
        runProfileBatchDownload(ctx.username, readMaxPosts());
      } else if (ctx.type === 'reels') {
        runReelsDownload(ctx.username, readMaxPosts());
      }
    });

    shadowRoot.getElementById('exportBtn').addEventListener('click', () => {
      if (taskState.running) return;
      const ctx = detectPageContext();
      if (ctx.type === 'profile') {
        runProfileExport(ctx.username, readMaxPosts());
      }
    });

    shadowRoot.getElementById('pauseBtn').addEventListener('click', () => {
      if (!taskState.running) return;
      taskState.paused = !taskState.paused;
      updateStatus(taskState.paused ? '已暂停，点击“继续”恢复' : '继续执行中...');
    });

    shadowRoot.getElementById('stopBtn').addEventListener('click', () => {
      if (!taskState.running) return;
      taskState.aborted = true;
      taskState.paused = false;
      updateStatus('正在停止...');
    });

    document.body.appendChild(uiHost);
  }

  /** 统计栏内容：首行为进度，其后每种跳过原因各占一行，互不混在一起 */
  function buildStatsLines() {
    const st = taskState.stats;
    const total = taskState.progress.total;
    const exporting = taskState.action === 'export';
    const isReels = taskState.mode === 'reels';
    const unit = isReels ? '个' : '帖';
    const posts =
      `${isReels ? 'Reels' : '帖子'} ${st.postsScanned}` +
      (taskState.mode !== 'post' && total > 0 ? `/${total}` : '');

    const lines = [
      exporting
        ? `${posts} | 已列出 ${st.filesListed} 个文件名`
        : `${posts} | 已下载 ${st.filesDownloaded} 个 | 失败 ${st.filesFailed} 个`,
    ];
    const optional = [
      [st.postsFailed, `失败 · 无法获取${isReels ? '视频' : '帖子内容'}: ${st.postsFailed} ${unit}${exporting ? '（未写入清单）' : ''}`],
      [st.filesSkippedVideo, `跳过 · 是视频: ${st.filesSkippedVideo} 个文件`],
      [st.postsSkippedReels, `跳过 · 是 Reels: ${st.postsSkippedReels} 帖`],
      [st.postsSkippedCollab, `跳过 · 只是协作者: ${st.postsSkippedCollab} ${unit}`],
      [st.filesSkippedByList, `跳过 · 清单中已有: ${st.filesSkippedByList} 个文件`],
      [st.postsSkippedByList, `跳过 · 清单中已有: ${st.postsSkippedByList} ${unit}`],
      [exporting ? st.postsLookedUp : 0, `补查 · 列表信息不全，已单独访问: ${st.postsLookedUp} 帖`],
    ];
    for (const [count, text] of optional) {
      if (count > 0) lines.push(text);
    }
    return lines;
  }

  function renderIncrementalBox(isReels) {
    const running = taskState.running;
    const mode = getSkipListMode();
    const listInfo = shadowRoot.getElementById('listInfo');
    const strictRadio = shadowRoot.getElementById('skipStrictRadio');
    const looseRadio = shadowRoot.getElementById('skipLooseRadio');
    const clearListBtn = shadowRoot.getElementById('clearListBtn');
    const importBtn = shadowRoot.getElementById('importBtn');

    if (skipList) {
      listInfo.className = 'hint-text ok';
      listInfo.textContent =
        `已导入 ${skipList.fileName}：识别到 ` +
        (isReels ? '' : `${skipList.names.size} 个文件名、`) +
        `${skipList.postIds.size} 个${isReels ? '' : '帖子'} ID`;
    } else {
      listInfo.className = skipListError ? 'hint-text error' : 'hint-text';
      listInfo.textContent = skipListError || '未导入，将下载全部。可直接用 ls / tree 等命令的输出';
    }
    importBtn.textContent = skipList ? '重新导入清单 (.txt)' : '导入已下载清单 (.txt)';
    clearListBtn.classList.toggle('hidden', !skipList);

    strictRadio.checked = mode === 'strict';
    looseRadio.checked = mode === 'loose';
    shadowRoot.getElementById('skipModeRow').classList.toggle('hidden', isReels);
    shadowRoot.getElementById('skipModeHint').textContent = isReels
      ? '清单里出现过 Reel 的 ID 就跳过'
      : mode === 'strict'
        ? '文件名一致才跳过（忽略 .jpg/.png 等后缀），缺的单张会补下'
        : '清单里出现过帖子 ID 就跳过整个帖子';

    for (const el of [importBtn, clearListBtn, strictRadio, looseRadio]) {
      el.disabled = running;
    }
  }

  function renderPanel() {
    ensureUiMounted();
    if (!shadowRoot) return;

    const pillBtn = shadowRoot.getElementById('pillBtn');
    const card = shadowRoot.getElementById('card');
    const modeBadge = shadowRoot.getElementById('modeBadge');
    const targetName = shadowRoot.getElementById('targetName');
    const profileOptions = shadowRoot.getElementById('profileOptions');
    const namingHint = shadowRoot.getElementById('namingHint');
    const actionBtn = shadowRoot.getElementById('actionBtn');
    const incrementalBox = shadowRoot.getElementById('incrementalBox');
    const exportBtn = shadowRoot.getElementById('exportBtn');
    const exportHint = shadowRoot.getElementById('exportHint');
    const runningControls = shadowRoot.getElementById('runningControls');
    const pauseBtn = shadowRoot.getElementById('pauseBtn');
    const includeChk = shadowRoot.getElementById('includeVideosChk');
    const collabOptionRow = shadowRoot.getElementById('collabOptionRow');
    const includeCollabChk = shadowRoot.getElementById('includeCollabChk');
    const maxPostsInput = shadowRoot.getElementById('maxPostsInput');
    const pageDelayInput = shadowRoot.getElementById('pageDelayInput');
    const statusBox = shadowRoot.getElementById('statusBox');
    const progressWrap = shadowRoot.getElementById('progressWrap');
    const progressLabel = shadowRoot.getElementById('progressLabel');
    const progressCounter = shadowRoot.getElementById('progressCounter');
    const progressFill = shadowRoot.getElementById('progressFill');
    const statusMain = shadowRoot.getElementById('statusMain');
    const statusSub = shadowRoot.getElementById('statusSub');
    const statsBar = shadowRoot.getElementById('statsBar');

    // 页面不是主页、Reels 标签页或帖子，且没有正在执行的任务 -> 隐藏整个悬浮窗
    const shouldShow = taskState.running || currentContext.type !== 'other';
    if (!shouldShow) {
      pillBtn.classList.add('hidden');
      card.classList.add('hidden');
      return;
    }

    const minimized = Boolean(getStoredValue(STORAGE_KEYS.minimized, false));
    if (minimized) {
      pillBtn.classList.remove('hidden');
      card.classList.add('hidden');
      if (taskState.running) {
        const p = taskState.progress;
        if (p.total > 0) {
          const pct = Math.min(100, Math.round((p.current / p.total) * 100));
          pillBtn.textContent = `⬇ ${p.current}/${p.total} (${pct}%)`;
        } else {
          pillBtn.textContent = `⬇ 已处理 ${p.current} ${p.unit}`;
        }
      } else {
        pillBtn.textContent = '⬇ IG 下载';
      }
      return;
    }

    pillBtn.classList.add('hidden');
    card.classList.remove('hidden');

    // 任务执行中锁定展示当前任务模式；空闲时跟随页面上下文切换
    const activeMode = taskState.running ? taskState.mode : currentContext.type;
    const exporting = taskState.running && taskState.action === 'export';

    const isReels = activeMode === 'reels';

    incrementalBox.classList.toggle('hidden', activeMode === 'post');
    for (const el of [exportBtn, exportHint, shadowRoot.getElementById('reelsHint')]) {
      el.classList.toggle('hidden', activeMode !== 'profile');
    }
    shadowRoot.getElementById('videoOptionRow').classList.toggle('hidden', isReels);
    shadowRoot.getElementById('maxPostsLabel').textContent =
      isReels ? '最多数量 (留空=全部)' : '最多帖子数 (留空=全部)';
    exportBtn.textContent = exporting ? '正在导出清单...' : '仅导出文件名清单 (.txt)';
    exportBtn.disabled = taskState.running;
    renderIncrementalBox(isReels);

    if (activeMode === 'post') {
      modeBadge.textContent = '帖子页面';
      modeBadge.className = 'badge post';
      targetName.textContent = taskState.running
        ? taskState.targetLabel
        : currentContext.shortcode || '';
      collabOptionRow.classList.add('hidden');
      profileOptions.classList.add('hidden');
      actionBtn.textContent = taskState.running ? '正在下载帖子...' : '下载当前帖子';
      namingHint.textContent = '命名：原作者用户名_帖子数字ID_01.ext';
    } else {
      const uname = taskState.running
        ? taskState.targetLabel
        : `@${currentContext.username || ''}`;
      modeBadge.textContent = isReels ? 'Reels' : '用户主页';
      modeBadge.className = 'badge';
      targetName.textContent = uname;
      collabOptionRow.classList.remove('hidden');
      profileOptions.classList.remove('hidden');
      if (taskState.running && !exporting) {
        actionBtn.textContent = isReels ? '正在下载 Reels...' : '正在批量下载...';
      } else {
        actionBtn.textContent =
          (isReels ? '下载全部 Reels' : '批量下载全部帖子') + (skipList ? '（跳过清单已有）' : '');
      }
      const rawName = taskState.running
        ? taskState.targetLabel.replace(/^@/, '')
        : currentContext.username || '用户名';
      const includeCollab = Boolean(getStoredValue(STORAGE_KEYS.includeCollabPosts, false));
      namingHint.textContent =
        `命名：${includeCollab ? '原作者用户名' : rawName}_${isReels ? '数字ID.mp4' : '帖子数字ID_01.ext'}`;
    }

    includeChk.disabled = taskState.running;
    includeCollabChk.disabled = taskState.running;
    maxPostsInput.disabled = taskState.running;
    pageDelayInput.disabled = taskState.running;
    actionBtn.disabled = taskState.running;

    if (taskState.running) {
      runningControls.classList.remove('hidden');
      pauseBtn.textContent = taskState.paused ? '继续' : '暂停';
    } else {
      runningControls.classList.add('hidden');
    }

    // 状态与进度显示
    const hasStatus = taskState.running || (taskState.statusText && taskState.statusText !== '就绪');
    if (hasStatus) {
      statusBox.classList.remove('hidden');

      // 进度条与 xxx/xxxx 计数
      const p = taskState.progress;
      const showProgress = taskState.running || p.total > 0 || p.current > 0;
      if (showProgress) {
        progressWrap.classList.remove('hidden');
        progressLabel.textContent =
          p.unit === '文件' ? '文件进度' : p.unit === '个' ? 'Reels 进度' : '帖子进度';
        if (p.total > 0) {
          const pct = Math.min(100, Math.round((p.current / p.total) * 100));
          progressCounter.textContent = `${p.current} / ${p.total} (${pct}%)`;
          progressFill.classList.remove('indeterminate');
          progressFill.style.width = `${pct}%`;
        } else {
          progressCounter.textContent = `已处理 ${p.current} ${p.unit}`;
          if (taskState.running) {
            progressFill.classList.add('indeterminate');
            progressFill.style.width = '';
          } else {
            progressFill.classList.remove('indeterminate');
            const finishedCleanly =
              !taskState.aborted && !String(taskState.statusText || '').startsWith('出错');
            progressFill.style.width = finishedCleanly ? '100%' : '0%';
          }
        }
      } else {
        progressWrap.classList.add('hidden');
      }

      statusMain.textContent = taskState.statusText;
      if (taskState.detailText) {
        statusSub.classList.remove('hidden');
        statusSub.textContent = taskState.detailText;
      } else {
        statusSub.classList.add('hidden');
      }

      if (Object.values(taskState.stats).some((n) => n > 0)) {
        statsBar.classList.remove('hidden');
        statsBar.replaceChildren(
          ...buildStatsLines().map((text) => {
            const line = document.createElement('div');
            line.textContent = text;
            return line;
          })
        );
      } else {
        statsBar.classList.add('hidden');
      }
    } else {
      statusBox.classList.add('hidden');
    }
  }

  // =========================
  // SPA 路由监听
  // =========================
  function handleRouteChange(force = false) {
    if (!force && location.href === lastUrl) return;
    lastUrl = location.href;

    const nextCtx = detectPageContext(location.pathname);
    const changed =
      nextCtx.type !== currentContext.type ||
      nextCtx.username !== currentContext.username ||
      nextCtx.shortcode !== currentContext.shortcode;

    currentContext = nextCtx;
    if (changed && !taskState.running) {
      taskState.statusText = '就绪';
      taskState.detailText = '';
      taskState.progress = {
        current: 0,
        total: 0,
        unit: nextCtx.type === 'post' ? '文件' : '帖',
      };
      taskState.stats = createEmptyStats();
    }
    renderPanel();
  }

  function installRouteWatcher() {
    const wrapHistory = (fnName) => {
      try {
        const orig = PAGE_WINDOW.history[fnName];
        if (typeof orig === 'function' && !orig.__igDlPatched) {
          const wrapped = function () {
            const ret = orig.apply(this, arguments);
            setTimeout(() => handleRouteChange(false), 50);
            return ret;
          };
          wrapped.__igDlPatched = true;
          PAGE_WINDOW.history[fnName] = wrapped;
        }
      } catch (_) {}
    };

    wrapHistory('pushState');
    wrapHistory('replaceState');
    window.addEventListener('popstate', () => setTimeout(() => handleRouteChange(false), 50));
    setInterval(() => handleRouteChange(false), 600);
  }

  // =========================
  // 启动入口
  // =========================
  installNetworkSniffer();

  const onReady = () => {
    installRouteWatcher();
    handleRouteChange(true);
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', onReady, { once: true });
  } else {
    onReady();
  }
})();
