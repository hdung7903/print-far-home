/* Print Far Home service worker: handles ONLY POST /share-target (Android share sheet).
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

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method === "POST" && url.pathname === "/share-target") {
    event.respondWith(handleShare(event.request));
  }
});
