// La fiche d'un indicateur du scanner : tous les réglages de son script, ses critères, un essai, son code.
import { api, bouton, dit, duChamp, el, ligneCritere, NOMS, nombre, numero, pluriel, pourChamp, quandEcrit } from "./scanner-outils.js";
import { bascule, champ, chiffre, choix, coche, mots, pliable, signale, suis, texte, travail } from "./scanner-champs.js";
import { scriptsDesGraphiques } from "./scanner-degenview.js";
import { quand } from "./scanner-quand.js";

const venue = (ind) => (ind.modele ? { modele: ind.modele } : { source: ind.source });
export const fautes = (d) => d.errors.map((e) => `Ligne ${e.line} : ${e.message}`).join("\n");
const descriptions = new Map();
function decris(ind) {
  const cle = ind.modele ? `modele:${ind.modele}` : ind.source;
  if (!descriptions.has(cle)) descriptions.set(cle, api("/api/scanner/script", venue(ind)).catch((e) => { descriptions.delete(cle); throw e; }));
  return descriptions.get(cle);
}

// --- un réglage du script ------------------------------------------------------------------------

const COURS = ["open", "high", "low", "close", "hl2", "hlc3", "ohlc4", "hlcc4"];
const PERIODES = [["", "Celle du scan"], ["1", "1 minute"], ["3", "3 minutes"], ["5", "5 minutes"], ["15", "15 minutes"], ["30", "30 minutes"],
  ["45", "45 minutes"], ["60", "1 heure"], ["120", "2 heures"], ["180", "3 heures"], ["240", "4 heures"], ["1D", "1 jour"], ["1W", "1 semaine"],
  ["1M", "1 mois"], ["3M", "3 mois"]];

/** Les choix d'un réglage qui n'en admet que certains. */
function choixDe(entree, valeur) {
  if (entree.options) return entree.options.map((o, i) => [o.value, String(entree.option_titles?.[i] ?? o.value)]);
  if (entree.default.kind === "source" && COURS.includes(valeur)) return COURS.map((c) => [c, c]);
  if (entree.control !== "timeframe") return null;
  if (PERIODES.some(([v]) => v === valeur)) return PERIODES;
  // « D » et « 1D » disent la même chose, et un script peut vouloir une unité hors de la liste.
  return [...PERIODES, [valeur, PERIODES.find(([v]) => v === `1${valeur}`)?.[1] ?? valeur]];
}
/** Une couleur du moteur : rouge, vert, bleu, opacité. */
const teinte = (valeur) => `#${Math.floor(valeur / 256).toString(16).padStart(6, "0")}`;
const opacite = (valeur) => Math.round((valeur % 256) / 2.55);
function couleur(valeur, pose) {
  const change = (rvb, part) => { valeur = parseInt(rvb.slice(1), 16) * 256 + Math.round(part * 2.55); pose(valeur); };
  return el("span", { class: "couleur" },
    el("input", { type: "color", value: teinte(valeur), change: (e) => { change(e.target.value, opacite(valeur)); signale(); } }),
    chiffre(opacite(valeur), (part) => change(teinte(valeur), part), { min: 0, max: 100, step: 5, "aria-label": "Opacité en %", title: "Opacité en %" }), "%");
}
function saisie(entree, valeur, pose) {
  const { kind } = entree.default, options = choixDe(entree, valeur);
  if (options) return choix(options, valeur, pose);
  if (kind === "bool") return bascule(valeur, pose);
  if (kind === "color") return couleur(valeur, pose);
  if (entree.time) return el("input", { type: "datetime-local", value: pourChamp(valeur), change: (e) => {
    const date = duChamp(e.target.value);
    if (date !== null) { pose(date); signale(); }
  } });
  if (kind === "int" || kind === "float") {
    const entier = kind === "int";
    return chiffre(valeur, (v) => pose(entier ? Math.round(v) : v), { min: entree.min, max: entree.max, step: entree.step ?? (entier ? 1 : "any") });
  }
  // Tel quel, blancs compris : un texte peut en vouloir.
  const zone = el(entree.control === "text" ? "textarea" : "input", { rows: 3, autocomplete: "off", spellcheck: "false",
    ...(entree.control === "symbol" && { list: "symboles", placeholder: "Celui du scan" }), ...(entree.control === "session" && { placeholder: "0930-1600" }),
    change: () => { pose(zone.value); signale(); } });
  zone.value = valeur;
  return zone;
}
/** Comment une valeur se lit. */
function dite(entree, valeur) {
  const { kind } = entree.default;
  if (kind === "bool") return valeur ? "coché" : "décoché";
  if (kind === "color") return `${teinte(valeur)}, ${opacite(valeur)} %`;
  if (entree.time) return quandEcrit(valeur);
  const nom = choixDe(entree, valeur)?.find(([v]) => v === valeur)?.[1];
  return nom ?? (typeof valeur === "number" ? nombre(valeur, 8) : valeur || "vide");
}

