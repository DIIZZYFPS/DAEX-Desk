// Web links in text that is about to be wrapped. A link's characters are swapped for private ones, one for
// one, so that markdown cleaning and wrapping treat it as a word like any other; each row is then turned
// back into text, with where on it the links are.

export type Span = [from: number, n: number, url: string]
export type Shown = [text: string, links: Span[]]

const ADDRESS = "https?://(?:[^\\s<>\"`()\\[\\]]|\\([^\\s<>\"`()]*\\))+"
const BARE = new RegExp(ADDRESS, "gi")
const BOTH = new RegExp(`\\[([^\\[\\]\\n]+)\\]\\((${ADDRESS})(?:\\s+"[^"\\n]*")?\\)|${ADDRESS}`, "gi")
const FIRST = 0xe000, MOST = 0xf8ff - FIRST + 1
const TAIL = /(?:[.,;:!?'*…]|__)+$/ // the sentence's, not the address's

/**
 * The text with its links held, and what turns a row of it back: call that once for each row, in order.
 * With `markdown`, [words](address) shows its words alone, unless they read as an address themselves.
 */
export function hold(text: string, markdown = true): [string, (row: string) => Shown] {
  if (!/https?:\/\//i.test(text)) return [text, (row) => [row, []]]
  const held: { chars: string[]; at: number; url: string }[] = []
  const put = (shown: string, url: string) => {
    if (held.length >= MOST) return shown
    const mark = String.fromCharCode(FIRST + held.length)
    held.push({ chars: [...shown].filter((c) => c !== " "), at: 0, url })
    return [...shown].map((c) => (c === " " ? c : mark)).join("")
  }
  const out = text.replace(/[\ue000-\uf8ff]/g, "□").replace(markdown ? BOTH : BARE, (all, words, to) => {
    if (markdown && to) {
      const label = String(words).replace(/\*\*|__|`/g, "").trim() || to
      // words that look like another address would hide where it goes
      return put(label, to) + (/\w\.\w|:\/\//.test(label) && !String(to).includes(label) ? ` (${put(to, to)})` : "")
    }
    const tail = TAIL.exec(all)?.[0] ?? "", url = all.slice(0, all.length - tail.length)
    return put(url, url) + tail
  })
  return [out, (row) => {
    const links: Span[] = []
    let s = "", n = 0, last = -1
    for (const c of row) {
      const id = c.charCodeAt(0) - FIRST, h = id >= 0 ? held[id] : undefined
      if (h) {
        const open = links.at(-1)
        s += h.chars[h.at++] ?? " "
        if (open && last === id && n - (open[0] + open[1]) <= 1) open[1] = n - open[0] + 1 // over the space between two of its words
        else links.push([n, 1, h.url])
        last = id
      } else s += c
      n++
    }
    return [s, links]
  }]
}
