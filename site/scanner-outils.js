// Ce que partagent les morceaux de la page du scanner.
export const $ = (id) => document.getElementById(id);

export async function api(chemin, corps) {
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
export function el(nom, attributs = {}, ...enfants) {
  const element = document.createElement(nom);
  for (const [cle, valeur] of Object.entries(attributs)) {
    if (typeof valeur === "function") element.addEventListener(cle, valeur);
    else if (typeof valeur === "boolean" && !cle.startsWith("aria-")) element[cle] = valeur;
    else if (valeur !== undefined && valeur !== null) element.setAttribute(cle, valeur);
  }
  element.append(...enfants.flat(3).filter((enfant) => enfant !== null && enfant !== undefined && enfant !== false));
  return element;
}
export const bouton = (texte, clic, classe) => el("button", { type: "button", class: classe, click: clic }, texte);
export const nombre = (x, decimales = 1) => Number(x).toLocaleString("fr-FR", { maximumFractionDigits: decimales });
export const numero = () => Math.random().toString(16).slice(2, 10);
export const pluriel = (n, mot) => `${nombre(n, 0)} ${mot}${n > 1 ? "s" : ""}`;

let congeMot = 0;
export function dit(texte) {
  $("mot").textContent = texte;
  $("mot").hidden = false;
  clearTimeout(congeMot);
  congeMot = setTimeout(() => { $("mot").hidden = true; }, 6000);
}

export const NOMS = { achat: "Achat", vente: "Vente" };
export const ligneCritere = (c) => el("li", { "data-etat": c.etat }, c.unite ? `${c.nom} (${c.unite})` : c.nom, el("small", {}, c.detail));

// Une réserve refusée ou pleine n'empêche rien : la page oublie, c'est tout.
export function lis(reserve, cle) { try { return JSON.parse(globalThis[reserve].getItem(cle)); } catch { return null; } }
export function garde(reserve, cle, valeur) {
  try {
    if (valeur === null) globalThis[reserve].removeItem(cle); else globalThis[reserve].setItem(cle, JSON.stringify(valeur));
  } catch { /* tant pis */ }
}

// --- dates ---------------------------------------------------------------------------------------

// Le même fuseau que DegenView, qui le laisse ici ; celui de l'appareil tant qu'il n'a jamais été ouvert.
let fuseau = lis("localStorage", "degenview.fuseau");
/** Dit si les dates s'écrivent autrement depuis. */
export function poseFuseau(nom) {
  const change = !!nom && nom !== fuseau;
  if (change) fuseau = nom;
  return change;
}

/** Ce que marque une horloge de ce fuseau à cet instant, comme si c'était de l'heure universelle. */
function horloge(ms, zone) {
  const lu = new Intl.DateTimeFormat("en-GB", {
    timeZone: zone ?? undefined, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric",
  }).formatToParts(ms);
  const { year, month, day, hour, minute } = Object.fromEntries(lu.map((partie) => [partie.type, Number(partie.value)]));
  return Date.UTC(year, month - 1, day, hour, minute);
}
/** Un instant pour un champ `datetime-local`, et retour. */
export const pourChamp = (ms) => new Date(horloge(ms, fuseau)).toISOString().slice(0, 16);
export function duChamp(texte) {
  const voulue = Date.parse(`${texte}Z`);
  if (Number.isNaN(voulue)) return null;
  // Le décalage dépend de l'instant cherché : un second passage le corrige près d'un changement d'heure.
  const presque = voulue - (horloge(voulue, fuseau) - voulue);
  return voulue - (horloge(presque, fuseau) - presque);
}
export const quandEcrit = (ms) => new Intl.DateTimeFormat("fr-FR", {
  timeZone: fuseau ?? undefined, weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
  // Dit quand ce n'est pas l'heure d'ici.
  timeZoneName: horloge(ms, fuseau) === horloge(ms, null) ? undefined : "short",
}).format(ms);
