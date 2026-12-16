// How the terminal is reached, and so how much drawing it can take. Over SSH every changed cell
// is bytes on a network: the draft measured 2.5 MB/s at 284×70, which a slow link cannot carry.

export interface Link {
  remote: string // "" locally, else "ssh"
  mux: string // tmux, screen, zellij or ""
  term: string
  truecolor: boolean
  utf8: boolean
  /** frames a second: while something moves, at rest, and when the window is not looked at */
  fps: { live: number; rest: number; blur: number }
  /** bytes a second the drawing may send; frames are spaced out to stay under it */
  budget: number
  /** colour bits kept per channel: fewer bits, fewer cells that changed only slightly */
  quant: number
}

export function link(env = process.env): Link {
  const remote = env.SSH_CONNECTION || env.SSH_CLIENT || env.SSH_TTY ? "ssh" : ""
  const mux = env.TMUX ? "tmux" : env.ZELLIJ ? "zellij" : env.STY ? "screen" : ""
  const term = env.KITTY_WINDOW_ID ? "kitty" : env.TERM_PROGRAM || env.TERM || "unknown"
  const truecolor = /truecolor|24bit/.test(env.COLORTERM ?? "") || term === "kitty" || !!env.OPENTUI_FORCE_TRUECOLOR
  const utf8 = /utf-?8/i.test(env.LC_ALL || env.LC_CTYPE || env.LANG || "")
  const kbps = Number(env.DAEX_TUI_KBPS) // an explicit budget wins, in kilobytes a second
  return {
    remote,
    mux,
    term,
    truecolor,
    utf8,
    fps: remote ? { live: 12, rest: 4, blur: 1 } : { live: 30, rest: 15, blur: 2 },
    budget: (kbps > 0 ? kbps : remote ? 150 : 2500) * 1000,
    quant: remote ? 0xf0 : 0xfc,
  }
}

/**
 * Estimated bytes to redraw `changed` cells. Scattered dots change one cell at a time, and
 * each is sent with its own cursor move, foreground, background and reset: measured at
 * 37 to 60 bytes a changed cell in true colour (more when fewer cells change together).
 */
export const bytesFor = (changed: number, truecolor: boolean) => changed * (truecolor ? 45 : 30)
