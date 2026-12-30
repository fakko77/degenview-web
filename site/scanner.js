// La page du scanner : le tableau des set-ups, et ses réglages. Le serveur calcule (serveur/scanner.py).
const $ = (id) => document.getElementById(id);

async function api(chemin, corps) {
  const reponse = await fetch(chemin, corps === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corps),
  }).catch(() => { throw new Error("Le serveur ne répond pas."); });
  if (reponse.status === 401) { location.href = "/entrer?vers=scanner"; throw new Error("Session expirée."); }
  const rendu = await reponse.json().catch(() => ({}));
  if (!reponse.ok) throw new Error(rendu.detail || `Erreur ${reponse.status}`);
  return rendu;
}

// Un élément, ses attributs et ses enfants. Un texte reste un texte : rien de ce qu'un script ou un
// broker envoie n'est lu comme du HTML.
function el(nom, attributs = {}, ...enfants) {
  const element = document.createElement(nom);
  for (const [cle, valeur] of Object.entries(attributs)) {
    if (typeof valeur === "function") element.addEventListener(cle, valeur);
    else if (typeof valeur === "boolean" && !cle.startsWith("aria-")) element[cle] = valeur;
    else if (valeur !== undefined && valeur !== null) element.setAttribute(cle, valeur);
  }
  element.append(...enfants.flat(3).filter((enfant) => enfant !== null && enfant !== undefined && enfant !== false));
  return element;
}
const bouton = (texte, clic, classe) => el("button", { type: "button", class: classe, click: clic }, texte);
const nombre = (x, decimales = 1) => Number(x).toLocaleString("fr-FR", { maximumFractionDigits: decimales });
const numero = () => Math.random().toString(16).slice(2, 10);
const pluriel = (n, mot) => `${nombre(n, 0)} ${mot}${n > 1 ? "s" : ""}`;

let congeMot = 0;
function dit(texte) {
  $("mot").textContent = texte;
  $("mot").hidden = false;
  clearTimeout(congeMot);
  congeMot = setTimeout(() => { $("mot").hidden = true; }, 6000);
}

// --- set-ups -------------------------------------------------------------------------------------

const vue = { sens: "meilleur", mini: "0", tri: "note", inverse: false };
try { Object.assign(vue, JSON.parse(localStorage.getItem("scanner.vue"))); } catch { /* réserve refusée */ }
function gardeVue() { try { localStorage.setItem("scanner.vue", JSON.stringify(vue)); } catch { /* tant pis */ } }

const NOMS = { achat: "Achat", vente: "Vente" };
const COLONNES = [["valide"], ["formation", "approche"], ["manquant", "erreur", "attente"]];
const TITRES = ["Critères validés", "En formation", "Manquants"];
const rangees = new Map();
let etat = null;

/** Le ou les sens à montrer pour un actif : par défaut celui où le set-up est le plus avancé. */
function sensMontres(ligne) {
  if (vue.sens === "deux") return ["achat", "vente"];
  if (vue.sens !== "meilleur") return [vue.sens];
  const force = (sens) => ligne[sens].note * 100 + ligne[sens].criteres.filter((c) => c.etat === "valide").length;
  return [force("vente") > force("achat") ? "vente" : "achat"];
}

const adresse = (actif, unite) => `/?${new URLSearchParams({ actif, unite })}`;

function creeRangee(ligne, sens) {
  const prix = el("span"), autre = el("small"), pourcent = el("b"), barre = el("i");
  const listes = COLONNES.map((_, i) => el("ul", { "aria-label": TITRES[i] }));
  const tr = el("tr", {},
    el("th", { scope: "row", class: "actif" }, el("strong", {}, ligne.actif), el("span", { class: "unite" }, ligne.unite), el("small", {}, prix)),
    el("td", { class: "sens", "data-sens": sens }, el("b", {}, NOMS[sens]), autre),
    el("td", { class: "note" }, pourcent, el("span", { class: "jauge", "aria-hidden": "true" }, barre)),
    listes.map((liste) => el("td", { class: "criteres" }, liste)),
    el("td", {}, el("a", { class: "bouton", href: adresse(ligne.actif, ligne.unite), click: (e) => ouvreActif(e, ligne.actif, ligne.unite) }, "Ouvrir")));
  tr.title = ligne.titre;
  let vus = "";
  const maj = (l) => {
    const cote = l[sens], oppose = l[sens === "achat" ? "vente" : "achat"];
    prix.textContent = l.prix ?? "";
    autre.textContent = l.pret && vue.sens === "meilleur" && oppose.criteres.length ? `${sens === "achat" ? "vente" : "achat"} ${oppose.note} %` : "";
    pourcent.textContent = l.pret ? `${cote.note} %` : "…";
    barre.style.width = `${cote.note}%`;
    tr.toggleAttribute("data-complet", l.pret && cote.note === 100);
    const criteres = JSON.stringify(cote.criteres);
    if (criteres === vus) return;
    vus = criteres;
    listes.forEach((liste, i) => liste.replaceChildren(...cote.criteres.filter((c) => COLONNES[i].includes(c.etat)).map(ligneCritere)));
  };
  return { tr, maj };
}
const ligneCritere = (c) => el("li", { "data-etat": c.etat }, c.unite ? `${c.nom} (${c.unite})` : c.nom, el("small", {}, c.detail));

function rangee(ligne, sens) {
  const cle = `${ligne.actif}|${ligne.unite}|${sens}`;
  if (!rangees.has(cle)) rangees.set(cle, creeRangee(ligne, sens));
  const { tr, maj } = rangees.get(cle);
  maj(ligne);
  return tr;
}
const rangeeErreur = (l) => el("tr", {},
  el("th", { scope: "row", class: "actif" }, el("strong", {}, l.actif), el("span", { class: "unite" }, l.unite)), el("td", { colspan: 6, class: "aide" }, l.erreur));