/** Son nom, son champ, son aide, et de quoi revenir à la valeur du script. */
function champReglage(ind, entree, touche) {
  const { kind, value: defaut } = entree.default, numeroChamp = `r-${numero()}`, cadre = el("div", { class: "reglage" });
  const aide = entree.tooltip ? el("small", { class: "aide", hidden: true }, entree.tooltip) : null;
  const montreAide = aide && el("button", { type: "button", class: "rond", "aria-label": `Aide : ${entree.label}`, "aria-expanded": false, title: entree.tooltip, click: () => {
    aide.hidden = !aide.hidden;
    montreAide.setAttribute("aria-expanded", !aide.hidden);
  } }, "?");
  const remet = el("button", { type: "button", class: "rond", "aria-label": `Remettre ${entree.label} à la valeur du script`, title: `Revenir à la valeur du script : ${dite(entree, defaut)}`,
    click: () => { delete ind.reglages[entree.id]; montre(); touche(); signale(); } }, "↺");
  const marque = () => { remet.hidden = !(entree.id in ind.reglages); cadre.toggleAttribute("data-change", !remet.hidden); };
  function montre() {
    const valeur = ind.reglages[entree.id]?.value ?? defaut;
    const lui = saisie(entree, valeur, (v) => {
      if (v === defaut) delete ind.reglages[entree.id]; else ind.reglages[entree.id] = { kind, value: v };
      marque();
      touche();
    });
    (lui.matches("span") ? lui.firstElementChild : lui).id = numeroChamp;
    const nom = el("label", { for: numeroChamp }, entree.label);
    cadre.replaceChildren(...[
      el("div", { class: "nom" }, kind === "bool" && !entree.options ? [lui, nom] : nom, montreAide, remet),
      kind === "bool" && !entree.options ? null : lui, aide].filter(Boolean));
    marque();
  }
  montre();
  return { cadre, permet(actif) {
    cadre.classList.toggle("inactif", !actif);
    for (const lui of cadre.querySelectorAll("input, select, textarea")) lui.disabled = !actif;
  } };
}

// --- tous ses réglages ---------------------------------------------------------------------------

/** Rangés comme dans DegenView : ceux d'une même ligne ensemble, ceux d'un même groupe sous son nom, et
 *  ceux qui n'en ont pas à la suite du dernier groupe commencé. */
function groupes(entrees) {
  const trouves = [{ nom: "", lignes: [], suite: [] }], lignes = new Map();
  for (const entree of entrees) {
    const cle = entree.inline && JSON.stringify([entree.group ?? "", entree.inline]);
    if (cle && lignes.has(cle)) { lignes.get(cle).push(entree); continue; }
    const ligne = [entree];
    if (cle) lignes.set(cle, ligne);
    if (!entree.group) { trouves.at(-1).suite.push(ligne); continue; }
    let groupe = trouves.find((g) => g.nom === entree.group);
    if (!groupe) trouves.push(groupe = { nom: entree.group, lignes: [], suite: [] });
    groupe.lignes.push(ligne);
  }
  return trouves.map(({ nom, lignes: siennes, suite }) => ({ nom, lignes: [...siennes, ...suite] })).filter((g) => g.lignes.length);
}
const sansAccent = (t) => t.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();
const modifies = (n) => (n ? `${n} modifié${n > 1 ? "s" : ""}` : "");
/** Ce que des réglages changent vraiment à ce script. */
export function propres(reglages, d) {
  const defauts = new Map(d.inputs.map((entree) => [entree.id, entree.default]));
  return Object.fromEntries(Object.entries(reglages).filter(([id, { value }]) => defauts.has(id) && defauts.get(id).value !== value));
}

