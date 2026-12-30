// Les champs de la page des réglages, et ce qu'ils modifient.
import { el } from "./scanner-outils.js";

/** `page` : ce que le serveur a donné. `brouillon` : la configuration à enregistrer. `rend` refait la page,
 *  `montre` aussi, et va à la fiche de cet indicateur. */
export const travail = { page: null, brouillon: null, symboles: [], rend() {}, montre() {} };

// Ce qui dépend d'un autre champ se remet à jour à chaque changement, sans refaire la page.
let rappels = [];
export const suis = (rappel) => rappels.push(rappel);
export const oublie = () => { rappels = []; };
export function signale() { for (const rappel of rappels) rappel(); }

export const champ = (nom, entree, aide, classe = "") => el("label", { class: `champ ${classe}`, title: aide }, nom, entree);
export const coche = (nom, valeur, pose, aide) => el("label", { class: "case", title: aide }, bascule(valeur, pose), nom);
export const bascule = (valeur, pose) => el("input", { type: "checkbox", checked: !!valeur, change: (e) => { pose(e.target.checked); signale(); } });
export function chiffre(valeur, pose, { min, max, step, ...reste } = {}) {
  let juste = valeur;
  return el("input", { type: "number", inputmode: "decimal", value: valeur, min, max, step: step ?? "any", ...reste, change: (e) => {
    const lu = e.target.valueAsNumber;
    if (!Number.isNaN(lu)) pose(juste = Math.min(max ?? Infinity, Math.max(min ?? -Infinity, lu)));
    e.target.value = juste;
    signale();
  } });
}
export const texte = (valeur, pose, reste = {}) => el("input", { type: "text", value: valeur, autocomplete: "off", spellcheck: "false", ...reste,
  change: (e) => { pose(e.target.value.trim()); signale(); } });
export const mots = (valeur, pose, exemple) => texte(valeur.join(", "), (t) => pose(t.split(",").map((m) => m.trim()).filter(Boolean)), { placeholder: exemple });
export function choix(options, valeur, pose, reste = {}) {
  const liste = el("select", { ...reste, change: (e) => { pose(options[e.target.selectedIndex][0]); signale(); } },
    options.map(([v, nom]) => el("option", {}, nom)));
  liste.selectedIndex = options.findIndex(([v]) => v === valeur);
  return liste;
}

// Ce qui a été déplié ou replié le reste quand la page se refait.
const plis = new Map();
export const deplie = (cle) => plis.set(cle, true);
export function pliable(cle, titre, remplit, { classe = "carte", ouvert = false, ...reste } = {}) {
  const corps = el("div", { class: "corps" });
  const ouvre = () => { if (!corps.childElementCount) corps.append(...[remplit()].flat().filter(Boolean)); };
  const bloc = el("details", { class: classe, ...reste, toggle: (e) => {
    if (e.target !== bloc) return;
    plis.set(cle, bloc.open);
    if (bloc.open) ouvre();
  } }, el("summary", {}, titre), corps);
  if (plis.get(cle) ?? ouvert) { bloc.open = true; ouvre(); }
  return bloc;
}