// Une ligne ne change pas de place sous le doigt : l'ordre attend que la souris quitte le tableau.
const survole = () => matchMedia("(hover: hover)").matches && $("lignes").matches(":hover, :focus-within");

function montre() {
  if (!etat) return;
  const mot = $("cherche").value.trim().toLowerCase(), mini = Number(vue.mini);
  const montrees = etat.lignes
    .filter((l) => `${l.actif} ${l.titre}`.toLowerCase().includes(mot))
    .flatMap((l) => (l.erreur ? [{ l, note: -1, tr: rangeeErreur(l) }] : sensMontres(l).map((s) => ({ l, note: l[s].note, tr: rangee(l, s) }))))
    .filter((r) => (r.l.erreur ? !mini : r.note >= mini));
  const parNom = (a, b) => a.l.actif.localeCompare(b.l.actif);
  montrees.sort((a, b) => (vue.tri === "actif" ? parNom(a, b) : b.note - a.note || parNom(a, b)) * (vue.inverse ? -1 : 1));
  const voulues = montrees.map((r) => r.tr), corps = $("lignes"), presentes = [...corps.children], la = new Set(presentes);
  const memes = voulues.length === presentes.length && voulues.every((tr) => la.has(tr));
  if (!(memes && survole()) && voulues.some((tr, i) => tr !== presentes[i]) || voulues.length !== presentes.length) corps.replaceChildren(...voulues);
  for (const th of document.querySelectorAll("#table [aria-sort]")) {
    const actif = th.firstElementChild.dataset.tri === vue.tri;
    th.setAttribute("aria-sort", !actif ? "none" : (vue.tri === "note") !== vue.inverse ? "descending" : "ascending");
  }
  $("table").hidden = !voulues.length;
  $("vide").hidden = !!voulues.length || !etat.lignes.length;
  $("vide").textContent = mot ? "Aucun actif du scan ne porte ce nom." : `Aucun set-up à ${mini} % ${mini < 100 ? "ou plus " : ""}pour l'instant.`;
}

function avertit() {
  const e = etat, zone = $("avis");
  const [texte, ...actions] =
    !e.moteur ? ["Le moteur des scripts manque sur ce serveur : réinstalle le site avec le dossier « moteur »."]
    : !e.connecte ? ["Aucun compte de trading connecté : le scanner a besoin des bougies de ton broker.", el("a", { class: "bouton", href: "/" }, "Le connecter dans DegenView")]
    : !e.marche ? ["Le scanner est en pause.", bouton("Reprendre", reprend, "principal")]
    : !e.lignes.length ? ["Aucun actif à scanner.", el("a", { class: "bouton", href: "#reglages" }, "En choisir")]
    : !e.criteres ? ["Aucun critère à vérifier.", el("a", { class: "bouton", href: "#reglages" }, "En ajouter")]
    : !e.en_ligne ? ["Liaison coupée avec ton broker. Elle reprend toute seule ; les notes datent d'avant."]
    : e.panne ? [`Le scanner a eu un problème et réessaie : ${e.panne}`]
    : [];
  const vu = `${texte}`;
  if (zone.dataset.vu !== vu) zone.replaceChildren(el("p", {}, texte ?? ""), ...actions);
  zone.dataset.vu = vu;
  zone.hidden = !texte;
}
async function reprend() {
  const { config } = await api("/api/scanner/config");
  await api("/api/scanner/config", { ...config, marche: true });
  await lit();
}

function ilYA(ms) {
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  return s < 90 ? `il y a ${s} s` : s < 5400 ? `il y a ${Math.round(s / 60)} min` : `il y a ${Math.round(s / 3600)} h`;
}
function resume() {
  const e = etat;
  if (!e.lignes.length || !e.marche || !e.connecte) return "";
  if (e.faits < e.total) return `Premier calcul : ${e.faits} sur ${e.total}`;
  const anciens = e.lignes.filter((l) => l.calcule_ms).map((l) => l.calcule_ms);
  const combien = pluriel(new Set(e.lignes.map((l) => l.actif)).size, "actif");
  return anciens.length ? `${combien}, calculés ${ilYA(Math.min(...anciens))}, prix en direct` : combien;
}

let minuterie = 0;
async function lit() {
  clearTimeout(minuterie);
  if (document.hidden || $("setups").hidden) return;
  try {
    etat = await api("/api/scanner");
    avertit();
    $("etat").textContent = resume();
    montre();
  } catch (e) {
    $("etat").textContent = e.message;
  }
  clearTimeout(minuterie);
  // Des centaines de lignes à refaire occupent un téléphone : on relit moins souvent.
  const lignes = etat?.lignes.length ?? 0;
  minuterie = setTimeout(lit, lignes > 300 ? 10000 : lignes > 80 ? 5000 : etat?.faits < etat?.total ? 1000 : 2500);
}
document.addEventListener("visibilitychange", lit);

$("cherche").oninput = montre;
for (const cle of ["sens", "mini"]) {
  $(cle).value = vue[cle];
  $(cle).onchange = () => { vue[cle] = $(cle).value; gardeVue(); montre(); };
}
for (const b of document.querySelectorAll("[data-tri]")) b.onclick = () => {
  vue.inverse = vue.tri === b.dataset.tri && !vue.inverse;
  vue.tri = b.dataset.tri;
  gardeVue();
  montre();
};

// --- ouvrir un actif dans DegenView --------------------------------------------------------------

