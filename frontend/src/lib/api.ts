import type { Structure, StructureKit, StructureValidation, StyleSection, StyleTitre, Theme } from "@/types";

export const apiConfigured = Boolean(import.meta.env["VITE_REYO_API_URL"]?.trim());
export const generateEnabled = import.meta.env["VITE_ENABLE_GENERATE"] === "true";
export class ApiError extends Error { constructor(public messages: string[], public status?: number) { super(messages.join("\n")); } }
export function detailMessages(detail: unknown): string[] {
  if (typeof detail === "string") return [detail];
  if (Array.isArray(detail)) return detail.map(item => `${Array.isArray(item?.loc) ? item.loc.join(" > ") : "Validation"} : ${typeof item?.msg === "string" ? item.msg : "Valeur invalide"}`);
  return ["Le service n’a pas pu traiter le document."];
}
export function filenameFromDisposition(header: string | null): string {
  const encoded = header?.match(/filename\*\s*=\s*UTF-8''([^;]+)/i)?.[1];
  let filename = header?.match(/filename\s*=\s*"([^"]+)"/i)?.[1] ?? header?.match(/filename\s*=\s*([^;]+)/i)?.[1];
  if (encoded) { try { filename = decodeURIComponent(encoded.trim()); } catch { /* use plain filename */ } }
  return filename?.trim().split(/[\\/]/).pop() || "compte_rendu.docx";
}
async function request(path: string, options: RequestInit = {}) {
  const base = import.meta.env["VITE_REYO_API_URL"]?.trim().replace(/\/$/, "");
  if (!base) throw new ApiError(["Impossible de joindre le service. L’adresse de l’API n’est pas configurée."]);
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 30_000);
  try {
    const response = await fetch(`${base}${path}`, { ...options, signal: controller.signal });
    if (!response.ok) {
      let body: { detail?: unknown } = {};
      try { body = await response.json(); } catch { /* no JSON response */ }
      if (response.status === 429) {
        const msg = typeof body.detail === "string" ? body.detail : "Trop de requêtes. Réessayez dans quelques secondes.";
        throw new ApiError([msg], 429);
      }
      throw new ApiError(response.status === 422 ? detailMessages(body.detail) : [`Le service a renvoyé une erreur (${response.status}). Réessayez.`], response.status);
    }
    // Consume the body before clearing the timeout, including binary transfers.
    return path === "/render" ? { blob: await response.blob(), filename: filenameFromDisposition(response.headers.get("Content-Disposition")) } : await response.json();
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError([controller.signal.aborted ? "Délai dépassé (30 s). Réessayez dans un instant." : "Impossible de joindre le service"]);
  } finally { clearTimeout(timeout); }
}
export const api = {
  health: (): Promise<unknown> => request("/health"),
  themes: async (): Promise<Record<string, Theme>> => normalizeThemes(await request("/themes")),
  structureKit: async (): Promise<StructureKit> => {
    const [prompt, schema] = await Promise.all([request("/prompt-structure"), request("/schema")]) as [{ version: string; prompt: string }, Record<string, unknown>];
    return { version: prompt.version, prompt: prompt.prompt, schema };
  },
  validate: (texte: string): Promise<StructureValidation> => request("/validate", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ json: texte }) }),
  render: (structure: Structure, theme: string): Promise<{ blob: Blob; filename: string }> => request("/render", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ structure, theme }) }),
  generate: (file: File): Promise<Structure> => { if (!generateEnabled) return Promise.reject(new ApiError(["Bientôt disponible"])); const form = new FormData(); form.append("file", file); return request("/generate", { method: "POST", body: form }); }
};
export function downloadDocument(result: { blob: Blob; filename: string }) {
  const url = URL.createObjectURL(result.blob);
  const link = document.createElement("a"); link.href = url; link.download = result.filename; document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
const defaultPalette: [string, string, string, string, string] = ["Calibri", "#1F3864", "#5B6B7F", "#222222", "#F7F8FA"];
const palettes: Record<string, [string, string, string, string, string]> = {
  academic: ["Times New Roman", "#1B365D", "#5B6B7F", "#1F242D", "#FAF8F5"],
  compte_rendu_tp: ["Calibri", "#1D4ED8", "#C2410C", "#1E293B", "#F8FAFC"],
  modern_tech: ["Segoe UI", "#0F766E", "#0891B2", "#0F172A", "#ECFEFF"],
  universitaire: ["Cambria", "#312E81", "#B45309", "#1C1917", "#FEFCE8"],
  classique_bordeaux: ["Georgia", "#7F1D1D", "#92400E", "#292524", "#FFF7ED"],
  rapport_ingenieur: ["Calibri", "#0F172A", "#0284C7", "#1E293B", "#F0F9FF"],
  minimal_gris: ["Arial", "#18181B", "#52525B", "#27272A", "#FAFAFA"],
  nature_vert: ["Trebuchet MS", "#14532D", "#15803D", "#1A2E1A", "#F0FDF4"],
  litteraire: ["Garamond", "#451A03", "#92400E", "#291D12", "#FFFBEB"],
  accessible: ["Verdana", "#000000", "#0047AB", "#000000", "#FFFFFF"],
};
/** The service may return either full theme objects or a simple key → name map. */
export function normalizeThemes(data: unknown): Record<string, Theme> {
  if (!data || typeof data !== "object") return {};
  const out: Record<string, Theme> = {};
  for (const [key, value] of Object.entries(data as Record<string, unknown>)) {
    const [font, primary, secondary, text, fond] = palettes[key] ?? defaultPalette;
    const base: Theme = { nom: key, police_principale: font, couleur_primaire: primary, couleur_secondaire: secondary, couleur_texte: text, couleur_fond: fond, taille_titre: 20, taille_section: 14, taille_texte: 11 };
    if (typeof value === "string") { out[key] = { ...base, nom: value }; continue; }
    if (!value || typeof value !== "object") { out[key] = base; continue; }
    const theme: Theme = { ...base };
    const fields = value as Record<string, unknown>;
    for (const field of ["nom", "description", "categorie", "police_principale", "police_web", "police_code", "couleur_primaire", "couleur_secondaire", "couleur_accent", "couleur_texte", "couleur_fond", "couleur_fond_code", "couleur_bordure_cadre"] as const) {
      if (typeof fields[field] === "string" && fields[field]) theme[field] = fields[field] as string;
    }
    if (typeof fields["style_titre"] === "string" && ["souligne", "bandeau", "barre_gauche", "epure"].includes(fields["style_titre"])) {
      theme.style_titre = fields["style_titre"] as StyleTitre;
    }
    if (typeof fields["style_section"] === "string" && ["barre_gauche", "souligne", "pilule", "classique"].includes(fields["style_section"])) {
      theme.style_section = fields["style_section"] as StyleSection;
    }
    for (const field of ["taille_titre", "taille_section", "taille_texte", "interligne"] as const) {
      if (typeof fields[field] === "number" && fields[field]) theme[field] = fields[field] as number;
    }
    out[key] = theme;
  }
  return out;
}
