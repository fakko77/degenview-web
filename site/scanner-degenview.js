// DegenView, dans son onglet : lui faire ouvrir un actif, suivre son replay, lire les scripts de ses graphiques.
import { $, dit, garde, lis, poseFuseau } from "./scanner-outils.js";

// Sur téléphone et dans l'application installée, il n'y a qu'une page : le lien la remplace.
export const unePage = matchMedia("(pointer: coarse)").matches || matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const canal = new BroadcastChannel("degenview-web");
globalThis.name = "degenview-scanner";
let fenetre = globalThis.opener;

// --- les pages ouvertes --------------------------------------------------------------------------

// Celles ouvertes à part, et quand chacune a répondu : elles s'annoncent, et on leur redemande à chaque
// retour ici.
const presentes = new Map();
let question = 0;
function sonde() { question = performance.now(); canal.postMessage({ type: "present ?" }); }
/** L'une d'elles, toujours la même. Une page muette une seconde après la question n'est plus là. */
function ailleurs() {
  const patiente = performance.now() - question < 1000;
  return [...presentes].find(([, reponse]) => patiente || reponse >= question)?.[0];
}
/** DegenView, s'il est dans une fenêtre que cette page peut montrer. */
function joignable() {
  try { return fenetre && !fenetre.closed && fenetre.name === "degenview" && fenetre.dvWebOuvreActif ? fenetre : null; } catch { return null; }
}

// --- son replay ----------------------------------------------------------------------------------

// Où en est celui de chaque page : `{fin, actif, unite, joue}`. Le dernier à bouger est à la fin.
const replays = new Map();
let previens = () => {};
/** Appelé quand le replay suivi bouge, ou que les dates changent de fuseau, avec ce que ce replay est et ce
 *  qu'il était ; `null` en direct. */
export function surReplay(f) { previens = f; }
export const replay = () => [...replays.values()].at(-1) ?? null;

function pose(page, neuf, fuseau) {
  const avant = replay(), memes = JSON.stringify(replays.get(page) ?? null) === JSON.stringify(neuf);
  if (poseFuseau(fuseau) && memes) previens(avant, avant);
  if (memes) return;
  replays.delete(page);
  if (neuf) replays.set(page, neuf);
  // La page suivante de cet onglet, ou celle-ci rechargée, reprend de là.
  const suivi = [...replays].at(-1);
  garde("sessionStorage", "degenview.replay", suivi ? { page: suivi[0], a: Date.now(), replay: suivi[1] } : null);
  previens(replay(), avant);
}
// Sur téléphone, la page de DegenView que celle-ci a remplacée a laissé le sien.
export const laisse = lis("sessionStorage", "degenview.replay");
if (laisse) {
  replays.set(laisse.page, laisse.replay);
  // Ailleurs, cette page est encore ouverte, et répond ; ou elle ne l'est plus.
  if (!unePage) setTimeout(() => { if (!presentes.has(laisse.page)) pose(laisse.page, null); }, 1500);
}
/** Sur téléphone, DegenView se rouvrira en direct. */
export function sansReplay() { for (const page of [...replays.keys()]) pose(page, null); }

// --- les scripts de ses graphiques ---------------------------------------------------------------

let recus = null;
/** Les scripts posés sur les graphiques ouverts, avec leurs réglages, et `null` si DegenView n'est pas là. */
export async function scriptsDesGraphiques() {
  const reponse = new Promise((donne) => { recus = donne; });
  canal.postMessage({ type: "scripts ?" });
  return await Promise.race([reponse, new Promise((donne) => setTimeout(donne, 800, null))]) ?? lis("sessionStorage", "degenview.scripts");
}

canal.onmessage = ({ data }) => {
  if (data.type === "present" || data.type === "replay") {
    presentes.set(data.page, performance.now());
    pose(data.page, data.replay ?? null, data.fuseau);
  }
  if (data.type === "parti") { presentes.delete(data.page); pose(data.page, null); }
  if (data.type === "scripts") recus?.(data.liste);
};
sonde();
addEventListener("focus", sonde);

// --- lui montrer un actif ------------------------------------------------------------------------

/** Le lien vers un actif : en direct, ou en replay à cette date. */
export const adresse = (actif, unite, date) => `/?${new URLSearchParams({ actif, unite, ...(date && { date }) })}`;

export function ouvreActif(evenement, actif, unite, date) {
  if (unePage || evenement.ctrlKey || evenement.metaKey || evenement.shiftKey) return;
  evenement.preventDefault();
  if (joignable()) {
    fenetre.dvWebOuvreActif(actif, unite, date);
    // Rouvrir une fenêtre par son nom est la seule façon de la faire passer devant.
    globalThis.open("", "degenview")?.focus();
  } else if (ailleurs()) {
    canal.postMessage({ type: "ouvre", page: ailleurs(), actif, unite, date });
    dit(`${actif} est affiché dans ton onglet DegenView déjà ouvert.`);
  } else {
    fenetre = globalThis.open(adresse(actif, unite, date), "degenview");
  }
}
$("retour").onclick = (evenement) => {
  if (unePage || !joignable()) return;
  evenement.preventDefault();
  globalThis.open("", "degenview")?.focus();
};
