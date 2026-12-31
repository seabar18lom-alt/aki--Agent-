/* aki-agent v1.19.5 PC 리모컨 PWA 서비스워커 — network-first 전략
 *
 * 구버전 캐시가 새 UI를 가리는 "캐시 고착"을 막기 위해, 정적 셸이라도 항상 네트워크를 먼저
 * 시도하고 성공하면 캐시를 조용히 갱신한다. 네트워크가 없을 때만 캐시로 폴백한다.
 * /api/* 와 GET 이외의 요청은 절대 캐시하지 않는다(토큰 인증·스크린샷·오디오 포함).
 */
const CACHE_NAME = "pc-remote-v1195";
const SHELL_ASSETS = [
  "/",
  "/index.html",
  "/styles.css",
  "/app.js",
  "/manifest.json",
  "/manifest.webmanifest",
  "/icon.svg",
  "/aki-avatar.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) => cache.addAll(SHELL_ASSETS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  let url;
  try {
    url = new URL(request.url);
  } catch (e) {
    return;
  }
  // /api/* · 다른 출처 · POST 등은 캐시하지 않고 항상 네트워크로 직결한다.
  if (url.origin !== self.location.origin || url.pathname.startsWith("/api/") || request.method !== "GET") {
    return;
  }
  // network-first: 네트워크 → 성공 시 캐시 갱신 → 실패(오프라인) 시 캐시 폴백
  event.respondWith(
    fetch(request)
      .then((resp) => {
        if (resp && resp.ok && resp.type === "basic") {
          const clone = resp.clone();
          caches
            .open(CACHE_NAME)
            .then((cache) => cache.put(request, clone))
            .catch(() => {});
        }
        return resp;
      })
      .catch(() =>
        caches.match(request).then((cached) => {
          if (cached) return cached;
          if (request.mode === "navigate") {
            return caches.match("/index.html");
          }
          return new Response("", { status: 504, statusText: "offline" });
        })
      )
  );
});
