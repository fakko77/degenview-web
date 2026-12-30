// Les réglages du scanner : le scan, ses actifs, ses critères, et tout ce qui se règle dans un indicateur.
import { $, api, bouton, dit, el, nombre, numero, pluriel } from "./scanner-outils.js";
import { champ, chiffre, choix, coche, deplie, oublie, pliable, signale, suis, travail } from "./scanner-champs.js";
import { carteIndicateur, critereNeuf, fautes, propres, regleNeuve } from "./scanner-indicateur.js";
import { scriptsDesGraphiques } from "./scanner-degenview.js";

const change = () => !!travail.brouillon && JSON.stringify(travail.brouillon) !== JSON.stringify(travail.page.config);
export function montreBarre() { $("barre").hidden = !change() || $("reglages").hidden; }
addEventListener("beforeunload", (e) => { if (change()) e.preventDefault(); });

function prend(page) {
  travail.page = page;
  travail.brouillon = structuredClone(page.config);
}
export async function litReglages() {
  if (!change()) prend(await api("/api/scanner/config"));
  rend();
  if (!travail.symboles.length) {
    travail.symboles = await api("/broker/symbols", {}).catch(() => []);
    if (travail.symboles.length) rend();
  }
}
$("annuler").onclick = () => { travail.brouillon = structuredClone(travail.page.config); rend(); };
$("enregistrer").onclick = async () => {
  $("enregistrer").disabled = true;
  try {
    prend(await api("/api/scanner/config", travail.brouillon));
    rend();
    dit("Réglages enregistrés. Le scanner recalcule ce qui a changé.");
  } catch (e) { dit(e.message); }
  $("enregistrer").disabled = false;
};

/** Un script enregistré dans Pine Studio arrive ici tout seul : la page le montre, sans toucher au brouillon. */
async function relit() {
  const occupe = $("reglages").contains(document.activeElement) && document.activeElement.matches("input, select, textarea");
  if (!travail.page || $("reglages").hidden || document.hidden || occupe) return;
  const page = await api("/api/scanner/config").catch(() => null);
  if (!page || JSON.stringify(page) === JSON.stringify(travail.page)) return;
  if (change()) {
    travail.page = page;
    for (const ind of travail.brouillon.indicateurs) {
      const lui = page.config.indicateurs.find((i) => i.id === ind.id);
      if (lui && ind.origine && ind.suit && ind.origine === lui.origine) Object.assign(ind, { source: lui.source, version_ms: lui.version_ms });
    }
  } else prend(page);
  rend();
}
addEventListener("focus", relit);
setInterval(relit, 8000);

function rend() {
  oublie();
  suis(montreBarre);
  $("reglages").replaceChildren(rendScan(), el("section", { id: "actifs" }), rendIndicateurs(), rendAjout(), rendFichier(),
    el("datalist", { id: "symboles" }, travail.symboles.map((s) => el("option", { value: s.name }, s.description))));
  rendActifs();
  signale();
}
travail.rend = rend;
travail.montre = (id) => {
  deplie(id);
  rend();
  requestAnimationFrame(() => $(`ind-${id}`)?.scrollIntoView({ block: "start", behavior: "smooth" }));
};

// --- le scan et les actifs -----------------------------------------------------------------------

