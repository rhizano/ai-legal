/**
 * Smart search for the Knowledge Repository monitoring tables.
 *
 * A free-form query such as "perda no 1 tahun 2026 pasal 24" is split into
 * structured parts (jenis, nomor, tahun, pasal) plus the remaining words. A row
 * must match every structured part that is present, and contain every remaining
 * word in its text fields. Plain keyword queries keep working: with no
 * structured part the query is just a word search over several fields.
 *
 * Supported forms (case-insensitive):
 *   jenis   uu | undang-undang | pp | peraturan pemerintah | perda | peraturan daerah
 *           | permen | perpres | keppres | perppu | pojk | pbi | kuhperdata ...
 *   nomor   "no 1", "no. 1", "nomor 1", "uu 11", "11/2008"
 *   tahun   "tahun 2026", "thn 2026", "11/2008", or a bare year (19xx/20xx)
 *   pasal   "pasal 24", "psl 24", "pasal 24a"
 */

export interface ParsedQuery {
  jenis?: string;
  nomor?: string;
  tahun?: number;
  pasal?: string;
  /** Remaining lower-case words; every one must appear in the row text. */
  terms: string[];
}

// Longest phrases first, so "peraturan pemerintah pengganti undang-undang"
// is read as Perppu and not as PP followed by UU.
const JENIS_ALIASES: ReadonlyArray<readonly [string, string]> = [
  ["peraturan pemerintah pengganti undang-undang", "Perppu"],
  ["peraturan pemerintah pengganti undang undang", "Perppu"],
  ["peraturan otoritas jasa keuangan", "POJK"],
  ["peraturan bank indonesia", "PBI"],
  ["peraturan pemerintah", "PP"],
  ["peraturan menteri", "Permen"],
  ["peraturan daerah", "Perda"],
  ["peraturan presiden", "Perpres"],
  ["keputusan presiden", "Keppres"],
  ["burgerlijk wetboek", "KUHPerdata"],
  ["undang-undang", "UU"],
  ["undang undang", "UU"],
  ["kuh perdata", "KUHPerdata"],
  ["kuhperdata", "KUHPerdata"],
  ["perppu", "Perppu"],
  ["perpres", "Perpres"],
  ["keppres", "Keppres"],
  ["permen", "Permen"],
  ["perda", "Perda"],
  ["pojk", "POJK"],
  ["pbi", "PBI"],
  ["pp", "PP"],
  ["uu", "UU"],
];

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Remove the first match of `re` from `text` and return the capture groups. */
function take(
  text: string,
  re: RegExp,
): { rest: string; groups: string[] | null } {
  const m = re.exec(text);
  if (!m) return { rest: text, groups: null };
  const rest = `${text.slice(0, m.index)} ${text.slice(m.index + m[0].length)}`;
  return { rest, groups: m.slice(1) };
}

export function parseQuery(raw: string): ParsedQuery {
  let text = ` ${raw.toLowerCase().replace(/\s+/g, " ").trim()} `;
  const out: ParsedQuery = { terms: [] };
  if (text.trim() === "") return out;

  // "11/2008" -> nomor 11, tahun 2008
  let r = take(text, /(?<![\w/])(\d{1,5})\s*\/\s*((?:19|20)\d{2})(?![\w/])/);
  if (r.groups) {
    out.nomor = r.groups[0];
    out.tahun = Number(r.groups[1]);
    text = r.rest;
  }

  // pasal 24 / psl 24 / pasal 24a
  r = take(text, /(?<!\w)(?:pasal|psl)\s*(\d+[a-z]?)(?!\w)/);
  if (r.groups) {
    out.pasal = r.groups[0];
    text = r.rest;
  }

  // tahun 2026 / thn 2026
  if (out.tahun === undefined) {
    r = take(text, /(?<!\w)(?:tahun|thn|th)\.?\s*((?:19|20)\d{2})(?!\w)/);
    if (r.groups) {
      out.tahun = Number(r.groups[0]);
      text = r.rest;
    }
  }

  // nomor 1 / no 1 / no. 1
  if (out.nomor === undefined) {
    r = take(text, /(?<!\w)(?:nomor|nmr|no)\b\.?\s*(\d+[a-z]?)(?!\w)/);
    if (r.groups) {
      out.nomor = r.groups[0];
      text = r.rest;
    }
  }

  // jenis, optionally followed by a bare number ("uu 11") when nomor is unset
  for (const [alias, canonical] of JENIS_ALIASES) {
    const re = new RegExp(`(?<![\\w-])${escapeRegExp(alias)}(?![\\w-])`);
    const m = re.exec(text);
    if (!m) continue;
    out.jenis = canonical;
    const after = text.slice(m.index + m[0].length);
    let consumed = m[0].length;
    if (out.nomor === undefined) {
      const num = /^\s+(\d{1,5}[a-z]?)(?!\w)/.exec(after);
      if (num) {
        out.nomor = num[1];
        consumed += num[0].length;
      }
    }
    text = `${text.slice(0, m.index)} ${text.slice(m.index + consumed)}`;
    break;
  }

  // a bare year left over, e.g. "uu 11 2008"
  if (out.tahun === undefined) {
    r = take(text, /(?<!\w)((?:19|20)\d{2})(?!\w)/);
    if (r.groups) {
      out.tahun = Number(r.groups[0]);
      text = r.rest;
    }
  }

  out.terms = text.split(/[\s,;]+/).filter((w) => w.length > 0);
  return out;
}

