// La page autour de DegenView : chargement, connexion au broker, notifications, alertes du serveur.
const $ = (id) => document.getElementById(id);
const appareil = (() => {
  try {
    let nom = localStorage.getItem("degenview-web.appareil");
    if (!nom) localStorage.setItem("degenview-web.appareil", (nom = crypto.randomUUID()));
    return nom;
  } catch { return crypto.randomUUID(); }
})();
globalThis.dvWebAppareil = appareil;

async function api(chemin, corps) {
  const reponse = await fetch(chemin, corps === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corps),
  }).catch(() => { throw new Error("Le serveur ne répond pas."); });
  if (reponse.status === 401) { location.href = "/entrer"; throw new Error("Session expirée."); }
  const rendu = await reponse.json().catch(() => ({}));
  if (!reponse.ok) throw Object.assign(new Error(rendu.detail || `Erreur ${reponse.status}`), rendu);
  return rendu;
}

// --- chargement de DegenView -------------------------------------------------------------------

function echec(texte) {
  $("attente").hidden = false;
  $("attente-barre").hidden = true;
  $("attente-texte").textContent = texte;
  // Les alertes et les notifications vivent sur le serveur : le panneau marche même sans DegenView.
  $("attente-choix").hidden = false;
}
$("attente-encore").onclick = () => location.reload();
$("attente-panneau").onclick = () => ouvre();

// Safari peut refuser un si gros fichier dans sa réserve ordinaire et le retélécharger à chaque
// visite : la page le range elle-même, une fois par version.
async function range(reserve, adresse, reponse) {
  await reserve.put(adresse, reponse);
  for (const autre of await reserve.keys()) {
    if (new URL(autre.url).pathname !== adresse) await reserve.delete(autre);
  }
}
async function telecharge(adresse, taille) {
  const reserve = await globalThis.caches?.open("degenview").catch(() => null);
  const garde = await reserve?.match(adresse).catch(() => null);
  if (garde) return garde;
  const reponse = await fetch(adresse, reserve ? { cache: "no-store" } : {});
  if (reponse.status === 401) { location.href = "/entrer"; }
  if (!reponse.ok) throw new Error(`le module n'a pas pu être téléchargé (${reponse.status})`);
  if (reserve) range(reserve, adresse, reponse.clone()).catch(() => {});
  let recus = 0;
  const suivi = new TransformStream({
    transform(morceau, sortie) {
      recus += morceau.byteLength;
      $("attente-barre").value = (100 * recus) / taille;
      sortie.enqueue(morceau);
    },
  });
  return new Response(reponse.body.pipeThrough(suivi), { headers: { "Content-Type": "application/wasm" } });
}

// Un iPhone peut refuser de réserver 1 Go : la page se contente alors de moins.
function memoire([depart, plafond]) {
  for (const pages of [plafond, 12288, 8192, 6144]) {
    try { return new WebAssembly.Memory({ initial: depart, maximum: pages, shared: true }); } catch { /* plus petit */ }
  }
  throw new Error("il n'y a pas assez de mémoire libre. Ferme des onglets ou des applis, puis recharge.");
}

async function demarre() {
  if (!globalThis.crossOriginIsolated) {
    if (!isSecureContext) throw new Error("ouvre le site en https : sans lui, le navigateur bloque DegenView et les notifications.");
    throw new Error(iphone && installe
      ? "l'appli de l'écran d'accueil n'a pas accès à la mémoire partagée. Regarde tes graphiques dans Safari ; ici, les notifications et les alertes marchent."
      : "ce navigateur bloque la mémoire partagée. Mets-le à jour (Safari 16.4 ou plus).");
  }
  $("attente-texte").textContent = "Chargement de DegenView…";
  const version = await api("/version.json");
  const module = await import(`/${version.dossier}/degenview_web_app.js`);
  await module.default({
    module_or_path: telecharge(`/${version.dossier}/degenview_web_app_bg.wasm`, version.taille), memory: memoire(version.memoire),
  });
  $("attente-texte").textContent = "Ouverture…";
  await module.start($("canvas"), undefined, appareil);
  $("attente").hidden = true;
  degenview = module;
  for (const demande of demandes.splice(0)) degenview.open_market(...demande);
  // Safari garde en mémoire les ouvriers d'une page quittée, et toute la page avec eux : on les congédie.
  let partie = false;
  const revient = () => { if (partie && !document.hidden) location.reload(); };
  addEventListener("pagehide", () => { partie = true; module.leave(); });
  addEventListener("pageshow", revient);
  document.addEventListener("visibilitychange", revient);
}

