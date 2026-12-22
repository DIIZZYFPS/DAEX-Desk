// How the terminal is reached, and so how much drawing it can take. Over SSH every changed cell
// is bytes on a network: the draft measured 2.5 MB/s at 284×70, which a slow link cannot carry.

export interface Link {
  remote: string // "" locally, else "ssh"
  mux: string // tmux, screen, zellij or ""
  term: string
  truecolor: boolean
  utf8: boolean
  /**
   * frames a second: while something moves, at rest, and when the window is not looked at.
   * Locally he rests at 30 too: at 15 his drift steps visibly (frames 67 ms apart), for 4% CPU saved.
   */
  fps: { live: number; rest: number; blur: number }
  /** bytes a second the drawing may send; frames are spaced out to stay under it */
  budget: number
  /** colour bits kept per channel: fewer bits, fewer cells that changed only slightly */
  quant: number
}

export function link(env = process.env, platform = process.platform): Link {
  const remote = env.SSH_CONNECTION || env.SSH_CLIENT || env.SSH_TTY ? "ssh" : ""
  const mux = env.TMUX ? "tmux" : env.ZELLIJ ? "zellij" : env.STY ? "screen" : ""
  const wt = !!env.WT_SESSION
  const term = env.KITTY_WINDOW_ID ? "kitty" : env.TERM_PROGRAM || (wt ? "windows-terminal" : env.TERM || (platform === "win32" ? "windows" : "unknown"))
  const truecolor = /truecolor|24bit/.test(env.COLORTERM ?? "") || term === "kitty" || wt || env.TERM_PROGRAM === "vscode" || env.TERM_PROGRAM === "WezTerm" || !!env.OPENTUI_FORCE_TRUECOLOR
  const utf8 = /utf-?8/i.test(env.LC_ALL || env.LC_CTYPE || env.LANG || "") || wt || (platform === "win32" && !remote)
  const kbps = Number(env.DAEX_TUI_KBPS) // an explicit budget wins, in kilobytes a second
  // an explicit pace wins too: "live,rest,blur" frames a second, e.g. DAEX_TUI_FPS=60,30,2
  const [live, rest, blur] = (env.DAEX_TUI_FPS ?? "").split(",").map(Number)
  return {
    remote,
    mux,
    term,
    truecolor,
    utf8,
    fps: live! > 0 ? { live: live!, rest: rest! > 0 ? rest! : live!, blur: blur! > 0 ? blur! : 2 } : remote ? { live: 12, rest: 4, blur: 1 } : { live: 30, rest: 30, blur: 2 },
    // locally the terminal reads from memory: a cap would only cost frames (crop needs ~7 MB/s)
    budget: kbps > 0 ? kbps * 1000 : remote ? 150_000 : Infinity,
    quant: remote ? 0xf0 : 0xfc,
  }
}

/**
 * Estimated bytes to redraw `changed` cells. Scattered dots change one cell at a time, and
 * each is sent with its own cursor move, foreground, background and reset: measured at
 * 37 to 60 bytes a changed cell in true colour (more when fewer cells change together).
 */
export const bytesFor = (changed: number, truecolor: boolean) => changed * (truecolor ? 45 : 30)
