// De quand date le tableau : d'en ce moment, ou d'une date passée. Il suit le replay de DegenView ; une date
// se choisit aussi ici.
import { $, api, dit, duChamp, el, garde, lis, pourChamp, quandEcrit } from "./scanner-outils.js";
import { adresse, laisse, replay, sansReplay, surReplay, unePage } from "./scanner-degenview.js";

const DUREES = { "1m": 6e4, "5m": 3e5, "15m": 9e5, "30m": 18e5, "1h": 36e5, "2h": 72e5, "4h": 144e5, "1D": 864e5, "1W": 6048e5 };

// `date` est la clôture de la dernière bougie connue, `null` en direct. `suit` : le tableau va où va le replay.
export const quand = { date: null, suit: true };
// La barre est ouverte ; une date est en train de s'écrire dans son champ.
let ouverte = false, tape = false, previens = () => {};
/** Appelé quand le tableau change de date. */
export function surDate(f) { previens = f; }

function va(date, suit) {
  const bouge = date !== quand.date;
  Object.assign(quand, { date, suit });
  ouverte &&= date === null;
  garde("sessionStorage", "scanner.quand", { date, suit, a: Date.now() });
  montreDate();
  if (bouge) previens();
}

/** L'actif s'ouvre dans DegenView en replay à la date du tableau : on suit ce replay. */
export function suisLe() { quand.suit = true; montreDate(); }

/** La date du tableau qui suit ce replay. Une bougie de quatre heures reste la dernière fermée pendant toutes
 *  celles d'une heure qui la suivent : le tableau peut être plus loin qu'elle, tant que la suivante court. */
const suivie = (r, date) => (date !== null && r.fin <= date && date < r.fin + (DUREES[r.unite] ?? 0) ? date : r.fin);

surReplay((neuf, avant) => {
  // Le dernier qu'on bouge à la main l'emporte ; une lecture, elle, ne reprend pas un tableau mis ailleurs.
  const suit = quand.suit || !!neuf && !neuf.joue && neuf.fin !== avant?.fin;
  if (suit) va(neuf && suivie(neuf, quand.date), true); else montreDate();
});

// --- la barre ------------------------------------------------------------------------------------

let montree = null;
/** La date du tableau à l'écran : pendant un calcul, celui d'avant y reste. */
export function tableauDu(date) { montree = date; montreDate(); }

function montreDate() {
  const { date, suit } = quand, champ = $("date"), graphique = replay();
  // Sur téléphone, DegenView se rouvre à la date du tableau : celle où on l'a laissé ne compte plus.
  const r = unePage && !suit ? null : graphique;
  $("temps").hidden = date === null && !r && !ouverte;
  $("backtest").hidden = !$("temps").hidden;
  $("suivre").hidden = !r || suit;
  $("direct").textContent = date === null && !r ? "Fermer" : "Revenir au direct";
  $("direct").hidden = date === null && !!r;
  if (!tape) champ.value = date === null ? "" : pourChamp(date);
  $("quand").replaceChildren(...[
    date === null ? r ? "Le tableau est en direct." : "Choisis une date, ou lance le replay dans DegenView : le tableau le suit."
      : ["Backtest à la clôture du ", el("b", {}, quandEcrit(montree ?? date)), montree !== null && montree !== date ? `, calcul du ${quandEcrit(date)}…` : ""],
    !r ? "" : suit && date !== null ? `. Suit le replay de DegenView${r.actif ? ` (${r.actif}, ${r.unite})` : ""}.`
      : `${date === null ? "" : "."} DegenView est en replay au ${quandEcrit(r.fin)}.`,
  ].flat());
  $("retour").href = unePage && date !== null && graphique?.actif ? adresse(graphique.actif, graphique.unite, date) : "/";
}

async function pas(sens, depuis = quand.date) {
  const unite = $("pas").value || "1h";
  for (const id of ["avant", "apres"]) $(id).disabled = true;
  try {
    const actif = replay()?.actif;
    const { date } = await api(`/api/scanner/pas?${new URLSearchParams({ date: depuis ?? Date.now(), unite, sens, ...(actif && { actif }) })}`);
    if (sens && date === depuis) dit(sens > 0 ? "C'est la dernière bougie fermée." : "Ton broker n'a rien avant.");
    va(date, false);
  } catch (e) { dit(e.message); }
  for (const id of ["avant", "apres"]) $(id).disabled = false;
}
$("avant").onclick = () => pas(-1);
$("apres").onclick = () => pas(1);

// Une date se tape chiffre par chiffre : elle ne compte qu'une fois entière.
let saisie = 0;
function choisit() {
  clearTimeout(saisie);
  const date = tape ? duChamp($("date").value) : null;
  if (date === null || date < Date.UTC(1990)) return;
  tape = false;
  if (date > Date.now()) { dit("Cette date n'est pas encore passée."); montreDate(); } else if (date !== quand.date) pas(0, date);
}
$("date").oninput = () => { tape = true; clearTimeout(saisie); saisie = setTimeout(choisit, 900); };
$("date").onblur = () => { choisit(); tape = false; };
$("date").onkeydown = (e) => { if (e.key === "Enter") choisit(); };

$("backtest").onclick = () => { ouverte = true; montreDate(); $("date").focus(); };
$("direct").onclick = () => {
  ouverte = false;
  if (unePage) sansReplay();
  va(null, !replay());
};
$("suivre").onclick = () => va(replay().fin, true);

// De combien avancer : la plus petite unité du scan, tant qu'une autre n'est pas choisie.
$("pas").append(...Object.keys(DUREES).map((unite) => el("option", { value: unite }, unite)));
$("pas").value = lis("localStorage", "scanner.pas") ?? "";
$("pas").onchange = () => garde("localStorage", "scanner.pas", $("pas").value);
export function unitesDuScan(unites) {
  if (!$("pas").value && unites.length) $("pas").value = Object.keys(DUREES).find((unite) => unites.includes(unite)) ?? "";
}

// Reprend où on en était : la date choisie ici, ou le replay de DegenView s'il a bougé depuis.
const choisie = lis("sessionStorage", "scanner.quand");
if (choisie && !choisie.suit && !(laisse?.a > choisie.a)) Object.assign(quand, { date: choisie.date, suit: false });
else if (laisse) quand.date = suivie(laisse.replay, choisie?.date ?? null);
montreDate();