// Le clavier de l'iPhone recouvre la page sans la réduire : DegenView se range au-dessus de lui.
const vue = globalThis.visualViewport;
function place() {
  const cache = vue.scale > 1.01 ? 0 : Math.max(0, Math.round(Math.max(innerHeight, document.documentElement.clientHeight) - vue.height));
  document.documentElement.style.setProperty("--clavier", `${cache > 80 ? cache : 0}px`);
  if (cache > 80 && $("panneau").hidden) scrollTo(0, 0);
}
if (vue) for (const type of ["resize", "scroll"]) vue.addEventListener(type, place);

// --- panneau -----------------------------------------------------------------------------------

let onglet = "broker", minuterie = 0, avant = null;
function ouvre(page = onglet) {
  avant = document.activeElement;
  $("panneau").hidden = $("voile").hidden = false;
  montre(page);
  $("fermer").focus();
}
function ferme() {
  $("panneau").hidden = $("voile").hidden = true;
  clearInterval(minuterie);
  (avant && avant !== document.body ? avant : $("canvas")).focus?.();
}
function montre(page) {
  onglet = page;
  for (const bouton of document.querySelectorAll("nav button")) {
    const choisi = bouton.dataset.onglet === page;
    bouton.setAttribute("aria-selected", choisi);
    $(`page-${bouton.dataset.onglet}`).hidden = !choisi;
  }
  rafraichit();
  clearInterval(minuterie);
  minuterie = setInterval(rafraichit, 4000);
}
const rafraichit = () => ({ broker: litBroker, notifs: litNotifs, alertes: litAlertes })[onglet]().catch(() => {});
globalThis.dvWebOuvre = ouvre;

$("fermer").onclick = $("voile").onclick = ferme;
document.querySelectorAll("nav button").forEach((b) => (b.onclick = () => montre(b.dataset.onglet)));
// DegenView écoute le clavier de toute la page : ce qui est tapé dans le panneau reste ici.
for (const type of ["keydown", "keyup", "keypress", "paste", "copy", "cut"]) {
  $("panneau").addEventListener(type, (e) => {
    if (type === "keydown" && e.key === "Escape") ferme();
    e.stopPropagation();
  });
}

// --- scanner -----------------------------------------------------------------------------------