// Sur téléphone et dans l'application installée, il n'y a qu'une page : le lien la remplace.
const unePage = matchMedia("(pointer: coarse)").matches || matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const canal = new BroadcastChannel("degenview-web");
globalThis.name = "degenview-scanner";
let fenetre = globalThis.opener;
// Les pages DegenView ouvertes à part, et quand chacune a répondu : elles s'annoncent, et on leur
// redemande à chaque retour ici.
const presentes = new Map();
let question = 0;
canal.onmessage = ({ data }) => {
  if (data.type === "present") presentes.set(data.page, performance.now());
  if (data.type === "parti") presentes.delete(data.page);
};
function sonde() { question = performance.now(); canal.postMessage({ type: "present ?" }); }
sonde();
addEventListener("focus", sonde);
/** L'une d'elles, toujours la même. Une page muette une seconde après la question n'est plus là. */
function ailleurs() {
  const patiente = performance.now() - question < 1000;
  return [...presentes].find(([, reponse]) => patiente || reponse >= question)?.[0];
}

/** DegenView, s'il est dans une fenêtre que cette page peut montrer. */
function joignable() {
  try { return fenetre && !fenetre.closed && fenetre.name === "degenview" && fenetre.dvWebOuvreActif ? fenetre : null; } catch { return null; }
}
function ouvreActif(evenement, actif, unite) {
  if (unePage || evenement.ctrlKey || evenement.metaKey || evenement.shiftKey) return;
  evenement.preventDefault();
  if (joignable()) {
    fenetre.dvWebOuvreActif(actif, unite);
    // Rouvrir une fenêtre par son nom est la seule façon de la faire passer devant.
    globalThis.open("", "degenview")?.focus();
  } else if (ailleurs()) {
    canal.postMessage({ type: "ouvre", page: ailleurs(), actif, unite });
    dit(`${actif} est affiché dans ton onglet DegenView déjà ouvert.`);
  } else {
    fenetre = globalThis.open(adresse(actif, unite), "degenview");
  }
}
$("retour").onclick = (evenement) => {
  if (unePage || !joignable()) return;
  evenement.preventDefault();
  globalThis.open("", "degenview")?.focus();
};

// --- réglages : ce que la page modifie -----------------------------------------------------------

let page = null, brouillon = null, symboles = [];
const ouverts = new Set(), descriptions = new Map();
// Ce qui dépend d'un autre champ se remet à jour à chaque changement, sans refaire la page.
let rappels = [];
const change = () => !!brouillon && JSON.stringify(brouillon) !== JSON.stringify(page.config);
function signale() {
  for (const rappel of rappels) rappel();
  $("barre").hidden = !change() || $("reglages").hidden;
}
addEventListener("beforeunload", (e) => { if (change()) e.preventDefault(); });

async function litReglages() {
  if (!change()) {
    page = await api("/api/scanner/config");
    brouillon = structuredClone(page.config);
  }
  rend();
  if (!symboles.length) {
    symboles = await api("/broker/symbols", {}).catch(() => []);
    if (symboles.length) rendActifs();
  }
}
$("annuler").onclick = () => { brouillon = structuredClone(page.config); rend(); };
$("enregistrer").onclick = async () => {
  $("enregistrer").disabled = true;
  try {
    page = await api("/api/scanner/config", brouillon);
    brouillon = structuredClone(page.config);
    rend();
    dit("Réglages enregistrés. Le scanner recalcule ce qui a changé.");
  } catch (e) { dit(e.message); }
  $("enregistrer").disabled = false;
};

// --- réglages : les champs -----------------------------------------------------------------------

const champ = (nom, entree, aide, classe = "") => el("label", { class: `champ ${classe}`, title: aide }, nom, entree);
const coche = (nom, valeur, pose, aide) => el("label", { class: "case", title: aide },
  el("input", { type: "checkbox", checked: !!valeur, change: (e) => { pose(e.target.checked); signale(); } }), nom);
function chiffre(valeur, pose, { min, max, step } = {}) {
  return el("input", { type: "number", inputmode: "decimal", value: valeur, min, max, step: step ?? "any", change: (e) => {
    const lu = e.target.valueAsNumber;
    if (Number.isNaN(lu)) { e.target.value = valeur; return; }
    pose(Math.min(max ?? Infinity, Math.max(min ?? -Infinity, lu)));
    signale();
  } });
}
const texte = (valeur, pose, reste = {}) => el("input", { type: "text", value: valeur, autocomplete: "off", spellcheck: "false", ...reste,
  change: (e) => { pose(e.target.value.trim()); signale(); } });
const mots = (valeur, pose, exemple) => texte(valeur.join(", "), (t) => pose(t.split(",").map((m) => m.trim()).filter(Boolean)), { placeholder: exemple });
function choix(options, valeur, pose) {
  const liste = el("select", { change: (e) => { pose(options[e.target.selectedIndex][0]); signale(); } },
    options.map(([v, nom]) => el("option", {}, nom)));
  liste.selectedIndex = options.findIndex(([v]) => v === valeur);
  return liste;
}

// --- réglages : le scan et les actifs ------------------------------------------------------------

function rend() {
  rappels = [];
  $("reglages").replaceChildren(rendScan(), el("section", { id: "actifs" }), rendIndicateurs(), rendAjout(), rendFichier());
  rendActifs();
  signale();
}