function editeReglages(ind, d) {
  if (!d.inputs.length) return el("p", { class: "aide" }, "Ce script n'a aucun réglage.");
  const combien = (entrees) => entrees.filter((entree) => entree.id in ind.reglages).length;
  const beaucoup = d.inputs.length > 12, lies = d.inputs.some((entree) => entree.dependent);
  const compte = el("small"), liste = el("div", { class: "groupes" }), remise = bouton("Revenir aux réglages du script", () => prend({}), "discret");
  let compteurs = [], champs = new Map(), actifs = new Map(d.inputs.map((entree) => [entree.id, entree.active])), tour = 0;

  // Un script peut n'ouvrir certains réglages que selon les autres : lui seul le sait.
  async function permets() {
    if (!lies) return;
    const ici = ++tour, lu = await api("/api/scanner/script", { ...venue(ind), reglages: ind.reglages }).catch(() => null);
    if (!lu || ici !== tour) return;
    actifs = new Map(lu.inputs.map((entree) => [entree.id, entree.active]));
    for (const [id, lui] of champs) lui.permet(actifs.get(id) ?? true);
  }
  const touche = () => { for (const compteur of compteurs) compteur(); permets(); };
  const pose = (entree) => {
    const lui = champReglage(ind, entree, touche);
    lui.permet(actifs.get(entree.id) ?? true);
    champs.set(entree.id, lui);
    return lui.cadre;
  };
  const rangees = (lignes) => el("div", { class: "grille" }, lignes.map((ligne) => (ligne.length > 1 ? el("div", { class: "ligne" }, ligne.map(pose)) : pose(ligne[0]))));

  const cherche = el("input", { type: "search", placeholder: "Chercher un réglage", "aria-label": "Chercher un réglage", autocomplete: "off", spellcheck: "false", input: () => montre() });
  const seuls = el("input", { type: "checkbox", change: () => montre() });
  function montre() {
    const cherches = sansAccent(cherche.value).split(/\s+/).filter(Boolean), trie = cherches.length > 0 || seuls.checked;
    const voulu = (entree) => (!seuls.checked || entree.id in ind.reglages)
      && cherches.every((mot) => sansAccent(`${entree.label} ${entree.group ?? ""} ${entree.tooltip ?? ""}`).includes(mot));
    const trouves = groupes(trie ? d.inputs.filter(voulu) : d.inputs);
    champs = new Map();
    compteurs = [() => {
      const change = modifies(combien(d.inputs));
      compte.textContent = `${d.inputs.length}${change && `, dont ${change}`}`;
      remise.hidden = !change;
    }];
    liste.replaceChildren(...trouves.map(({ nom, lignes }) => {
      if (!nom || trie || d.inputs.length <= 30 || trouves.length < 3) return el("div", { class: "groupe" }, nom ? el("h4", {}, nom) : null, rangees(lignes));
      const entrees = lignes.flat(), change = el("small");
      compteurs.push(() => { change.textContent = modifies(combien(entrees)) || String(entrees.length); });
      return pliable(`${ind.id}/${nom}`, [el("span", {}, nom), change], () => rangees(lignes), { classe: "groupe" });
    }));
    if (!trouves.length) liste.append(el("p", { class: "aide" }, seuls.checked && !cherches.length ? "Aucun réglage modifié : l'indicateur tourne avec ceux du script." : "Aucun réglage de ce nom."));
    for (const compteur of compteurs) compteur();
  }
  const prend = (reglages) => { ind.reglages = reglages; montre(); permets(); signale(); };
  montre();
  if (Object.keys(ind.reglages).length) permets();
  return el("section", { class: "reglages-script" },
    el("div", { class: "rang" }, el("h3", {}, "Réglages ", compte),
      beaucoup ? cherche : null, beaucoup ? el("label", { class: "case" }, seuls, "Modifiés seulement") : null,
      duGraphique(ind, d, prend), remise),
    liste);
}

/** Reprendre les réglages du même script là où il est posé, dans DegenView. */
function duGraphique(ind, d, prend) {
  const zone = el("span", { class: "graphiques" });
  scriptsDesGraphiques().then((scripts) => {
    const siens = (scripts ?? []).filter((s) => (s.fiche && ind.origine === `script.${s.fiche}`) || s.source === d.source);
    zone.replaceChildren(...siens.slice(0, 3).map((s) => bouton(`Prendre ceux du graphique ${s.ou[0]}`, () => {
      prend(propres(s.reglages, d));
      dit(`Réglages repris de ton graphique ${s.ou[0]}. Enregistre pour les garder.`);
    })));
  });
  return zone;
}

