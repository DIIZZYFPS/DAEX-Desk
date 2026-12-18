// Small shared helpers. Colours are 0xRRGGBB numbers throughout: no string parsing per cell.

export const clamp = (x: number, a = 0, b = 1) => (x < a ? a : x > b ? b : x)
export const mix = (a: number, b: number, k: number) => a + (b - a) * k
/** smoothstep from a to b */
export const ss = (a: number, b: number, x: number) => {
  const t = clamp((x - a) / (b - a))
  return t * t * (3 - 2 * t)
}
/** interleaved gradient noise: a stable per-cell dither */
export const ign = (x: number, y: number) => {
  const v = 52.9829189 * ((0.06711056 * x + 0.00583715 * y) % 1)
  return v - Math.floor(v)
}

// One seeded generator, so the figure is stippled the same way on every start.
let seed = 4411
export const rand = () => (seed = (seed * 16807) % 2147483647) / 2147483647
export const reseed = (s: number) => {
  seed = s
}

export const hex = (s: string) => parseInt(s.length === 4 ? [...s.slice(1)].map((c) => c + c).join("") : s.slice(1), 16)
export const rgb = (r: number, g: number, b: number) =>
  (clamp(r | 0, 0, 255) << 16) | (clamp(g | 0, 0, 255) << 8) | clamp(b | 0, 0, 255)
/** a colour at k of its brightness */
export const shade = (c: number, k: number) => rgb(((c >> 16) & 255) * k, ((c >> 8) & 255) * k, (c & 255) * k)

/** Word wrap that keeps the text's own line breaks and breaks words longer than a line. */
export const wrap = (s: string, n: number): string[] => wrapped(s, n).map(([q]) => q)

/** how a row follows the one before it: a line of its own, after a space, or straight on (a broken word) */
export type Join = 0 | 1 | 2
/** wrap, saying how to put the rows together again */
export function wrapped(s: string, n: number): [string, Join][] {
  const out: [string, Join][] = []
  n = Math.max(4, n)
  for (const para of s.replace(/\t/g, "  ").split("\n")) {
    let line: string | null = null, join: Join = 0 // null: nothing on the row yet; "" is the start of an indent
    for (let word of para.split(" ")) {
      while (word.length > n) {
        if (line?.trim()) {
          out.push([line, join])
          join = 1
        }
        line = null
        out.push([word.slice(0, n), join])
        word = word.slice(n)
        join = 2
      }
      if (line !== null && line.length + 1 + word.length > n) {
        out.push([line, join])
        line = word
        join = 1
      } else line = line === null ? word : line + " " + word
    }
    out.push([line ?? "", join])
  }
  return out
}

export const plural = (n: number, one: string, many = one + "s") => `${n} ${n === 1 ? one : many}`
export const numw = (n: number) =>
  ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"][n] ?? String(n)