function rendScan() {
  const b = brouillon;
  return el("section", {}, el("h2", {}, "Le scan"),
    coche("Scanner en marche", b.marche, (v) => { b.marche = v; }),
    el("h3", {}, "Unités de temps"),
    el("div", { class: "puces" }, page.unites.map((u) => el("button", { type: "button", "aria-pressed": b.unites.includes(u), click: (e) => {
      if (!b.unites.includes(u) && b.unites.length >= page.max_unites) { dit(`${page.max_unites} unités de temps au plus : retires-en une d'abord.`); return; }
      b.unites = page.unites.filter((x) => (x === u ? !b.unites.includes(u) : b.unites.includes(x)));
      e.target.setAttribute("aria-pressed", b.unites.includes(u));
      signale();
    } }, u))),
    el("div", { class: "rang", style: "margin-top:16px" },
      champ("Bougies analysées", choix([500, 1000, 1500, 2000, 3000, 5000].concat(b.bougies).filter((x, i, t) => t.indexOf(x) === i).sort((x, y) => x - y).map((n) => [n, nombre(n, 0)]), b.bougies, (v) => { b.bougies = v; }),
        "Plus il y en a, plus les vieilles zones comptent, et plus le premier calcul est long."),
      champ("Un critère en formation compte pour (%)", chiffre(b.partiel, (v) => { b.partiel = Math.round(v); }, { min: 0, max: 100, step: 5 }),
        "La part de son poids, au plus, d'un critère qui se forme ou dont le prix s'approche."),
      champ("Recalcul de la bougie en cours (secondes)", chiffre(b.rafraichir, (v) => { b.rafraichir = Math.round(v); }, { min: 15, max: 3600, step: 15 }),
        "Seulement quand cette page est ouverte. Sinon le scanner recalcule à chaque clôture.")));
}

const dossier = (s) => s.path.split("\\").slice(0, -1).join(" / ");
function rendActifs() {
  const b = brouillon, zone = $("actifs");
  if (!zone || !b) return;
  const pose = (liste) => { b.actifs = [...new Set(liste)]; signale(); rendActifs(); };
  const connus = new Map(symboles.map((s) => [s.name, s])), choisis = b.actifs ?? [];
  const trouves = el("ul", { id: "trouves" });
  const cherche = el("input", { type: "search", placeholder: "EURUSD, or, US500…", autocomplete: "off", spellcheck: "false" });
  const montreTrouves = () => {
    const mot = cherche.value.trim().toLowerCase();
    const rang = (s) => (s.name.toLowerCase().startsWith(mot) ? 0 : 1);
    const lus = !mot ? [] : symboles.filter((s) => !b.actifs?.includes(s.name) && `${s.name} ${s.description}`.toLowerCase().includes(mot)).sort((x, y) => rang(x) - rang(y)).slice(0, 12);
    trouves.replaceChildren(...lus.map((s) => el("li", {}, el("span", {}, s.name, el("small", {}, s.description)), bouton("Ajouter", () => pose([...choisis, s.name])))));
  };
  cherche.oninput = montreTrouves;
  const dossiers = Map.groupBy ? Map.groupBy(symboles, dossier) : symboles.reduce((m, s) => m.set(dossier(s), [...(m.get(dossier(s)) ?? []), s]), new Map());
  const tries = [...dossiers].filter(([nom]) => nom).sort((x, y) => x[0].localeCompare(y[0]));
  const groupe = choix([["", "Tout un dossier du broker…"], ...tries.map(([nom, s]) => [nom, `${nom} (${s.length})`])], "", (nom) => {
    if (nom) pose([...choisis, ...dossiers.get(nom).map((s) => s.name)]);
  });
  zone.replaceChildren(el("h2", {}, `Actifs scannés (${choisis.length})`),
    el("p", { class: "aide" }, symboles.length ? "Touche un actif pour le retirer. 200 au plus." : "La liste des symboles arrive quand un compte de trading est connecté."),
    el("div", { class: "puces" }, choisis.map((nom) => el("button", { type: "button", class: "retire", title: connus.get(nom)?.description ?? "", "aria-label": `Retirer ${nom}`, click: () => pose(choisis.filter((x) => x !== nom)) }, nom))),
    symboles.length ? el("div", { class: "rang", style: "margin-top:16px" }, champ("Ajouter un actif", cherche), champ("Ajouter plusieurs actifs", groupe),
      choisis.length ? bouton("Tout retirer", () => pose([]), "discret") : null) : null,
    trouves);
}

// --- réglages : les critères ---------------------------------------------------------------------

const GENRES = {
  signal: ["Un signal", "Une condition d'alerte ou une flèche du script : une divergence, un croisement."],
  zone: ["Une zone", "Le prix dans un cadre dessiné par le script, ou proche : un support, une résistance, un order block."],
  courbe: ["Une courbe", "Le prix proche d'une courbe, au-delà, ou du bon côté : une bande de Bollinger, une moyenne."],
  valeur: ["Une valeur", "Une courbe du script au-dessus ou en dessous d'un seuil : un RSI sous 30."],
};
const HAUSSE = /hauss|bull|achat|buy|long|▲/i, BAISSE = /baiss|bear|vente|sell|short|▼/i, FORME = /formation|forming|potentiel/i;
const signaux = (d) => [...new Set([...d.conditions, ...d.shapes])];

/** Une règle neuve de ce genre, avec ce que les noms du script laissent deviner. */
function regleNeuve(genre, d) {
  if (genre === "signal") {
    const tous = signaux(d), cote = (dit) => ({
      noms: tous.filter((n) => dit.test(n) && !FORME.test(n)), formation: tous.filter((n) => dit.test(n) && FORME.test(n)), mots: [],
    });
    return { genre, fenetre: 5, oppose: true, achat: cote(HAUSSE), vente: cote(BAISSE) };
  }
  if (genre === "zone") return { genre, camp: "position", mots: [], sans: [], lignes: false, finies: false, distance: 0.25, approche: 1.5, achat: { mots: [] }, vente: { mots: [] } };
  if (genre === "courbe") return { genre, place: "proche_exces", distance: 0.25, approche: 1, fenetre: 1,
    achat: { courbes: d.plots.filter((n) => /\b(basse?|low(er)?|inf)/i.test(n)) }, vente: { courbes: d.plots.filter((n) => /\b(haute?|up(per)?|sup|high)/i.test(n)) } };
  return { genre, fenetre: 1, marge: 0, achat: { courbe: d.plots[0] ?? "", test: "<=", seuil: 30 }, vente: { courbe: d.plots[0] ?? "", test: ">=", seuil: 70 } };
}
const critereNeuf = (genre, nom, regle) => ({ id: numero(), nom, poids: 20, actif: true, unite: "", regle });

