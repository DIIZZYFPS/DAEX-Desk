// How far behind the far end of a remote link is, measured rather than guessed.
//
// A status query (ESC [5n) goes out behind the frames already written; the terminal answers (ESC [0n) only when it
// has read everything before it. So the time to the answer is the round trip plus whatever is queued on the way:
// in the pty, sshd, TCP, a relay. The least time seen lately is the round trip alone; anything above it is queue,
// and a queue is what makes a remote TUI feel late. The budget follows: less when a queue builds, more while none does.

const QUERY = "\x1b[5n", ANSWER = "\x1b[0n"

export class LinkProbe {
  budget: number // bytes a second the link is given
  lag = 0 // the last answer's delay, ms
  base = 0 // the least delay in the last ten seconds: the round trip with nothing queued
  answered = false // the terminal has answered at least once; until then the budget is the fixed guess
  dead = false // it never answers: stop asking
  usage = 0 // bytes a second actually sent lately, set by the host
  private sentAt = -1
  private recent: number[] = []
  private misses = 0

  constructor(
    private write: (s: string) => boolean,
    start: number,
    private min = 16_000,
    private max = 4_000_000,
    private every = 250, // ms between queries
  ) {
    this.budget = start
  }

  /**
   * The link is behind: a query has been out longer than a clear round trip allows. Sending more now only deepens
   * the queue, so the host holds frames until the answer is back.
   */
  behind(now: number) {
    return this.answered && this.sentAt >= 0 && now - this.sentAt > this.base + 60
  }

  /** after each frame: ask again if the last answer is in and it is time */
  tick(now: number) {
    if (this.dead) return
    if (this.sentAt >= 0) {
      // no answer: either a deep queue or a terminal that does not answer
      if (now - this.sentAt > 3000) {
        this.sentAt = -1
        if (!this.answered && ++this.misses >= 2) this.dead = true
        else this.budget = Math.max(this.min, this.budget * 0.5)
      }
      return
    }
    if (now - this.lastAsked < this.every) return
    if (this.write(QUERY)) (this.sentAt = now), (this.lastAsked = now)
  }
  private lastAsked = -1e9

  /** raw input: true if it was the answer, which is then not a key */
  input(seq: string, now: number): boolean {
    if (!seq.includes(ANSWER)) return false
    if (this.sentAt < 0) return true // late, after a timeout
    this.lag = now - this.sentAt
    this.sentAt = -1
    this.answered = true
    this.recent.push(this.lag)
    if (this.recent.length > Math.floor(10_000 / this.every)) this.recent.shift()
    this.base = Math.min(...this.recent)
    const queue = this.lag - this.base
    // back off fast when a queue builds, recover gently when it is gone: the screen should never run behind
    if (queue > 120) this.budget *= 0.6
    else if (queue > 50) this.budget *= 0.9
    else if (this.usage > this.budget * 0.6) this.budget *= 1.12 // grow only while it is used: an untested budget would flood on the next burst
    this.budget = Math.min(this.max, Math.max(this.min, this.budget))
    return true
  }
}
