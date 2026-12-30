// Reçoit les notifications, site fermé. Rien n'est gardé en cache ici : le serveur décide.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("push", (e) => {
  let m = {};
  try { m = e.data.json(); } catch { m = { texte: e.data ? e.data.text() : "" }; }
  // iOS coupe l'abonnement d'un site qui reçoit un message sans rien afficher : toujours montrer.
  e.waitUntil(self.registration.showNotification(m.titre || "DegenView Web", {
    body: m.texte || "", tag: m.etiquette || undefined, icon: "/icone-192.png", badge: "/badge-96.png", vibrate: [200, 100, 200],
    lang: "fr", data: { lien: m.lien || "/" }, renotify: Boolean(m.etiquette),
  }));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  e.waitUntil((async () => {
    const pages = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    // Le graphique plutôt que le scanner, s'ils sont ouverts tous les deux.
    const page = pages.find((p) => new URL(p.url).pathname === "/") || pages[0];
    if (page) return page.focus();
    return self.clients.openWindow(new URL(e.notification.data?.lien || "/", self.location.origin).href);
  })());
});
// Le navigateur renouvelle parfois l'abonnement de lui-même : sans ceci, les alertes s'arrêteraient
// sans rien dire jusqu'à la prochaine visite du site.
self.addEventListener("pushsubscriptionchange", (e) => {
  e.waitUntil((async () => {
    const cle = e.oldSubscription?.options.applicationServerKey;
    const nouveau = e.newSubscription
      || (cle && await self.registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: cle }));
    if (!nouveau) return;
    const envoie = (chemin, corps) => fetch(chemin, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corps) });
    await envoie("/api/push/abonner", { abonnement: nouveau.toJSON(), appareil: "Abonnement renouvelé" });
    if (e.oldSubscription) await envoie("/api/push/desabonner", { adresse: e.oldSubscription.endpoint });
  })());
});