/** Un rôle à choisir pour chaque nom du script ; ceux de la règle que le script n'a plus restent visibles. */
function roles(regle, champs, noms, options) {
  const range = (sens, c, nom, mis) => { regle[sens][c] = regle[sens][c].filter((n) => n !== nom).concat(mis ? [nom] : []); };
  const connus = [...new Set([...noms, ...["achat", "vente"].flatMap((s) => champs.flatMap((c) => regle[s][c]))])];
  if (!connus.length) return el("p", { class: "aide", style: "margin-top:12px" }, "Ce script n'en déclare aucun.");
  return el("div", { class: "roles" }, connus.flatMap((nom) => {
    const actuel = options.map(([v]) => v).find((v) => ["achat", "vente"].every((s) => champs.every((c) => regle[s][c].includes(nom) === v.includes(`${s}.${c}`)))) ?? [];
    return [el("span", {}, nom, noms.includes(nom) ? null : el("small", {}, " (absent du script)")),
      choix(options, actuel, (role) => { for (const s of ["achat", "vente"]) for (const c of champs) range(s, c, nom, role.includes(`${s}.${c}`)); })];
  }));
}
const ROLES_SIGNAL = [[[], "Ignoré"], [["achat.noms"], "Achat"], [["vente.noms"], "Vente"], [["achat.formation"], "Achat en formation"], [["vente.formation"], "Vente en formation"], [["achat.noms", "vente.noms"], "Achat et vente"]];
const ROLES_COURBE = [[[], "Ignorée"], [["achat.courbes"], "Achat"], [["vente.courbes"], "Vente"], [["achat.courbes", "vente.courbes"], "Achat et vente"]];

function editeRegle(r, d, refait) {
  const distances = [
    champ("Validé à moins de (ATR)", chiffre(r.distance, (v) => { r.distance = v; }, { min: 0, max: 50, step: 0.05 }), "ATR : l'amplitude moyenne d'une bougie."),
    champ("En approche à moins de (ATR)", chiffre(r.approche, (v) => { r.approche = v; }, { min: 0, max: 100, step: 0.1 }))];
  const fenetre = (nom) => champ(nom, chiffre(r.fenetre, (v) => { r.fenetre = Math.round(v); }, { min: 1, max: 200, step: 1 }));
  if (r.genre === "signal") return [
    roles(r, ["noms", "formation"], signaux(d), ROLES_SIGNAL),
    el("div", { class: "rang", style: "margin-top:14px" }, fenetre("Valable pendant (bougies)"),
      coche("Un signal opposé plus récent l'annule", r.oppose, (v) => { r.oppose = v; })),
    el("div", { class: "rang" },
      champ("Achat : mots dans une alerte ou une étiquette", mots(r.achat.mots, (v) => { r.achat.mots = v; }, "séparés par des virgules"), "", "large"),
      champ("Vente : mots dans une alerte ou une étiquette", mots(r.vente.mots, (v) => { r.vente.mots = v; }, "séparés par des virgules"), "", "large"))];
  if (r.genre === "zone") return [
    el("div", { class: "rang", style: "margin-top:14px" },
      champ("Le sens d'une zone", choix([["mots", "D'après son texte"], ["position", "D'après sa place : sous le prix, achat ; au-dessus, vente"]], r.camp, (v) => { r.camp = v; refait(); }), "", "large"), distances),
    r.camp === "mots" ? el("div", { class: "rang" },
      champ("Achat : la zone dit", mots(r.achat.mots, (v) => { r.achat.mots = v; }, "Support, OB haussier"), "Un de ces mots suffit. Une couleur marche aussi : #00AA88.", "large"),
      champ("Vente : la zone dit", mots(r.vente.mots, (v) => { r.vente.mots = v; }, "Résistance, OB baissier"), "", "large")) : null,
    el("div", { class: "rang" },
      champ("Seulement si elle dit aussi", mots(r.mots, (v) => { r.mots = v; }, "facultatif"), "", "large"),
      champ("Sauf si elle dit", mots(r.sans, (v) => { r.sans = v; }, "facultatif"), "", "large")),
    el("div", { class: "rang" }, coche("Compter aussi les lignes horizontales", r.lignes, (v) => { r.lignes = v; }), coche("Compter les zones terminées", r.finies, (v) => { r.finies = v; }))];
  if (r.genre === "courbe") return [
    el("div", { class: "rang", style: "margin-top:14px" },
      champ("Le prix doit être", choix([["proche_exces", "Proche ou au-delà (excès)"], ["proche", "Proche"], ["exces", "Au-delà (excès)"], ["cote", "Du bon côté : au-dessus à l'achat, en dessous à la vente"]], r.place, (v) => { r.place = v; refait(); }), "", "large"),
      r.place === "proche" || r.place === "proche_exces" ? distances[0] : null, distances[1],
      r.place === "proche_exces" || r.place === "exces" ? fenetre("Touchée depuis (bougies)") : null),
    roles(r, ["courbes"], d.plots, ROLES_COURBE)];
  const cote = (sens) => {
    const c = r[sens], noms = [...new Set([...d.plots, c.courbe])].map((n) => [n, n || "Aucune"]);
    return el("div", { class: "rang" },
      champ(`${NOMS[sens]} : la courbe`, choix(noms.some(([n]) => !n) ? noms : [...noms, ["", "Aucune"]], c.courbe, (v) => { c.courbe = v; })),
      champ("est", choix([["<=", "sous"], [">=", "au-dessus de"]], c.test.length > 1 ? c.test : `${c.test}=`, (v) => { c.test = v; })),
      champ("Seuil", chiffre(c.seuil, (v) => { c.seuil = v; })));
  };
  return [cote("achat"), cote("vente"), el("div", { class: "rang" }, fenetre("Depuis au plus (bougies)"),
    champ("En approche à moins de", chiffre(r.marge, (v) => { r.marge = v; }, { min: 0 }), "L'écart au seuil à partir duquel le critère compte en partie."))];
}

