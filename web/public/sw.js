/* Print Far Home service worker: handles POST /share-target (Android share sheet) and Web Push (push, notificationclick).
   Stores the shared payload in IndexedDB and redirects to the print page, which consumes it.
   No caching, no other fetch handling. */
const DB = "pfh-share";
const STORE = "inbox";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

function openDb() {
  return new Promise((resolve, reject) => {
    const r = indexedDB.open(DB, 1);
    r.onupgradeneeded = () => r.result.createObjectStore(STORE);
    r.onsuccess = () => resolve(r.result);
    r.onerror = () => reject(r.error);
  });
}

async function save(payload) {
  const db = await openDb();
  await new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, "readwrite");
    tx.objectStore(STORE).put(payload, "latest");
    tx.oncomplete = resolve;
    tx.onerror = () => reject(tx.error);
  });
  db.close();
}

function foreignReferrer(request) {
  // A share sheet sends no referrer; a web page posting to /share-target does. Ignore cross-site posts.
  const ref = request.referrer;
  if (!ref || ref === "about:client") return false;
  try {
    return new URL(ref).origin !== self.location.origin;
  } catch (_) {
    return true;
  }
}

async function handleShare(request) {
  if (foreignReferrer(request)) return Response.redirect("/#/print", 303);
  try {
    const form = await request.formData();
    const files = form.getAll("file").filter((f) => typeof f !== "string" && f.size > 0);
    const str = (k) => (typeof form.get(k) === "string" ? form.get(k) : "");
    await save({ files, url: str("url"), text: str("text"), title: str("title"), ts: Date.now() });
  } catch (_) {
    /* fall through: the page shows an empty state */
  }
  return Response.redirect("/#/print?shared=1", 303);
}

// ---- Web Push (docs/CONTRACT-v7.md): payload is {title, body, url, tag}; only same-origin paths are opened.
self.addEventListener("push", (event) => {
  let d = {};
  try {
    d = event.data ? event.data.json() : {};
  } catch (_) {
    /* show the generic notification */
  }
  const title = typeof d.title === "string" && d.title ? d.title : "Print Far Home";
  event.waitUntil(
    self.registration.showNotification(title, {
      body: typeof d.body === "string" ? d.body : "",
      icon: "/icons/icon-192.png",
      badge: "/icons/icon-192.png",
      tag: typeof d.tag === "string" && d.tag ? d.tag : undefined,
      data: { url: typeof d.url === "string" && d.url.startsWith("/") && !d.url.startsWith("//") ? d.url : "/#/print" },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = new URL(event.notification.data && event.notification.data.url ? event.notification.data.url : "/#/print", self.location.origin).href;
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((list) => {
      for (const c of list) {
        if (new URL(c.url).origin === self.location.origin && "focus" in c) {
          if ("navigate" in c) return c.navigate(target).then((w) => (w || c).focus()).catch(() => c.focus());
          return c.focus();
        }
      }
      return self.clients.openWindow(target);
    }),
  );
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method === "POST" && url.pathname === "/share-target") {
    event.respondWith(handleShare(event.request));
  }
});