// --- les critères ---------------------------------------------------------------------------------

const GENRES = {
  signal: ["Un signal", "Une condition d'alerte ou une flèche du script : une divergence, un croisement."],
  zone: ["Une zone", "Le prix dans un cadre dessiné par le script, proche, ou qui vient de le toucher : un support, une résistance, un order block."],
  courbe: ["Une courbe", "Le prix proche d'une courbe, au-delà, ou du bon côté : une bande de Bollinger, une moyenne."],
  valeur: ["Une valeur", "Une courbe du script au-dessus ou en dessous d'un seuil : un RSI sous 30."],
};
const HAUSSE = /hauss|bull|achat|buy|long|▲/i, BAISSE = /baiss|bear|vente|sell|short|▼/i, FORME = /formation|forming|potentiel/i;
const signaux = (d) => [...new Set([...d.conditions, ...d.shapes])];

/** Une règle neuve de ce genre, avec ce que les noms du script laissent deviner. */
export function regleNeuve(genre, d) {
  if (genre === "signal") {
    const tous = signaux(d), cote = (dit) => ({
      noms: tous.filter((n) => dit.test(n) && !FORME.test(n)), formation: tous.filter((n) => dit.test(n) && FORME.test(n)), mots: [],
    });
    return { genre, fenetre: 5, oppose: true, sans_attendre: false, achat: cote(HAUSSE), vente: cote(BAISSE) };
  }
  if (genre === "zone") return { genre, camp: "position", mots: [], sans: [], lignes: false, finies: false, distance: 0.25, approche: 1.5, fenetre: 8, milieu: "libre",
    achat: { mots: [] }, vente: { mots: [] } };
  if (genre === "courbe") return { genre, place: "proche_exces", distance: 0.25, approche: 1, fenetre: 1,
    achat: { courbes: d.plots.filter((n) => /\b(basse?|low(er)?|inf)/i.test(n)) }, vente: { courbes: d.plots.filter((n) => /\b(haute?|up(per)?|sup|high)/i.test(n)) } };
  return { genre, fenetre: 1, marge: 0, achat: { courbe: d.plots[0] ?? "", test: "<=", seuil: 30 }, vente: { courbe: d.plots[0] ?? "", test: ">=", seuil: 70 } };
}
export const critereNeuf = (genre, nom, regle) => ({ id: numero(), nom, poids: 20, actif: true, unite: "", regle });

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
const MILIEUX = [["libre", "Peu importe"], ["avant", "Pas touché avant cette visite"], ["jamais", "Jamais touché, même maintenant"]];
const ROLES_COURBE = [[[], "Ignorée"], [["achat.courbes"], "Achat"], [["vente.courbes"], "Vente"], [["achat.courbes", "vente.courbes"], "Achat et vente"]];