function editeCritere(ind, critere, d) {
  const cadre = el("div", { class: "critere" }), part = el("span");
  rappels.push(() => {
    const total = brouillon.indicateurs.flatMap((i) => i.criteres).filter((c) => c.actif).reduce((s, c) => s + c.poids, 0);
    part.textContent = critere.actif && total ? `Poids (${Math.round((100 * critere.poids) / total)} % de la note)` : "Poids";
  });
  const refait = () => {
    cadre.replaceChildren(
      el("div", { class: "rang" },
        champ("Critère", texte(critere.nom, (v) => { critere.nom = v || critere.nom; }), "", "large"),
        champ(part, chiffre(critere.poids, (v) => { critere.poids = Math.round(v); }, { min: 0, max: 100, step: 5 })),
        champ("Unité de temps", choix([["", "Celle du scan"], ...page.unites.map((u) => [u, `Toujours ${u}`])], critere.unite, (v) => { critere.unite = v; })),
        coche("Compte dans la note", critere.actif, (v) => { critere.actif = v; }),
        bouton("Retirer", () => { ind.criteres = ind.criteres.filter((c) => c !== critere); rend(); }, "discret")),
      ...editeRegle(critere.regle, d, refait).filter(Boolean));
  };
  refait();
  return cadre;
}

// --- réglages : les indicateurs ------------------------------------------------------------------

const venue = (ind) => (ind.modele ? { modele: ind.modele } : { source: ind.source });
function decris(ind) {
  const cle = ind.modele ? `modele:${ind.modele}` : ind.source;
  if (!descriptions.has(cle)) descriptions.set(cle, api("/api/scanner/script", venue(ind)).catch((e) => { descriptions.delete(cle); throw e; }));
  return descriptions.get(cle);
}

function champReglage(ind, entree, refait) {
  const { kind, value: defaut } = entree.default, garde = ind.reglages[entree.id];
  const valeur = garde ? garde.value : defaut;
  const pose = (v) => { if (v === defaut) delete ind.reglages[entree.id]; else ind.reglages[entree.id] = { kind, value: v }; };
  if (kind === "color") return null;
  if (kind === "bool") return coche(entree.label, valeur, pose, entree.tooltip);
  const sources = ["close", "open", "high", "low", "hl2", "hlc3", "ohlc4", "hlcc4"];
  const options = entree.options?.map((o, i) => [o.value, String(entree.option_titles?.[i] ?? o.value)]) ?? (kind === "source" && sources.includes(valeur) ? sources.map((s) => [s, s]) : null);
  const saisie = options ? choix(options, valeur, pose)
    : kind === "int" || kind === "float" ? chiffre(valeur, (v) => pose(kind === "int" ? Math.round(v) : v), { min: entree.min, max: entree.max, step: entree.step ?? (kind === "int" ? 1 : "any") })
    : texte(valeur, pose);
  return champ(entree.label, saisie, entree.tooltip);
}
function editeReglages(ind, d) {
  const groupes = new Map();
  for (const entree of d.inputs) {
    const vu = champReglage(ind, entree);
    if (vu) groupes.set(entree.group ?? "", [...(groupes.get(entree.group ?? "") ?? []), vu]);
  }
  if (!groupes.size) return null;
  const zone = el("details", {}, el("summary", {}, el("h3", { style: "display:inline-block" }, "Réglages de l'indicateur")));
  zone.append(...[...groupes].flatMap(([nom, champs]) => [nom ? el("h3", {}, nom) : null, el("div", { class: "reglages-script" }, champs)]).filter(Boolean));
  if (Object.keys(ind.reglages).length) zone.append(el("div", { class: "bas" }, bouton("Revenir aux réglages du script", () => { ind.reglages = {}; rend(); }, "discret")));
  return zone;
}

