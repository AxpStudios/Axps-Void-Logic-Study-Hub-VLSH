/* ============================================================
   VLSH Service Worker
   ------------------------------------------------------------
   目标：
     1. 静态资源缓存 —— 二次打开更快
     2. 断网时给一个说得过去的离线页，而不是浏览器的错误页
     3. 支持后续更新（新版本部署后能自动接管）

   **不缓存的东西（重要）**：
     - /api/ 开头的所有请求
       论坛是动态的，缓存 API 会让人看到过期数据，
       而且用户 A 的响应可能被塞给用户 B（共享缓存）。
     - 非 GET 请求（发帖、留言、投票都是 POST）

   缓存策略分类：
     forum.html    -> network-first（要最新版本，但要离线可用）
     静态资源      -> cache-first（vendor 字体图标几乎不变）
     其它          -> 走网络，失败再退缓存
   ============================================================ */

// 改动图标等 /assets/ 下的文件时，必须把这个版本号 +1：
// 下面 isStatic() 对 /assets/ 走 cache-first，永远不发网络请求，
// 光改文件名或加 ?v= 都刷不掉已装好的浏览器，只有换版本号才会清缓存。
const VERSION = 'anstudy-v34';
const STATIC_CACHE = `${VERSION}-static`;
const PAGE_CACHE = `${VERSION}-pages`;

// 预缓存：首次安装就把这些抓好，断网后至少能用
const PRECACHE = [
  '/forum.html',
  '/manifest.json',
  '/assets/icon-32.png',
  '/assets/icon-180.png',
  '/assets/icon-192.png',
];

// 离线兜底页（内联，不额外请求，断网时才能保证有东西显示）
const OFFLINE_HTML = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<title>VLSH · 离线</title>
<style>
  :root { color-scheme: light dark; }
  html, body { height: 100%; margin: 0; }
  body {
    display: grid; place-items: center;
    font: 15px/1.7 -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
    background: #0f1520; color: #d6deeb;
    padding: 24px; text-align: center;
  }
  .card { max-width: 380px; }
  .ico { font-size: 44px; margin-bottom: 14px; opacity: .85; }
  h1 { font-size: 19px; margin: 0 0 10px; font-weight: 800; }
  p { margin: 0 0 20px; color: #8b96b0; font-size: 14px; }
  button {
    border: 1px solid #2f3648; background: #1a1d27; color: #d6deeb;
    padding: 10px 22px; border-radius: 10px; font-size: 14px;
    cursor: pointer; font-family: inherit;
  }
  button:hover { background: #232839; }
  small { display: block; margin-top: 18px; color: #5c6580; font-size: 12px; }
</style>
</head>
<body>
  <div class="card">
    <div class="ico">📡</div>
    <h1>现在没有网络</h1>
    <p>VLSH 需要联网才能获取帖子。<br>网络恢复后点下面重试即可。</p>
    <button onclick="location.reload()">重试</button>
    <small>已经打开过的页面可能还可以看</small>
  </div>
</body>
</html>`;

// ---------------------------------------------------------------- install
self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(PAGE_CACHE);
      // 逐个抓，某个失败不影响整体安装
      await Promise.all(
        PRECACHE.map((url) =>
          fetch(url, { cache: 'reload' })
            .then((r) => (r.ok ? cache.put(url, r) : null))
            .catch(() => null)
        )
      );
      // 立刻接管，不等旧 worker 自然退出
      await self.skipWaiting();
    })()
  );
});

// ---------------------------------------------------------------- activate
self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      // 清掉旧版本的缓存
      const keys = await caches.keys();
      await Promise.all(
        keys
          .filter((k) => k.startsWith('anstudy-') && !k.startsWith(VERSION))
          .map((k) => caches.delete(k))
      );
      await self.clients.claim();
    })()
  );
});

// ---------------------------------------------------------------- 工具
function isApi(url) {
  return url.pathname.startsWith('/api/');
}

function isStatic(url) {
  // vendor 和 assets 里的东西内容不变，适合 cache-first
  if (url.pathname.startsWith('/vendor/')) return true;
  if (url.pathname.startsWith('/assets/')) return true;
  return /\.(png|jpg|jpeg|gif|webp|svg|ico|woff2?|ttf)$/i.test(url.pathname);
}

// 程序 CSS/JS 也走 network-first；安装旧版后直接加载 style.css，
// 如果保留 cache-first，VERSION 升级但浏览器仍会执行上一版布局和脚本。
function isAsset(url) {
  return isStatic(url) || /\.(css|js)$/i.test(url.pathname);
}

// network-first：先要最新的，失败再用缓存
async function networkFirst(request, cacheName) {
  const cache = await caches.open(cacheName);
  try {
    const resp = await fetch(request);
    if (resp && resp.ok) {
      // 复制一份再放缓存 —— 响应流只能读一次
      await cache.put(request, resp.clone());
    }
    return resp;
  } catch (e) {
    const hit = await cache.match(request);
    if (hit) return hit;
    throw e;
  }
}

// cache-first：缓存优先，没有就联网并补进缓存
async function cacheFirst(request, cacheName) {
  const cache = await caches.open(cacheName);
  const hit = await cache.match(request);
  if (hit) return hit;
  const resp = await fetch(request);
  if (resp && resp.ok) cache.put(request, resp.clone());
  return resp;
}

// ---------------------------------------------------------------- fetch
self.addEventListener('fetch', (event) => {
  const req = event.request;

  // 只处理 GET。POST/PUT/DELETE 一律直连（发帖留言不能被缓存拦）
  if (req.method !== 'GET') return;

  const url = new URL(req.url);

  // 只接管同源请求。第三方（如果有）不碰
  if (url.origin !== self.location.origin) return;

  // **API 一律不缓存**，直接走网络。
  // 缓存 API 的后果：看到过期帖子、未读数是旧的、甚至串到别的账号。
  if (isApi(url)) return;

  // 页面导航：network-first，断网给离线页
  if (req.mode === 'navigate' || url.pathname.endsWith('/forum.html')) {
    event.respondWith(
      (async () => {
        try {
          return await networkFirst(req, PAGE_CACHE);
        } catch (e) {
          const cache = await caches.open(PAGE_CACHE);
          const hit = await cache.match('/forum.html');
          if (hit) return hit;
          // 连缓存的 forum.html 都没有 -> 离线提示页
          return new Response(OFFLINE_HTML, {
            status: 200,
            headers: { 'Content-Type': 'text/html; charset=utf-8' },
          });
        }
      })()
    );
    return;
  }

  // 静态资源：cache-first
  if (isAsset(url)) {
    event.respondWith(
      networkFirst(req, STATIC_CACHE).catch(() => {
        // 静态资源拿不到就返回空响应，不弹错误
        return new Response('', { status: 504 });
      })
    );
    return;
  }

  // 其它同源 GET（比如 /uploads/xxx.png）：走网络，失败退缓存
  event.respondWith(
    (async () => {
      try {
        return await networkFirst(req, STATIC_CACHE);
      } catch (e) {
        return new Response('', { status: 504 });
      }
    })()
  );
});

// ---------------------------------------------------------------- message
// 页面可以发消息让 SW 立即更新
self.addEventListener('message', (event) => {
  if (event.data === 'skipWaiting') self.skipWaiting();
});