function rendScan() {
  const { page, brouillon: b } = travail;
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
  const { brouillon: b, symboles } = travail, zone = $("actifs");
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

// --- les indicateurs -----------------------------------------------------------------------------

function rendIndicateurs() {
  const { brouillon, page } = travail, fournis = brouillon.indicateurs.every((i) => i.modele);
  return el("section", {}, el("h2", {}, "Indicateurs et critères"),
    el("p", { class: "aide" }, "Le scanner fait tourner le code Pine de chaque indicateur, avec les réglages que tu lui donnes ici. Un critère lit ce qu'il dit ou dessine."),
    fournis && brouillon.indicateurs.length ? el("p", { class: "aide" }, `Ceux-ci sont fournis avec le scanner, ce ne sont pas les tiens. ${page.scripts.length
      ? "Ajoute les tiens plus bas, puis retire ceux dont tu n'as pas besoin." : "Enregistre les tiens dans Pine Studio, ou colle-les plus bas."}`) : null,
    brouillon.indicateurs.map(carteIndicateur));
}

function ajoute(ind) {
  travail.brouillon.indicateurs.push(ind);
  travail.montre(ind.id);
}
/** Un script Pine à soi, avec les critères que ses noms laissent deviner. */
async function ajouteScript(demande, origine = "", reglages = {}) {
  const d = await api("/api/scanner/script", demande);
  if (d.errors.length) throw new Error(fautes(d));
  const nom = d.title || d.short_title || "Mon indicateur", criteres = [];
  const signal = regleNeuve("signal", d), courbe = regleNeuve("courbe", d);
  if (signal.achat.noms.length || signal.vente.noms.length) criteres.push(critereNeuf("signal", nom, signal));
  else if (d.overlay && courbe.achat.courbes.length && courbe.vente.courbes.length) criteres.push(critereNeuf("courbe", nom, courbe));
  ajoute({ id: numero(), nom, modele: "", origine, source: d.source, suit: true, version_ms: 0, reglages: propres(reglages, d), criteres });
  dit(criteres.length ? `${nom} est ajouté. Vérifie son critère, puis enregistre.` : `${nom} est ajouté. Donne-lui un critère : « Tester » montre ce qu'il dessine.`);
}

let aColler = "";
function rendAjout() {
  const { page } = travail;
  /** Une façon d'ajouter : ses refus s'écrivent sous elle. */
  const facon = (cle, titre, remplit, ouvert) => pliable(`ajout.${cle}`, el("strong", {}, titre), () => {
    const erreur = el("p", { class: "erreur", role: "alert" });
    const essaie = (action) => async () => { erreur.textContent = ""; try { await action(); } catch (e) { erreur.textContent = e.message; } };
    return [remplit(essaie), erreur].flat();
  }, { ouvert });
  const ligne = (nom, aide, action) => el("li", {}, el("span", {}, nom, aide ? el("small", {}, aide) : null), bouton("Ajouter", action));
  return el("section", {}, el("h2", {}, "Ajouter un indicateur"),
    facon("pine", "Mes scripts de Pine Studio", (essaie) => page.scripts.length
      ? el("ul", { class: "choix" }, page.scripts.map((s) => ligne(s.nom, "", essaie(() => ajouteScript({ fiche: s.fiche }, s.fiche)))))
      : el("p", { class: "aide" }, "Aucun pour l'instant. Un script enregistré dans Pine Studio, dans DegenView, apparaît ici après la synchronisation."), page.scripts.length > 0),
    facon("graphiques", "Les scripts de mes graphiques, avec leurs réglages", (essaie) => {
      const zone = el("div", {}, el("p", { class: "aide" }, "Je demande à DegenView…"));
      scriptsDesGraphiques().then((scripts) => zone.replaceChildren(!scripts
        ? el("p", { class: "aide" }, "Ouvre DegenView à côté : les scripts posés sur tes graphiques apparaissent ici.")
        : !scripts.length ? el("p", { class: "aide" }, "Aucun script Pine sur tes graphiques ouverts.")
        : el("ul", { class: "choix" }, scripts.map((s) => {
          const regles = Object.keys(s.reglages).length;
          return ligne(s.nom, `${s.ou.join(", ")}${regles ? ` · ${pluriel(regles, "réglage")} à toi` : ""}`,
            essaie(() => ajouteScript({ source: s.source }, s.fiche ? `script.${s.fiche}` : "", s.reglages)));
        }))));
      return zone;
    }),
    facon("colle", "Coller ou importer un script Pine", (essaie) => {
      const colle = el("textarea", { class: "code", "aria-label": "Script Pine", placeholder: "//@version=6\nindicator(…)", spellcheck: "false", input: () => { aColler = colle.value; } });
      colle.value = aColler;
      const fichier = el("input", { type: "file", accept: ".pine,.txt,text/plain", hidden: true, change: async (e) => { colle.value = aColler = (await e.target.files[0]?.text()) ?? aColler; } });
      return [colle, fichier,
        el("div", { class: "bas" }, bouton("Ajouter ce script", essaie(async () => { await ajouteScript({ source: colle.value }); aColler = ""; }), "principal"), bouton("Choisir un fichier", () => fichier.click())),
        el("p", { class: "aide" }, "Le script reste dans le dossier de données de ton serveur.")];
    }),
    facon("fournis", "Fournis avec le scanner", () => el("ul", { class: "choix" }, page.modeles.map((m) => ligne(m.nom, m.description, () => ajoute({
      id: numero(), nom: m.nom, modele: m.cle, origine: "", source: "", suit: true, version_ms: 0, reglages: {},
      criteres: m.criteres.map((c) => ({ ...critereNeuf(c.regle.genre, c.nom, structuredClone(c.regle)), poids: c.poids })),
    }))))));
}

function rendFichier() {
  const fichier = el("input", { type: "file", accept: ".json,application/json", hidden: true, change: async (e) => {
    const choisi = e.target.files[0];
    e.target.value = "";
    if (!choisi) return;
    try {
      const lu = JSON.parse(await choisi.text());
      // Ce que le fichier ne dit pas reste comme c'est : un fichier d'indicateurs ne vide pas les actifs.
      travail.brouillon = await api("/api/scanner/config?essai=1", { ...travail.brouillon, ...lu });
      rend();
      dit("Configuration chargée. Vérifie, puis enregistre.");
    } catch (erreur) { dit(erreur instanceof SyntaxError ? "Ce fichier n'est pas une configuration du scanner." : erreur.message); }
  } });
  return el("section", {}, el("h2", {}, "Sauvegarder ou reprendre une configuration"),
    el("p", { class: "aide" }, "Le fichier contient tout : actifs, critères, réglages, et tes scripts."),
    el("div", { class: "rang" }, bouton("Exporter", () => {
      const lien = el("a", { href: URL.createObjectURL(new Blob([JSON.stringify(travail.brouillon, null, 1)], { type: "application/json" })), download: "scanner-degenview.json" });
      lien.click();
      setTimeout(() => URL.revokeObjectURL(lien.href), 10000);
    }), bouton("Importer", () => fichier.click()), fichier));
}