/** Fait tourner l'indicateur sur un actif et montre ce que ses critères en disent. */
function rendEssai(ind) {
  const zone = el("div", { class: "essai" }), b = brouillon;
  const quoi = { actif: b.actifs?.[0] ?? symboles[0]?.name ?? "", unite: b.unites[0] ?? page.unites[0] };
  const lance = bouton("Tester", async () => {
    lance.disabled = true;
    zone.replaceChildren(el("p", { class: "aide" }, "Calcul en cours…"));
    try { zone.replaceChildren(...montreEssai(await api("/api/scanner/apercu", { ...venue(ind), reglages: ind.reglages, ...quoi, regles: ind.criteres.map((c) => c.regle) }), ind)); }
    catch (e) { zone.replaceChildren(el("p", { class: "erreur" }, e.message)); }
    lance.disabled = false;
  });
  const noms = b.actifs?.length ? b.actifs : symboles.slice(0, 50).map((s) => s.name);
  return el("div", {}, el("h3", {}, "Tester"),
    el("p", { class: "aide" }, "Avec les réglages affichés ici, même pas encore enregistrés. Pratique pour trouver les mots qu'écrit un script dans ses zones."),
    el("div", { class: "rang", style: "margin-top:10px" },
      champ("Actif", choix(noms.map((n) => [n, n]), quoi.actif, (v) => { quoi.actif = v; })),
      champ("Unité de temps", choix(page.unites.map((u) => [u, u]), quoi.unite, (v) => { quoi.unite = v; })), lance),
    zone);
}
function montreEssai(e, ind) {
  if (e.erreur) return [el("p", { class: "erreur" }, `Le script s'est arrêté : ${e.erreur}`)];
  const prefixe = { achat: "Achat", vente: "Vente" };
  const avis = e.avis.flatMap((a, i) => ["achat", "vente"].filter((s) => a[s]).map((s) => ligneCritere({ ...a[s], nom: `${prefixe[s]} : ${ind.criteres[i]?.nom ?? ""}`, unite: "" })));
  const quand = (age) => {
    const fermees = age - (e.en_cours ? 1 : 0);
    return fermees < 0 ? "bougie en cours" : fermees ? `il y a ${pluriel(fermees, "bougie")}` : "dernière bougie fermée";
  };
  const liste = (nom, elements, dit) => (elements.length ? [el("dt", {}, nom), el("dd", {}, elements.map((x, i) => [i ? el("br") : null, dit(x)]))] : []);
  return [
    avis.length ? el("div", { class: "criteres" }, el("ul", {}, avis)) : null,
    el("dl", {},
      el("dt", {}, "Prix"), el("dd", {}, `${nombre(e.prix, 5)}, ATR ${nombre(e.atr ?? 0, 5)}, ${pluriel(e.bougies, "bougie")}`),
      liste("Signaux", e.signaux, (s) => `${s.nom} : ${s.ages.map(quand).join(", ")}`),
      liste("Zones", e.zones, (z) => `${z.texte || "sans texte"} : ${nombre(z.bas, 5)} à ${nombre(z.haut, 5)}${z.finie ? " (terminée)" : ""}${z.sens.length ? ` → ${z.sens.map((s) => NOMS[s].toLowerCase()).join(" et ")}` : ""}`),
      liste("Étiquettes", e.etiquettes, (x) => `${x.texte}, ${quand(x.age)}`),
      liste("Courbes", e.courbes, (c) => `${c.nom} : ${c.valeur === null ? "vide" : nombre(c.valeur, 5)}`)),
    e.manquantes.length ? el("p", { class: "aide" }, `Séries absentes chez ton broker : ${e.manquantes.join(", ")}.`) : null,
  ].filter(Boolean);
}

function carteIndicateur(ind) {
  const corps = el("div", { class: "corps" });
  const remplit = async () => {
    corps.replaceChildren(el("p", { class: "aide" }, "Lecture du script…"));
    let d;
    try { d = await decris(ind); } catch (e) { corps.replaceChildren(el("p", { class: "erreur" }, e.message)); return; }
    const ajoute = choix([["", "Ajouter un critère…"], ...Object.entries(GENRES).map(([g, [nom, aide]]) => [g, `${nom} : ${aide}`])], "", (genre) => {
      if (!genre) return;
      ind.criteres.push(critereNeuf(genre, `${ind.nom} : ${GENRES[genre][0].toLowerCase()}`, regleNeuve(genre, d)));
      rend();
    });
    corps.replaceChildren(...[
      d.errors.length ? el("p", { class: "erreur" }, d.errors.map((e) => `Ligne ${e.line} : ${e.message}`).join("\n")) : null,
      page.a_mettre_a_jour.includes(ind.id) && ind.source === page.config.indicateurs.find((i) => i.id === ind.id)?.source
        ? el("div", { class: "rang" }, el("p", {}, "Ce script a changé dans Pine Studio depuis."), bouton("Prendre la nouvelle version", async () => {
          ind.source = (await api("/api/scanner/script", { fiche: ind.origine })).source;
          rend();
        })) : null,
      el("div", { class: "rang" }, champ("Nom", texte(ind.nom, (v) => { ind.nom = v || ind.nom; }), "", "large"),
        bouton("Retirer l'indicateur", () => { brouillon.indicateurs = brouillon.indicateurs.filter((i) => i !== ind); rend(); }, "discret")),
      ...ind.criteres.map((c) => editeCritere(ind, c, d)),
      el("div", { class: "rang", style: "margin-top:14px" }, ajoute),
      editeReglages(ind, d),
      rendEssai(ind)].filter(Boolean));
    signale();
  };
  const nom = el("strong"), criteres = el("small");
  rappels.push(() => {
    nom.textContent = ind.nom;
    criteres.textContent = ind.criteres.filter((c) => c.actif).map((c) => `${c.nom} (${c.poids})`).join(", ") || "aucun critère : il ne compte pas";
  });
  const carte = el("details", { class: "carte", toggle: (e) => {
    if (e.target !== carte) return;
    if (!carte.open) { ouverts.delete(ind.id); return; }
    if (!corps.childElementCount) remplit();
    ouverts.add(ind.id);
  } }, el("summary", {}, nom, criteres), corps);
  if (ouverts.has(ind.id)) { carte.open = true; remplit(); }
  return carte;
}

function rendIndicateurs() {
  return el("section", {}, el("h2", {}, "Indicateurs et critères"),
    el("p", { class: "aide" }, "Chaque critère lit ce qu'un indicateur dit ou dessine. Ouvre un indicateur pour changer ses réglages et ses critères."),
    brouillon.indicateurs.map(carteIndicateur));
}

