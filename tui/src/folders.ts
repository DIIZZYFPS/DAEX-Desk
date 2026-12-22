// Folders as they are typed after /project: found, and completed. Any folder on this machine can be
// named there; the Portal then keeps it as a project.
import { readdirSync, realpathSync, statSync } from "node:fs"
import { homedir } from "node:os"
import { basename, dirname, join, resolve, sep } from "node:path"

/** what was typed or pasted, as a path: quotes and a shell's backslashes are left out, ~ is home */
export function expand(typed: string, base: string, home = homedir()): string {
  let s = typed.trim().replace(/^(['"])(.*)\1$/, "$2")
  if (sep === "/") s = s.replace(/\\(.)/g, "$1")
  return resolve(base, /^~(?=$|[\\/])/.test(s) ? join(home, s.slice(1)) : s)
}

/** whether it is written as a path, rather than as a project's name */
export const isPath = (s: string) => /^['"]?(~|\.)/.test(s.trim()) || /[\\/]/.test(s)

const isDir = (p: string) => {
  try {
    return statSync(p).isDirectory()
  } catch {
    return false
  }
}

const real = (p: string) => {
  try {
    return realpathSync(p)
  } catch {
    return p
  }
}

const norm = (p: string) => (sep === "\\" ? p.toLowerCase() : p)

/** `home`: it is the user's home folder, which is only opened once they say they trust it */
export function findFolder(typed: string, base: string, home = homedir()): { path: string; home?: true } | { problem: string } {
  const path = expand(typed, base, home)
  if (!isDir(path)) return { problem: `There is no folder ${path}.` }
  const at = norm(real(path)), own = norm(real(home))
  if (at === own) return { path, home: true }
  if (own.startsWith(at.endsWith(sep) ? at : at + sep)) return { problem: `${path} is the whole machine's: name a folder in it.` }
  return { path }
}

/** the folders it could be going on to, the one it already names first */
export function complete(typed: string, base: string, most = 8, home = homedir()): string[] {
  const path = expand(typed, base, home), open = /[\\/]['"]?$/.test(typed) || /^~$/.test(typed.trim())
  const parent = open ? path : dirname(path), start = open ? "" : basename(path).toLowerCase()
  let names: string[] = []
  try {
    names = readdirSync(parent, { withFileTypes: true })
      .filter((e) => (e.isDirectory() || (e.isSymbolicLink() && isDir(join(parent, e.name)))) && (start.startsWith(".") || !e.name.startsWith(".")) && e.name.toLowerCase().startsWith(start))
      .map((e) => e.name)
  } catch {} // not there, or not to be read
  names.sort((a, b) => Number(b.toLowerCase() === start) - Number(a.toLowerCase() === start) || a.localeCompare(b))
  const found = names.map((n) => join(parent, n))
  return [...(open && "path" in findFolder(typed, base, home) ? [path] : []), ...found].slice(0, most)
}
