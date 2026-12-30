// La page du scanner : le tableau des set-ups. Le serveur calcule (serveur/scanner.py).
import { $, api, bouton, el, ligneCritere, NOMS, pluriel } from "./scanner-outils.js";
import { adresse, ouvreActif, replay } from "./scanner-degenview.js";
import { quand, suisLe, surDate, tableauDu, unitesDuScan } from "./scanner-quand.js";
import { litReglages, montreBarre } from "./scanner-reglages.js";

// --- set-ups -------------------------------------------------------------------------------------

const vue = { sens: "meilleur", mini: "0", tri: "note", inverse: false };
try { Object.assign(vue, JSON.parse(localStorage.getItem("scanner.vue"))); } catch { /* réserve refusée */ }
function gardeVue() { try { localStorage.setItem("scanner.vue", JSON.stringify(vue)); } catch { /* tant pis */ } }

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

function creeRangee(ligne, sens) {
  const prix = el("span"), autre = el("small"), pourcent = el("b"), barre = el("i");
  const lien = el("a", { class: "bouton", click: (e) => { ouvreActif(e, ligne.actif, ligne.unite, quand.date); suisLe(); } }, "Ouvrir");
  const listes = COLONNES.map((_, i) => el("ul", { "aria-label": TITRES[i] }));
  const tr = el("tr", {},
    el("th", { scope: "row", class: "actif" }, el("strong", {}, ligne.actif), el("span", { class: "unite" }, ligne.unite), el("small", {}, prix)),
    el("td", { class: "sens", "data-sens": sens }, el("b", {}, NOMS[sens]), autre),
    el("td", { class: "note" }, pourcent, el("span", { class: "jauge", "aria-hidden": "true" }, barre)),
    listes.map((liste) => el("td", { class: "criteres" }, liste)),
    el("td", {}, lien));
  tr.title = ligne.titre;
  let vus = "";
  const maj = (l) => {
    const cote = l[sens], oppose = l[sens === "achat" ? "vente" : "achat"];
    lien.href = adresse(l.actif, l.unite, quand.date);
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
  $("table").classList.remove("ancien");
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
  const e = etat, combien = pluriel(new Set(e.lignes.map((l) => l.actif)).size, "actif");
  if (!e.lignes.length || !e.marche || !e.connecte) return "";
  if (e.faits < e.total) return `${e.replay ? "Calcul" : "Premier calcul"} : ${e.faits} sur ${e.total}`;
  if (e.replay) return combien;
  const anciens = e.lignes.filter((l) => l.calcule_ms).map((l) => l.calcule_ms);
  return anciens.length ? `${combien}, calculés ${ilYA(Math.min(...anciens))}, prix en direct` : combien;
}

// Quand relire : un tableau en direct vit avec les prix, celui d'une date passée ne change plus.
function attente() {
  const lignes = etat?.lignes.length ?? 0, fini = etat?.faits >= etat?.total;
  if (quand.date !== null) return !etat?.en_ligne ? 3000 : fini ? 30000 : 250;
  // Des centaines de lignes à refaire occupent un téléphone : on relit moins souvent.
  return lignes > 300 ? 10000 : lignes > 80 ? 5000 : fini ? 2500 : 1000;
}
let minuterie = 0, enRoute = false, demandee = null;
async function lit() {
  clearTimeout(minuterie);
  // Une demande à la fois : un replay qui avance vite en ferait des dizaines, et seule la dernière compte.
  if (enRoute || document.hidden || $("setups").hidden) return;
  enRoute = true;
  const { date } = quand, devant = replay()?.actif;
  let delai = 4000;
  try {
    const lu = await api(date === null ? "/api/scanner"
      : `/api/scanner?${new URLSearchParams({ date, ...(date !== demandee && { neuve: 1 }), ...(devant && { actif: devant }) })}`);
    demandee = date;
    if ((quand.date === null) === (date === null)) {
      etat = lu;
      tableauDu(lu.replay?.date ?? null);
      unitesDuScan(lu.lignes.map((l) => l.unite));
      avertit();
      $("etat").textContent = resume();
      montre();
    }
    delai = attente();
  } catch (e) {
    $("etat").textContent = e.message;
  }
  enRoute = false;
  clearTimeout(minuterie);
  minuterie = setTimeout(lit, quand.date === date ? delai : 0);
}
document.addEventListener("visibilitychange", lit);
surDate(() => {
  // Jusqu'à la réponse, l'ancien tableau reste, en retrait : il ne parle pas de cette date.
  $("table").classList.toggle("ancien", !etat?.replay || quand.date === null);
  lit();
});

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

// --- départ --------------------------------------------------------------------------------------

function change_de_vue() {
  const choisie = location.hash === "#reglages" ? "reglages" : "setups";
  for (const lien of document.querySelectorAll("#tete nav a")) {
    if (lien.dataset.vue === choisie) lien.setAttribute("aria-current", "page"); else lien.removeAttribute("aria-current");
  }
  $("setups").hidden = choisie !== "setups";
  $("reglages").hidden = choisie !== "reglages";
  scrollTo(0, 0);
  montreBarre();
  if (choisie === "reglages") litReglages().catch((e) => $("reglages").replaceChildren(el("p", { class: "vide" }, e.message)));
  else lit();
}
addEventListener("hashchange", change_de_vue);
change_de_vue();
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