function ajouteIndicateur(ind) {
  brouillon.indicateurs.push(ind);
  ouverts.add(ind.id);
  rend();
  document.querySelector("#reglages .carte:last-of-type")?.scrollIntoView({ block: "start", behavior: "smooth" });
}
/** Un script Pine à soi, avec les critères que ses noms laissent deviner. */
async function ajouteScript(corps, origine) {
  const d = await api("/api/scanner/script", corps);
  if (d.errors.length) throw new Error(d.errors.map((e) => `Ligne ${e.line} : ${e.message}`).join("\n"));
  const nom = d.title || d.short_title || "Mon indicateur", criteres = [];
  const signal = regleNeuve("signal", d), courbe = regleNeuve("courbe", d);
  if (signal.achat.noms.length || signal.vente.noms.length) criteres.push(critereNeuf("signal", nom, signal));
  else if (d.overlay && courbe.achat.courbes.length && courbe.vente.courbes.length) criteres.push(critereNeuf("courbe", nom, courbe));
  ajouteIndicateur({ id: numero(), nom, modele: "", origine, source: d.source, reglages: {}, criteres });
  dit(criteres.length ? `${nom} est ajouté. Vérifie son critère, puis enregistre.` : `${nom} est ajouté. Donne-lui un critère : « Tester » montre ce qu'il dessine.`);
}

function rendAjout() {
  const pris = new Set(brouillon.indicateurs.map((i) => i.modele)), erreur = el("p", { class: "erreur", role: "alert" });
  const essaie = (action) => async () => { erreur.textContent = ""; try { await action(); } catch (e) { erreur.textContent = e.message; } };
  const colle = el("textarea", { "aria-label": "Script Pine", placeholder: "//@version=6\nindicator(…)", spellcheck: "false" });
  const fichier = el("input", { type: "file", accept: ".pine,.txt,text/plain", hidden: true, change: async (e) => { colle.value = (await e.target.files[0]?.text()) ?? colle.value; } });
  const ligne = (nom, aide, action) => el("li", {}, el("span", {}, nom, aide ? el("small", {}, aide) : null), bouton("Ajouter", essaie(action)));
  return el("section", {}, el("h2", {}, "Ajouter un indicateur"),
    el("details", { class: "carte", open: !pris.size }, el("summary", {}, el("strong", {}, "Fournis avec le scanner")), el("div", { class: "corps" }, el("ul", { class: "choix" },
      page.modeles.map((m) => ligne(m.nom, m.description, () => ajouteIndicateur({
        id: numero(), nom: m.nom, modele: m.cle, origine: "", source: "", reglages: {},
        criteres: m.criteres.map((c) => ({ ...critereNeuf(c.regle.genre, c.nom, structuredClone(c.regle)), poids: c.poids })),
      })))))),
    el("details", { class: "carte" }, el("summary", {}, el("strong", {}, "Mes scripts de Pine Studio")), el("div", { class: "corps" },
      page.scripts.length ? el("ul", { class: "choix" }, page.scripts.map((s) => ligne(s.nom, "", () => ajouteScript({ fiche: s.fiche }, s.fiche))))
        : el("p", { class: "aide" }, "Aucun pour l'instant. Un script enregistré dans Pine Studio, dans DegenView, apparaît ici après la synchronisation."))),
    el("details", { class: "carte" }, el("summary", {}, el("strong", {}, "Coller ou importer un script Pine")), el("div", { class: "corps" }, colle, fichier,
      el("div", { class: "bas" }, bouton("Ajouter ce script", essaie(() => ajouteScript({ source: colle.value }, "")), "principal"), bouton("Choisir un fichier", () => fichier.click())),
      el("p", { class: "aide", style: "margin-top:10px" }, "Le script reste dans le dossier de données de ton serveur."))),
    erreur);
}

function rendFichier() {
  const fichier = el("input", { type: "file", accept: ".json,application/json", hidden: true, change: async (e) => {
    const choisi = e.target.files[0];
    e.target.value = "";
    if (!choisi) return;
    try {
      const lu = JSON.parse(await choisi.text());
      // Ce que le fichier ne dit pas reste comme c'est : un fichier d'indicateurs ne vide pas les actifs.
      brouillon = await api("/api/scanner/config?essai=1", { ...brouillon, ...lu });
      rend();
      dit("Configuration chargée. Vérifie, puis enregistre.");
    } catch (erreur) { dit(erreur instanceof SyntaxError ? "Ce fichier n'est pas une configuration du scanner." : erreur.message); }
  } });
  return el("section", {}, el("h2", {}, "Sauvegarder ou reprendre une configuration"),
    el("p", { class: "aide" }, "Le fichier contient tout : actifs, critères, réglages, et tes scripts."),
    el("div", { class: "rang" }, bouton("Exporter", () => {
      const lien = el("a", { href: URL.createObjectURL(new Blob([JSON.stringify(brouillon, null, 1)], { type: "application/json" })), download: "scanner-degenview.json" });
      lien.click();
      setTimeout(() => URL.revokeObjectURL(lien.href), 10000);
    }), bouton("Importer", () => fichier.click()), fichier));
}

// --- départ --------------------------------------------------------------------------------------

function change_de_vue() {
  const choisie = location.hash === "#reglages" ? "reglages" : "setups";
  for (const lien of document.querySelectorAll("#tete nav a")) {
    if (lien.dataset.vue === choisie) lien.setAttribute("aria-current", "page"); else lien.removeAttribute("aria-current");
  }
  $("setups").hidden = choisie !== "setups";
  $("reglages").hidden = choisie !== "reglages";
  scrollTo(0, 0);
  signale();
  if (choisie === "reglages") litReglages().catch((e) => $("reglages").replaceChildren(el("p", { class: "vide" }, e.message)));
  else lit();
}
addEventListener("hashchange", change_de_vue);
change_de_vue();
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