function editeRegle(r, d, refait) {
  const distances = [
    champ("Validé à moins de (ATR)", chiffre(r.distance, (v) => { r.distance = v; }, { min: 0, max: 50, step: 0.05 }), "ATR : l'amplitude moyenne d'une bougie."),
    champ("En approche à moins de (ATR)", chiffre(r.approche, (v) => { r.approche = v; }, { min: 0, max: 100, step: 0.1 }))];
  const fenetre = (nom, min = 1, aide = "") => champ(nom, chiffre(r.fenetre, (v) => { r.fenetre = Math.round(v); }, { min, max: 200, step: 1 }), aide);
  if (r.genre === "signal") return [
    roles(r, ["noms", "formation"], signaux(d), ROLES_SIGNAL),
    el("div", { class: "rang", style: "margin-top:14px" }, fenetre("Valable pendant (bougies)"),
      coche("Un signal opposé plus récent l'annule", r.oppose, (v) => { r.oppose = v; }),
      coche("Compter en entier dès sa formation", r.sans_attendre, (v) => { r.sans_attendre = v; },
        "Sans attendre les bougies qui le confirment. Il vient plus tôt, mais peut encore disparaître.")),
    el("div", { class: "rang" },
      champ("Achat : mots dans une alerte ou une étiquette", mots(r.achat.mots, (v) => { r.achat.mots = v; }, "séparés par des virgules"), "", "large"),
      champ("Vente : mots dans une alerte ou une étiquette", mots(r.vente.mots, (v) => { r.vente.mots = v; }, "séparés par des virgules"), "", "large"))];
  if (r.genre === "zone") return [
    el("div", { class: "rang", style: "margin-top:14px" },
      champ("Le sens d'une zone", choix([["mots", "D'après son texte"], ["position", "D'après sa place : sous le prix, achat ; au-dessus, vente"]], r.camp, (v) => { r.camp = v; refait(); }), "", "large"), distances,
      fenetre("Validé après un contact pendant (bougies)", 0, "Le prix est entré dans la zone, puis en est reparti sans la traverser. 0 : la zone ne compte que tant que le prix y est."),
      champ("Le 50 % de la zone", choix(MILIEUX, r.milieu, (v) => { r.milieu = v; }), "Le milieu de la zone. S'il a déjà été touché, la zone n'est plus validée.")),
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
  suis(() => {
    const total = travail.brouillon.indicateurs.flatMap((i) => i.criteres).filter((c) => c.actif).reduce((s, c) => s + c.poids, 0);
    part.textContent = critere.actif && total ? `Poids (${Math.round((100 * critere.poids) / total)} % de la note)` : "Poids";
  });
  const refait = () => {
    cadre.replaceChildren(
      el("div", { class: "rang" },
        champ("Critère", texte(critere.nom, (v) => { critere.nom = v || critere.nom; }), "", "large"),
        champ(part, chiffre(critere.poids, (v) => { critere.poids = Math.round(v); }, { min: 0, max: 100, step: 5 })),
        champ("Unité de temps", choix([["", "Celle du scan"], ...travail.page.unites.map((u) => [u, `Toujours ${u}`])], critere.unite, (v) => { critere.unite = v; })),
        coche("Compte dans la note", critere.actif, (v) => { critere.actif = v; }),
        bouton("Retirer", () => { ind.criteres = ind.criteres.filter((c) => c !== critere); travail.rend(); }, "discret")),
      ...editeRegle(critere.regle, d, refait).filter(Boolean));
  };
  refait();
  return cadre;
}

// --- l'essayer -----------------------------------------------------------------------------------

/** Fait tourner l'indicateur sur un actif et montre ce que ses critères en disent. */
function rendEssai(ind) {
  const { brouillon: b, page, symboles } = travail, zone = el("div", { class: "essai" });
  const quoi = { actif: b.actifs?.[0] ?? symboles[0]?.name ?? "", unite: b.unites[0] ?? page.unites[0] };
  const lance = bouton("Tester", async () => {
    lance.disabled = true;
    zone.replaceChildren(el("p", { class: "aide" }, "Calcul en cours…"));
    const { date } = quand;
    try {
      const vu = await api("/api/scanner/apercu", { ...venue(ind), reglages: ind.reglages, ...quoi, regles: ind.criteres.map((c) => c.regle), date });
      zone.replaceChildren(...montreEssai(vu, ind, date));
    }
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
function montreEssai(e, ind, date) {
  if (e.erreur) return [el("p", { class: "erreur" }, `Le script s'est arrêté : ${e.erreur}`)];
  const prefixe = { achat: "Achat", vente: "Vente" };
  const avis = e.avis.flatMap((a, i) => ["achat", "vente"].filter((s) => a[s]).map((s) => ligneCritere({ ...a[s], nom: `${prefixe[s]} : ${ind.criteres[i]?.nom ?? ""}`, unite: "" })));
  const ilYA = (age) => {
    const fermees = age - (e.en_cours ? 1 : 0);
    return fermees < 0 ? "bougie en cours" : fermees ? `il y a ${pluriel(fermees, "bougie")}` : "dernière bougie fermée";
  };
  const liste = (nom, elements, dit) => (elements.length ? [el("dt", {}, nom), el("dd", {}, elements.map((x, i) => [i ? el("br") : null, dit(x)]))] : []);
  return [
    avis.length ? el("div", { class: "criteres" }, el("ul", {}, avis)) : null,
    el("dl", {},
      date === null ? null : [el("dt", {}, "Date"), el("dd", {}, quandEcrit(date))],
      el("dt", {}, "Prix"), el("dd", {}, `${nombre(e.prix, 5)}, ATR ${nombre(e.atr ?? 0, 5)}, ${pluriel(e.bougies, "bougie")}`),
      liste("Signaux", e.signaux, (s) => `${s.nom} : ${s.ages.map(ilYA).join(", ")}`),
      liste("Zones", e.zones, (z) => `${z.texte || "sans texte"} : ${nombre(z.bas, 5)} à ${nombre(z.haut, 5)}${z.finie ? " (terminée)" : ""}${z.entamee ? ", 50 % déjà touché" : ""}${z.sens.length ? ` → ${z.sens.map((s) => NOMS[s].toLowerCase()).join(" et ")}` : ""}`),
      liste("Étiquettes", e.etiquettes, (x) => `${x.texte}, ${ilYA(x.age)}`),
      liste("Courbes", e.courbes, (c) => `${c.nom} : ${c.valeur === null ? "vide" : nombre(c.valeur, 5)}`)),
    e.manquantes.length ? el("p", { class: "aide" }, `Séries absentes chez ton broker : ${e.manquantes.join(", ")}.`) : null,
  ].filter(Boolean);
}

// --- d'où vient son script, et son code ----------------------------------------------------------

function rendOrigine(ind) {
  const { page } = travail;
  if (ind.modele) return el("p", { class: "aide" }, "Fourni avec le scanner : ce n'est pas un de tes scripts. Ses réglages et son code se changent comme ceux des tiens.");
  if (!ind.origine) return el("div", {}, el("p", { class: "aide" }, page.scripts.length
    ? "Ton script, gardé dans le scanner. Il suivra Pine Studio si tu l'y enregistres tel quel, ou si tu choisis ici lequel suivre."
    : "Ton script, gardé dans le scanner. Enregistre-le tel quel dans Pine Studio, et le scanner suivra chacune de ses versions."),
  page.scripts.length ? el("div", { class: "rang" }, champ("Suivre un script de Pine Studio", choix([["", "Aucun"], ...page.scripts.map((s) => [s.fiche, s.nom])], "", async (fiche) => {
    if (!fiche) return;
    try {
      const d = await api("/api/scanner/script", { fiche });
      if (d.errors.length) throw new Error(fautes(d));
      Object.assign(ind, { origine: fiche, suit: true, source: d.source, version_ms: Date.now() });
      travail.rend();
    } catch (e) { dit(e.message); }
  }))) : null);
  // Le serveur ne parle que de ce qui est enregistré.
  const connu = page.config.indicateurs.find((i) => i.id === ind.id)?.origine === ind.origine ? page.suivis[ind.id] : null;
  const nom = connu?.nom || page.scripts.find((s) => s.fiche === ind.origine)?.nom || ind.nom;
  const pris = connu?.etat === "change" && !ind.suit;
  return el("div", {},
    coche(`Suivre « ${nom} » de Pine Studio : chaque version que tu y enregistres arrive ici`, ind.suit, (v) => { ind.suit = v; travail.rend(); }),
    connu?.etat === "absent" ? el("p", { class: "aide" }, "Ce script n'est plus dans Pine Studio : le scanner garde sa copie.")
      : connu?.erreur ? el("p", { class: "erreur" }, `Ta dernière version ne tourne pas, le scanner garde celle d'avant. ${connu.erreur[0].toUpperCase()}${connu.erreur.slice(1)}`)
      : pris ? el("div", { class: "rang" }, el("p", {}, "Ce script a changé dans Pine Studio."), bouton("Prendre la nouvelle version", async () => {
        try { Object.assign(ind, { source: (await api("/api/scanner/script", { fiche: ind.origine })).source, version_ms: Date.now() }); travail.rend(); } catch (e) { dit(e.message); }
      }))
      : ind.version_ms ? el("p", { class: "aide" }, `Dernière version prise le ${quandEcrit(ind.version_ms)}.`) : null);
}

// Un code modifié et pas encore utilisé survit à une page refaite.
const codes = new Map();
function rendCode(ind, d) {
  const zone = el("textarea", { class: "code", "aria-label": `Code Pine de ${ind.nom}`, spellcheck: "false", autocapitalize: "off" });
  const erreur = el("p", { class: "erreur", role: "alert" });
  const utilise = bouton("Utiliser ce code", async () => {
    utilise.disabled = true;
    erreur.textContent = "";
    try {
      const neuf = await api("/api/scanner/script", { source: zone.value });
      if (neuf.errors.length) throw new Error(fautes(neuf));
      codes.delete(ind.id);
      Object.assign(ind, { source: neuf.source, modele: "", origine: "", version_ms: 0 });
      travail.rend();
      dit("Code vérifié. Enregistre pour que le scanner l'utilise.");
    } catch (e) { erreur.textContent = e.message; }
    utilise.disabled = false;
  }, "principal");
  const montre = () => { utilise.hidden = annule.hidden = zone.value === d.source; };
  const annule = bouton("Annuler", () => { codes.delete(ind.id); zone.value = d.source; erreur.textContent = ""; montre(); }, "discret");
  zone.value = codes.get(ind.id) ?? d.source;
  zone.oninput = () => { codes.set(ind.id, zone.value); montre(); };
  montre();
  return [
    el("p", { class: "aide" }, ind.modele ? "Modifié, il devient le tien : il ne change plus avec les mises à jour du site."
      : ind.origine ? "Modifié ici, il devient une copie à part, qui ne suit plus Pine Studio. Pour changer les deux, modifie-le dans Pine Studio."
      : "C'est ce code que le scanner fait tourner."),
    zone, erreur, el("div", { class: "bas" }, utilise, annule, bouton("Copier", async () => {
      try { await navigator.clipboard.writeText(zone.value); dit("Code copié."); } catch { zone.focus(); zone.select(); }
    }))];
}

// --- la fiche ------------------------------------------------------------------------------------

function copie(ind) {
  const neuf = { ...structuredClone(ind), id: numero(), nom: `${ind.nom} (copie)`, criteres: ind.criteres.map((c) => ({ ...structuredClone(c), id: numero() })) };
  const { indicateurs } = travail.brouillon;
  indicateurs.splice(indicateurs.indexOf(ind) + 1, 0, neuf);
  travail.montre(neuf.id);
}

async function remplit(ind, corps) {
  let d;
  try { d = await decris(ind); } catch (e) { corps.replaceChildren(el("p", { class: "erreur" }, e.message)); return; }
  const ajoute = choix([["", "Ajouter un critère…"], ...Object.entries(GENRES).map(([g, [nom, aide]]) => [g, `${nom} : ${aide}`])], "", (genre) => {
    if (!genre) return;
    ind.criteres.push(critereNeuf(genre, `${ind.nom} : ${GENRES[genre][0].toLowerCase()}`, regleNeuve(genre, d)));
    travail.rend();
  }, { "aria-label": "Ajouter un critère" });
  corps.replaceChildren(...[
    d.errors.length ? el("p", { class: "erreur" }, fautes(d)) : null,
    el("div", { class: "rang" }, champ("Nom", texte(ind.nom, (v) => { ind.nom = v || ind.nom; }), "", "large"),
      bouton("Dupliquer", () => copie(ind)),
      bouton("Retirer l'indicateur", () => { travail.brouillon.indicateurs = travail.brouillon.indicateurs.filter((i) => i !== ind); travail.rend(); }, "discret")),
    rendOrigine(ind),
    editeReglages(ind, d),
    el("section", {}, el("h3", {}, "Critères"), ind.criteres.map((c) => editeCritere(ind, c, d)), el("div", { class: "rang", style: "margin-top:14px" }, ajoute)),
    rendEssai(ind),
    pliable(`${ind.id}/code`, el("span", {}, "Code Pine"), () => rendCode(ind, d), { classe: "groupe code-pine" })].filter(Boolean));
  signale();
}

const origineDite = (ind) => (ind.modele ? "Fourni" : ind.origine ? (ind.suit ? "Pine Studio" : "Copie de Pine Studio") : "Ton script");
export function carteIndicateur(ind) {
  const nom = el("strong"), detail = el("small");
  suis(() => {
    const change = Object.keys(ind.reglages).length, comptes = ind.criteres.filter((c) => c.actif);
    nom.textContent = ind.nom;
    detail.textContent = [change ? `${pluriel(change, "réglage")} à toi` : "", comptes.map((c) => `${c.nom} (${c.poids})`).join(", ") || "aucun critère : il ne compte pas"].filter(Boolean).join(" · ");
  });
  return pliable(ind.id, [nom, el("span", { class: "origine", "data-sien": ind.modele ? null : "" }, origineDite(ind)), detail], () => {
    const zone = el("div", {}, el("p", { class: "aide" }, "Lecture du script…"));
    remplit(ind, zone);
    return zone;
  }, { id: `ind-${ind.id}` });
}
