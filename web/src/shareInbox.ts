/** Reads (and clears) what the service worker stored from an Android share (POST /share-target). */
export type SharedPayload = { files: File[]; url: string; text: string; title: string; ts: number };

function open(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const r = indexedDB.open("pfh-share", 1);
    r.onupgradeneeded = () => r.result.createObjectStore("inbox");
    r.onsuccess = () => resolve(r.result);
    r.onerror = () => reject(r.error);
  });
}

export async function takeShared(): Promise<SharedPayload | null> {
  try {
    const db = await open();
    const val = await new Promise<SharedPayload | undefined>((resolve, reject) => {
      const tx = db.transaction("inbox", "readwrite");
      const st = tx.objectStore("inbox");
      const g = st.get("latest");
      g.onsuccess = () => { st.delete("latest"); resolve(g.result as SharedPayload | undefined); };
      g.onerror = () => reject(g.error);
    });
    db.close();
    return val ?? null;
  } catch {
    return null;
  }
}