// La page du scanner retrouve celle-ci par son nom, ou par le canal si elle a été ouverte à part.
globalThis.name = "degenview";
let degenview = null, enPanne = false, replay = null, fuseau = null, conge = 0;
const demandes = [], cettePage = crypto.randomUUID(), canal = new BroadcastChannel("degenview-web");
const annonce = (type, suite) => canal.postMessage({ type, page: cettePage, replay, fuseau, ...suite });
// Sur téléphone, la page du scanner remplace celle-ci dans le même onglet : elle y trouve où on en était.
function laisse(reserve, cle, valeur) {
  try { if (valeur) globalThis[reserve].setItem(cle, JSON.stringify(valeur)); else globalThis[reserve].removeItem(cle); } catch { /* elle s'en passera */ }
}
laisse("sessionStorage", "degenview.replay", null);
// Où en est le replay, rien en direct, et dans quel fuseau DegenView écrit ses dates : il le dit à chaque pas,
// et le tableau du scanner le suit.
globalThis.dvWebReplay = (texte, zone) => {
  replay = JSON.parse(texte);
  fuseau = zone;
  laisse("sessionStorage", "degenview.replay", replay && { page: cettePage, a: Date.now(), replay });
  laisse("localStorage", "degenview.fuseau", fuseau);
  // Une lecture rapide en fait des dizaines par seconde.
  conge ||= setTimeout(() => { conge = 0; annonce("replay"); }, 100);
};
// Les scripts des graphiques ouverts et leurs réglages, une fois chacun : le même est souvent sur plusieurs.
function scripts() {
  const uniques = new Map();
  for (const { actif, unite, ...script } of JSON.parse(degenview?.chart_scripts() ?? "[]")) {
    const cle = JSON.stringify([script.fiche, script.source, Object.entries(script.reglages).sort()]);
    if (!uniques.has(cle)) uniques.set(cle, { ...script, ou: [] });
    uniques.get(cle).ou.push(`${actif} ${unite}`);
  }
  return [...uniques.values()];
}
// Avec une date, l'actif s'ouvre en replay à ce moment-là.
function ouvreActif(actif, unite, date) {
  if (!$("panneau").hidden) ferme();
  const demande = [actif, unite, date ?? undefined];
  if (degenview) degenview.open_market(...demande); else demandes.push(demande);
}
globalThis.dvWebOuvreActif = ouvreActif;
canal.onmessage = ({ data }) => {
  if (data.type === "present ?" && !enPanne) annonce("present");
  if (data.type === "scripts ?" && degenview) annonce("scripts", { liste: scripts() });
  if (data.type === "ouvre" && data.page === cettePage) ouvreActif(data.actif, data.unite, data.date);
};
annonce("present");
addEventListener("pagehide", () => {
  annonce("parti");
  laisse("sessionStorage", "degenview.scripts", degenview && scripts());
});
// Le bouton radar de la barre de DegenView et le lien du panneau.
function versScanner() {
  if (!$("panneau").hidden) ferme();
  // Sur téléphone et dans l'application installée, il n'y a qu'une page : celle du scanner la remplace.
  if (matchMedia("(pointer: coarse)").matches || installe) return location.assign("/scanner");
  const fenetre = globalThis.open("", "degenview-scanner");
  if (!fenetre) location.assign("/scanner"); // fenêtre refusée par le navigateur
  else if (fenetre.location.pathname === "/scanner") fenetre.focus();
  else fenetre.location.href = "/scanner";
}
globalThis.dvWebScanner = versScanner;
$("vers-scanner").onclick = (evenement) => {
  if (evenement.ctrlKey || evenement.metaKey || evenement.shiftKey) return;
  evenement.preventDefault();
  versScanner();
};

// « Download image » de DegenView : une page n'écrit dans aucun dossier, c'est le navigateur qui enregistre.
globalThis.dvWebTelecharge = (nom, png) => {
  const lien = Object.assign(document.createElement("a"), { href: URL.createObjectURL(new Blob([png], { type: "image/png" })), download: nom });
  lien.click();
  setTimeout(() => URL.revokeObjectURL(lien.href), 60_000);
};

// --- broker ------------------------------------------------------------------------------------

// Lu par DegenView, qui colore le point de son bouton.
function pastille(etat) { globalThis.dvWebEtat = etat; }
async function litBroker() {
  const e = await api("/api/broker");
  const zone = $("broker-etat");
  if (e.connecting) [zone.textContent, zone.dataset.etat] = ["Connexion en cours…", "moyen"];
  else if (e.online) [zone.textContent, zone.dataset.etat] = [`Connecté à ${e.server}, compte ${e.login}. ${e.symbols} symboles.`, "bon"];
  else if (e.connected) [zone.textContent, zone.dataset.etat] = [`Liaison coupée avec ${e.server}. Reconnexion automatique…`, "moyen"];
  else [zone.textContent, zone.dataset.etat] = [e.error || "Aucun compte connecté.", ""];
  pastille(e.online ? "bon" : e.connected || e.connecting ? "moyen" : "");
  $("broker-form").hidden = e.connected || e.connecting;
  $("broker-quitter").hidden = !e.connected;
  return e;
}
$("broker-form").onsubmit = async (evenement) => {
  evenement.preventDefault();
  const forme = evenement.target, bouton = forme.querySelector("button"), erreur = $("broker-erreur");
  const champs = Object.fromEntries(new FormData(forme));
  champs.retenir = forme.retenir.checked;
  erreur.hidden = true;
  bouton.disabled = true;
  bouton.textContent = "Connexion…";
  try {
    await api("/api/broker/connexion", champs);
    forme.mot_de_passe.value = "";
    await litBroker();
  } catch (e) {
    erreur.textContent = e.message;
    erreur.hidden = false;
    if (e.adresse_requise) { $("champ-adresse").hidden = false; forme.adresse.focus(); }
  } finally {
    bouton.disabled = false;
    bouton.textContent = "Se connecter";
  }
};
$("broker-quitter").onclick = async () => { await api("/api/broker/deconnexion", {}); await litBroker(); };

