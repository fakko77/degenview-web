// Reçoit les notifications, site fermé. Rien n'est gardé en cache ici : le serveur décide.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("push", (e) => {
  let m = {};
  try { m = e.data.json(); } catch { m = { texte: e.data ? e.data.text() : "" }; }
  // iOS coupe l'abonnement d'un site qui reçoit un message sans rien afficher : toujours montrer.
  e.waitUntil(self.registration.showNotification(m.titre || "DegenView Web", {
    body: m.texte || "", tag: m.etiquette || undefined, icon: "/icone-192.png", badge: "/icone-192.png",
    lang: "fr", data: { lien: m.lien || "/" }, renotify: Boolean(m.etiquette),
  }));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  e.waitUntil((async () => {
    const pages = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    if (pages.length) return pages[0].focus();
    return self.clients.openWindow(new URL(e.notification.data?.lien || "/", self.location.origin).href);
  })());
});