/** True when the query has at least one structured part. */
export function hasStructure(p: ParsedQuery): boolean {
  return (
    p.jenis !== undefined ||
    p.nomor !== undefined ||
    p.tahun !== undefined ||
    p.pasal !== undefined
  );
}

/** Short human-readable reading of the query, shown under the search box. */
export function describeParsed(p: ParsedQuery): string {
  const parts: string[] = [];
  if (p.jenis) parts.push(`Jenis: ${p.jenis}`);
  if (p.nomor) parts.push(`No.: ${p.nomor}`);
  if (p.tahun !== undefined) parts.push(`Tahun: ${p.tahun}`);
  if (p.pasal) parts.push(`Pasal: ${p.pasal.toUpperCase()}`);
  if (p.terms.length > 0) parts.push(`Kata kunci: ${p.terms.join(" ")}`);
  return parts.join(" · ");
}

function stripZeros(s: string): string {
  return s.replace(/^0+(?=\d)/, "");
}

function nomorMatches(rowNomor: string, wanted: string): boolean {
  const w = stripZeros(wanted.toLowerCase());
  return rowNomor
    .toLowerCase()
    .split(/[^a-z0-9]+/)
    .filter(Boolean)
    .some((tok) => stripZeros(tok) === w);
}

function pasalMatches(rowPasal: string | null, wanted: string): boolean {
  if (!rowPasal) return false;
  const row = rowPasal.toLowerCase().replace(/^\s*pasal\s*/, "").trim();
  const w = wanted.toLowerCase();
  if (row === w) return true;
  // "24 ayat (1)" matches pasal 24, but "24a" does not.
  return row.startsWith(w) && !/[a-z0-9]/.test(row.charAt(w.length));
}

function textHas(haystack: string, terms: string[]): boolean {
  const h = haystack.toLowerCase();
  return terms.every((t) => h.includes(t));
}

export interface RegulationRow {
  jenis_peraturan: string;
  nomor: string;
  tahun: number;
  pasal: string | null;
  judul: string;
  status: string;
  source: string;
}

export interface ArticleRow {
  judul: string;
  sumber: string;
  tahun: number | null;
  status: string | null;
  source: string;
}

export function matchRegulation(r: RegulationRow, p: ParsedQuery): boolean {
  if (p.jenis && r.jenis_peraturan.toLowerCase() !== p.jenis.toLowerCase()) return false;
  if (p.nomor && !nomorMatches(String(r.nomor ?? ""), p.nomor)) return false;
  if (p.tahun !== undefined && Number(r.tahun) !== p.tahun) return false;
  if (p.pasal && !pasalMatches(r.pasal, p.pasal)) return false;
  if (p.terms.length === 0) return true;
  const hay = [r.judul, r.jenis_peraturan, r.nomor, r.status, r.source, r.pasal ?? ""].join(" ");
  return textHas(hay, p.terms);
}

/**
 * Articles carry no jenis, nomor or pasal, so a query that names one of them
 * cannot match an article. Tahun and keywords are matched.
 */
export function matchArticle(a: ArticleRow, p: ParsedQuery): boolean {
  if (p.jenis || p.nomor || p.pasal) return false;
  if (p.tahun !== undefined && a.tahun !== p.tahun) return false;
  if (p.terms.length === 0) return true;
  return textHas([a.judul, a.sumber, a.status ?? "", a.source].join(" "), p.terms);
}