// --- notifications -----------------------------------------------------------------------------

const iphone = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const installe = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const possible = "serviceWorker" in navigator && "PushManager" in globalThis && "Notification" in globalThis;
const octets = (texte) => Uint8Array.from(atob(texte.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
const abonnement = async () => (possible ? (await (await navigator.serviceWorker.ready).pushManager.getSubscription()) : null);

const android = /Android/.test(navigator.userAgent);
function nomAppareil() {
  const ua = navigator.userAgent;
  const systeme = iphone ? (/iPad|Macintosh/.test(ua) ? "iPad" : "iPhone")
    : android ? "Android" : /Windows/.test(ua) ? "Windows" : /Mac OS/.test(ua) ? "Mac" : /Linux|CrOS/.test(ua) ? "Linux" : "Appareil";
  const navigateur = /Edg\//.test(ua) ? "Edge" : /SamsungBrowser/.test(ua) ? "Samsung Internet"
    : /Firefox|FxiOS/.test(ua) ? "Firefox" : /Chrome|CriOS/.test(ua) ? "Chrome" : /Safari/.test(ua) ? "Safari" : "";
  return `${systeme} ${navigateur}`.trim();
}

// Chrome et Edge (Android et PC) proposent d'installer le site comme une application.
let installation = null;
addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); installation = e; $("notifs-installer").hidden = false; });
addEventListener("appinstalled", () => { installation = null; $("notifs-installer").hidden = true; });
$("notifs-installer").onclick = async () => { await installation?.prompt(); installation = null; $("notifs-installer").hidden = true; };

// Abonne l'appareil, ou confirme au serveur l'abonnement qu'il a déjà. Refait celui qui a été pris
// avec une autre clé : un serveur réinstallé ne pourrait plus rien lui envoyer.
async function inscrit() {
  const { cle } = await api("/api/push");
  const inscription = await navigator.serviceWorker.ready;
  const voulue = octets(cle);
  let abo = await inscription.pushManager.getSubscription();
  const ancienne = abo?.options.applicationServerKey;
  if (ancienne && new Uint8Array(ancienne).join() !== voulue.join()) { await abo.unsubscribe(); abo = null; }
  abo ||= await inscription.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: voulue });
  await api("/api/push/abonner", { abonnement: abo.toJSON(), appareil: nomAppareil() });
}
// À chaque visite : le serveur a pu perdre ou retirer l'abonnement pendant que l'appareil le croit actif.
async function reconfirme() {
  if (possible && Notification.permission === "granted" && await abonnement()) await inscrit();
}

async function litNotifs() {
  const zone = $("notifs-etat"), actif = await abonnement();
  $("notifs-iphone").hidden = !(iphone && !installe);
  $("notifs-android").hidden = !android;
  $("notifs-pc").hidden = iphone || android;
  $("notifs-activer").hidden = !!actif || !possible || (iphone && !installe);
  $("notifs-essai").hidden = $("notifs-couper").hidden = !actif;
  zone.dataset.etat = actif ? "bon" : "";
  if (actif) zone.textContent = "Notifications actives sur cet appareil.";
  else if (iphone && !installe) zone.textContent = "Pas encore actives.";
  else if (!possible) zone.textContent = "Ce navigateur ne reçoit pas de notifications.";
  else if (Notification.permission === "denied") zone.textContent = iphone
    ? "Notifications refusées : Réglages, Notifications, DegenView Web, puis autorise-les."
    : "Notifications refusées : touche l'icône à gauche de l'adresse, puis autorise les notifications.";
  else zone.textContent = "Pas encore actives sur cet appareil.";
}
const signaleErreur = (texte) => { $("notifs-erreur").textContent = texte; $("notifs-erreur").hidden = !texte; };
$("notifs-activer").onclick = async () => {
  signaleErreur("");
  try {
    // Le téléphone n'accepte la demande que dans la suite directe du toucher.
    if ((await Notification.requestPermission()) !== "granted") throw new Error("L'autorisation n'a pas été donnée.");
    await inscrit();
  } catch (e) { signaleErreur(e.message); }
  await litNotifs();
};
$("notifs-essai").onclick = async () => {
  signaleErreur("");
  try {
    const { recus } = await api("/api/push/essai", { adresse: (await abonnement())?.endpoint || "" });
    if (!recus) signaleErreur("Le service de notification n'a pas accepté l'envoi. Coupe puis réactive.");
  } catch (e) { signaleErreur(e.message); }
};
$("notifs-couper").onclick = async () => {
  const abo = await abonnement();
  if (abo) { await api("/api/push/desabonner", { adresse: abo.endpoint }); await abo.unsubscribe(); }
  await litNotifs();
};

// --- alertes -----------------------------------------------------------------------------------

const heure = (ms) => new Date(ms).toLocaleString("fr-FR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
function ligne(titre, detail, classe, action) {
  const li = document.createElement("li"), rang = document.createElement("div"), bloc = document.createElement("div");
  rang.className = "ligne";
  bloc.append(titre);
  const petit = document.createElement("small");
  petit.textContent = detail;
  if (classe) petit.className = classe;
  bloc.append(petit);
  rang.append(bloc);
  if (action) rang.append(action);
  li.append(rang);
  return li;
}
async function litAlertes() {
  const { alertes, journal } = await api("/api/alertes");
  const classes = { "surveillée": "bon", "à vérifier": "moyen", "en attente": "moyen" };
  $("alertes-liste").replaceChildren(...alertes.map((a) => {
    const bouton = document.createElement("button");
    bouton.type = "button";
    bouton.textContent = "Supprimer";
    bouton.onclick = async () => { bouton.disabled = true; await api("/api/alertes/retirer", { genre: a.genre, id: a.id }); await litAlertes(); };
    const etat = a.etat[0].toUpperCase() + a.etat.slice(1) + (a.declenchee_ms ? ` le ${heure(a.declenchee_ms)}` : "");
    return ligne(a.titre, a.detail ? `${etat}. ${a.detail}` : etat, classes[a.etat], bouton);
  }));
  if (!alertes.length) $("alertes-liste").replaceChildren(ligne("Aucune alerte pour l'instant.", ""));
  $("alertes-journal").replaceChildren(...journal.map((s) => ligne(s.titre, `${s.texte}\n${heure(s.quand_ms)}${s.appareils ? "" : ", aucun appareil prévenu"}`)));
  if (!journal.length) $("alertes-journal").replaceChildren(ligne("Aucun signal pour l'instant.", ""));
}

$("sortir").onclick = async () => { await api("/api/sortir", {}); location.href = "/entrer"; };

// --- départ ------------------------------------------------------------------------------------

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
// Un lien du scanner : l'actif s'ouvre dès que DegenView est prêt, et une seule fois.
const lien = new URLSearchParams(location.search);
if (lien.get("actif")) {
  ouvreActif(lien.get("actif"), lien.get("unite") || "1h", Number(lien.get("date")) || undefined);
  history.replaceState(null, "", "/");
}
// Sans attendre DegenView : les notifications ne dépendent pas de lui.
reconfirme().catch((e) => console.warn("notifications :", e.message));
demarre()
  .then(() => litBroker())
  .then((e) => { if (e && !e.connected && !e.connecting && !e.retenu) ouvre("broker"); })
  .catch((e) => {
    console.error(e);
    enPanne = true;
    annonce("parti");
    // Un module abîmé dans la réserve empêcherait toute ouverture : on le reprendra au serveur.
    if (e instanceof WebAssembly.CompileError) globalThis.caches?.delete("degenview");
    echec(`DegenView n'a pas pu démarrer : ${e.message || e}`);
  });
setInterval(() => { if ($("panneau").hidden && !document.hidden) litBroker().catch(() => pastille(globalThis.dvWebEtat && "moyen")); }, 15000);
